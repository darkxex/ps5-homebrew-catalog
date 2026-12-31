"""Find newer upstream releases and turn them into updated records.

For a listed release, the newest published release of its repository
(pre-releases included) that has a successor file becomes the proposed update; releases
without one (data releases, desktop-only builds) are passed over for the previous release.
A release becomes the proposed update when:

- it has an asset with the same file type that is unambiguously the successor
  of the listed one (same name, or the same name with the version changed, or
  the only asset of that type); a file built for a desktop OS or CPU is never
  chosen for a listed file that is not one;
- GitHub reports a SHA-256 digest for that asset (nothing is downloaded);
- when it is a ZIP, the archive holds the app's `eboot.bin` (at the top, or in a `<titleid>/` folder),
  read from the archive's directory alone. A release of something else (a front end, a data pack)
  that lacks it is passed over for the previous release.

The version follows the tag in the record's existing style, and a tag-pinned
icon_url is moved to the new tag when the icon exists there. Everything else in
the record stays unchanged.
"""

from __future__ import annotations

import json
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, unquote

from . import artifacts
from .github import GitHub
from .records import TITLE_ID, Record, license_matches, load_record, tag_version
from .report import Report

BUMP_FIELDS = ("version", "artifact_url", "sha256", "icon_url", "icon_member")


@dataclass
class Update:
    record: Record
    data: dict                      # the complete new record
    tag: str
    prerelease: bool
    notes: list[str] = field(default_factory=list)
    replaces: str = ""              # the listed release that is gone, when this is its replacement
    record_only: bool = False       # same release; only the repository's name or the license is corrected


def by_publication(releases: list[dict]) -> list[dict]:
    """The releases newest first by the date they were published.

    GitHub's list is not always in that order: a repository whose tags were moved or recreated can
    have an older release listed first, and "the newest release" is the one published last. A
    release without a date, or two published at the same time, keep the order GitHub gave them.
    """
    return sorted(releases, key=lambda r: r.get("published_at") or "", reverse=True)


def newest_release(github: GitHub, owner: str, repo: str, extension: str | None = None) -> dict | None:
    """The newest published release (drafts skipped; pre-releases count).

    A release whose tag has no digit (build-cache, build-inputs, nightly) holds build files, not
    a version of the app, and is skipped as well. With `extension`, so are releases that carry no
    file of that type (a repository that also publishes "database-2026.11.03" data releases).
    """
    for release in by_publication(github.releases(owner, repo)):
        if not release.get("draft") and any(c.isdigit() for c in release.get("tag_name", "")):
            if extension is None or any(_extension(a.get("name", "")) == extension
                                        for a in release.get("assets", [])):
                return release
    return None


def candidate_releases(github: GitHub, owner: str, repo: str, listed_tag: str) -> list[dict]:
    """Published releases that look like versions, newest first, down to and including the listed one.

    The newest release is not always the app's: a repository may publish data or desktop-only
    releases in between, so the caller walks the list until one of them can be the successor.
    When the first page of releases does not reach the listed tag, more pages are read.
    """
    def usable(releases):
        return [r for r in releases if not r.get("draft") and any(c.isdigit() for c in r.get("tag_name", ""))]

    releases = github.releases(owner, repo)
    if len(releases) >= 20 and not any(r.get("tag_name") == listed_tag for r in releases) \
            and hasattr(github, "all_releases"):
        releases = github.all_releases(owner, repo, max_pages=3)
    found = []
    for release in by_publication(usable(releases)):
        found.append(release)
        if release.get("tag_name") == listed_tag:
            break
    return found


def tag_number(tag: str) -> tuple[int, ...] | None:
    """The number a release tag counts by: its first dotted version (v1.2.3, ps5-v1.0), else its last run of digits."""
    dotted = re.search(r"\d+(?:\.\d+)+", tag)
    if dotted:
        return tuple(int(part) for part in dotted.group().split("."))
    runs = re.findall(r"\d+", tag)
    return (int(runs[-1]),) if runs else None


def is_older(new_tag: str, old_tag: str) -> bool:
    """True when new_tag is clearly an earlier version than old_tag (same kind of number, strictly lower)."""
    new, old = tag_number(new_tag), tag_number(old_tag)
    if new is None or old is None or (len(new) == 1) != (len(old) == 1):
        return False
    width = max(len(new), len(old))
    return new + (0,) * (width - len(new)) < old + (0,) * (width - len(old))


def _extension(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def _version_tokens(tag: str, version: str | None) -> list[str]:
    tokens = {tag, tag_version(tag)}
    if version:
        tokens.add(version)
    return sorted((t for t in tokens if t), key=len, reverse=True)


def pick_asset(assets: list[dict], old_name: str, old_tag: str, old_version: str | None,
               new_tag: str) -> tuple[dict | None, str]:
    """Choose the successor of old_name among a release's assets; return (asset, how) or (None, why)."""
    from .discover import DESKTOP_BUILD   # discover imports draft, which imports this module

    ext = _extension(old_name)
    candidates = [a for a in assets if _extension(a.get("name", "")) == ext]
    if not DESKTOP_BUILD.search(old_name):
        desktop = [a for a in candidates if DESKTOP_BUILD.search(a["name"])]
        candidates = [a for a in candidates if a not in desktop]
        if desktop and not candidates:
            return None, f"the release has only desktop builds (.{ext}): {desktop[0]['name']}"
    by_name = {a["name"]: a for a in candidates}
    if old_name in by_name:
        return by_name[old_name], "same file name"
    for token in _version_tokens(old_tag, old_version):
        if token in old_name:
            replacement = new_tag if token == old_tag else tag_version(new_tag)
            expected = old_name.replace(token, replacement)
            if expected in by_name:
                return by_name[expected], "file name with the new version"
    if len(candidates) == 1:
        # A repository that holds several apps can publish one file per app: a lone file that names
        # a different title ID than the old one belongs to another app, not to this one.
        wanted, found = set(TITLE_ID.findall(old_name)), set(TITLE_ID.findall(candidates[0]["name"]))
        if found and not found & wanted:
            return None, f"the only .{ext} file, {candidates[0]['name']}, names another title ID than {old_name!r}"
        return candidates[0], f"the only .{ext} file"
    if not candidates:
        return None, f"the release has no .{ext} file"
    return None, f"the release has {len(candidates)} .{ext} files and none matches {old_name!r}"


def new_version(old_version: str, old_tag: str, new_tag: str) -> str:
    if old_version == old_tag:
        return new_tag
    return tag_version(new_tag)


def find_update(record: Record, github: GitHub, icon_exists=None, archive_ok=None) -> tuple[Update | None, str]:
    """Return (update, "") or (None, reason there is nothing to propose).

    The releases newer than the listed one are tried newest first; the first that has a successor
    file with a digest is proposed. When none has, the reason is the newest release's.
    """
    if record.reserved:
        return None, "reservation"
    releases = candidate_releases(github, record.owner, record.repo, record.tag)
    if not releases:
        return None, "no published releases"
    first_reason = ""
    for release in releases:
        tag = release.get("tag_name", "")
        if tag == record.tag:
            return (None, first_reason) if first_reason else (None, _same_tag(record, release))
        if is_older(tag, record.tag):
            first_reason = first_reason or f"newest release {tag} is older than the listed {record.tag}; not proposed"
            continue
        update, reason = _propose(record, release, tag, icon_exists, archive_ok)
        if update:
            return update, ""
        first_reason = first_reason or reason
    return None, first_reason


def _same_tag(record: Record, release: dict) -> str:
    """"up to date", or a warning when the author uploaded the listed file again under the same tag."""
    current = next((a for a in release.get("assets", [])
                    if a.get("name") in (record.asset_name, unquote(record.asset_name))), None)
    digest = (current or {}).get("digest") or ""
    if digest.startswith("sha256:") and digest.removeprefix("sha256:") != record.data["sha256"]:
        return (f"release {release.get('tag_name')} still lists {current['name']}, but its file was replaced "
                f"(GitHub's digest differs from the listed sha256)")
    return "up to date"


def _propose(record: Record, release: dict, tag: str, icon_exists, archive_ok=None) -> tuple[Update | None, str]:
    asset, how = pick_asset(release.get("assets", []), record.asset_name, record.tag,
                            record.data["version"], tag)
    if asset is None:
        return None, f"newer release {tag} found, but {how}"
    digest = asset.get("digest") or ""
    if not digest.startswith("sha256:"):
        return None, f"newer release {tag} found, but GitHub reports no digest for {asset['name']}"

    data = dict(record.data)
    data["artifact_url"] = f"{data['source_repo']}/releases/download/{quote(tag, safe='')}/{asset['name']}"
    data["sha256"] = digest.removeprefix("sha256:")
    data["version"] = new_version(data["version"], record.tag, tag)
    notes = [f"asset chosen by {how}: {asset['name']}"]

    old_segment = f"/{quote(record.tag, safe='')}/"
    # An icon inside the release file (icon_member) moves with the file; verify checks it is in the new one.
    if data["icon_url"] and old_segment in data["icon_url"]:
        candidate = data["icon_url"].replace(old_segment, f"/{quote(tag, safe='')}/", 1)
        exists = icon_exists or _icon_exists
        if exists(candidate):
            data["icon_url"] = candidate
        else:
            notes.append("icon kept at the listed tag (not found at the new tag)")

    problems = validate(record.path.name, data)
    if problems:
        return None, f"newer release {tag} found, but the updated record would be invalid: {problems[0]}"
    if _extension(asset["name"]) == "zip" and not (archive_ok or _archive_has_eboot)(data["artifact_url"], record.titleid):
        return None, f"newer release {tag} found, but {asset['name']} has no `eboot.bin`, so it is not a build of this app"
    return Update(record, data, tag, bool(release.get("prerelease")), notes), ""


def follow_rename(record: Record, github: GitHub) -> tuple[Record, str]:
    """The record under its repository's canonical name, and a note when that differs from the listed one.

    Only a new spelling or a new repository name under the same owner is followed. A move to
    another account is left as it is, for a maintainer to look at.
    """
    if record.reserved:
        return record, ""
    repo = github.repo(record.owner, record.repo)
    if repo is None or repo.get("private") or not repo.get("full_name"):
        return record, ""
    old = record.data["source_repo"]
    new = f"https://github.com/{repo['full_name']}"
    if new == old or repo["full_name"].split("/")[0].casefold() != record.owner.casefold():
        return record, ""

    data = dict(record.data, source_repo=new)
    old_path, new_path = old.removeprefix("https://github.com/"), repo["full_name"]
    for key in ("artifact_url", "icon_url"):
        for host in ("https://github.com/", "https://raw.githubusercontent.com/"):
            if data[key] and data[key].startswith(f"{host}{old_path}/"):
                data[key] = f"{host}{new_path}/" + data[key].removeprefix(f"{host}{old_path}/")
    if validate(record.path.name, data):
        return record, ""
    return Record(record.path, data), f"the repository is now {new} (listed as {old})"


def follow_license(record: Record, github: GitHub) -> tuple[Record, str]:
    """The record with the license GitHub detects in its repository, and a note when the listed one differs.

    When GitHub detects no license (or cannot name it) the listed one stays: it may have been
    taken by hand from the README.
    """
    if record.reserved:
        return record, ""
    repo = github.repo(record.owner, record.repo)
    detected = ((repo or {}).get("license") or {}).get("spdx_id")
    old = record.data["license"]
    if not detected or detected == "NOASSERTION" or license_matches(old, detected):
        return record, ""
    data = dict(record.data, license=detected)
    if validate(record.path.name, data):
        return record, ""
    return Record(record.path, data), f"license changed from {old} to {detected}, as GitHub detects it in the repository"


def find_gone(record: Record, github: GitHub) -> str | None:
    """Why a listed app can no longer be installed (its repository, release or file is gone), or None.

    Only GitHub's plain "not found" counts; any other failure raises GitHubError and proves nothing.
    """
    if record.reserved:
        return None
    if github.repo(record.owner, record.repo) is None:
        return "the repository no longer exists"
    release = github.release_by_tag(record.owner, record.repo, record.tag)
    if release is None:
        return f"the release {record.tag} no longer exists"
    names = {a.get("name") for a in release.get("assets", [])}
    if not names & {record.asset_name, unquote(record.asset_name)}:
        return f"the release {record.tag} no longer has {record.asset_name}"
    return None


def find_replacement(record: Record, github: GitHub, icon_exists=None, archive_ok=None) -> Update | None:
    """Another published release that can stand in for a listed release that is gone, or None.

    Used before an app is proposed for withdrawal: a developer who deletes a release (a broken
    build, a re-tag) usually leaves earlier ones, and the app can stay listed on one of those. Unlike
    find_update, older releases count, newest first; the first with a successor file, a digest and
    (for a ZIP) an `eboot.bin` wins, under the same checks as an update.
    """
    if record.reserved:
        return None
    for release in candidate_releases(github, record.owner, record.repo, record.tag):
        tag = release.get("tag_name", "")
        if tag == record.tag:
            continue    # the release is there but lost the listed file; its other files are not a replacement
        update, _ = _propose(record, release, tag, icon_exists, archive_ok)
        if update:
            update.replaces = record.tag
            kind = "an earlier" if is_older(tag, record.tag) else "a later"
            update.notes.append(f"the listed release {record.tag} is gone; {tag} is {kind} release "
                                f"that can still be installed, so the app can stay listed")
            return update
    return None


def _icon_exists(url: str) -> bool:
    try:
        return artifacts.inspect_icon(artifacts.fetch_small(url, artifacts.MAX_ICON_BYTES))[0] is not None
    except (artifacts.DownloadError, OSError):
        return False


def _archive_has_eboot(url: str, titleid: str) -> bool:
    """False only when the ZIP was read and holds no `eboot.bin` (at the top, or in `<titleid>/`).

    An archive that cannot be read now proves nothing, so it is still proposed: the pull request's
    own checks read it again and a maintainer sees the result."""
    try:
        names = artifacts.zip_names(url)
    except (artifacts.DownloadError, OSError):
        return True
    return any(n == "eboot.bin" or n.endswith(f"{titleid}/eboot.bin") for n in names)


def validate(filename: str, data: dict) -> list[str]:
    report = Report()
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / filename
        path.write_text(render(data), encoding="utf-8")
        load_record(path, report)
    return [message for level, _, message in report.items if level == "error"]


def render(data: dict) -> str:
    """Serialize a record the way the repository stores records."""
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def is_release_bump(old: Record, new: Record, github: GitHub, extra_fields: tuple[str, ...] = ()) -> bool:
    """True when new only moves old to its repository's newest release.

    Such an update can come from anyone, including the catalog bot: the release
    it points at was published by the repository's owner. extra_fields are fields
    the caller also lets change, for an author it has already shown to be the owner.
    """
    if old.reserved or new.reserved or old.data["source_repo"] != new.data["source_repo"]:
        return False
    if any(old.data.get(f) != new.data.get(f) for f in old.data.keys() | new.data.keys()
           if f not in BUMP_FIELDS + extra_fields):
        return False
    release = newest_release(github, new.owner, new.repo, extension=_extension(new.asset_name))
    if release and release.get("tag_name") == new.tag:
        return True
    return _newest_with_successor(old, new, github)


def _newest_with_successor(old: Record, new: Record, github: GitHub) -> bool:
    """True when new points at the newest release that holds a successor of the listed file.

    A newer release that only carries other builds (a "tester" pre-release with desktop zips, a
    data release) does not make new stale: it is passed over exactly as the update check passes it
    over when it proposes the release.
    """
    for release in candidate_releases(github, old.owner, old.repo, old.tag):
        tag = release.get("tag_name", "")
        if tag == old.tag:
            return False
        if is_older(tag, old.tag):
            continue
        asset, _ = pick_asset(release.get("assets", []), old.asset_name, old.tag, old.data["version"], tag)
        if asset is not None:
            return tag == new.tag and unquote(asset["name"]) == unquote(new.asset_name)
    return False
