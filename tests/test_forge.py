"""Reading the releases of an app's mirror_repo on a Forgejo or Gitea server."""

import io
import json
import unittest
import urllib.error

from catalog import forge

URL = "https://forge.example.dev/example/example-app"


def release(number, draft=False):
    return {"id": number, "tag_name": f"v0.{number}.0", "draft": draft,
            "assets": [{"name": "PPSA01234.zip", "size": 4096, "download_count": number}]}


class Server:
    """Answers like a Forgejo server: pages of `per_page` releases, then an empty page."""

    def __init__(self, releases, per_page=forge.PAGE, ignore_page=False):
        self.releases, self.per_page, self.ignore_page = releases, per_page, ignore_page
        self.asked = []

    def __call__(self, request, timeout):
        self.asked.append(request.full_url)
        page = 1 if self.ignore_page else int(request.full_url.rsplit("page=", 1)[1])
        start = (page - 1) * self.per_page
        return io.BytesIO(json.dumps(self.releases[start:start + self.per_page]).encode())


class ReleasesTests(unittest.TestCase):
    def test_pages_are_read_until_one_is_empty(self):
        server = Server([release(n) for n in range(1, 121)])
        found = forge.releases(URL, server)
        self.assertEqual([r["id"] for r in found], list(range(1, 121)))
        self.assertEqual(server.asked[0], "https://forge.example.dev/api/v1/repos/example/example-app/releases?limit=50&page=1")
        self.assertEqual(len(server.asked), 4)                       # 50 + 50 + 20, then an empty page

    def test_a_server_with_a_smaller_page_is_read_to_the_end(self):
        found = forge.releases(URL, Server([release(n) for n in range(1, 71)], per_page=30))
        self.assertEqual(len(found), 70)

    def test_a_server_that_ignores_the_page_number_is_read_once(self):
        server = Server([release(n) for n in range(1, 11)], ignore_page=True)
        self.assertEqual(len(forge.releases(URL, server)), 10)
        self.assertEqual(len(server.asked), 2)

    def test_drafts_are_left_out(self):
        found = forge.releases(URL, Server([release(1), release(2, draft=True)]))
        self.assertEqual([r["id"] for r in found], [1])

    def test_at_most_max_pages_are_read(self):
        server = Server([release(n) for n in range(1, forge.PAGE * (forge.MAX_PAGES + 2))])
        self.assertEqual(len(forge.releases(URL, server)), forge.PAGE * forge.MAX_PAGES)
        self.assertEqual(len(server.asked), forge.MAX_PAGES)

    def test_a_bad_answer_raises_forge_error(self):
        def answer(payload):
            return lambda request, timeout: io.BytesIO(payload)

        def refuse(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 503, "busy", {}, None)

        def silent(request, timeout):
            raise urllib.error.URLError("timed out")

        for opener in (answer(b"<html>"), answer(b'{"message": "not found"}'), answer(b" " * (forge.MAX_PAGE_BYTES + 1)),
                       refuse, silent):
            with self.subTest(opener=opener):
                with self.assertRaises(forge.ForgeError):
                    forge.releases(URL, opener)

    def test_the_api_address_is_built_from_the_repository(self):
        self.assertEqual(forge.api_base("https://codeberg.org/Some_One/app.v2"),
                         "https://codeberg.org/api/v1/repos/Some_One/app.v2")


if __name__ == "__main__":
    unittest.main()
