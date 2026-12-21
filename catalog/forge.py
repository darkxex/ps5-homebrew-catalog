"""Releases of an app's second home: a Forgejo or Gitea server it also publishes on.

Some developers release on their own Forgejo (or Gitea, or Codeberg) server first and mirror each
release to GitHub for the catalog. People who download from that server don't show up in GitHub's
counts, so a record may name the repository there in `mirror_repo` (docs/metadata.md), and the build
adds the downloads of its releases, counted the way GitHub's are (catalog/facts.py).

Only the list of releases is read: anonymous requests to the server's API, bounded in number, size
and time. Nothing is downloaded from it, and nothing it answers is run or rendered as HTML.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from urllib.parse import quote, urlsplit

USER_AGENT = "ps5-homebrew-catalog-verifier"
TIMEOUT = 30
PAGE = 50                       # releases asked for per page (the most Forgejo and Gitea send by default)
MAX_PAGES = 20                  # at most 1000 releases
MAX_PAGE_BYTES = 4 * 1024 * 1024


class ForgeError(RuntimeError):
    pass


def api_base(url: str) -> str:
    """The API address of a validated mirror_repo: https://host/owner/repo -> https://host/api/v1/repos/owner/repo."""
    parts = urlsplit(url)
    owner, repo = parts.path.strip("/").split("/")
    return f"https://{parts.netloc}/api/v1/repos/{quote(owner)}/{quote(repo)}"


def _get(url: str, opener=urllib.request.urlopen):
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": USER_AGENT})
    try:
        with opener(request, timeout=TIMEOUT) as response:
            payload = response.read(MAX_PAGE_BYTES + 1)
    except urllib.error.HTTPError as error:
        raise ForgeError(f"{urlsplit(url).netloc} returned HTTP {error.code} for its releases") from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise ForgeError(f"{urlsplit(url).netloc} did not answer for its releases: {error}") from error
    if len(payload) > MAX_PAGE_BYTES:
        raise ForgeError(f"{urlsplit(url).netloc} sent more than {MAX_PAGE_BYTES} bytes for one page of releases")
    try:
        return json.loads(payload)
    except ValueError as error:
        raise ForgeError(f"{urlsplit(url).netloc} did not send JSON for its releases") from error


def releases(url: str, opener=urllib.request.urlopen) -> list[dict]:
    """Every published release of a Forgejo or Gitea repository, newest first; raises ForgeError when it can't be read.

    A server may send fewer than PAGE releases per page (its own limit), so pages are read until one is empty.
    A release already seen ends the list, in case a server ignores the page number."""
    found: list[dict] = []
    seen = set()
    for page in range(1, MAX_PAGES + 1):
        batch = _get(f"{api_base(url)}/releases?limit={PAGE}&page={page}", opener)
        if not isinstance(batch, list):
            raise ForgeError(f"{urlsplit(url).netloc} did not send a list of releases")
        fresh = [r for r in batch if isinstance(r, dict) and r.get("id") not in seen]
        if not fresh:
            break
        seen.update(r.get("id") for r in fresh)
        found.extend(r for r in fresh if not r.get("draft"))
    return found
