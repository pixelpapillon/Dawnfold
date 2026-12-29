# DSH Go integration for Dawnfold

This directory holds the DSH Go integration for Dawnfold (the new public
identity of PatchCue, "A personal newspaper"). It is deliberately small: one
native plugin package, one Today panel, no runtime dependencies and no changes
to the rest of this repository.

- Plugin package: [`dawnfold-today/`](dawnfold-today/README.md)
- Public contract consumed: portable edition v1 from `dawnfold today --json` on
  the same host
- Status: source and offline tests are included; **no real DSH Go host, app or
  `dawnfold today --json` producer was available in this job** (details below)

## What the plugin is

DSH Go (upstream `ccch1mneyyy/dsh-Go`) is a community client for DeepSeek
Harness and other coding agents on Android, iOS, HarmonyOS and desktops. Its
native plugin protocol lets an ordinary DSH npm plugin declare slots in
`package.json` → `dshGo` and serve JSON views and data from its host half
through `ctx.dshGo`. The app draws those JSON views with its own components and
never runs plugin code; plugin code runs in the DSH engine on the host.

`dawnfold-today` is such a plugin:

| Part | Choice | Documented by |
| --- | --- | --- |
| Manifest | `dshGo.v = 1`, one `panels` entry `today`, title `Dawnfold Today`, icon `today`, placements `features` and `session.tab` | protocol doc `1; `slots.md`, "Where panels go" |
| Registration | `ctx.inject(['dshGo'], (ctx) => ctx.dshGo.panel('today', { view, data, actions }))`; no top-level `inject` | protocol `2.1 (`['dshGo']`, never `['dshGo?']`) |
| View | view v1 `stack` → two `text`, one `list` bound to `data.rows`, one `actions` with a `Refresh` button | `components.md`, `versions.md` |
| Data | `data(scope, emit, caps)` receives the whole model `{ heading, status, rows }` and returns a cancel function; default locale-independent English | `slots.md`, `capabilities.md`; example usage plugin |
| Tap | `actions.open` returns `{ type: 'link', url }` for the validated edition URL at `value.index`; `actions.refresh` re-runs the CLI | `actions.md` (effect whitelist, https only, app confirms) |
| Host command | `child_process.execFile(binary, ['today', '--json'], { shell: false, windowsHide: true, encoding: 'utf8', timeout: 10_000, maxBuffer: 256 * 1024 })`; binary is `dawnfold` or one executable named by `DAWNFOLD_BIN` | Node `child_process` API; upstream says host-half plugins are Node packages in the engine |
| Lifecycle | `ctx.effect(() => () => service.dispose())` cancels a pending run | example usage plugin uses `ctx.effect` |

No undocumented transport route, internal bridge field or private app API is
used. The bridge's own `/dsh-go/v1/*` routes are internal and are not called by
this plugin.

### Fixed argv and no shell

The only command the plugin can start is:

```
<dawnfold executable> today --json
```

`FIXED_ARGS` is a frozen constant. `shell: false` is explicit, `timeout` and
`maxBuffer` are bounded, stdin is not used, and `execFile` receives the
arguments as an array. The executable is resolved once in `apply()` from
`options.binary` (tests) or `DAWNFOLD_BIN`, then `dawnfold`. Chat text,
clipboard, draft, message text, scope ids, capabilities, view events and link
arguments never reach the runner; the manifest declares no `wants`. Setting
`DAWNFOLD_BIN` to `"dawnfold today --json"` still passes that whole string as
one file name and keeps the argv `['today', '--json']`; it is never split into a
command line.

## Portable edition v1

The shared product contract defines the payload as:

```json
{ "schema": 1, "day": "YYYY-MM-DD", "stories": [{ "id": "", "title": "", "summary": "", "url": "https://...", "source": "", "at": 0, "kind": "article" }] }
```

`source` is the public publisher display name and `at` is integer epoch
seconds. The plugin reads exactly those seven story fields, ignores unknown
fields, never forwards notes, reasons, keywords or paths, sanitizes untrusted
text, caps lengths and data size, accepts only credential-free `https:` links
and requires schema `1` (other versions get a fixed "not supported" message).
Details and the old-data tolerances are in
[`dawnfold-today/README.md`](dawnfold-today/README.md#portable-edition-v1-compatibility).

Install Dawnfold on the host and refresh the local reader first. If `dawnfold today --json` is missing on a real
host, the panel shows the fixed "not found / could not prepare" status and a
Refresh button instead of inventing data. The plugin deliberately does not fall
back to running `python -m patchcue ...`, because that would add a second
command and argument vector; `python -m patchcue` remains the documented CLI
fallback for people, not an input to this plugin.

## Install limitations (Android, iOS, remote)

The upstream host/install documentation and the plugin's consequences:

| Host kind | Bridge and native panels | Installing this plugin and its producer | Documented in |
| --- | --- | --- | --- |
| Windows / macOS / Linux DSH Go desktop | The app runs a bundled DSH engine; a local engine paired with the app is a bridge host | Install the plugin dir with `dsh plugin --profile web add <abs path>` on that host; put `dawnfold` on that host's `PATH` or set `DAWNFOLD_BIN` before starting the engine. Not executed or tested here. | upstream `README.md` (Install), `hosts.md` |
| Android on-device engine | Bridge ships with the app runtime, so native slots are available | The plugin folder and the `dawnfold` executable must live inside the app's own Linux environment (for example, the engine user’s `~/.dsh/dsh-go/plugins/` directory), installed from the app's Terminal or copied into phone storage. The PC's `dawnfold` is not visible there. Not tested; no Android device is attached. | `hosts.md` ("Installing a local plugin", "Getting the folder into the on-device environment") |
| iOS | The host table lists only Android and HarmonyOS under on-device engines and does not document native bridge slots for iOS | Not supported or claimed here. No iOS device or macOS/Xcode is attached; treat the panel as unavailable/unverified on iOS until upstream documents and tests it. | `hosts.md` host table; `app/ios/README.md` |
| HarmonyOS on-device engine | Bridge ships bundled with the runtime | On-device install, update and removal of third-party plugins is explicitly **unsupported**; only bundled plugins can be toggled or a desktop host can be used. | `hosts.md` host table; `from-zero.md` step 1 |
| SSH host | Native slots need a compatible `dsh-go-bridge` installed on the remote host, with HTTP routes reachable through the SSH tunnel and the WebSocket route for live streams | The plugin and `dawnfold` must both be installed on the remote host; a path on the local computer is not copied. Not tested here. | `hosts.md` host table |
| Relay host (DSHarness Remote) | `/dsh-go/*` is not passed by the relay, so capsules, strips, panels and web plugins do not work there; only tool cards travel with the log | This plugin has no tool card and no relay fallback; the panel is unavailable on relay hosts. | `hosts.md`; `capabilities.md` ("Native slots appear only on hosts with the dsh-go bridge") |

Upstream also states that existing remote hosts keep their own engine versions
and that DSH 0.3.0-rc.2 hosts require Node `^24.22.3 || >=26.13.1`; the plugin
declares the same `engines.dsh` range as the official example plugins
(`>=0.2.1-rc.2 <0.3.0-0 || >=0.3.0-alpha.1 <0.4.0-0`) but has not been admitted
or run by a real DSH install here.

## Checks

Run from this directory (or from `dawnfold-today/`):

```
cd integrations/dsh-go/dawnfold-today
npm test
```

This runs five `node --test` files with only Node installed. On Windows the real
`execFile` shebang test in `spawn.test.js` is skipped; all other tests use a
scripted `execFile` double. See [`dawnfold-today/README.md`](dawnfold-today/README.md#tests)
for the per-file coverage.

If a full dsh-Go checkout is available, the upstream manifest/view checker can
be pointed at this package:

```
node "$DSHGO_DEV_ROOT/sdk/plugin-kit/bin/check.mjs" integrations/dsh-go/dawnfold-today --load
```

The plugin kit is not published to npm and is not vendored into this
repository, so that command could not be run here.

## Public sources (pinned)

All upstream sources were read on 2026-12-28 from
`ccch1mneyyy/dsh-Go` at commit
[`8d197d8a9f0f77bdcaf953cc5c05e514425a1032`](https://github.com/ccch1mneyyy/dsh-Go/commit/8d197d8a9f0f77bdcaf953cc5c05e514425a1032)
(commit date 2026-12-27T16:50:41Z). The links below pin that commit.

| Source | What it establishes |
| --- | --- |
| [`docs/design/native-plugins-protocol.md`](https://github.com/ccch1mneyyy/dsh-Go/blob/8d197d8a9f0f77bdcaf953cc5c05e514425a1032/docs/design/native-plugins-protocol.md) | Native plugins protocol v1: `dshGo` manifest (`v: 1`, `contributes.panels`, ids, text limits), `ctx.dshGo.panel/strip/on/refresh`, callback arguments, `emit` whole-data pushes, 3 s handler budget, effect/error/issue rules |
| [`docs/plugins/en/README.md`](https://github.com/ccch1mneyyy/dsh-Go/blob/8d197d8a9f0f77bdcaf953cc5c05e514425a1032/docs/plugins/en/README.md) | Plugins stay ordinary DSH npm packages; the app draws a declaration and JSON views and never runs plugin code |
| [`docs/plugins/en/slots.md`](https://github.com/ccch1mneyyy/dsh-Go/blob/8d197d8a9f0f77bdcaf953cc5c05e514425a1032/docs/plugins/en/slots.md) | Manifest fields, `ctx.inject(['dshGo'])` (never `['dshGo?']`), `panel`/`data`/`actions`, cancel functions, placements, panel limits, icons |
| [`docs/plugins/en/components.md`](https://github.com/ccch1mneyyy/dsh-Go/blob/8d197d8a9f0f77bdcaf953cc5c05e514425a1032/docs/plugins/en/components.md) | View v1 components (`stack`, `text`, `list`, `actions`), bindings `{ "$": "data.…" }`, row and action shapes, panel limits (32 KiB, 120 nodes, 8 levels) |
| [`docs/plugins/en/actions.md`](https://github.com/ccch1mneyyy/dsh-Go/blob/8d197d8a9f0f77bdcaf953cc5c05e514425a1032/docs/plugins/en/actions.md) | Effect whitelist (`link` https only ≤ 2048 chars, app confirms), 3 s window, at most 4 effects, deferred results |
| [`docs/plugins/en/hosts.md`](https://github.com/ccch1mneyyy/dsh-Go/blob/8d197d8a9f0f77bdcaf953cc5c05e514425a1032/docs/plugins/en/hosts.md) | Host support table (Android, HarmonyOS, SSH, relay), Node requirements, `dsh plugin --profile web add <abs path>`, directory link vs code reload, on-device environment paths |
| [`docs/plugins/en/capabilities.md`](https://github.com/ccch1mneyyy/dsh-Go/blob/8d197d8a9f0f77bdcaf953cc5c05e514425a1032/docs/plugins/en/capabilities.md) | Capability boundaries; slots appear only on hosts with the bridge; no background wake-up |
| [`docs/plugins/en/stability.md`](https://github.com/ccch1mneyyy/dsh-Go/blob/8d197d8a9f0f77bdcaf953cc5c05e514425a1032/docs/plugins/en/stability.md) | Stable surface (manifest v1, `ctx.dshGo` public methods, views v1), limits, five-violations degradation rule |
| [`docs/plugins/en/versions.md`](https://github.com/ccch1mneyyy/dsh-Go/blob/8d197d8a9f0f77bdcaf953cc5c05e514425a1032/docs/plugins/en/versions.md) | Protocol v1 additive evolution, view v1/v2, `engines.dsh` ranges and DSH baselines |
| [`docs/plugins/en/from-zero.md`](https://github.com/ccch1mneyyy/dsh-Go/blob/8d197d8a9f0f77bdcaf953cc5c05e514425a1032/docs/plugins/en/from-zero.md) | Package/bundle layout (`dsh.bundle.patch`, `cordis.patch.yml`), `engines.dsh`, `apply(ctx)`, `node --test`, checker usage, HarmonyOS install limitation |
| [`sdk/plugin-kit/README.md`](https://github.com/ccch1mneyyy/dsh-Go/blob/8d197d8a9f0f77bdcaf953cc5c05e514425a1032/sdk/plugin-kit/README.md) | SDK is not published to npm; zero runtime dependencies; Node 22.19+ for the kit and the real host Node range; `check`, `createTestHost()` |
| [`examples/plugins/dsh-go-example-usage/package.json`](https://github.com/ccch1mneyyy/dsh-Go/blob/8d197d8a9f0f77bdcaf953cc5c05e514425a1032/examples/plugins/dsh-go-example-usage/package.json), [`cordis.patch.yml`](https://github.com/ccch1mneyyy/dsh-Go/blob/8d197d8a9f0f77bdcaf953cc5c05e514425a1032/examples/plugins/dsh-go-example-usage/cordis.patch.yml), [`lib/index.js`](https://github.com/ccch1mneyyy/dsh-Go/blob/8d197d8a9f0f77bdcaf953cc5c05e514425a1032/examples/plugins/dsh-go-example-usage/lib/index.js), [`lib/view.js`](https://github.com/ccch1mneyyy/dsh-Go/blob/8d197d8a9f0f77bdcaf953cc5c05e514425a1032/examples/plugins/dsh-go-example-usage/lib/view.js) | Closest upstream example: a strip + panel plugin, package metadata, `ctx.inject(['dshGo'])`, data-bound `list` rows, cancel-returning data function, `ctx.effect` cleanup |
| [`app/ios/README.md`](https://github.com/ccch1mneyyy/dsh-Go/blob/8d197d8a9f0f77bdcaf953cc5c05e514425a1032/app/ios/README.md), [`README.md`](https://github.com/ccch1mneyyy/dsh-Go/blob/8d197d8a9f0f77bdcaf953cc5c05e514425a1032/README.md) | iOS platform notes (no native bridge slot claim), supported platforms and install channels |
| [`runtime/bridge/dsh-go-bridge/`](https://github.com/ccch1mneyyy/dsh-Go/tree/8d197d8a9f0f77bdcaf953cc5c05e514425a1032/runtime/bridge/dsh-go-bridge) | Existence and location of the host-side bridge the protocol document names |

## Verification boundary

The tests use a local double of the documented `ctx.dshGo` interfaces. The
installed Windows CLI can supply the panel through `execFile`. Rendering in
the DSH Go app, permission handling and device connectivity still require
a live host and phone. Do not expose the local reading server to the network.
