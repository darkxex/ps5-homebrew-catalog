"""Facts about a listed release that GitHub knows and the record doesn't state.

The store API (docs/api.md) publishes each app's download size, release date
and content version. None of them needs the artifact: the size and date come
from the release in GitHub's API, and the content version from the
`sce_sys/param.json` the repository holds at the release tag.

The content version (`contentVersion`, "01.000.070") is what a console reports
for an installed title, so it is the value clients compare to find updates. It
is `None` when neither the repository at the tag nor the release's ZIP (read with range
requests, never downloaded whole) has a param.json for this title, or
its contentVersion isn't in the PlayStation format; clients then can't tell
whether an installed copy is current.

Facts belong to one exact file, so they are cached by the record's sha256 and
looked up again when an app moves to a new release, or when its icon moves:
the content version is read from the param.json beside the icon, so a record
whose icon now points at a commit that holds one must be asked again.

The release notes (catalog/notes.py) are the exception: a developer can edit
them at any time. So an answer is trusted for a day, then asked again; when
GitHub can't answer, the older one keeps being used.

Downloads come from GitHub, plus the releases of the record's `mirror_repo` when it
has one (catalog/forge.py): a Forgejo or Gitea server the developer also publishes on.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import unquote

from . import artifacts, forge
from .github import GitHub, GitHubError
from .records import Record

CONTENT_VERSION = re.compile(r"[0-9]{2}\.[0-9]{3}\.[0-9]{3}")
# The same version without its leading zero (1.000.350 for 01.000.350), as some apps write it.
ONE_DIGIT_MAJOR = re.compile(r"[0-9]\.[0-9]{3}\.[0-9]{3}")
MAX_PARAM_BYTES = 65536
MAX_PARAM_FILES = 5     # param.json files tried when the repository has several (vendored samples)
MAX_NOTES = 40000       # characters of release notes kept
FRESH_SECONDS = 72000   # how long a cached answer is used before GitHub is asked again (20 h: a daily build always renews it)


@dataclass(frozen=True)
class Facts:
    size: int | None = None                # bytes of the listed file
    released: str | None = None            # when the release was published (ISO 8601, UTC)
    prerelease: bool | None = None
    content_version: str | None = None     # param.json contentVersion at the tag
    param_path: str | None = None          # where it was read from ("version" when taken from the record)
    notes: str | None = None               # the release's notes as the developer wrote them (GitHub Markdown)
    uploader: str | None = None            # who attached the file: "actions" (a workflow) or "developer"
    downloads: int | None = None           # times GitHub (and mirror_repo) served the app's files (every download, not only the store's)
    downloads_total: bool = False          # downloads adds up every release of the file (older answers counted one)
    downloads_zips: bool = False           # downloads adds up the .zip files of every release (older answers matched one file name)
    downloads_top: bool = False            # downloads counts only the most downloaded .zip of each release (older answers added every .zip)
    mirror_downloads: int | None = None    # the part of downloads served by the record's mirror_repo; None without one


def canonical_content_version(value: object) -> str | None:
    """A content version as NN.NNN.NNN; a one-digit major gains its leading zero. None when it isn't one.

    Clients compare content versions as fixed-width strings or as three numbers, so the API always
    publishes the two-digit form: 1.000.350 is published as 01.000.350, which every client reads."""
    if not isinstance(value, str):
        return None
    if ONE_DIGIT_MAJOR.fullmatch(value):
        return "0" + value
    return value if CONTENT_VERSION.fullmatch(value) else None


def content_version_key(value: str | None) -> tuple[int, int, int] | None:
    """A content version as three integers, the way clients order them; None when it isn't one."""
    value = canonical_content_version(value)
    if not value:
        return None
    major, minor, patch = value.split(".")
    return int(major), int(minor), int(patch)


def _content_version(text: str, titleid: str) -> str | None:
    """The contentVersion of a param.json, when the file is this title's and the value is well formed."""
    try:
        param = json.loads(text)
    except ValueError:
        return None
    if not isinstance(param, dict) or param.get("titleId") != titleid:
        return None
    return canonical_content_version(param.get("contentVersion"))


def find_content_version(record: Record, github: GitHub, fetch=None) -> tuple[str | None, str | None]:
    """(contentVersion, where it was found) for the record's release; raises GitHubError when GitHub can't answer."""
    fetch = fetch or artifacts.fetch_small
    data = record.data
    # The icon usually sits next to param.json; that path costs one plain download and no API request.
    raw = f"https://raw.githubusercontent.com/{record.owner}/{record.repo}/"
    icon = data["icon_url"] or ""
    if icon.startswith(raw) and icon.endswith("/sce_sys/icon0.png"):
        # The icon's ref is usually a branch (master); the release's param.json is the one at its tag.
        _, _, folder = icon.removeprefix(raw).removesuffix("icon0.png").partition("/")
        url = f"{raw}{record.tag}/{folder}param.json"
        try:
            found = _content_version(fetch(url, MAX_PARAM_BYTES).decode("utf-8", errors="replace"), data["titleid"])
        except (artifacts.DownloadError, OSError):
            found = None
        if found:
            return found, url.removeprefix(raw).split("/", 1)[-1]
    tree = github.tree(record.owner, record.repo, record.tag)
    paths = sorted((p for p in tree if p.endswith("sce_sys/param.json")),
                   key=lambda p: (p.removesuffix("param.json") + "icon0.png" not in set(tree), p.count("/"), p))
    for path in paths[:MAX_PARAM_FILES]:
        found = _content_version(github.file_text(record.owner, record.repo, path, record.tag) or "", data["titleid"])
        if found:
            return found, path
    # A repository that doesn't commit param.json still ships it inside the release's ZIP.
    if data["artifact_url"].lower().endswith(".zip"):
        try:
            member = artifacts.read_zip_member(data["artifact_url"], "sce_sys/param.json", MAX_PARAM_BYTES)
        except (artifacts.DownloadError, OSError):
            member = None
        found = member and _content_version(member[1].decode("utf-8", errors="replace"), data["titleid"])
        if found:
            return found, "release:" + member[0]
    # Releases tagged with the content version itself need no param.json in the repository.
    if version := canonical_content_version(data["version"]):
        return version, "version"
    return None, None


def release_downloads(release: dict) -> int | None:
    """A release's downloads: its most downloaded `.zip` asset, or None when it has no ZIP with a count."""
    counts = [asset.get("download_count") for asset in release.get("assets") or []
              if isinstance(asset, dict) and isinstance(asset.get("name"), str) and asset["name"].lower().endswith(".zip")
              and isinstance(asset.get("download_count"), int) and asset["download_count"] >= 0]
    return max(counts) if counts else None


def total_downloads(record: Record, github: GitHub, current: int) -> int:
    """Downloads of the app across every release of the repository, not only the listed one.

    A new release attaches a new file whose counter starts at zero, and many apps put the version in the
    file's name (Emby5-1.2.9.zip, Emby5-1.2.8.zip), so the total adds up releases. A release that ships
    several ZIPs (variants, split parts) counts once, as its most downloaded `.zip`: a person who installs
    that version downloads one of them, and adding all of them would count the same install twice.
    Assets are uploaded files only: GitHub's automatic source-code archives are not assets, and
    checksums or other non-ZIP files are skipped. `current` (the listed release's own count) is the floor:
    when the release list can't be read or doesn't contain the listed release, nothing is lost."""
    try:
        releases = github.all_releases(record.owner, record.repo)
    except GitHubError:
        return current
    total = 0
    seen_listed = False
    for release in releases:
        count = release_downloads(release)
        if count is None:
            continue
        total += count
        seen_listed = seen_listed or release.get("tag_name") == record.tag
    return max(total, current) if seen_listed else current


def mirror_downloads(record: Record, size: int | None, read=None) -> int | None:
    """Downloads of the app from its mirror_repo, counted like GitHub's: the top `.zip` of every release, added up.

    The mirror counts only when its release with the listed tag carries the listed file, with the same
    name and size as on GitHub: that ties the repository to this app. None when the record has no
    mirror_repo or the mirror doesn't carry the listed file; raises forge.ForgeError when it can't be read."""
    url = record.data.get("mirror_repo")
    if not url or not isinstance(size, int):
        return None
    releases = (read or forge.releases)(url)
    listed = next((r for r in releases if r.get("tag_name") == record.tag), None)
    name = unquote(record.asset_name)
    if not listed or not any(isinstance(a, dict) and a.get("name") == name and a.get("size") == size
                             for a in listed.get("assets") or []):
        return None
    return sum(count for count in map(release_downloads, releases) if count is not None)


def lookup(record: Record, github: GitHub, fetch=None, older: Facts | None = None, read_mirror=None) -> Facts:
    """Ask GitHub (and the record's mirror_repo) about the record's release; raises GitHubError when GitHub can't answer.

    When the mirror can't answer, the count it gave in an older answer (older) is used again."""
    release = github.release_by_tag(record.owner, record.repo, record.tag) or {}
    asset = next((a for a in release.get("assets", []) if a.get("name") == record.asset_name), {})
    content_version, where = find_content_version(record, github, fetch)
    body = release.get("body")
    login = (asset.get("uploader") or {}).get("login")
    uploader = None if not login else "actions" if login == "github-actions[bot]" else "developer"
    count = asset.get("download_count")
    count = count if isinstance(count, int) and count >= 0 else None
    if count is not None:
        count = total_downloads(record, github, count)
    try:
        mirror = mirror_downloads(record, asset.get("size"), read_mirror)
    except forge.ForgeError:
        mirror = older.mirror_downloads if older else None
    if count is not None and mirror is not None:
        count += mirror
    return Facts(size=asset.get("size"), downloads=count, downloads_total=True, downloads_zips=True, downloads_top=True,
                 mirror_downloads=mirror, released=release.get("published_at"),
                 prerelease=release.get("prerelease"), content_version=content_version, param_path=where,
                 notes=body[:MAX_NOTES] if isinstance(body, str) and body.strip() else None, uploader=uploader)


def cached(record: Record, github: GitHub | None, cache: Path | None, fetch=None) -> tuple[Facts, str | None]:
    """Facts for a release, from the cache when it has them; (Facts(), reason) when they can't be had now."""
    if record.reserved:
        return Facts(), None
    entry = cache / "facts" / f"{record.data['sha256']}.json" if cache else None
    older = None        # a cached answer that is due to be asked again
    if entry and entry.is_file():
        try:
            saved = json.loads(entry.read_text(encoding="utf-8"))
            # An entry without "notes", "uploader", "downloads", "downloads_total", "downloads_zips" or "downloads_top" was
            # written before they were read (or before downloads were counted as the top ZIP of each release).
            # One written for another mirror_repo (or before the record had one) counted other downloads.
            if (saved.pop("icon_url", None) == record.icon_source
                    and saved.pop("mirror_repo", None) == record.data.get("mirror_repo")
                    and all(key in saved for key in ("notes", "uploader", "downloads", "downloads_total", "downloads_zips", "downloads_top"))):
                older = Facts(**saved)
                if github is None or time.time() - entry.stat().st_mtime < FRESH_SECONDS:
                    return older, None
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        if older is None:
            entry.unlink(missing_ok=True)      # unreadable, or answered for another icon
    if github is None:
        return Facts(), None
    try:
        facts = lookup(record, github, fetch, older=older)
    except GitHubError as error:
        # A new answer isn't cached, so the next build asks again; an older one keeps serving.
        return (older, None) if older else (Facts(), str(error))
    if entry:
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text(json.dumps(asdict(facts) | {"icon_url": record.icon_source,
                                                     "mirror_repo": record.data.get("mirror_repo")}), encoding="utf-8")
    return facts, None


def prune(cache: Path | None, records: list[Record]) -> None:
    """Drop cached facts of releases that are no longer listed."""
    if not cache or not (cache / "facts").is_dir():
        return
    wanted = {f"{r.data['sha256']}.json" for r in records if not r.reserved}
    for entry in (cache / "facts").glob("*.json"):
        if entry.name not in wanted:
            entry.unlink()


def update_note(old: Facts, new: Facts) -> str:
    """What an update means for consoles, for the update pull request."""
    if new.content_version is None:
        return ("No `contentVersion` could be read for the new release (no `sce_sys/param.json` for this title "
                "at the tag): consoles can't tell that an installed copy is outdated.")
    if old.content_version == new.content_version:
        return (f"`contentVersion` is still `{new.content_version}`: consoles won't see this release as an "
                "update until the developer raises it.")
    old_key, new_key = content_version_key(old.content_version), content_version_key(new.content_version)
    if old_key and new_key < old_key:
        return (f"`contentVersion` goes down, from `{old.content_version}` to `{new.content_version}`: consoles "
                "that have the listed release won't see this one as an update.")
    return f"`contentVersion`: `{old.content_version or 'unknown'}` → `{new.content_version}`."
