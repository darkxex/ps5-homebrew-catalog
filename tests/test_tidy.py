import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from catalog import __main__ as cli
from catalog.records import fix_kind, load_record
from catalog.report import Report

from helpers import record, write_record


class FixKindTests(unittest.TestCase):
    def test_category_decides_the_kind(self):
        for category, kind in (("utilities", "tool"), ("emulators", "app"), ("pc-ports", "game")):
            wrong = next(k for k in ("app", "game", "tool") if k != kind)
            data = {"kind": wrong, "category": category}
            self.assertTrue(fix_kind(data))
            self.assertEqual(data["kind"], kind)
            self.assertFalse(fix_kind(data))

    def test_what_the_field_checks_reject_is_left_alone(self):
        for data in ({"kind": "thing", "category": "utilities"}, {"kind": "app", "category": "nope"},
                     {"kind": "app", "category": ["utilities"]}, {"kind": ["app"], "category": "utilities"}, {}):
            before = json.dumps(data)
            self.assertFalse(fix_kind(data))
            self.assertEqual(json.dumps(data), before)

    def test_loading_a_record_corrects_the_kind_and_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = Report()
            loaded = load_record(write_record(Path(tmp) / "apps", record(kind="app", category="utilities")), report)
        self.assertEqual(loaded.data["kind"], "tool")
        self.assertEqual([level for level, _, _ in report.items], ["warning"])
        self.assertIn("does not match category", report.items[0][2])


class TidyMainTests(unittest.TestCase):
    """A record on main with the wrong kind gets one pull request of the bot, merged by the bot."""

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
        write_record(self.origin / "apps", record(kind="app", category="utilities"))
        write_record(self.origin / "apps", record(
            titleid="PPSA04321", name="Fine App", kind="app", category="emulators", sha256="b" * 64,
            artifact_url="https://github.com/example/example-app/releases/download/01.000.000/PPSA04321.zip"))
        self.run_git(self.origin, "add", ".")
        self.run_git(self.origin, "commit", "-q", "-m", "base")
        self.run_git(root, "clone", "-q", str(self.origin), str(self.clone))
        self.run_git(self.clone, "config", "user.email", "bot@example.com")
        self.run_git(self.clone, "config", "user.name", "Bot")
        self.created, self.updated, self.merged, self.open_pr = [], [], [], {}
        self.bot = mock.Mock(
            open_pull=lambda repo, branch: self.open_pr.get(branch),
            create_pull=lambda repo, head, base, title, body: self.created.append((head, title, body)) or {"number": 7},
            update_pull=lambda repo, number, title, body: self.updated.append(number) or {"number": number},
            merge_pull=lambda repo, number, sha, title: self.merged.append((number, sha)),
        )

    def sweep(self, merge=True):
        with mock.patch.object(cli, "ROOT", self.clone), mock.patch.object(cli, "APPS", self.clone / "apps"):
            found = cli.tidy_main()
            if not merge:
                return found
            title, body = cli.tidy_text(found, "")
            return found, title, body, cli.merge_tidy(found, title, body, "example/catalog", self.bot)

    def test_only_the_wrong_record_is_found_and_corrected(self):
        self.assertEqual(list(self.sweep(merge=False)), ["apps/PPSA01234.json"])
        found, title, body, number = self.sweep()
        self.assertEqual((number, title), (7, "Tidy PPSA01234"))
        self.assertIn("kind set to `tool`", body)
        pushed = json.loads(self.run_git(self.origin, "show", "catalog-update/tidy-records:apps/PPSA01234.json"))
        self.assertEqual((pushed["kind"], pushed["category"]), ("tool", "utilities"))
        self.assertEqual(self.created[0][0], "catalog-update/tidy-records")
        self.assertEqual([n for n, _ in self.merged], [7])
        # The working tree is back on main, untouched.
        self.assertEqual(json.loads((self.clone / "apps" / "PPSA01234.json").read_text())["kind"], "app")

    def test_a_pull_request_left_open_is_reused(self):
        self.open_pr["catalog-update/tidy-records"] = {"number": 5}
        _, _, _, number = self.sweep()
        self.assertEqual((number, self.updated, self.created), (5, [5], []))
        self.assertEqual([n for n, _ in self.merged], [5])

    def test_nothing_to_do_when_every_record_follows_the_rules(self):
        self.run_git(self.origin, "rm", "-q", "apps/PPSA01234.json")
        self.run_git(self.origin, "commit", "-q", "-m", "drop")
        self.assertEqual(self.sweep(merge=False), {})

    def test_description_is_still_cut(self):
        write_record(self.origin / "apps", record(description="a" * 300, kind="tool"))
        self.run_git(self.origin, "commit", "-qam", "long")
        found = self.sweep(merge=False)
        content, fixed = found["apps/PPSA01234.json"]
        self.assertEqual(json.loads(content)["description"], "a" * 197 + "...")
        self.assertEqual(fixed, ["description cut to 200 characters"])


if __name__ == "__main__":
    unittest.main()
