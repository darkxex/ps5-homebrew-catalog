# Website

The store at <https://prosperostore.net/> is a static site generated from
`apps/` by `python3 -m catalog build` and published to the repository's GitHub Pages site by GitHub
Actions after every merge to `main`. There is no database or tracking, and no server-side code except an optional
sign-in Worker for the submit page (see below).

## What the build produces

```text
dist/
├── _headers, _redirects        header and redirect rules (GitHub Pages ignores them)
├── 404.html, robots.txt
├── index.html                  the catalog: Discover, and a section each for apps, games, tools and coming soon
├── tv/                         TV mode: the catalog as a 10-foot interface
├── app/<ID>/                   one page per app (<ID> is the title ID, or <TITLEID>-<owner> when shared): download, install steps, sha256
├── dev/<owner>/                one page per developer: their apps, downloads, likes, comments, an Edit listing button and the badge window
├── press/                      the "Get it on ProsperoStore" badges (PNG, dark and light) at fixed addresses
├── submit/                     the submit page: from a GitHub repository to a listing file and a pull request
├── api/v1/                     the store API: per-app files, index, versions, PNG icons, signed manifest
├── catalog/v1.json             the older single-file feed
└── assets/                     content-hashed CSS, JS, WebP icons and each app's ambient picture
```

- **One catalog page, as a store front.** `/` opens on **Discover**: a stage
  that shows one app big (the five newest in turn, eight seconds each, or the
  tile under the pointer) over shelves: New in the catalog (apps listed in the
  last thirty days), Recently updated (apps with a release published after
  they were listed, by the release's date, new apps included), Most liked, one shelf per
  category (the apps listed last first), Coming soon. Editing a listing, such as a new category or a
  corrected description, doesn't make an app "updated". The tabs in the top bar switch to a section, which is a grid of
  the same tiles. The section, the search and the order live in the URL
  (`?section=games&q=…&sort=updated`), so any view can be linked. The old
  `/list/` and `?view=list` addresses open the catalog. The site used to live
  under `/ps5/`; every `/ps5/…` URL redirects to the same page at the root.
- **Search and order.** The search box (or `/`) finds apps by name, developer,
  title ID or description, across every section. A section is ordered by name
  or by most recently updated.
- **An app's page** is a complete static page: the app over its own colours,
  its facts as chips (version, size, licence, format), a panel with the
  download, the install steps and the SHA-256. Direct links, link previews and
  search engines see everything.
- **Each app's colours come from its icon.** The build takes the icon's two
  main hues and paints a small soft picture from them (96 x 54 pixels), used
  behind the app on the stage, on its tile and on its page, and puts the main
  hue in the stylesheet as that app's accent. This is the picture ProsperoStore
  makes on the console, by the same rules. A grey icon gets the theme's violet.
  It needs Pillow; without it every app gets the theme's own picture.
- **An app's own picture on the stage.** When the app ships a `pic0.dds` (or, failing that, a `pic1.dds`)
  in the same folder as its icon (`.../sce_sys/`, in the repository or in the release ZIP), the build converts
  it to a WebP (quality 94) of at most 1920 x 1080 and the stage shows it behind the app instead of the soft
  field made from the icon. It is looked for on every build, so it follows the release the record names. It needs Pillow.
- **Languages.** A flag at the top right (a button in TV mode's rail) changes the
  page between English, Spanish, French, Portuguese, Japanese, German, Dutch, Turkish and
  Simplified Chinese. Only the
  interface changes: its words, the names of the categories and kinds, dates and
  plurals. The records in `apps/` are never translated, so `category` stays
  `emulators` in the JSON and the page shows "Emuladores", "Émulateurs" and so on
  from the key; names, descriptions and release notes stay as their developers wrote
  them. The words live in `site/shared/i18n.js`; the pages are built in English
  (what search engines and a browser without JavaScript see) and the script
  translates them with the `data-i18n` attributes of the templates. The choice is
  kept in the browser (`?lang=es` sets it), then the browser's own language is used.
  To add a language, copy the English block in that file, translate it and add it to
  the list at its top; a test checks that every language has every word. The
  `holo` theme is not translated.
- **Phones.** The top bar wraps and its tabs scroll sideways, shelves scroll
  with a finger, grids go to two columns and then one, and an app's download
  panel moves up under its name.
- **Updated dates.** Each app shows when its record last changed on `main`,
  taken from the git history of `apps/<ID>.json`. The build deepens a
  shallow clone first so dates stay correct in CI.
- **Release notes.** An app's page shows what its developer wrote on the listed
  GitHub release, read from GitHub at build time (again at most once a day,
  since developers edit them). The text is the developer's and nobody reviews
  it, so only headings, paragraphs and lists are kept: images, links' targets
  and raw HTML are dropped (`catalog/notes.py`). Long notes are cut, with a
  link to the release; a release without notes has no such section.
- **Shared title ID.** When two listed apps have the same title ID, each one's page
  shows a **The ID is not unique** chip and a note linking to the other: a console
  holds one app per title ID, so installing one replaces the other. See
  [Shared title IDs](metadata.md#shared-title-ids).
- **Coming soon.** Title ID reservations appear as cards with the shared
  "Coming soon" picture (`site/shared/coming-soon.png`) in place of an icon,
  and no download; see [Reserving a title ID](submitting.md#reserving-a-title-id).
- Every metadata value is HTML-escaped; descriptions render as plain text.
- Icons are fetched from `icon_url`, resized to 512 px WebP (when Pillow is
  installed) and served from the site, so visitors never hit the original host.
  The deploy job keeps them in a CI cache and fetches an icon again only when its
  copy is older than an hour, so a changed picture at the same address shows up
  with the next deploy after that. A broken icon becomes a placeholder with a build warning.
- Search waits for a pause in typing. A shelf shows at most 20 tiles; its
  section shows them all.
- Without JavaScript the catalog page is the plain grid of every app, and every
  app page is complete; the script adds Discover, the sections, search, the
  order and the copy buttons. The pages carry no inline styles or scripts, as
  the content security policy requires.
- **Comments and likes** are the app's GitHub Discussion
  ([how they get there](automation.md#comments-and-likes)). The page's script
  reads them from the `comments-data` branch through raw.githubusercontent.com,
  the one address besides the site itself the content security policy lets it
  fetch from: an app's page has Like and Comment buttons with their counts and
  the latest comments, every tile shows the app's likes and comments (zero
  included), Discover gets a ranked "Most liked" shelf once an app
  has a like, and the sections can be ordered by "Most liked". The same goes for "Most downloaded": a shelf
  of the ten apps GitHub has served most (each with its place and its count) and an order, offered once the build knows the
  counts. TV mode shows
  the counts on every tile and in an app's details with its latest comments,
  can order by "Most liked", and shows two QR codes there: one for the app's
  page, to download it, and one for its discussion, to like or comment. They
  are drawn in the page by a bundled library
  ([qrcode-generator](https://github.com/kazuhikoarase/qrcode-generator), MIT);
  no address is sent anywhere to make them. Everything is
  shown as plain text. Writing happens on GitHub, through the link on the page.
  When the files can't be read the page keeps only that link.
- **Downloads** on an app's page and its developer's page are the `download_count` GitHub keeps for the
  most downloaded `.zip` file of each of the repository's releases, added up across every release (so a new version keeps the
  total of the earlier ones, even when the file's name carries the version), read at build time with the
  release facts (so at most a day old). It counts every download of those files from GitHub, repeat
  installs and downloads outside the store included, so it is a rough sign of popularity and not the
  number of consoles that have the app. GitHub's automatic source-code archives, checksums and other
  non-ZIP files are not counted. Nothing is collected from the store or from visitors. For an app with a
  [`mirror_repo`](metadata.md#mirror_repo), the releases on that Forgejo or Gitea server are added the same
  way, and the app's page shows how many came from GitHub and how many from that server.
- **Developer pages** (`/dev/<owner>/`, the owner of `source_repo`, lowercase) are public: there is no login.
  Each lists the owner's apps with version, update date, downloads, likes and comments (the last two read like
  the app page's) and an **Edit listing** button that opens `apps/<ID>.json` in GitHub's editor. An app's
  developer name links to its page. Reservations have no owner, so no page.
  Each app's **Badge** button opens a window that makes the "Get it on ProsperoStore" badge for that app (its
  selector can switch to another of the owner's apps): pick a dark or light badge, and copy the snippet for a
  README (Markdown), a web page (HTML) or a forum (BBCode). Each snippet links to the app's page. The badges are
  PNG files only: `site/shared/press/badge-{dark,light}.png` (916 x 224, shown at a height of 56 px by the README
  and HTML snippets, so they stay sharp on dense screens and when enlarged) and `badge-{dark,light}-forum.png`
  (458 x 112, for BBCode, since a forum shows an image at its own size). They are published unchanged under
  `/press/`: fixed addresses, because developers paste them into pages the store does not control. The PNGs are
  renderings of the drawings in `site/shared/press-source/` (not published), whose words are outlines of the
  theme's faces (Inter for "GET IT ON", Montserrat for the name, both under the SIL Open Font License).
- **The submit page** (`/submit/`) turns a GitHub repository into a listing file and a pull request, in the
  visitor's browser. It asks GitHub's API for the repository, its recent releases and the files of the release's tag, and
  fetches `sce_sys/param.json` and the icon from raw.githubusercontent.com: the facts `python3 -m catalog draft` finds.
  The developer chooses the release (the newest that has a file to list; if it lacks `param.json`, the next ones are
  tried) and the file of that release, and fills in what needs judgement: type, category (only the ones that suit the
  type), description (the repository's, or the README's first paragraph, as a start), name and license. The icon is
  always a link: the `icon0.png` beside the chosen `param.json` (default branch's latest commit first, then the tag) when it exists, or one pasted (any PNG, JPEG or WebP
  will do); the field is marked and the button stays off until there is a valid one. A repository that is already
  listed is stopped, with a link to its developer page.
  - *No `param.json` in the repository:* the page reads it, and the `icon0.png` beside it, from the release's `.zip`
    without downloading the archive: a few ranged reads (its end, the index, the two files, inflated with the browser's
    `DecompressionStream`) through a small Cloudflare Worker ([`worker/zip-peek/`](../worker/zip-peek/README.md)), because
    GitHub's download servers send no CORS headers. The file's SHA-256 can't be compared that way, so the page warns, and
    the catalog's checks read the release file again. An icon found in the ZIP is listed as `icon_member` (`icon_url` null).
    The Worker's address is `ZIP_PEEK_URL` in `catalog/site.py` (and in the content security policy). Without the Worker,
    or when it fails, the page asks for the `.zip` from the developer's disk, reads it there, and checks that its SHA-256
    equals the digest GitHub reports for one of the release's files. Nothing is uploaded.
  - *A RecompStore link* (`recompstore.com/game/PPSA12345`, which blocks CORS too): the same Worker reads that page and
    gives back only the GitHub repository it names (its schema.org `sameAs`); the check goes on from that repository.
    Without the Worker the page asks for the repository instead.
  - *Limits:* requests go without sign-in, which GitHub caps at 60 an hour per address; answers are kept for ten
    minutes in the tab, and a check costs about three. The only address the content security policy allows besides
    raw.githubusercontent.com is `https://api.github.com`. Nothing is sent to the site.
  - *The pull request:* the button links to `…/new/main?filename=apps/<ID>.json&value=…`; GitHub forks the catalog for a
    visitor without write access and opens the pull request from their account, which is what the checks require.
    GitHub's editor shows the file on one line, which is valid JSON. The catalog's own checks run on it as on any
    submission.
  - *Sign in with GitHub* (optional): when GitHub's limit stops a check, the page offers to sign the developer in, which
    raises it to 5,000 an hour. A small Cloudflare Worker ([`worker/github-login/`](../worker/github-login/README.md))
    does the one step a browser can't, trading GitHub's code for a token. It asks for no permissions and keeps nothing;
    the token lives in that tab's session storage. The button exists only when `GITHUB_LOGIN_URL` in `catalog/site.py`
    is set.
- The page of an app withdrawn in the last 30 days redirects to the front page,
  and its API file is replaced by one that says `"status": "withdrawn"`.
  A host can keep serving a file for a while after a deployment drops
  it; the redirect at that address takes over at once.
- The build fails, and the previous deployment stays online, if any record
  is invalid.

## TV mode

`/tv/` is the catalog as a 10-foot interface for a television, driven by a
controller or a TV remote: a rail of sections (All, Apps, Games, Tools, Coming
soon), a grid of large tiles, and a full-screen page per app with the install
steps, the short link to open on a phone, and the SHA-256.

- **Controls.** The PS5 browser turns the controller into keys: the D-pad
  moves, ✕ (Enter) opens, ○ (Escape) goes back, △ (F1) changes the sort and □
  (F2) jumps to the rail. On an app's page, Left and Right step through the
  apps and Up and Down scroll. The TV remote's channel and track keys work too.
  Other browsers get the same controls from a connected gamepad (a DualSense
  over USB or Bluetooth, for example) through the Gamepad API, and the
  keyboard's arrows, Enter and Escape always work.
- **Automatic.** TV browsers are sent to TV mode before the regular page is
  drawn: the PS5 browser and common smart-TV browsers (Tizen, webOS, Android
  TV, Fire TV and others), recognised by their user agent. An app page opens
  the same app in TV mode, and catalog filters carry over.
- **Your choice sticks.** "Exit TV mode" returns to the regular layout and
  remembers it on that browser (`?layout=web`); the header's "TV mode" link
  (`?layout=tv`) goes back to the automatic choice. Both links work on any
  device.
- **Same data, no extra requests.** The build embeds the catalog in the page
  as JSON, and `tv.js` draws it with DOM APIs, so metadata is never parsed as
  HTML. The section, sort and open app live in the URL hash.

TV mode was inspired by [tv4play](https://github.com/ps5-payload-dev/tv4play)
by ps5-payload-dev, a 10-foot web app for the PS5 whose README documents how
the console's browser presents the controller.

## Store API: `api/v1/`

The build publishes the catalog as static JSON for the console store, for apps
that check themselves for updates, and for other clients: one file per app, a
compact index, a version map, PNG icons, and a signed manifest of all of it.
**[Store API](api.md)** is its
specification, including how clients find updates and how the API is versioned.

Besides the records, it carries each release's download size, release date and
content version. They come from GitHub's API and from the `param.json` in the
app's repository; no artifact is downloaded. Each belongs to one exact file, so
it is looked up once and kept in the build's cache next to the icons. An
offline build (`--no-icons`) leaves them `null`.

## Older feed: `catalog/v1.json`

The first feed, kept for clients that already use it. New clients should use
the [store API](api.md).

```json
{
  "schema": 1,
  "name": "PS5 Homebrew Catalog",
  "homepage": "https://prosperostore.net/",
  "source": { "repository": "https://github.com/…/ps5-homebrew-catalog", "commit": "<sha>" },
  "apps": [
    { "…all twelve record fields…": "",
      "format": "zip | ffpkg | ffpfsc",
      "updated": "2026-09-28T22:30:46-04:00",
      "page": "https://prosperostore.net/app/PPSA01234/",
      "icon": "https://prosperostore.net/assets/icon-PPSA01234.<hash>.webp" }
  ],
  "coming_soon": [
    { "…all twelve fields, links and sha256 null…": "", "updated": "…", "page": "…", "icon": "…" }
  ]
}
```

The feed is minified. `apps` holds only installable releases; reservations are
listed separately in `coming_soon`. Both are sorted by title ID. `updated` is
`null` when the history isn't available. The feed is served with
`Access-Control-Allow-Origin: *` and a five-minute cache.

## Design

The site uses the **Farlight** theme: ProsperoStore's own look, so the catalog
looks the same on the web and on the console. From the store it takes the
colours (a warm white for all words, a deep indigo, a violet mid tone and one
gold for calls to action), the faces (Inter, and Montserrat for headlines), the
measurements (the stylesheet's unit is one pixel of the store's 1920 x 1080
canvas), the stage, shelves and tiles of its Discover screen, and the glass
panel of its app page. Its templates, stylesheet and script are in
`site/themes/farlight/`.

The earlier **Holo** theme (every app a holographic trading card, with a list
view and format filters) is still in `site/themes/holo/` and builds with
`--theme holo`; `site/shared/` holds its script and the images both themes
use. A theme may bring its own `app.js` and `favicon.svg`; otherwise the
shared ones are used.

## Build and preview locally

```sh
pip install -r requirements.txt            # optional: WebP icons
python3 -m catalog build                   # writes dist/
python3 -m http.server --directory dist 8000
```

Open <http://localhost:8000/>. Useful options: `--no-icons` (offline,
placeholders, and no release facts in the API), `--base /path/` (serve under a sub-path), `--site-url` (origin used in the
feed and canonical links), `--out`.

## Deployment

Every merge to `main` (or a run started by hand: Actions > CI > Run workflow on
`main`) runs the tests and
verifies the changed records, then the **Build and sign the website** job builds
the site for `https://prosperostore.net/`, signs the store API with `CATALOG_SIGNING_KEY` (a
secret of the environment still named `cloudflare-pages`, which accepts only
`main`), and the **Publish the website to GitHub Pages** job publishes it. A
broken or unverified catalog is never published, and a failed run leaves the
last good site online.

One-time setup, by the repository's owner:

- **Settings → Pages:** source **GitHub Actions**, custom domain `prosperostore.net`
  (with its DNS pointing at GitHub Pages) and **Enforce HTTPS**.
- **Settings → Environments:** `github-pages` allows deployments from `main`;
  the environment that holds `CATALOG_SIGNING_KEY` allows only `main`.

GitHub Pages ignores `_headers` and `_redirects`: the site has no custom
security headers or cache rules there, and a withdrawn app's page answers with
the 404 page.
