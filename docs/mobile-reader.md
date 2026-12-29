# Phone reading path for the downloaded news edition

Dawnfold offers two phone reading paths. Import a portable JSON file into the
[standalone phone reader](../platforms/mobile/reader.htm) to keep the 14 most
recent dates in browser storage. Get a file from the desktop under **Settings →
Take today's edition with you** or from **Past editions → Download edition as
JSON**. Opening the reader from a file works without a server. When hosted,
its manual Refresh reads a same-origin edition file. The [DshGo plugin](../integrations/dsh-go/dawnfold-today/README.md)
also accepts one explicitly configured portable JSON file on its host.

This document covers the standalone English HTML edition saved by
**Download offline summaries** (`#export-edition`) through `downloadEdition()`
in `patchcue/panel/panel.js`. The saved file is a plain local HTML file opened
in a phone browser, with the stories and styles already embedded.

The CLI offline renderer page from `patchcue/render.py` is a separate output and
is not changed or wired into this export by this work. The production export
remains the single `downloadEdition()` flow in `panel.js`; it was updated in
place rather than reimplemented elsewhere.

## Where the file comes from and what stayed the same

- On Windows desktop (`/desktop`) and the browser sidebar (`/`), the receipt
  footer keeps its original **Download offline summaries** button and behavior.
  The live receipt files (`index.html`, `layout.css`, `receipt.css`,
  `receipt-paper.webp`) and the rest of `panel.js` are unchanged, so the Windows
  live receipt visual stays as reviewed.
- Clicking the button saves `Dawnfold-YYYY-MM-DD.html` from `state.issue`. The
  download uses the existing Blob/anchor flow, one embedded `<style>` block and
  no external asset.
- The local service in `patchcue/sidebar.py` is untouched and still serves only
  the existing panel assets on loopback. The phone receives the saved file by
  whatever method the reader already uses; Dawnfold adds no phone server.

## What the exported file contains

| Included | Excluded |
| --- | --- |
| Edition date in the header (`en-US` medium format, local noon of `state.day`) | Personal note and its draft |
| Article metadata: topic label, publisher name, local short date | Saved, skipped and read state; saved-only stories |
| Title and publisher summary (when supplied) | Recommendation reasons ("Why this story") and conversation reasons |
| Original article/video link (`Read original ↗` / `Watch video ↗`) and related-coverage links (`Publisher · Title`) | Project labels, folder paths, connected assistants, activity directions and private keywords |
| | Preferences, source health, local service address and loopback URLs |
| | Scripts, inline event handlers, external stylesheets, images, frames, forms and other subresources |

Article metadata keeps the existing visible text, for example
`Science & Health · BBC News · Dec 28`, with the date wrapped in
`<time datetime="...">` using the story's ISO instant. Original and coverage
links keep `rel="noopener noreferrer"` and no `target`, as before; they open
publisher pages that need a connection, while the saved edition itself needs
none.

## Reader-facing design in the embedded stylesheet

- **Viewport and zoom:** `width=device-width, initial-scale=1,
  viewport-fit=cover`; `user-scalable=no` and `maximum-scale` are not used.
  A `color-scheme` meta tag declares `light dark`.
- **Safe areas:** body padding includes
  `env(safe-area-inset-top/right/bottom/left)` inside `max()`/`min()` rules,
  with a plain `rem` fallback declaration first for browsers without those
  functions. In a normal desktop or emulated browser these safe-area values are
  zero; they only grow on hardware with notches, rounded corners or gesture
  bars.
- **Short screens and wrapping.** Fluid sizes use `clamp()`. Spacing tightens
  below 340 CSS px, and titles, summaries and related-coverage links wrap in
  full at narrow widths and larger text sizes.
- **Comfortable tap sizes:** the original/video link row and each
  related-coverage link have `min-height: 44px` and full-row width; links use a
  visible `:focus-visible` outline and underline, and `forced-colors` is
  supported.
- **System dark theme:** `@media (prefers-color-scheme: dark)` switches the CSS
  variables to a dark palette (`#14130f` background, `#efe9db` text, lighter
  muted and link colours). The palette is chosen for at least 4.5:1 contrast,
  and the browser variant asserts computed body, link and metadata contrast.
- **Print theme:** `@media print` comes after the dark rules so it also wins
  when a dark system prints. It forces a white background and black text,
  removes the body width limit and padding, returns links to inline underlined
  text, and avoids breaking an article across pages
  (`break-inside: avoid` / `page-break-inside: avoid`).
- **Text scaling:** `-webkit-text-size-adjust: 100%` and
  `text-size-adjust: 100%` keep browser text inflation predictable, and text,
  spacing and fluid sizes are in `rem`/`clamp()` units so browser zoom or a
  larger root font size reflows instead of overflowing.

## Automated browser variant

`tests/variant-mobile-edition.cjs` is the focused check for this flow. It needs
Node, the repository's existing `playwright-core` and Chromium, and Python
3.11+ (it probes `PATCHCUE_TEST_PYTHON`, `py -3`, standard Windows Python
folders, then `python3`/`python`). `axe-core` is used only if it resolves, as in
the other browser tests.

What the script does:

1. Creates a temporary SQLite database and isolated profile environment, then
   seeds synthetic data: six issue stories including a long unbroken title, a
   long unbroken summary, a video item and a related-coverage link from another
   publisher, plus a recurring-topic story, a personal note, a connected
   project/folder with activity directions, a private keyword and a saved-only
   story. It never reads a real install or real user data.
2. Starts `python -m patchcue sidebar --port 0 --news-db <temp>` on
   `127.0.0.1`, asserts the port is not 8765, and verifies `/`, `/desktop`,
   `/panel.js`, `/layout.css`, `/receipt.css`, `/receipt-paper.webp`,
   `/api/health` and `/api/issue` answer. It compares the served panel bytes
   with the files in `patchcue/panel/` so the real production assets are used.
3. Opens `/desktop` in Chromium, confirms the live receipt theme, receipt width
   and `receipt-paper.webp` background, confirms the private/reason text is
   present in the live state, and blocks any non-loopback request.
4. Clicks the actual `#export-edition` button, captures the downloaded file and
   inspects the raw bytes: filename shape, lightweight size, strict UTF-8
   round-trip, `<!doctype html>`, language, viewport/color-scheme metas, `<time
   datetime>`, exactly one `<style>`, required CSS markers, absence of scripts
   or subresources, and absence of every synthetic private value and generic
   private/reason/project/local marker.
5. Opens the saved file from `file://` in offline, touch/mobile Chromium
   contexts at **280, 364 and 430 CSS px**. It asserts every request is a
   `file:` request (zero remote requests), layout viewport equals the requested
   width, `scrollWidth === clientWidth`, the body stays within the viewport and
   no element crosses either edge. It also checks every link is at least
   44 × 44 CSS px, and at 364 px compares article metadata, title, summary,
   original link, coverage links and `<time datetime>` against the live
   `state.issue`.
6. At 364 px it computes light, dark and print colours/contrast, including
   print overriding an emulated dark scheme; it runs the optional axe WCAG
   2.0/2.1/2.2 A/AA scan and records whether it passed or was skipped.
7. At all three widths it sets the root font size to 200%, then checks there is
   no horizontal overflow, body text grows to at least 32 px, the heading grows,
   and link targets stay at least 44 px.
8. Writes `mobile-edition-result.json` and screenshots to
   `PATCHCUE_TASK_OUTPUT` (or the system temp directory) and logs the measured
   byte counts and results.

Run from the repository root:

```powershell
node --check patchcue/panel/panel.js
node --check tests/variant-mobile-edition.cjs
node tests/variant-mobile-edition.cjs
python -m unittest discover -s tests -v
node tests/reader.cjs   # existing disposable service on 127.0.0.1:8783
```

Set `PATCHCUE_TEST_PYTHON` if Python 3.11+ is not discoverable, and
`PATCHCUE_TASK_OUTPUT` to choose where the result JSON and screenshots are
written. The variant's own assertions are the source of truth for its result;

## Manual real-device plan

No iPhone, Android phone or screen reader is attached to this repository job.
Browser emulation is **not** an iPhone or Android device test. A reviewer with
real hardware can use the synthetic fixture or a downloaded synthetic edition:

### iPhone (VoiceOver + Safari)

1. Save the downloaded `Dawnfold-YYYY-MM-DD.html` to Files or Safari Downloads,
   turn off Wi-Fi and cellular data, and open it. Confirm it still renders.
2. Swipe right from the top. Expected reading order: heading level 1
   `PATCHCUE NEWS`, the edition date, the story metadata line (topic, publisher,
   short date), heading level 2 title, summary paragraph, `Read original` or
   `Watch video` link, then any related-coverage links.
3. Use Rotor > Headings (one level-1 heading, one level-2 heading per story) and
   Rotor > Links (original plus coverage links). Activate a link: the export has
   no `target`, so it opens in the same Safari tab and the Back gesture returns
   to the offline file.
4. Change Safari text size (aA > 200%) or system text size and check that text
   reflows without horizontal scrolling. Enable a dark system appearance and
   confirm the dark palette; then use Print or a print preview to confirm the
   white/black print layout.
5. Check portrait and landscape on a notched/rounded-corner device: no text or
   link should sit under the notch or home indicator.

### Android (TalkBack + Chrome)

1. Enable TalkBack and open the saved file from Chrome Downloads or Files with
   data/Wi-Fi off. Confirm it renders.
2. Swipe through the same reading order and use TalkBack's Headings and Links
   menus. Double-tap a link, confirm the `https://` publisher page opens, and
   use Back to return to the offline file.
3. Set Chrome text scaling or Android system font size to a large value / 200%;
   confirm no horizontal cut-off at narrow widths, and check dark theme and
   print preview as above.

Record the device model, OS/browser versions, portrait/landscape state and any
reading-order or clipping issue. Never use a real personal note, project path or
conversation export for this check.

## Known gaps and unverified items

- No real iPhone, iPad, Android phone, Safari, Mobile Chrome, VoiceOver or
  TalkBack is available here. The browser checks use headless Chromium with
  touch/mobile emulation and a page-level root font size of 200%; that is not
  OS-level Dynamic Type/Android font scaling and does not exercise real
  `env(safe-area-inset-*)` notch/gesture-bar values.
- Moving the file through Files/Share sheet/Downloads, opening it from those
  apps, real printing and real mobile browsers' dark/print rendering remain
  manual checks.
- The automated axe scan is conditional on `axe-core` being resolvable; when
  absent it is recorded as skipped. Automated scans do not replace a manual
  screen-reader pass.
- The downloaded edition is a single offline file with no native app, widget,
  background sync or LAN server; those remain out of scope. The CLI renderer
  page in `patchcue/render.py` is unchanged by this work.

## Sources
