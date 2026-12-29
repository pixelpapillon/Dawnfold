# Dawnfold Today for DSH Go

A minimal native plugin for [dsh-go](https://github.com/ccch1mneyyy/dsh-Go) that
adds one **Dawnfold Today** panel. Dawnfold is a personal newspaper: one English
six-story daily receipt.

The panel reads the portable edition v1 that the same-host Dawnfold CLI prints
for:

```
dawnfold today --json
```

It is a host-half-only DSH plugin. There is no web half, no dependency and no
build step.

## Requirements

- A host with the dsh-go bridge (`dsh-go-bridge`) and the DSH Go app connected to
  it. The plugin calls `ctx.inject(['dshGo'], ...)`; on a host without the bridge
  it loads and does nothing.
- Node `>=22.19` (DSH 0.3.0-rc.2 hosts themselves require Node
  `^24.22.3 || >=26.13.1`).
- A Dawnfold CLI on **that same host** that implements `today --json` and prints
  the portable edition v1 JSON document on stdout. The executable must be named
  `dawnfold` on the host's `PATH`, or `DAWNFOLD_BIN` must name one executable
  (name or path, no arguments). On Windows this is normally `dawnfold.exe`; a
  `.cmd` shim is not used because the plugin never starts a shell.

## Install

Install by absolute path on the host that runs the engine and the Dawnfold CLI:

```
dsh plugin --profile web add /absolute/path/to/integrations/dsh-go/dawnfold-today
```

Remove with:

```
dsh plugin --profile web remove dsh-go-plugin-dawnfold-today
```

DSH installs a link to the directory, so keep it in place. Manifest-only edits
are re-read by modification time; changes under `lib/` need an engine restart.
DSH 0.3.0-rc.2 requires Node `^24.22.3 || >=26.13.1`; the declared
`engines.dsh` range follows the official example plugins
(`>=0.2.1-rc.2 <0.3.0-0 || >=0.3.0-alpha.1 <0.4.0-0`).

Optional host setting, read once when the plugin loads:

- `DAWNFOLD_BIN`: one executable name or path, for example
  `/opt/dawnfold/bin/dawnfold` or `C:\Tools\dawnfold\dawnfold.exe`.
  It is passed as `argv[0]` to `execFile` with `shell: false`; spaces are part of
  the path and never split into arguments.

## How the panel gets data

1. The manifest in `package.json` (`dshGo`, protocol `v: 1`) declares one panel,
   id `today`, placement `features` and `session.tab` (so it appears under
   **All features** and **chat details › Plugins**).
2. `lib/index.js` registers `ctx.dshGo.panel('today', { view, data, actions })`.
3. `lib/runner.js` calls Node's `child_process.execFile` with:

   ```js
   execFile(binary, ['today', '--json'], {
     shell: false,
     windowsHide: true,
     encoding: 'utf8',
     timeout: 10_000,        // ms
     maxBuffer: 256 * 1024,  // bytes
   })
   ```

   The argv is the frozen constant `['today', '--json']`. Nothing from chat text,
   clipboard, draft, scope, capabilities, view events or link arguments reaches
   the command, its arguments, the working directory or a shell. The plugin
   declares no `wants` (no `draft`, `clipboard` or `message`).
4. `lib/portable.js` validates the stdout text as portable edition v1 and builds
   the panel's data model; `lib/service.js` holds one shared feed. Each
   subscription receives the complete model `{ heading, status, rows }`.
5. Tapping a story row invokes the `open` action. The handler returns the
   `link` effect only for the URL stored at that integer index in the validated
   edition (https, no credentials, at most 2048 characters). The app asks the
   person before opening a link. No URL, command or text from the tap is used.
6. **Refresh** re-runs the same fixed command. Runs are single-flight; the last
   good edition stays visible while refreshing and when a refresh fails, so the
   panel works offline on Dawnfold's cached edition. Initial data is reused for
   30 seconds before a new subscription starts another run.

## Portable edition v1 compatibility

Expected shape:

```json
{
  "schema": 1,
  "day": "YYYY-MM-DD",
  "stories": [
    { "id": "", "title": "", "summary": "", "url": "https://...", "source": "", "at": 0, "kind": "article" }
  ]
}
```

- `schema` must be integer `1`. Any other version is refused with a fixed
  message ("Portable edition schema N is not supported; this panel reads schema
  1."); it is never guessed.
- `day` must be a real `YYYY-MM-DD` calendar date.
- Only the seven documented story fields are read. Unknown fields on the
  edition or on stories, including notes, reasons, keywords or paths, are
  dropped and never emitted to the app.
- `source` is shown as the public publisher display name; `summary` and `title`
  are plain untrusted text. Control characters and bidi/invisible marks are
  removed, whitespace is collapsed, markup stays literal text (the JSON view
  renders paragraphs, not HTML) and lengths are capped by Unicode code point:
  title 160, summary 280, source 64, id 96.
- `url` must be an `https:` URL with a hostname and no username/password, at
  most 2048 characters. Stories without a usable id, title or URL are skipped
  and counted in the status line rather than failing the whole edition.
- `at` is kept only when it is a non-negative safe integer (epoch seconds); it is
  not displayed. Invalid or missing values become `null`.
- `kind` is lower-cased; `video` gets the video icon and "Video" label, every
  other or unknown value is shown as an article. Older stories missing
  `summary`, `kind` or `source` still render (`""`, `article`, `Unknown source`).
- At most 24 stories are read; extras are skipped and counted. Rows are kept
  inside a 24 KiB UTF-8 budget (the bridge caps a data push at 32 KiB). If
  summaries must shrink or tail rows cannot fit, the status line reports the
  skipped count and only the shown rows are linkable.

All displayed strings are fixed English text or sanitized edition fields.

## Errors and retry

CLI and parser failures become fixed English status messages; raw stderr, exit
output, paths and error messages are never shown. Examples: "Dawnfold was not
found on this host. Install Dawnfold on the same host, or point DAWNFOLD_BIN at
its executable.", "Dawnfold did not answer in time.", "Dawnfold exited with
code 3.". A tap on **Refresh** retries cleanly. Five failing bridge callbacks
degrade any plugin until the engine restarts; this plugin keeps callbacks short
and does its waiting outside the bridge's 3-second handler budget.

## Documented install limits

Native slots exist only where the dsh-go bridge runs and its routes are
reachable. Per the upstream docs pinned in `../README.md`:

- **Android on-device engine:** the bridge ships with the app runtime, so the
  panel can appear; the plugin directory and the `dawnfold` CLI must exist inside
  that on-device environment (not on a paired PC).
- **iOS:** the upstream host table does not list iOS for native bridge slots,
  and no iOS device is available here. Treat the panel as unsupported/unverified
  on iOS until upstream documents it and it is tested.
- **HarmonyOS on-device:** the bridge ships, but on-device install, update and
  removal of third-party plugins is documented as unsupported.
- **SSH host:** needs a compatible bridge on the remote host with HTTP and
  WebSocket routes reachable through the tunnel, plus the Dawnfold CLI on that
  remote host.
- **Relay host (DSHarness Remote):** `/dsh-go/*` is not passed, so panels are
  unavailable. This plugin has no relay fallback.

## Files

| File | Role |
| --- | --- |
| `package.json` | npm/DSH bundle manifest plus the `dshGo` panel declaration |
| `cordis.patch.yml` | plain bundle insert (`id` + package `name`) |
| `lib/index.js` | `apply(ctx, options)`: `ctx.inject(['dshGo'])`, panel registration, dispose effect |
| `lib/portable.js` | portable edition v1 parser, text/URL cleaning, row builder and budgets |
| `lib/runner.js` | fixed-argv `execFile` runner, cancellation, safe error mapping |
| `lib/service.js` | shared feed: single-flight refresh, last-good-edition fallback, link lookup |
| `lib/view.js` | static view v1 (`stack`, `text`, `list`, `actions`) with data bindings |
| `test/*.test.js` | offline tests with synthetic fixtures; see below |

## Tests

```
cd integrations/dsh-go/dawnfold-today
npm test
```

`npm test` runs `node --test` on six files and needs only Node; nothing is
installed or fetched:

- `portable.test.js`: portable edition v1 parsing, schema refusal, unknown/private
  fields, legacy tolerance, URL/text cleaning, date formatting, row and data
  budgets.
- `runner.test.js`: exact `execFile` file/argv/options, binary-as-one-path,
  error mapping without leaked paths, cancellation, size limits.
- `service.test.js`: loading/ready/refresh states, single-flight refresh, stale
  edition kept on failure, unsubscribe, dispose, link index validation.
- `plugin.test.js`: `dshGo` manifest rules, bundle patch, no-shell source
  hygiene, registration through `ctx.inject(['dshGo'])`, view/binding limits,
  `DAWNFOLD_BIN`, inert behaviour without the bridge.
- `spawn.test.js`: real `execFile` against a temporary `dawnfold` script; runs on
  POSIX and is skipped on Windows because a shebang script is not a Windows
  executable and no shell is used.

The optional upstream checker from a full dsh-Go checkout is:

```
node "$DSHGO_DEV_ROOT/sdk/plugin-kit/bin/check.mjs" . --load
```

It is not bundled here (the SDK is not published to npm and vendor trees are not
part of this repository).

## Optional local portable file

Set `DAWNFOLD_EDITION_FILE` to one explicitly approved portable edition v1
JSON file. The plugin reads only that file, without scanning directories,
starting Python, or inferring a history location. This provides a supported
cached/past-edition path on hosts where the Dawnfold runtime is unavailable.
The compact mobile view places Refresh above the story list; status text
distinguishes loading, empty/retry, cached, and stale data.

## Sources

Upstream primary sources, pinned to dsh-Go commit
[`8d197d8a9f0f77bdcaf953cc5c05e514425a1032`](https://github.com/ccch1mneyyy/dsh-Go/commit/8d197d8a9f0f77bdcaf953cc5c05e514425a1032)
(2026-12-27), are listed with links in
[`../README.md`](../README.md).
