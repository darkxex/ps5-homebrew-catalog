import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import catalog.__main__ as cli

from catalog.policy import check_publisher
from catalog.records import Record
from catalog.report import Report
from catalog.updates import find_gone, find_replacement, find_update, follow_license, follow_rename, is_older, is_release_bump, new_version, pick_asset

from helpers import record, reservation, write_record

OLD = record(
    titleid="PPSA01234", version="0.5.0",
    source_repo="https://github.com/example/example-app",
    artifact_url="https://github.com/example/example-app/releases/download/v0.5.0/example-0.5.0-PPSA01234.zip",
    icon_url="https://raw.githubusercontent.com/example/example-app/v0.5.0/sce_sys/icon0.png",
)


def asset(name, digest="sha256:" + "c" * 64):
    return {"name": name, "digest": digest, "size": 1000}


def release(tag, assets, prerelease=False, draft=False, published=None):
    made = {"tag_name": tag, "assets": assets, "prerelease": prerelease, "draft": draft}
    if published:
        made["published_at"] = published
    return made


class FakeGitHub:
    def __init__(self, releases):
        self._releases = releases

    def releases(self, owner, name):
        return self._releases


class PickAssetTests(unittest.TestCase):
    def test_same_name_wins(self):
        chosen, how = pick_asset([asset("PPSA01234.zip"), asset("other.zip")], "PPSA01234.zip", "1", "1", "2")
        self.assertEqual((chosen["name"], how), ("PPSA01234.zip", "same file name"))

    def test_version_in_file_name(self):
        assets = [asset("example-0.6.0-PPSA01234.zip"), asset("sdk-0.6.0.zip")]
        chosen, how = pick_asset(assets, "example-0.5.0-PPSA01234.zip", "v0.5.0", "0.5.0", "v0.6.0")
        self.assertEqual(chosen["name"], "example-0.6.0-PPSA01234.zip")

    def test_only_file_of_that_type(self):
        chosen, how = pick_asset([asset("renamed.zip"), asset("notes.txt")], "old.zip", "1", "1", "2")
        self.assertEqual(chosen["name"], "renamed.zip")

    def test_a_lone_file_of_another_title_id_is_not_the_successor(self):
        chosen, how = pick_asset([asset("PPSA26371.-.Geometry.Dash.Lite.zip")],
                                 "PPSA26370.-.Subway.Surfers.v2.zip", "1.0.0", "1.0.0", "1.0.1")
        self.assertIsNone(chosen)
        self.assertIn("another title ID", how)
        chosen, _ = pick_asset([asset("PPSA26370.-.Subway.Surfers.v3.zip")],
                               "PPSA26370.-.Subway.Surfers.v2.zip", "1.0.0", "1.0.0", "1.0.1")
        self.assertEqual(chosen["name"], "PPSA26370.-.Subway.Surfers.v3.zip")

    def test_ambiguous_or_missing(self):
        self.assertIsNone(pick_asset([asset("a.zip"), asset("b.zip")], "old.zip", "1", "1", "2")[0])
        self.assertIsNone(pick_asset([asset("a.ffpkg")], "old.zip", "1", "1", "2")[0])

    def test_desktop_builds_are_never_the_successor(self):
        chosen, how = pick_asset([asset("Game-Windows-1.0.4.zip")], "Game-PS5-1.0.2.zip", "v1.0.2", "1.0.2", "v1.0.4")
        self.assertIsNone(chosen)
        self.assertIn("desktop", how)
        chosen, how = pick_asset([asset("Game-Windows-1.0.4.zip"), asset("Game-PS5-1.0.4.zip")],
                                 "Game-PS5-1.0.2.zip", "v1.0.2", "1.0.2", "v1.0.4")
        self.assertEqual(chosen["name"], "Game-PS5-1.0.4.zip")


class LicenseTests(unittest.TestCase):
    def follow(self, listed, detected):
        github = mock.Mock()
        github.repo.return_value = {"license": {"spdx_id": detected} if detected else None}
        data = dict(OLD, license=listed)
        return follow_license(Record(Path("PPSA01234.json"), data), github)

    def test_a_different_license_is_replaced_by_the_detected_one(self):
        fixed, note = self.follow("Unlicensed", "GPL-3.0")
        self.assertEqual(fixed.data["license"], "GPL-3.0")
        self.assertIn("Unlicensed to GPL-3.0", note)

    def test_matching_or_undetected_licenses_stay(self):
        for listed, detected in (("GPL-3.0-or-later", "GPL-3.0"), ("MIT OR Apache-2.0", "MIT"),
                                 ("MIT", None), ("MIT", "NOASSERTION")):
            fixed, note = self.follow(listed, detected)
            self.assertEqual((fixed.data["license"], note), (listed, ""))


class VersionTests(unittest.TestCase):
    def test_follows_the_tag_in_the_record_style(self):
        self.assertEqual(new_version("0.5.0", "v0.5.0", "v0.6.0"), "0.6.0")
        self.assertEqual(new_version("v0.5.0", "v0.5.0", "v0.6.0"), "v0.6.0")
        self.assertEqual(new_version("01.000.060", "01.000.060", "01.000.062"), "01.000.062")
        self.assertEqual(new_version("vk-285-112", "vk-285-112", "vk-290-001"), "vk-290-001")


class IsOlderTests(unittest.TestCase):
    def test_compares_versions_not_text(self):
        self.assertTrue(is_older("v1.9.0", "v1.10.0"))
        self.assertFalse(is_older("v1.10.0", "v1.9.0"))
        self.assertTrue(is_older("build-76", "build-135"))
        self.assertTrue(is_older("ps5-v1.0.0", "ps5-v1.0.6"))

    def test_prereleases_and_unlike_tags_are_never_older(self):
        self.assertFalse(is_older("1.0.0", "1.0.0-beta.5"))
        self.assertFalse(is_older("v8.1.0-alpha-8", "v8.0.0-alpha-8"))
        self.assertFalse(is_older("build-5", "v1.0.0"))
        self.assertFalse(is_older("nightly", "v1.0.0"))


class FindUpdateTests(unittest.TestCase):
    def find(self, releases, data=OLD, icon_exists=True, archive_ok=True):
        return find_update(Record(Path("PPSA01234.json"), data), FakeGitHub(releases),
                           icon_exists=lambda url: icon_exists, archive_ok=lambda url, titleid: archive_ok)

    def test_the_newest_release_is_the_one_published_last_not_the_first_GitHub_lists(self):
        # A repository whose tags were moved can have the listed release first even though a later
        # one was published after it (Nuvio Max'd: v1.0.0.8 first, v1.0.0.11 second).
        update, reason = self.find([
            release("v0.5.0", [asset("example-0.5.0-PPSA01234.zip", digest="sha256:" + "a" * 64)],
                    published="2026-11-05T01:20:10Z"),
            release("v0.6.0", [asset("example-0.6.0-PPSA01234.zip")], published="2026-11-05T15:47:12Z"),
            release("v0.5.5", [asset("example-0.5.5-PPSA01234.zip")], published="2026-11-05T02:46:04Z"),
        ])
        self.assertEqual(reason, "")
        self.assertEqual(update.data["version"], "0.6.0")

    def test_proposes_the_newest_release_including_prereleases(self):
        update, reason = self.find([
            release("v0.7.0-beta", [asset("example-0.7.0-beta-PPSA01234.zip")], prerelease=True),
            release("v0.5.0", [asset("example-0.5.0-PPSA01234.zip")]),
        ])
        self.assertEqual(reason, "")
        self.assertTrue(update.prerelease)
        self.assertEqual(update.data["version"], "0.7.0-beta")
        self.assertEqual(update.data["sha256"], "c" * 64)
        self.assertTrue(update.data["artifact_url"].endswith("/v0.7.0-beta/example-0.7.0-beta-PPSA01234.zip"))
        self.assertIn("/v0.7.0-beta/", update.data["icon_url"])
        unchanged = {k for k in OLD if OLD[k] == update.data[k]}
        self.assertEqual(unchanged, set(OLD) - {"version", "artifact_url", "sha256", "icon_url"})

    def test_skips_drafts_and_up_to_date(self):
        update, reason = self.find([release("v0.9.0", [asset("x.zip")], draft=True),
                                    release("v0.5.0", [asset("example-0.5.0-PPSA01234.zip", digest="sha256:" + "a" * 64)])])
        self.assertEqual((update, reason), (None, "up to date"))

    def test_same_tag_with_a_replaced_file_is_reported(self):
        update, reason = self.find([release("v0.5.0", [asset("example-0.5.0-PPSA01234.zip")])])
        self.assertIsNone(update)
        self.assertIn("file was replaced", reason)

    def test_an_older_newest_release_is_not_proposed(self):
        update, reason = self.find([release("v0.4.9", [asset("example-0.4.9-PPSA01234.zip")])])
        self.assertIsNone(update)
        self.assertIn("older than the listed", reason)

    def test_a_newer_data_release_does_not_hide_the_apps_release(self):
        update, reason = self.find([
            release("database-2026.11.03-r5", [asset("database.json")]),
            release("v0.6.0", [asset("example-0.6.0-PPSA01234.zip")]),
            release("v0.5.0", [asset("example-0.5.0-PPSA01234.zip", digest="sha256:" + "a" * 64)]),
        ])
        self.assertEqual(reason, "")
        self.assertEqual(update.tag, "v0.6.0")

    def test_a_desktop_only_release_falls_back_to_the_previous_one(self):
        update, reason = self.find([
            release("v0.7.0", [asset("example-Windows-0.7.0.zip")]),
            release("v0.6.0", [asset("example-0.6.0-PPSA01234.zip")]),
            release("v0.5.0", [asset("example-0.5.0-PPSA01234.zip")]),
        ])
        self.assertEqual(update.tag, "v0.6.0")

    def test_no_usable_release_keeps_the_newest_ones_reason(self):
        update, reason = self.find([
            release("v0.7.0", [asset("example-Windows-0.7.0.zip")]),
            release("v0.6.0", [asset("notes.txt")]),
            release("v0.5.0", [asset("example-0.5.0-PPSA01234.zip", digest="sha256:" + "a" * 64)]),
        ])
        self.assertIsNone(update)
        self.assertIn("v0.7.0", reason)
        self.assertIn("desktop", reason)

    def test_unprefixed_tags_after_a_ps5_prefix_are_still_followed(self):
        ps5 = dict(OLD, version="1.0.0", artifact_url=OLD["artifact_url"].replace(
            "v0.5.0/example-0.5.0-PPSA01234.zip", "ps5-v1.0.0/PPSA01234.zip"),
            icon_url=OLD["icon_url"].replace("v0.5.0", "ps5-v1.0.0"))
        update, reason = self.find([release("1.5.5", [asset("PPSA01234.zip")]),
                                    release("ps5-v1.0.0", [asset("PPSA01234.zip", digest="sha256:" + "a" * 64)])],
                                   data=ps5)
        self.assertEqual(reason, "")
        self.assertEqual(update.tag, "1.5.5")

    def test_skips_releases_that_are_not_versions(self):
        update, reason = self.find([release("build-cache", [asset("ccache-clang18.tar")], prerelease=True),
                                    release("v0.6.0", [asset("example-0.6.0-PPSA01234.zip")])])
        self.assertEqual(reason, "")
        self.assertEqual(update.data["version"], "0.6.0")

    def test_an_icon_inside_the_zip_moves_with_the_file(self):
        inside = dict(OLD, icon_url=None, icon_member="PPSA01234/sce_sys/icon0.png")
        update, reason = self.find([release("v0.6.0", [asset("example-0.6.0-PPSA01234.zip")])], data=inside)
        self.assertEqual(reason, "")
        self.assertIsNone(update.data["icon_url"])
        self.assertEqual(update.data["icon_member"], "PPSA01234/sce_sys/icon0.png")
        self.assertEqual(update.data["version"], "0.6.0")

    def test_keeps_icon_when_missing_at_new_tag(self):
        update, _ = self.find([release("v0.6.0", [asset("example-0.6.0-PPSA01234.zip")])], icon_exists=False)
        self.assertEqual(update.data["icon_url"], OLD["icon_url"])
        self.assertTrue(any("icon kept" in note for note in update.notes))

    def test_a_zip_without_eboot_is_passed_over_for_the_previous_release(self):
        # A release of something else in the same repository (a front end, a data pack) ships a
        # lone .zip that is "the only one of its type", but it holds no eboot.bin.
        update, reason = self.find([
            release("es-data-1", [asset("front-end.zip")], prerelease=True, published="2026-11-06T00:00:00Z"),
            release("v0.6.0", [asset("example-0.6.0-PPSA01234.zip")], published="2026-11-05T00:00:00Z"),
        ], archive_ok=False)
        self.assertIsNone(update)
        self.assertIn("eboot.bin", reason)

    def test_the_eboot_check_reads_the_chosen_file_and_the_title_id(self):
        seen = []
        find_update(Record(Path("PPSA01234.json"), OLD),
                    FakeGitHub([release("v0.6.0", [asset("example-0.6.0-PPSA01234.zip")])]),
                    icon_exists=lambda url: True,
                    archive_ok=lambda url, titleid: seen.append((url, titleid)) or True)
        self.assertEqual(seen, [("https://github.com/example/example-app/releases/download/v0.6.0/"
                                 "example-0.6.0-PPSA01234.zip", "PPSA01234")])

    def test_only_an_archive_that_was_read_and_lacks_eboot_is_rejected(self):
        from catalog import artifacts, updates
        url = "https://example.invalid/a.zip"
        for names, expected in ((["eboot.bin", "sce_sys/param.json"], True),
                                (["PPSA01234/eboot.bin"], True),
                                (["PPSA09999/eboot.bin"], False),
                                (["ES-DE/es-de.elf", "readme.txt"], False)):
            with mock.patch.object(artifacts, "zip_names", return_value=names):
                self.assertEqual(updates._archive_has_eboot(url, "PPSA01234"), expected, names)
        with mock.patch.object(artifacts, "zip_names", side_effect=artifacts.DownloadError("no ranges")):
            self.assertTrue(updates._archive_has_eboot(url, "PPSA01234"))

    def test_needs_a_digest(self):
        update, reason = self.find([release("v0.6.0", [asset("example-0.6.0-PPSA01234.zip", digest=None)])])
        self.assertIsNone(update)
        self.assertIn("no digest", reason)

    def test_gone_means_repository_release_or_file_not_found(self):
        listed = Record(Path("PPSA01234.json"), OLD)
        there = release("v0.5.0", [asset("example-0.5.0-PPSA01234.zip")])
        cases = [
            (None, there, "the repository no longer exists"),
            ({}, None, "the release v0.5.0 no longer exists"),
            ({}, release("v0.5.0", [asset("other.zip")]), "the release v0.5.0 no longer has example-0.5.0-PPSA01234.zip"),
            ({}, there, None),
        ]
        for repo, found, expected in cases:
            github = mock.Mock(repo=lambda owner, name: repo, release_by_tag=lambda owner, name, tag: found)
            self.assertEqual(find_gone(listed, github), expected)
        self.assertIsNone(find_gone(Record(Path("PPSA01234.json"), reservation(titleid="PPSA01234")), mock.Mock()))

    def test_a_gone_release_is_replaced_by_an_earlier_one_before_withdrawing(self):
        listed = Record(Path("PPSA01234.json"), OLD)
        check = lambda releases: find_replacement(listed, FakeGitHub(releases), icon_exists=lambda url: True,
                                                  archive_ok=lambda url, titleid: True)
        # v0.5.0 (listed) was deleted; v0.4.0 is still there.
        update = check([release("v0.4.0", [asset("example-0.4.0-PPSA01234.zip")])])
        self.assertEqual((update.tag, update.data["version"], update.replaces), ("v0.4.0", "0.4.0", "v0.5.0"))
        self.assertIn("is gone", update.notes[-1])
        self.assertIn("an earlier", update.notes[-1])
        # The newest release that fits wins, and one without the app's file is passed over.
        update = check([release("v0.4.1", [asset("data.json")]),
                        release("v0.4.0", [asset("example-0.4.0-PPSA01234.zip")])])
        self.assertEqual(update.tag, "v0.4.0")
        # The listed tag itself (it lost its file) and releases with no usable file give nothing.
        self.assertIsNone(check([release("v0.5.0", [asset("other.zip")])]))
        self.assertIsNone(check([release("v0.4.0", [asset("example-0.4.0-PPSA01234.zip", digest=None)])]))
        self.assertIsNone(check([]))
        self.assertIsNone(find_replacement(Record(Path("PPSA01234.json"), reservation(titleid="PPSA01234")), mock.Mock()))

    def test_reservations_are_skipped(self):
        self.assertEqual(self.find([], data=reservation(titleid="PPSA01234")), (None, "reservation"))


class FollowRenameTests(unittest.TestCase):
    def follow(self, full_name):
        github = mock.Mock()
        github.repo.return_value = {"full_name": full_name}
        return follow_rename(Record(Path("PPSA01234.json"), OLD), github)

    def test_a_renamed_repository_moves_every_url(self):
        renamed, note = self.follow("example/new-name")
        self.assertEqual(renamed.data["source_repo"], "https://github.com/example/new-name")
        self.assertEqual(renamed.data["artifact_url"],
                         OLD["artifact_url"].replace("example/example-app", "example/new-name"))
        self.assertEqual(renamed.data["icon_url"],
                         OLD["icon_url"].replace("example/example-app", "example/new-name"))
        self.assertIn("new-name", note)

    def test_the_same_name_changes_nothing(self):
        same, note = self.follow("example/example-app")
        self.assertEqual((same.data, note), (OLD, ""))

    def test_a_move_to_another_owner_is_not_followed(self):
        same, note = self.follow("someone-else/example-app")
        self.assertEqual((same.data, note), (OLD, ""))


class BumpPolicyTests(unittest.TestCase):
    def setUp(self):
        self.github = FakeGitHub([release("v0.6.0", [asset("example-0.6.0-PPSA01234.zip")])])
        self.old = Record(Path("PPSA01234.json"), OLD)
        update, _ = find_update(self.old, self.github, icon_exists=lambda url: True,
                                archive_ok=lambda url, titleid: True)
        self.new = Record(Path("PPSA01234.json"), update.data)

    def test_newest_release_bump_is_recognised(self):
        self.assertTrue(is_release_bump(self.old, self.new, self.github))

    def test_a_newer_data_release_does_not_stop_a_bump(self):
        github = FakeGitHub([release("database-2026.11.03-r5", [asset("database.json")]),
                             release("v0.6.0", [asset("example-0.6.0-PPSA01234.zip")])])
        self.assertTrue(is_release_bump(self.old, self.new, github))
        github = FakeGitHub([release("v0.7.0", [asset("example-0.7.0-PPSA01234.zip")]),
                             release("v0.6.0", [asset("example-0.6.0-PPSA01234.zip")])])
        self.assertFalse(is_release_bump(self.old, self.new, github))

    def test_a_newer_tester_prerelease_with_only_desktop_zips_does_not_stop_a_bump(self):
        # New Blitz: v1.0.12 was followed by "tester-1.0.12-1", a pre-release with desktop zips only.
        github = FakeGitHub([
            release("tester-0.6.0-1", [asset("example-v0.6.0-tester1-Windows-x64.zip")], prerelease=True,
                    published="2026-11-06T09:00:00Z"),
            release("v0.6.0", [asset("example-0.6.0-PPSA01234.zip")], published="2026-11-06T08:00:00Z")])
        self.assertTrue(is_release_bump(self.old, self.new, github))
        # A newer release that does hold a successor file still stops it.
        github = FakeGitHub([
            release("v0.7.0", [asset("example-0.7.0-PPSA01234.zip")], published="2026-11-07T09:00:00Z"),
            release("tester-0.6.0-1", [asset("example-v0.6.0-tester1-Windows-x64.zip")], prerelease=True,
                    published="2026-11-06T09:00:00Z"),
            release("v0.6.0", [asset("example-0.6.0-PPSA01234.zip")], published="2026-11-06T08:00:00Z")])
        self.assertFalse(is_release_bump(self.old, self.new, github))

    def test_the_newest_release_is_found_by_publication_date_not_by_GitHubs_order(self):
        # The listed release comes first in GitHub's list, but the bump's release was published later.
        github = FakeGitHub([release("v0.5.0", [asset("example-0.5.0-PPSA01234.zip")], published="2026-11-05T01:20:10Z"),
                             release("v0.6.0", [asset("example-0.6.0-PPSA01234.zip")], published="2026-11-05T15:47:12Z")])
        self.assertTrue(is_release_bump(self.old, self.new, github))
        # And a release published after the bump's still stops it, wherever GitHub lists it.
        github = FakeGitHub([release("v0.6.0", [asset("example-0.6.0-PPSA01234.zip")], published="2026-11-05T15:47:12Z"),
                             release("v0.7.0", [asset("example-0.7.0-PPSA01234.zip")], published="2026-11-06T09:00:00Z")])
        self.assertFalse(is_release_bump(self.old, self.new, github))

    def test_other_changes_are_not_a_bump(self):
        renamed = Record(self.new.path, dict(self.new.data, name="Other Name"))
        self.assertFalse(is_release_bump(self.old, renamed, self.github))
        older = FakeGitHub([release("v0.7.0", [])])
        self.assertFalse(is_release_bump(self.old, self.new, older))

    def test_description_may_change_only_when_allowed(self):
        edited = Record(self.new.path, dict(self.new.data, description="A new description."))
        self.assertFalse(is_release_bump(self.old, edited, self.github))
        self.assertTrue(is_release_bump(self.old, edited, self.github, ("description",)))

    def test_bot_may_open_a_bump_but_not_other_changes(self):
        report = Report()
        check_publisher("catalog-bot[bot]", False, self.old, self.new, self.github, report)
        self.assertFalse(report.failed)
        report = Report()
        renamed = Record(self.new.path, dict(self.new.data, name="Other Name"))
        github = FakeGitHub(self.github._releases)
        github.account_type = lambda login: "User"
        check_publisher("catalog-bot[bot]", False, self.old, renamed, github, report)
        self.assertTrue(report.failed)


OTHER = record(
    titleid="PPSA04321", name="Other App", version="1.0", sha256="b" * 64,
    source_repo="https://github.com/example/other-app",
    artifact_url="https://github.com/example/other-app/releases/download/1.0/other-PPSA04321.zip",
    icon_url="https://raw.githubusercontent.com/example/other-app/1.0/sce_sys/icon0.png",
)


class OpenPullRequestTests(unittest.TestCase):
    """One pull request, on one branch, carries every pending update."""

    def run_git(self, cwd, *args):
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.origin, self.clone = root / "origin", root / "clone"
        self.origin.mkdir()
        self.run_git(self.origin, "init", "-q", "-b", "main")
        self.run_git(self.origin, "config", "user.email", "t@example.com")
        self.run_git(self.origin, "config", "user.name", "T")
        self.run_git(self.origin, "config", "receive.denyCurrentBranch", "ignore")
        write_record(self.origin / "apps", OLD)
        write_record(self.origin / "apps", OTHER)
        self.run_git(self.origin, "add", ".")
        self.run_git(self.origin, "commit", "-q", "-m", "base")
        self.run_git(root, "clone", "-q", str(self.origin), str(self.clone))
        self.run_git(self.clone, "config", "user.email", "bot@example.com")
        self.run_git(self.clone, "config", "user.name", "Bot")

        first, _ = find_update(Record(self.clone / "apps" / "PPSA01234.json", OLD),
                               FakeGitHub([release("v0.6.0", [asset("example-0.6.0-PPSA01234.zip")])]),
                               icon_exists=lambda url: True, archive_ok=lambda url, titleid: True)
        second, _ = find_update(Record(self.clone / "apps" / "PPSA04321.json", OTHER),
                                FakeGitHub([release("2.0", [asset("other-PPSA04321.zip", "sha256:" + "d" * 64)])]),
                                icon_exists=lambda url: True, archive_ok=lambda url, titleid: True)
        self.updates = [first, second]
        self.created, self.updated, self.closed, self.open_pr = [], [], [], {}
        self.github = mock.Mock(
            open_pull=lambda repo, branch: self.open_pr.get(branch),
            create_pull=lambda repo, head, base, title, body: self.created.append((head, title, body)) or {"number": 7},
            update_pull=lambda repo, number, title, body: self.updated.append((number, title, body)),
            close_pull=lambda repo, number: self.closed.append(number),
        )

    def open(self, updates):
        report = Report()
        with mock.patch.object(cli, "ROOT", self.clone), mock.patch.object(cli, "APPS", self.clone / "apps"):
            cli.open_updates_pr(updates, "example/catalog", self.github, report)
        return [item[2] for item in report.items]

    def pushed(self, titleid):
        return json.loads(self.run_git(self.origin, "show", f"catalog-update/all:apps/{titleid}.json"))

    def test_all_updates_share_one_pull_request(self):
        self.open(self.updates)
        (head, title, body), = self.created
        self.assertEqual((head, title), ("catalog-update/all", "Update 2 apps: Example App to 0.6.0, Other App to 2.0"))
        self.assertEqual((self.pushed("PPSA01234")["version"], self.pushed("PPSA04321")["version"]), ("0.6.0", "2.0"))
        self.assertIn("### Example App (`PPSA01234`): 0.5.0 → 0.6.0", body)
        self.assertIn('<!-- catalog-updates: {"PPSA01234": "v0.6.0", "PPSA04321": "2.0"} -->', body)
        # The working tree is back on main, untouched.
        self.assertEqual(json.loads((self.clone / "apps" / "PPSA01234.json").read_text())["version"], "0.5.0")

    def test_identical_run_changes_nothing_and_a_new_update_refreshes_it(self):
        self.open(self.updates[:1])
        self.assertEqual(self.created[0][1], "Update Example App to 0.6.0")
        self.open_pr["catalog-update/all"] = {"number": 7, "title": "Update Example App to 0.6.0"}
        self.assertIn("already proposes", self.open(self.updates[:1])[-1])
        self.assertEqual(self.updated, [])
        self.open(self.updates)
        self.assertEqual([(n, t) for n, t, _ in self.updated], [(7, "Update 2 apps: Example App to 0.6.0, Other App to 2.0")])
        self.assertEqual(self.pushed("PPSA04321")["version"], "2.0")

    def test_gone_apps_get_one_removal_pull_request(self):
        gone = [(Record(self.clone / "apps" / "PPSA01234.json", OLD), "the repository no longer exists")]
        with mock.patch.object(cli, "ROOT", self.clone), mock.patch.object(cli, "APPS", self.clone / "apps"):
            cli.open_removals_pr(gone, "example/catalog", self.github, Report())
            (head, title, body), = self.created
            self.assertEqual((head, title), ("catalog-update/removals", "Withdraw Example App: its source is gone"))
            self.assertIn("the repository no longer exists", body)
            self.assertEqual(self.run_git(self.clone, "diff", "--name-only", "origin/main",
                                          "origin/catalog-update/removals").split(), ["apps/PPSA01234.json"])
            # The working tree is back on main, with the record still there.
            self.assertTrue((self.clone / "apps" / "PPSA01234.json").is_file())
            self.open_pr["catalog-update/removals"] = {"number": 9, "title": title}
            report = Report()
            cli.open_removals_pr(gone, "example/catalog", self.github, report)
            self.assertIn("already proposes", report.items[-1][2])
            cli.open_removals_pr([], "example/catalog", self.github, Report())
            self.assertEqual(self.closed, [9])

    def test_stale_pull_request_is_closed(self):
        self.open_pr["catalog-update/all"] = {"number": 7, "title": "Update Example App to 0.6.0"}
        self.open([])
        self.assertEqual(self.closed, [7])
        self.assertNotIn("catalog-updates:", self.updated[0][2])
        self.assertEqual(self.created, [])


if __name__ == "__main__":
    unittest.main()
