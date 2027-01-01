import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree

from catalog.report import Report
from catalog import site
from catalog.site import THEMES, build_site

try:
    import PIL  # noqa: F401
    HAVE_PILLOW = True
except ImportError:
    HAVE_PILLOW = False

from helpers import record, reservation, write_record


class SiteBuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.apps = root / "apps"
        self.out = root / "dist"
        write_record(self.apps, record(name="Evil <script>alert(1)</script>",
                                       description='Quote " and <b>tags</b> & ampersands.'))
        write_record(self.apps, record(
            titleid="PPSA04321", name="Image Game", kind="game", version="2", sha256="b" * 64,
            artifact_url="https://github.com/example/example-app/releases/download/2/PPSA04321.ffpkg"))
        write_record(self.apps, reservation())

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def icon_png():
        """A 64 x 64 plain red PNG."""
        import io
        from PIL import Image
        output = io.BytesIO()
        Image.new("RGB", (64, 64), (255, 0, 0)).save(output, "PNG")
        return output.getvalue()

    def build(self, **options):
        report = Report()
        with mock.patch.dict("os.environ", {"CF_PAGES_COMMIT_SHA": "abc1234def"}):
            options.setdefault("fetch_icons", False)
            options.setdefault("site_url", "https://catalog.example")
            options.setdefault("base", "/")
            count = build_site(self.out, self.apps, report, **options)
        return count, report

    def test_the_default_site_is_prosperostore_net(self):
        report = Report()
        with mock.patch.dict("os.environ", {"CF_PAGES_COMMIT_SHA": "abc1234def"}):
            build_site(self.out, self.apps, report, fetch_icons=False)
        root = self.out
        self.assertTrue((root / "index.html").is_file())
        app = json.loads((root / "api" / "v1" / "apps" / "PPSA01234.json").read_text(encoding="utf-8"))
        self.assertEqual(app["page"], "https://prosperostore.net/app/PPSA01234/")

    def test_builds_pages_feed_and_config(self):
        count, report = self.build()
        self.assertEqual((count, report.failed), (3, False))
        root = self.out
        for path in ("index.html", "app/PPSA01234/index.html", "app/PPSA04321/index.html",
                     "app/PPSA05555/index.html",
                     "catalog/v1.json", "favicon.svg", "404.html", "tv/index.html"):
            self.assertTrue((root / path).is_file(), path)
        for path in ("_headers", "_redirects", "404.html", "robots.txt"):
            self.assertTrue((self.out / path).is_file(), path)
        redirects = (self.out / "_redirects").read_text(encoding="utf-8")
        self.assertNotIn("/ / 302", redirects)
        self.assertIn("/list/ /?view=list 301", redirects)
        # Links from when the site lived under /ps5/ keep working.
        self.assertIn("/ps5/list/ /?view=list 301", redirects)
        self.assertIn("/ps5 / 301", redirects)
        self.assertIn("/ps5/* /:splat 301", redirects)
        self.assertNotIn(" 302", redirects)
        self.assertFalse((root / "list").exists())

    def test_search_engines_get_a_sitemap_and_structured_data(self):
        self.build()
        sitemap = ElementTree.fromstring((self.out / "sitemap.xml").read_bytes())
        urls = [loc.text for loc in sitemap.iter("{http://www.sitemaps.org/schemas/sitemap/0.9}loc")]
        self.assertIn("https://catalog.example/", urls)
        self.assertIn("https://catalog.example/app/PPSA01234/", urls)
        self.assertNotIn("https://catalog.example/tv/", urls)
        for url in urls:
            path = url.removeprefix("https://catalog.example/")
            self.assertTrue((self.out / path / "index.html").is_file(), url)
        self.assertIn("Sitemap: https://catalog.example/sitemap.xml",
                      (self.out / "robots.txt").read_text(encoding="utf-8"))
        page = (self.out / "app" / "PPSA01234" / "index.html").read_text(encoding="utf-8")
        block = page.split('<script type="application/ld+json">')[1].split("</script>")[0]
        self.assertEqual(json.loads(block)["@graph"][0]["name"], "Evil <script>alert(1)</script>")
        self.assertNotIn("<", block)

    def test_two_apps_can_share_a_title_id(self):
        write_record(self.apps, record(
            name="Other App", sha256="c" * 64, author="Other Dev",
            source_repo="https://github.com/other/other-app",
            artifact_url="https://github.com/other/other-app/releases/download/01.000.000/PPSA01234.zip"),
            "PPSA01234-other.json")
        count, report = self.build()
        self.assertEqual((count, report.failed), (4, False))
        api = self.out / "api" / "v1"
        first = json.loads((api / "apps" / "PPSA01234.json").read_text(encoding="utf-8"))
        second = json.loads((api / "apps" / "PPSA01234-other.json").read_text(encoding="utf-8"))
        self.assertEqual((first["id"], first["conflicts_with"]), ("PPSA01234", ["PPSA01234-other"]))
        self.assertEqual((second["id"], second["titleid"], second["conflicts_with"]),
                         ("PPSA01234-other", "PPSA01234", ["PPSA01234"]))
        self.assertEqual(second["page"], "https://catalog.example/app/PPSA01234-other/")
        self.assertTrue((self.out / "app" / "PPSA01234-other" / "index.html").is_file())
        # Released stores read only "apps", and refuse a title ID twice or a key that isn't one.
        index = json.loads((api / "index.json").read_text(encoding="utf-8"))
        self.assertEqual([a["id"] for a in index["apps"]], ["PPSA01234", "PPSA04321", "PPSA05555"])
        self.assertEqual([a["id"] for a in index["shared"]], ["PPSA01234-other"])
        versions = json.loads((api / "versions.json").read_text(encoding="utf-8"))
        self.assertNotIn("PPSA01234-other", versions["apps"])
        self.assertIn("PPSA01234-other", versions["shared"])

    def test_a_custom_prefix_stays_out_of_apps(self):
        write_record(self.apps, record(titleid="FAKE77031", name="Custom Prefix", sha256="d" * 64,
                                       source_repo="https://github.com/other/custom",
                                       artifact_url="https://github.com/other/custom/releases/download/01.000.000/FAKE77031.zip"),
                     "FAKE77031.json")
        count, report = self.build()
        self.assertFalse(report.failed)
        api = self.out / "api" / "v1"
        # A store released before custom prefixes refuses a title ID that isn't PPSA and then loads no catalog.
        index = json.loads((api / "index.json").read_text(encoding="utf-8"))
        self.assertNotIn("FAKE77031", [a["id"] for a in index["apps"]])
        self.assertEqual([a["id"] for a in index["shared"]], ["FAKE77031"])
        versions = json.loads((api / "versions.json").read_text(encoding="utf-8"))
        self.assertNotIn("FAKE77031", versions["apps"])
        self.assertIn("FAKE77031", versions["shared"])

    def test_withdrawn_apps_redirect_to_the_front_page(self):
        from catalog import site
        log = "apps/PPSA09999.json\n\napps/PPSA01234.json\napps/notes.txt\n"
        with mock.patch.object(site, "_git", lambda *args: log):
            # PPSA01234 was removed once and is listed again: it keeps its page.
            self.assertEqual(site.withdrawn_ids(self.apps, {"PPSA01234"}), ["PPSA09999"])
        with mock.patch.object(site, "_git", lambda *args: None):
            self.assertEqual(site.withdrawn_ids(self.apps, set()), [])
        with mock.patch.object(site, "withdrawn_ids", lambda apps, listed: ["PPSA09999"]):
            self.build()
        redirects = (self.out / "_redirects").read_text(encoding="utf-8")
        self.assertIn("/app/PPSA09999/ / 302", redirects)
        self.assertIn("/app/PPSA09999 / 302", redirects)
        # Its API file says so, and the signed manifest doesn't name it.
        api = self.out / "api" / "v1"
        self.assertEqual(json.loads((api / "apps" / "PPSA09999.json").read_text(encoding="utf-8")),
                         {"schema": 3, "id": "PPSA09999", "titleid": "PPSA09999", "status": "withdrawn"})
        self.assertNotIn("apps/PPSA09999.json", json.loads((api / "manifest.json").read_text(encoding="utf-8"))["files"])

    def test_footer_shows_when_the_catalog_last_changed(self):
        with mock.patch.object(site, "source_commit_time", lambda commit: "2026-10-03T04:05:00Z"):
            self.build()
        page = (self.out / "index.html").read_text(encoding="utf-8")
        self.assertIn('abc1234</a></span><span data-i18n="foot.updated" data-v-time="2026-10-03T04:05:00Z"> · last updated '
                      '3 Oct 2026, 04:05 UTC</span>.', page)
        self.assertIn('Maintained by <a href="https://github.com/darkxex">darkxex</a>, created by <a href="https://github.com/blackbearrevived">BlackBearRevived</a> · Built from', page)
        self.assertIn('<a class="notice"', page)
        self.assertIn('href="https://github.com/darkxex/ProsperoStore/releases"', page)
        tv = (self.out / "tv" / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-comments="https://raw.githubusercontent.com/darkxex/ps5-homebrew-catalog/comments-data/v1/"', tv)
        # The QR library is one of the site's own files and comes before the script that uses it.
        self.assertRegex(tv, r'<script src="/assets/qrcode\.[0-9a-f]+\.js" defer></script>\n<script src="/assets/tv\.')
        self.assertIn('<p class="tv-credit"><span data-i18n="tv.credit" data-v-short="abc1234">Maintained by darkxex, created by '
                      'BlackBearRevived · Built from abc1234</span><span data-i18n="foot.updated" data-v-time="2026-10-03T04:05:00Z">'
                      ' · last updated 3 Oct 2026, 04:05 UTC</span></p>', tv)
        self.assertEqual(site._commit_time_html(None), "")

    def test_metadata_is_escaped(self):
        self.build()
        for page in (self.out / "index.html", self.out / "app" / "PPSA01234" / "index.html"):
            html = page.read_text(encoding="utf-8")
            self.assertNotIn("<script>alert", html)
            self.assertNotIn("<b>tags</b>", html)
            self.assertIn("&lt;script&gt;", html)

    def test_version_label(self):
        from catalog.site import version_label
        self.assertEqual(version_label("01.000.005"), "v01.000.005")
        self.assertEqual(version_label("vk-285-113"), "vk-285-113")
        self.assertEqual(version_label("v1.0"), "v1.0")

    def test_api(self):
        self.build()
        api = self.out / "api" / "v1"
        app = json.loads((api / "apps" / "PPSA01234.json").read_text(encoding="utf-8"))
        self.assertEqual((app["schema"], app["status"], app["format"], app["artifact_name"], app["tag"]),
                         (3, "available", "zip", "PPSA01234.zip", "01.000.000"))
        self.assertEqual(app["sha256"], "a" * 64)                      # every record field is there
        self.assertEqual(app["page"], "https://catalog.example/app/PPSA01234/")
        self.assertEqual(app["release_url"], "https://github.com/example/example-app/releases/tag/01.000.000")
        # An offline build knows no release facts and has no icons; the fields are present and null.
        self.assertEqual([app[k] for k in ("size", "released", "prerelease", "content_version", "icon", "icon_small",
                                           "icon_hash", "release_notes", "release_notes_truncated")], [None] * 9)
        self.assertNotIn("notes-title", (self.out / "app" / "PPSA01234" / "index.html").read_text(encoding="utf-8"))
        soon = json.loads((api / "apps" / "PPSA05555.json").read_text(encoding="utf-8"))
        self.assertEqual((soon["status"], soon["artifact_url"], soon["format"], soon["tag"]),
                         ("coming_soon", None, None, None))
        index = json.loads((api / "index.json").read_text(encoding="utf-8"))
        self.assertEqual((index["schema"], index["count"], index["commit"]), (3, 3, "abc1234def"))
        self.assertEqual([a["titleid"] for a in index["apps"]], ["PPSA01234", "PPSA04321", "PPSA05555"])
        self.assertEqual(index["apps"][0]["description"], "Quote \" and <b>tags</b> & ampersands.")
        # When the catalog listed each app (null here: the test records have no git history).
        self.assertIn("added", index["apps"][0])
        self.assertIn("added", app)
        # Who an app is grouped under (a reservation has no repository) and its download count: in the index only,
        # because the count moves every day and an app's own file keeps its ETag between builds.
        self.assertEqual([a["owner"] for a in index["apps"]], ["example", "example", None])
        self.assertEqual([a["downloads"] for a in index["apps"]], [None, None, None])     # an offline build knows no counts
        self.assertNotIn("downloads", app)
        self.assertNotIn("owner", app)
        # The news is published beside the catalog and stays out of the manifest (asserted below).
        self.assertEqual(json.loads((api / "news.json").read_text(encoding="utf-8"))["schema"], 3)
        self.assertIn("/api/*/news.sig\n  Content-Type: application/octet-stream",
                      (self.out / "_headers").read_text(encoding="utf-8"))
        versions = json.loads((api / "versions.json").read_text(encoding="utf-8"))
        self.assertEqual(versions, {"schema": 3, "apps": {
            "PPSA01234": {"content_version": None, "version": "01.000.000"},
            "PPSA04321": {"content_version": None, "version": "2"}}})
        self.assertIn("/api/*\n  Access-Control-Allow-Origin: *", (self.out / "_headers").read_text(encoding="utf-8"))
        # Likes and comments come from the comments branch: the page says where, and may fetch from there.
        home = (self.out / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-comments="https://raw.githubusercontent.com/darkxex/ps5-homebrew-catalog/comments-data/v1/"', home)
        self.assertNotIn("data-likes-for", home)   # likes are on the "Most liked" shelf, which the script makes
        detail = (self.out / "app" / "PPSA01234" / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-comments-for="PPSA01234"', detail)
        # The Like and Comment buttons come right after the release facts, before the description.
        self.assertLess(detail.index('data-react="likes"'), detail.index('class="article"'))
        self.assertIn('data-react="comments"', detail)
        self.assertIn('href="https://github.com/darkxex/ps5-homebrew-catalog/discussions?discussions_q=PPSA01234"', detail)
        self.assertIn("connect-src 'self' https://api.github.com https://raw.githubusercontent.com https://translate.googleapis.com ", (self.out / "_headers").read_text(encoding="utf-8"))
        self.assertIn("/api/*/manifest.sig\n  Content-Type: application/octet-stream",
                      (self.out / "_headers").read_text(encoding="utf-8"))
        # The manifest names every JSON file of the API by its hash; the build itself never signs.
        import hashlib
        manifest = json.loads((api / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(manifest["files"]), ["apps/PPSA01234.json", "apps/PPSA04321.json", "apps/PPSA05555.json",
                                                     "index.json", "versions.json"])
        self.assertEqual(manifest["files"]["index.json"], hashlib.sha256((api / "index.json").read_bytes()).hexdigest())
        self.assertEqual((manifest["schema"], manifest["commit"]), (3, "abc1234def"))
        self.assertIsInstance(manifest["sequence"], int)
        self.assertFalse((api / "manifest.sig").exists())

    def test_a_mirror_of_the_api_links_pages_to_the_website(self):
        self.build(site_url="https://owner.github.io", base="/catalog/", pages_url="https://catalog.example/")
        app = json.loads((self.out / "catalog" / "api" / "v1" / "apps" / "PPSA01234.json").read_text(encoding="utf-8"))
        self.assertEqual(app["page"], "https://catalog.example/app/PPSA01234/")
        index = json.loads((self.out / "catalog" / "api" / "v1" / "index.json").read_text(encoding="utf-8"))
        self.assertEqual(index["count"], 3)

    def test_safety_labels_come_from_scan_summaries(self):
        from catalog import facts as facts_module
        from catalog import scan as scan_module
        sha = "a" * 64
        summary = {"scanner": scan_module.SCANNER, "sha256": sha, "titleid": "PPSA01234", "sandbox": "leaves",
                   "routes": ["payload"], "payloads": [{"path": "PPSA01234/helper.elf", "sha256": "b" * 64}],
                   "network": True, "attested": False, "workflow": None}
        scans = self.out.parent / "scans"
        scans.mkdir()
        (scans / f"{sha}.json").write_text(json.dumps(summary), encoding="utf-8")
        (scans / f"{'c' * 64}.json").write_text("not json", encoding="utf-8")
        known = facts_module.Facts(uploader="actions")
        with mock.patch.object(facts_module, "cached", lambda record, github, cache, fetch=None: (known, None)):
            self.build(scans=scans)
        api = self.out / "api" / "v1"
        app = json.loads((api / "apps" / "PPSA01234.json").read_text(encoding="utf-8"))
        self.assertEqual(app["safety"], {"sandbox": "leaves", "routes": ["payload"], "helpers": 1,
                                         "helpers_unapproved": 1, "network": True, "build": "workflow",
                                         "build_workflow": None})
        index = json.loads((api / "index.json").read_text(encoding="utf-8"))
        self.assertEqual([a["sandbox"] for a in index["apps"]], ["leaves", None, None])
        page = (self.out / "app" / "PPSA01234" / "index.html").read_text(encoding="utf-8")
        self.assertIn('<h2 id="safety-title" data-i18n="safety.title">Safety</h2>', page)
        self.assertIn("Leaves the sandbox", page)
        self.assertIn("1 helper(s) not reviewed", page)
        self.assertIn("Released by a workflow", page)
        # Without summaries nothing is claimed.
        self.build()
        app = json.loads((self.out / "api" / "v1" / "apps" / "PPSA01234.json").read_text(encoding="utf-8"))
        self.assertIsNone(app["safety"])
        self.assertNotIn("safety-title", (self.out / "app" / "PPSA01234" / "index.html").read_text(encoding="utf-8"))

    def test_api_release_facts_and_icons(self):
        from catalog import facts as facts_module
        known = facts_module.Facts(size=4096, released="2026-09-01T10:00:00Z", prerelease=False,
                                   content_version="01.000.000", param_path="sce_sys/param.json",
                                   notes="## Fixed\n- <b>Menus</b> open [faster](https://example.com) "
                                         "<script>alert(1)</script>\n\n**Full Changelog**: https://x/y")
        png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR" + (512).to_bytes(4, "big") * 2
        with mock.patch.object(site, "_icon", lambda url, cache, fetch=None: (png, "png", png)), \
                mock.patch.object(site, "png_icons", lambda data: {512: b"large", 256: b"small"}), \
                mock.patch.object(facts_module, "cached", lambda record, github, cache, fetch=None:
                                  (facts_module.Facts(), None) if record.reserved else (known, None)):
            self.build(fetch_icons=True, github=object())
        api = self.out / "api" / "v1"
        app = json.loads((api / "apps" / "PPSA01234.json").read_text(encoding="utf-8"))
        self.assertEqual((app["size"], app["released"], app["prerelease"], app["content_version"]),
                         (4096, "2026-09-01T10:00:00Z", False, "01.000.000"))
        self.assertEqual((app["release_notes"], app["release_notes_truncated"]),
                         ("Fixed\n- Menus open faster alert(1)", False))
        page = (self.out / "app" / "PPSA01234" / "index.html").read_text(encoding="utf-8")
        self.assertIn('<h2 id="notes-title" data-i18n="notes.title">Release notes</h2>', page)
        self.assertIn("<li>Menus open faster alert(1)</li>", page)
        self.assertNotIn("<script>alert", page)
        self.assertIn('rel="nofollow" data-i18n="notes.see">See this release on GitHub</a>', page)
        # An icon's address changes with the picture, so no cache can answer it with an older one.
        import hashlib
        fingerprint = hashlib.sha256(png).hexdigest()[:16]
        self.assertEqual(app["icon"], f"https://catalog.example/api/v1/icons/PPSA01234.png?v={fingerprint}")
        self.assertEqual(app["icon_small"], f"https://catalog.example/api/v1/icons/PPSA01234-256.png?v={fingerprint}")
        self.assertEqual((api / "icons" / "PPSA01234-256.png").read_bytes(), b"small")
        # The fingerprint is of the developer's image, so it changes only when that image does.
        import hashlib
        self.assertEqual(app["icon_hash"], hashlib.sha256(png).hexdigest()[:16])
        index = json.loads((api / "index.json").read_text(encoding="utf-8"))
        self.assertEqual(index["apps"][0]["icon_hash"], app["icon_hash"])
        self.assertIsNone(index["apps"][2]["icon_hash"])               # the reservation has no icon
        versions = json.loads((api / "versions.json").read_text(encoding="utf-8"))
        self.assertEqual(versions["apps"]["PPSA01234"], {"content_version": "01.000.000", "version": "01.000.000"})

    def test_developer_pages_downloads_and_the_submit_page(self):
        from catalog import facts as facts_module
        known = facts_module.Facts(downloads=1234)
        with mock.patch.object(facts_module, "cached", lambda record, github, cache, fetch=None:
                               (facts_module.Facts(), None) if record.reserved else (known, None)):
            self.build()
        # One page for the owner of the two listed apps (case does not matter); a reservation has no owner.
        dev = (self.out / "dev" / "example" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(sorted(p.name for p in (self.out / "dev").iterdir()), ["example"])
        for app in ("PPSA01234", "PPSA04321"):
            self.assertIn(f'data-dev-app="{app}"', dev)
            self.assertIn(f"https://github.com/darkxex/ps5-homebrew-catalog/edit/main/apps/{app}.json", dev)
        self.assertNotIn("PPSA05555", dev)
        self.assertIn('data-i18n="n.downloads" data-v-n="2468">2468 downloads</li>', dev)
        self.assertNotIn("<script>alert", dev)
        # The badge window: one option per app of the developer, each with the app's absolute page, and the badges
        # themselves at fixed addresses (developers link to them from their READMEs).
        for app in ("PPSA01234", "PPSA04321"):
            self.assertIn(f'data-badge-open="{app}"', dev)       # each app's own Badge button
            self.assertIn(f'<option value="{app}" data-page="https://catalog.example/app/{app}/">', dev)
        self.assertNotIn('data-page="https://catalog.example/app/PPSA05555/"', dev)
        self.assertIn('data-badge-site="https://catalog.example/press/"', dev)
        for name in ("badge-dark.png", "badge-light.png", "badge-dark-forum.png", "badge-light-forum.png"):
            self.assertTrue((self.out / "press" / name).is_file(), name)
        self.assertEqual(sorted(p.suffix for p in (self.out / "press").iterdir()), [".png"] * 4)   # PNG only, no SVG
        self.assertIn("Cache-Control: public, max-age=86400", (self.out / "_headers").read_text(encoding="utf-8"))
        # The catalog page's tiles carry the count, for the "Most downloaded" shelf and order.
        home = (self.out / "index.html").read_text(encoding="utf-8")
        # The developer rankings sum each developer's downloads, count their listed apps and lead to their page.
        self.assertIn('data-i18n="n.downloads" data-v-n="2468">2468 downloads</b>', home)
        self.assertIn('data-i18n="n.apps" data-v-n="2">2 apps</b>', home)
        self.assertIn('<a class="devtile tone-dev-example" href="/dev/example/">', home)
        self.assertEqual(home.count('data-downloads="1234"'), 2)       # the tile of each of the two apps
        # The app's page shows its downloads and leads to the developer.
        page = (self.out / "app" / "PPSA01234" / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-i18n="n.downloads" data-v-n="1234">1234 downloads</li>', page)
        self.assertIn('<dt data-i18n="d.downloads">Downloads</dt><dd>1234</dd>', page)
        self.assertIn('<a href="/dev/example/">Example Dev</a>', page)
        self.assertRegex(page, r'<meta property="og:title" content="[^"]+ — [^"]+">')
        self.assertIn('<meta name="twitter:card" content="summary">', page)
        self.assertIn('<meta property="og:image" content="https://avatars.githubusercontent.com/example?size=460">',
                      (self.out / "dev/example/index.html").read_text(encoding="utf-8"))
        self.assertIn('src="https://avatars.githubusercontent.com/example?size=460"',
                      (self.out / "dev/example/index.html").read_text(encoding="utf-8"))
        # The top bar's "Submit app" opens the submit page, which reads the repository in the browser.
        submit = (self.out / "submit" / "index.html").read_text(encoding="utf-8")
        self.assertIn('href="/submit/" data-i18n="link.submit"', submit)
        self.assertIn('data-catalog="/catalog/v1.json"', submit)
        self.assertRegex(submit, r'<script src="/assets/submit\.[0-9a-f]+\.js"></script>')
        self.assertIn('<option value="emulators" data-i18n="cat.emulators">Emulators</option>', submit)

    def test_the_submit_page_offers_each_kind_its_own_categories(self):
        from catalog.records import CATEGORIES, KINDS
        self.assertEqual(sorted(site.KIND_CATEGORIES), sorted(KINDS))
        offered = [key for keys in site.KIND_CATEGORIES.values() for key in keys]
        self.assertEqual(sorted(set(offered)), sorted(CATEGORIES))          # no category is left out
        self.build()
        submit = (self.out / "submit" / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-kind-categories="{&quot;app&quot;:[&quot;emulators&quot;', submit)

    def test_the_index_carries_the_download_counts(self):
        from catalog import facts as facts_module
        counts = {"PPSA01234": 1234, "PPSA04321": 0}
        with mock.patch.object(facts_module, "cached", lambda record, github, cache, fetch=None:
                               (facts_module.Facts(downloads=counts.get(record.id)), None)):
            self.build()
        index = json.loads((self.out / "api" / "v1" / "index.json").read_text(encoding="utf-8"))
        self.assertEqual({a["id"]: a["downloads"] for a in index["apps"]},
                         {"PPSA01234": 1234, "PPSA04321": 0, "PPSA05555": None})

    def test_the_sign_in_button_needs_the_workers_address(self):
        with mock.patch.object(site, "GITHUB_LOGIN_URL", ""):
            self.build()
        submit = (self.out / "submit" / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-login=""', submit)          # no Worker: the script leaves the button hidden
        with mock.patch.object(site, "GITHUB_LOGIN_URL", "https://login.example.workers.dev"):
            self.build()
        submit = (self.out / "submit" / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-login="https://login.example.workers.dev"', submit)

    def test_the_zip_reader_needs_the_workers_address(self):
        with mock.patch.object(site, "ZIP_PEEK_URL", ""):
            self.build()
        submit = (self.out / "submit" / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-zip=""', submit)            # no Worker: the page asks for the ZIP
        self.assertNotIn("workers.dev", (self.out / "_headers").read_text(encoding="utf-8").split("connect-src")[1].split(";")[0]
                         .replace("prosperostore-login.darkxex.workers.dev", ""))
        with mock.patch.object(site, "ZIP_PEEK_URL", "https://zip.example.workers.dev"):
            self.build()
        submit = (self.out / "submit" / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-zip="https://zip.example.workers.dev"', submit)
        headers = (self.out / "_headers").read_text(encoding="utf-8")
        self.assertIn("connect-src 'self' https://api.github.com https://raw.githubusercontent.com https://translate.googleapis.com "
                      "https://zip.example.workers.dev https://*.google-analytics.com", headers)

    def test_without_download_counts_nothing_is_claimed(self):
        self.build()
        page = (self.out / "app" / "PPSA01234" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("n.downloads", page)
        self.assertNotIn("d.downloads", page)
        self.assertNotIn("n.downloads", (self.out / "dev" / "example" / "index.html").read_text(encoding="utf-8").split("<ul class=\"dev-apps\">")[0])

    def test_tv_mode(self):
        self.build()
        html = (self.out / "tv" / "index.html").read_text(encoding="utf-8")
        # The metadata is data for tv.js; no value can close the JSON <script> element.
        self.assertNotIn("<script>alert", html)
        self.assertNotIn("</script>alert", html)
        raw = html.split('<script type="application/json" id="tv-data">', 1)[1].split("</script>", 1)[0]
        data = json.loads(raw)
        by_id = {a["titleid"]: a for a in data["apps"]}
        self.assertEqual(by_id["PPSA01234"]["name"], "Evil <script>alert(1)</script>")
        self.assertEqual(by_id["PPSA01234"]["short_url"], "catalog.example/app/PPSA01234/")
        self.assertTrue(by_id["PPSA01234"]["steps"][0].startswith("Download PPSA01234.zip"))
        self.assertTrue(by_id["PPSA05555"]["soon"])
        self.assertNotIn("sha256", by_id["PPSA05555"])
        self.assertIn('data-kind="soon"', html)
        self.assertIn('href="/tv/?layout=tv"', (self.out / "index.html").read_text(encoding="utf-8"))
        self.assertIn('href="/?layout=web"', html)

    def test_categories(self):
        self.build()
        home = (self.out / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-category="utilities" data-category-rank="9"', home)
        self.assertIn('data-category-label="Utilities"', home)
        self.assertIn("data-cats", home)
        page = (self.out / "app" / "PPSA04321" / "index.html").read_text(encoding="utf-8")
        self.assertIn('href="/?category=utilities" data-i18n="cat.utilities">Utilities</a>', page)
        self.assertIn('<dt data-i18n="d.category">Category</dt><dd data-i18n="cat.utilities">Utilities</dd>', page)
        tv = (self.out / "tv" / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-kind="cat:utilities"', tv)
        self.assertNotIn('data-kind="cat:emulators"', tv)  # a category without apps gets no entry
        raw = tv.split('<script type="application/json" id="tv-data">', 1)[1].split("</script>", 1)[0]
        data = json.loads(raw)
        self.assertEqual(data["categories"][0], {"key": "store", "label": "Stores"})
        self.assertEqual({a["category_label"] for a in data["apps"]}, {"Utilities", "Homebrew games"})
        # The API carries the key as an added field: same paths, same schema.
        index = json.loads((self.out / "api" / "v1" / "index.json").read_text(encoding="utf-8"))
        self.assertEqual(index["schema"], 3)
        self.assertEqual({a["category"] for a in index["apps"]}, {"utilities", "homebrew-games"})
        app = json.loads((self.out / "api" / "v1" / "apps" / "PPSA04321.json").read_text(encoding="utf-8"))
        self.assertEqual(app["category"], "utilities")

    def test_tiles_carry_listing_and_release_dates(self):
        self.build()
        home = (self.out / "index.html").read_text(encoding="utf-8")
        self.assertIn("data-added=", home)
        self.assertIn("data-released=", home)
        tv = (self.out / "tv" / "index.html").read_text(encoding="utf-8")
        self.assertIn('"released_iso":', tv)

    def test_feed(self):
        self.build()
        feed = json.loads((self.out / "catalog" / "v1.json").read_text(encoding="utf-8"))
        self.assertEqual(feed["schema"], 1)
        self.assertEqual(feed["source"]["commit"], "abc1234def")
        self.assertEqual([a["titleid"] for a in feed["apps"]], ["PPSA01234", "PPSA04321"])
        self.assertEqual([a["format"] for a in feed["apps"]], ["zip", "ffpkg"])
        self.assertTrue(feed["apps"][0]["page"].endswith("catalog.example/app/PPSA01234/"))
        self.assertEqual([a["titleid"] for a in feed["coming_soon"]], ["PPSA05555"])
        self.assertIsNone(feed["coming_soon"][0]["artifact_url"])
        self.assertIsNone(feed["coming_soon"][0]["source_repo"])

    def test_reservation_pages(self):
        self.build()
        root = self.out
        page = (root / "app" / "PPSA05555" / "index.html").read_text(encoding="utf-8")
        self.assertIn("Not released yet", page)
        self.assertNotIn("rel=\"nofollow\"", page)
        self.assertNotIn("None", page)
        html = (root / "index.html").read_text(encoding="utf-8")
        self.assertEqual(html.count('data-status="soon"'), 1)
        self.assertIn('class="tile tile--soon', html)
        self.assertIn('data-status="available"', html)

    def test_catalog_page_is_the_store_front(self):
        self.build()
        html = (self.out / "index.html").read_text(encoding="utf-8")
        self.assertEqual(html.count('class="tile-item"'), 3)
        for hook in ("data-tabs", "data-stage", "data-shelves", "data-tiles", "data-search", "data-sort",
                     'data-section="soon"', 'data-base="/"'):
            self.assertIn(hook, html)
        # The content security policy allows no inline styles: colours come from the stylesheet.
        for page in self.out.rglob("*.html"):
            self.assertNotIn(" style=", page.read_text(encoding="utf-8"), page)

    def test_sizes_are_worded_as_people_say_them(self):
        self.assertEqual((site.size_label(38_797_312), site.size_label(1_500_000), site.size_label(None)),
                         ("37 MB", "1.4 MB", ""))

    def test_a_build_without_pillow_uses_the_themes_own_picture(self):
        with mock.patch.object(site, "make_ambient", lambda icon: None):
            self.build()
        html = (self.out / "index.html").read_text(encoding="utf-8")
        self.assertEqual(len(list((self.out / "assets").glob("ambient.*.png"))), 1)
        self.assertIn('data-accent="#42358f"', html)

    @unittest.skipUnless(HAVE_PILLOW, "needs Pillow")
    def test_each_app_gets_its_picture_and_colour(self):
        png = self.icon_png()
        with mock.patch.object(site, "_icon", lambda url, cache, fetch=None: (png, "png", png)):
            self.build(fetch_icons=True)
        html = (self.out / "index.html").read_text(encoding="utf-8")
        pictures = sorted(path.name for path in (self.out / "assets").glob("ambient-*.png"))
        self.assertEqual([name.split(".")[0] for name in pictures],
                         ["ambient-PPSA01234", "ambient-PPSA04321", "ambient-PPSA05555", "ambient-dev-example"])
        self.assertIn(f'src="/assets/{pictures[0]}"', html)
        css = next((self.out / "assets").glob("farlight.*.css")).read_text(encoding="utf-8")
        # The test icon is plain red; the reservation takes its colour from the shared picture.
        self.assertIn(".tone-PPSA01234{--tone:#ff0000}", css)
        self.assertRegex(css, r"\.tone-PPSA05555\{--tone:#[0-9a-f]{6}\}")
        self.assertIn('data-accent="#ff0000"', html)
        # A ranked developer's card takes its colour from the avatar, the same way.
        self.assertIn(".tone-dev-example{--tone:#ff0000}", css)
        self.assertIn(f'<img class="devtile__field" src="/assets/{pictures[-1]}"', html)
        # A grey icon, or none, gets the theme's own violet.
        self.assertEqual(site.make_ambient(None)[1], "#42358f")

    def test_holo_catalog_page_holds_both_views_and_filters(self):
        self.build(theme="holo")
        html = (self.out / "index.html").read_text(encoding="utf-8")
        self.assertEqual(html.count('class="lrow '), 3)
        self.assertEqual(html.count('class="card-item"'), 3)
        self.assertEqual(html.count("data-grid"), 2)
        for hook in ("data-search", "data-status-filter", "data-format-filter", "data-sort",
                     'data-view-button="cards"', 'data-view-button="list"', 'data-base="/"'):
            self.assertIn(hook, html)

    def test_feed_is_minified(self):
        self.build()
        text = (self.out / "catalog" / "v1.json").read_text(encoding="utf-8")
        self.assertEqual(text.count("\n"), 1)

    def test_install_steps_follow_format(self):
        self.build()
        zip_page = (self.out / "app" / "PPSA01234" / "index.html").read_text(encoding="utf-8")
        image_page = (self.out / "app" / "PPSA04321" / "index.html").read_text(encoding="utf-8")
        self.assertIn("extract it", zip_page)
        self.assertIn("Copy the file as-is", image_page)

    def test_every_theme_builds(self):
        for theme in THEMES:
            with self.subTest(theme=theme):
                count, report = self.build(theme=theme)
                self.assertEqual(count, 3)
                html = (self.out / "index.html").read_text(encoding="utf-8")
                self.assertNotIn("$", html.replace("$ ", ""))

    def test_invalid_catalog_builds_nothing(self):
        write_record(self.apps, record(titleid="PPSA05555", name="Broken", sha256="nope"))
        count, report = self.build()
        self.assertTrue(report.failed)
        self.assertFalse(self.out.exists())

    def test_refuses_to_replace_foreign_directory(self):
        self.out.mkdir()
        (self.out / "keep.txt").write_text("mine", encoding="utf-8")
        with self.assertRaises(SystemExit):
            self.build()
        self.assertTrue((self.out / "keep.txt").exists())


class IconCacheTests(unittest.TestCase):
    PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR" + (512).to_bytes(4, "big") * 2)

    def test_icons_are_fetched_once_and_pruned(self):
        from catalog import site
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            apps, cache = root / "apps", root / "cache"
            write_record(apps, record())
            fetches, avatars = [], []

            def fake_fetch(url, limit):
                (avatars if url.startswith("https://avatars.") else fetches).append(url)
                return self.PNG

            with mock.patch.object(site.artifacts, "fetch_small", fake_fetch), \
                    mock.patch.object(site.artifacts, "fetch_backdrop", lambda data: None), \
                    mock.patch.object(site, "process_icon", lambda data: (data, "png")):
                for n in range(2):
                    site.build_site(root / f"out{n}", apps, Report(), icon_cache=cache)
                self.assertEqual(len(fetches), 1)
                self.assertEqual(len(list(cache.glob("*.img"))), 2)
                write_record(apps, record(icon_url="https://example.com/new.png"))
                site.build_site(root / "out3", apps, Report(), icon_cache=cache)
                self.assertEqual(len(fetches), 2)
                self.assertEqual(len(list(cache.glob("*.img"))), 2)
                # A copy older than a day is fetched again; when that fails, the copy is still used.
                self.assertEqual(avatars, ["https://avatars.githubusercontent.com/example?size=192"])
                entry = cache / (hashlib.sha256(b"https://example.com/new.png").hexdigest() + ".img")
                old = entry.stat().st_mtime - site.ICON_MAX_AGE - 60
                os.utime(entry, (old, old))
                site.build_site(root / "out4", apps, Report(), icon_cache=cache)
                self.assertEqual(len(fetches), 3)
                os.utime(entry, (old, old))

                def failing_fetch(url, limit):
                    raise site.artifacts.DownloadError("offline")

                report = Report()
                with mock.patch.object(site.artifacts, "fetch_small", failing_fetch):
                    site.build_site(root / "out5", apps, report, icon_cache=cache)
                self.assertTrue(list((root / "out5").rglob("*.png")))

    def test_an_icon_inside_the_release_zip_is_read_from_it_and_cached(self):
        from catalog import site
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            apps, cache = root / "apps", root / "cache"
            write_record(apps, record(icon_url=None, icon_member="PPSA01234/sce_sys/icon0.png"))
            reads = []

            def fake_zip(url, member, limit):
                reads.append((url, member))
                return member, self.PNG

            with mock.patch.object(site.artifacts, "read_zip_member", fake_zip), \
                    mock.patch.object(site.artifacts, "fetch_small", lambda url, limit: self.PNG), \
                    mock.patch.object(site.artifacts, "fetch_backdrop", lambda data: None), \
                    mock.patch.object(site, "png_icons", lambda data: {512: b"large", 256: b"small"}), \
                    mock.patch.object(site, "process_icon", lambda data: (data, "png")):
                for n in range(2):
                    report = Report()
                    site.build_site(root / f"out{n}", apps, report, icon_cache=cache)
                    self.assertFalse([item for item in report.items if "icon" in item[2]])
            self.assertEqual(reads, [(record()["artifact_url"], "PPSA01234/sce_sys/icon0.png")])
            self.assertEqual(len(list(cache.glob("*.img"))), 2)  # the icon and the avatar
            self.assertTrue(list((root / "out1").rglob("icon-PPSA01234*")))


class TranslationTests(unittest.TestCase):
    """site/shared/i18n.js: every language says the same things, and the records are never what is translated."""

    SCRIPT = (site.SITE / "shared" / "i18n.js").read_text(encoding="utf-8")

    def words(self) -> dict[str, set[str]]:
        import re
        start = self.SCRIPT.index("var WORDS = {")
        found = {}
        for match in re.finditer(r"^    (\w\w): \{\n(.*?)^    \}", self.SCRIPT[start:], re.S | re.M):
            found[match.group(1)] = set(re.findall(r'(?<!\\)"([a-z][\w.\-]*)": ', match.group(2)))
        return found

    def test_every_language_has_the_same_words(self):
        found = self.words()
        self.assertEqual(sorted(found), ["de", "en", "es", "fr", "ja", "nl", "pt", "tr", "zh"])
        for code, keys in found.items():
            self.assertEqual(sorted(found["en"] - keys), [], f"{code} lacks words")
            self.assertEqual(sorted(keys - found["en"]), [], f"{code} has words English does not")

    def test_every_category_and_kind_is_named_in_every_language(self):
        from catalog.records import CATEGORIES
        for code, keys in self.words().items():
            for category in CATEGORIES:
                self.assertIn(f"cat.{category}", keys, f"{code}: category {category}")
            for kind in ("app", "game", "tool"):
                self.assertIn(f"kind.{kind}", keys, f"{code}: kind {kind}")

    def test_every_key_the_templates_use_exists(self):
        import re
        known = self.words()["en"]
        used = set()
        for path in list((site.SITE / "themes" / "farlight").glob("*.html")) + [site.SITE / "shared" / "tv.js", site.SITE / "shared" / "submit.js", site.SITE / "themes" / "farlight" / "app.js"]:
            text = path.read_text(encoding="utf-8")
            used |= set(re.findall(r'data-i18n(?:-html)?="([\w.\-]+)"', text))
            used |= set(re.findall(r'I18N\.(?:t|html|text)\("([\w.\-]+)"', text))
            used |= set(re.findall(r'data-i18n-attr="[\w\-]+:([\w.\-]+)"', text))
        used |= set(re.findall(r'data-i18n(?:-html)?="([\w.\-]+)"', (Path(site.__file__)).read_text(encoding="utf-8")))
        dynamic = {key for key in used if "$" in key or "{" in key or key.endswith(".")}  # built from a record's field
        self.assertEqual(sorted(k for k in used - dynamic if k not in known), [])

    def test_the_pages_load_the_words_before_the_scripts_that_use_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            apps = root / "apps"
            apps.mkdir()
            write_record(apps, record())
            out = root / "out"
            build_site(out, apps, Report())
            page = (out / "index.html").read_text(encoding="utf-8")
            self.assertRegex(page, r'<script src="/assets/i18n\.[0-9a-f]+\.js"></script>\n<script src="/assets/app\.')
            tv = (out / "tv" / "index.html").read_text(encoding="utf-8")
            self.assertRegex(tv, r'<script src="/assets/i18n\.[0-9a-f]+\.js"></script>')
            # The records keep their own words: the category is the record's key and the page's English.
            self.assertEqual(json.loads((out / "api" / "v1" / "apps" / "PPSA01234.json").read_text(encoding="utf-8"))["category"],
                             record()["category"])


if __name__ == "__main__":
    unittest.main()


class BackdropTests(unittest.TestCase):
    """An app's pic0.dds (or pic1.dds) becomes the stage's picture; without either nothing changes."""

    @staticmethod
    def dds() -> bytes:
        from PIL import Image
        out = io.BytesIO()
        Image.new("RGB", (64, 36), (20, 120, 20)).save(out, "DDS")
        return out.getvalue()

    def test_pic0_is_used_and_pic1_when_there_is_no_pic0(self):
        from catalog import artifacts
        asked = []

        def fake(url, limit):
            asked.append(url.rsplit("/", 1)[1])
            if url.endswith("pic0.dds"):
                raise artifacts.DownloadError(f"HTTP 404 from {url}")
            return b"PIC1"

        with mock.patch.object(artifacts, "fetch_small", fake):
            self.assertEqual(artifacts.fetch_backdrop({"icon_url": "https://h/o/r/v1/ps5/sce_sys/icon0.png"}), b"PIC1")
        self.assertEqual(asked, ["pic0.dds", "pic1.dds"])

    def test_neither_picture_is_none_and_other_failures_are_not_hidden(self):
        from catalog import artifacts

        def missing(url, limit):
            raise artifacts.DownloadError(f"HTTP 404 from {url}")

        def broken(url, limit):
            raise artifacts.DownloadError("could not download: timed out")

        data = {"icon_url": "https://h/o/r/v1/ps5/sce_sys/icon0.png"}
        with mock.patch.object(artifacts, "fetch_small", missing):
            self.assertIsNone(artifacts.fetch_backdrop(data))
        with mock.patch.object(artifacts, "fetch_small", broken):
            self.assertRaises(artifacts.DownloadError, artifacts.fetch_backdrop, data)

    def test_the_picture_is_looked_for_beside_the_icon_inside_the_zip(self):
        from catalog import artifacts
        asked = []

        def fake_zip(url, member, limit, budget):
            asked.append(member)
            return (member, b"PIC") if member.endswith("pic1.dds") else None

        data = {"icon_url": None, "icon_member": "PPSA01234/sce_sys/icon0.png", "artifact_url": "https://h/a.zip"}
        with mock.patch.object(artifacts, "read_zip_member", fake_zip):
            self.assertEqual(artifacts.fetch_backdrop(data), b"PIC")
        self.assertEqual(asked, ["PPSA01234/sce_sys/pic0.dds", "PPSA01234/sce_sys/pic1.dds"])

    @unittest.skipUnless(HAVE_PILLOW, "needs Pillow")
    def test_a_dds_becomes_a_webp_no_larger_than_1080p(self):
        from PIL import Image
        from catalog import site
        out = Image.open(io.BytesIO(site.process_backdrop(self.dds())))
        self.assertEqual(out.format, "WEBP")
        self.assertLessEqual(out.size[0], 1920)
        self.assertLessEqual(out.size[1], 1080)
        self.assertRaises(ValueError, site.process_backdrop, b"not a picture")

    @unittest.skipUnless(HAVE_PILLOW, "needs Pillow")
    def test_the_api_publishes_the_picture_for_the_app_that_has_one(self):
        import hashlib
        from catalog import site
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            apps = root / "apps"
            write_record(apps, record())
            png = IconCacheTests.PNG
            for name, backdrop in (("with", self.dds()), ("without", None)):
                with mock.patch.object(site.artifacts, "fetch_small", lambda url, limit: png), \
                        mock.patch.object(site.artifacts, "fetch_backdrop", lambda data, b=backdrop: b), \
                        mock.patch.object(site, "process_icon", lambda data: (data, "png")):
                    site.build_site(root / name, apps, Report())
                api = root / name / "api" / "v1"
                app = json.loads((api / "apps" / "PPSA01234.json").read_text(encoding="utf-8"))
                entry = json.loads((api / "index.json").read_text(encoding="utf-8"))["apps"][0]
                if backdrop is None:
                    self.assertIsNone(app["backdrop"])
                    self.assertIsNone(app["backdrop_hash"])
                    self.assertIsNone(entry["backdrop_hash"])
                    self.assertFalse((api / "backdrops").exists())
                    continue
                file = (api / "backdrops" / "PPSA01234.webp").read_bytes()
                digest = hashlib.sha256(file).hexdigest()
                # The file is the one the website shows, and the signed JSON holds its full hash.
                self.assertEqual(app["backdrop_hash"], digest)
                self.assertEqual(entry["backdrop_hash"], digest)
                self.assertTrue(app["backdrop"].endswith(f"/api/v1/backdrops/PPSA01234.webp?v={digest[:16]}"))
                self.assertEqual(entry["backdrop"], app["backdrop"])

    @unittest.skipUnless(HAVE_PILLOW, "needs Pillow")
    def test_the_stage_gets_the_picture_only_for_the_app_that_has_one(self):
        from catalog import site
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            apps = root / "apps"
            write_record(apps, record())
            png = IconCacheTests.PNG
            for name, backdrop in (("with", self.dds()), ("without", None)):
                with mock.patch.object(site.artifacts, "fetch_small", lambda url, limit: png), \
                        mock.patch.object(site.artifacts, "fetch_backdrop", lambda data, b=backdrop: b), \
                        mock.patch.object(site, "process_icon", lambda data: (data, "png")):
                    site.build_site(root / name, apps, Report())
                page = (root / name / "index.html").read_text(encoding="utf-8")
                self.assertEqual("/assets/backdrop-" in page, backdrop is not None, name)
                self.assertIn('data-backdrop=""' if backdrop is None else 'data-backdrop="/assets/backdrop-', page)
