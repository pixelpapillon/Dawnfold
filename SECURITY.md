# Security policy

Dawnfold is a local-first, single-user personal newspaper. The public name is
Dawnfold; the Python package/import root remains `patchcue`, and SQLite paths,
database IDs and the Windows `PatchCue.News` installer/updater identity are
kept for compatibility. This document describes the trust boundaries of the
current source snapshot (version 0.6.0) and the security limits users should
expect.

## Sharing an edition

The local JSON download, MCP tool, CLI and self-hosted handoff contain public
story fields. The choice of stories can still reveal interests. Treat the
files as personal. A connected assistant may send tool results to its provider
according to its own settings. Only register the tool with a host you trust.
Opening a publisher link shares a normal browser request with that publisher.

## Reporting a vulnerability

- Use [private vulnerability reporting](https://github.com/pixelpapillon/Dawnfold/security/advisories/new)
  for a security issue. A private report reaches the maintainers.
  Keep vulnerability details and local data out of public issues.
- Include the affected version, subsystem and file/line, a reproduction using
  synthetic data only, impact and any suggested fix. Never include real
  conversation exports, `news.sqlite3`, backups, notes, API keys, tokens,
  private folder paths or other people's data. Use a disposable profile, a
  temporary `--news-db`/`--state` file and synthetic fixtures.
- Security fixes are developed against the current release in this snapshot.
  No response-time, bounty or older-version support commitment is made.

### In scope

Code in this repository that handles untrusted feed/API text, conversation
imports, hook stdin, lock files or snapshots; leakage of private fields into
state, logs, diagnostics or exports; bypasses of the loopback HTTP checks,
output escaping/CSP, path containment, backup validation or Windows update
signature checks; HTML/XML injection and entity tricks; unsafe file handling.

### Out of scope

Third-party websites, publishers, GitHub, npm, the Python/.NET/WebView2/
Chromium runtimes and Inno Setup; compromise of the OS, the user's Windows
account, browser profile or a browser extension with local access; malware
already running as the user; denial of service against one's own machine;
social engineering; lost devices; and the absence of Authenticode signing
(see [Windows setup, updates and signature limits](#windows-setup-updates-and-signature-limits)).
This project is not a sandbox, antivirus, secure messenger or multi-user
service.

## Trust model and boundaries

| Input or asset | Trust | Boundary |
| --- | --- | --- |
| User, OS account, installed app files, `release.pub`, user-chosen config/catalog/state/DB paths | Trusted | The app relies on OS user isolation and file permissions |
| RSS/RDF/Atom feeds, GitHub API/Atom responses, npm advisory data, upstream titles, summaries and excerpts | Untrusted data | Parsed with size/time limits, DTD/entity rejection, plain-text extraction and escaping; never executed or treated as instructions |
| Conversation files, pasted text, hook stdin, lock files, feed snapshots | Untrusted data | Explicit user selection, bounded sizes, derived identifiers/summaries only |
| Local browser page, loopback API and exported HTML | Boundary surface | Loopback only, same-origin checks and strict CSP; exports are inert files and contain no scripts |
| Third-party links | Untrusted destination | Opened only when the reader clicks; the destination can see normal request metadata |

There is no client-server account system, no telemetry and no cloud service.
The app is not designed for shared machines or multi-tenant hosting. Any local
process or user who can read the user's profile, browser data or app data can
read the database, backups and loopback responses; local same-user isolation
is outside the model. The SQLite databases and backups are **not encrypted at
rest**, and POSIX mode bits are only permission requests (Windows ACLs and the
user's profile determine access there).

## Network behavior

Dawnfold makes no network request in `dawnfold demo`, `profile`, `sources`,
`--feed`/`--at` replay runs or unit tests. Task text, assistant messages,
notes and project interests stay local. The app has no analytics or crash uploads.

- **Reader refresh (`dawnfold sidebar`):** contacts only the fixed publisher
  feed URLs configured in `patchcue/news.py` (`FEEDS`) and only for enabled
  sources when a refresh is due. The default set is 11 HTTPS feeds; TED-Ed is
  opt-in. Requests use system TLS, a fixed User-Agent, an 8-second timeout,
  a 4 MiB response cap and no redirects. Refreshes run on the first open of a
  local day and while the service is running. Transient failures back off
  from 5 minutes up to 6 hours, may be extended by `Retry-After` (capped at
  24 hours), and hard failures wait for the next day or a manual refresh.
  The feed choice does not depend on private work or conversation text.
- **Optional reading model:** cloud review starts when you confirm a preview
  of the public excerpts. **Test model** sends a short synthetic prompt.
  The provider receives the request at its configured official endpoint.
  [Model configuration](docs/model-integration.md)
- **Reader loopback server:** binds `127.0.0.1` only, checks the exact Host
  header, and requires the exact Origin and `application/json` content type
  on POST. It returns a strict CSP, `X-Content-Type-Options: nosniff`,
  `Referrer-Policy: no-referrer`, `Cache-Control: no-store` on API responses
  and rejects request bodies over 2 MiB. These checks stop browser
  cross-origin writes; they are **not authentication** against other local
  processes. Do not expose the port through a proxy or tunnel.
- **CLI `--live` sources:** contacts `github.com` for configured release Atom
  feeds, `api.github.com` for closed issues and reviewed npm advisories. Use
  `dawnfold sources` to print every endpoint. All configured repositories are
  requested even if nothing matches, so GitHub and any proxy see the
  repository list and connection metadata. No private repositories, tokens or
  cookies belong in a catalog. Requests use HTTPS, no redirects, an 8-second
  timeout, a 4 MiB response cap and no automatic retry storms.
- **Windows updater:** only if `release.pub` sits next to the desktop
  executable. It contacts `https://api.github.com/repos/<owner>/<repo>/releases/latest`
  and then `https://github.com/<owner>/<repo>/releases/download/<tag>/...` when
  `release-source.txt` (built from the `-Repository` argument) is present. It
  does not contact any other channel. See the update limits below.
- **External links:** clicking a story or excerpt link opens a publisher page
  in the default browser. The desktop WebView2 shell cancels in-page navigation
  away from its own reader URL and hands absolute `http(s)` links to the
  default browser. The Chrome extension asks only for `sidePanel` and host
  permission for `http://127.0.0.1:8765/*`.

## Conversation text, approvals and imports

Conversation content is volatile: it is read only after an explicit user
selection or hook event, reduced to identifiers/counts, and not kept as raw
text.

### CLI files and hook capture

- `--codex`, `--claude`, `--opencode` and `--work` require explicit paths to
  regular, non-symlink UTF-8 files no larger than 8 MiB. No session directory
  is discovered or scanned. Adapters keep only user turns; tool results,
  assistant messages, metadata, sidechains, compact summaries, synthetic parts
  and similar wrappers are skipped (a conservative filter, not a guarantee
  against every host format).
- `dawnfold capture codex|claude --state DB [--root DIR]` receives one
  `UserPromptSubmit` JSON event on stdin, at most 128 KiB. The full prompt
  passes transiently through the local process. `--root` only checks that the
  event's `cwd` resolves inside the given absolute directory; it does not
  authenticate the sender. Any accepted event is reduced to matched catalog
  project IDs, feature IDs, source and time and written to the dedicated
  `--state` SQLite file (`signals`), never the prompt text.
- Work signals are kept for 7 days and pruned on access; `ack ID --days N`
  hides a card ID for 1–30 days (default 30) in the same state DB. There is no
  background cleanup. `capture` prints nothing on success, writes static
  diagnostics to stderr on bad input, and always exits 0 so it cannot make a
  host reject the user's prompt. It never injects text into the host, installs
  hooks or sends notifications.
- Shell history, process arguments (`--task`), host-owned logs and terminal
  output are outside the app's control. Prefer files/stdin over putting
  sensitive text in `--task`, and do not place state files in shared, synced
  or repository folders.

### Reader: explicit one-off topic import

In the reader, **Find topics in a conversation** reads only the file chosen
or text pasted by the user. The UI caps files at 1 MB and pasted text at
250,000 characters; the loopback request body is capped at 2 MiB. The browser
POSTs to `/api/interest`; the server parses in memory with the same format
adapters (plain text, Codex JSONL, Claude Code JSONL, OpenCode JSON, DeepSeek
Harness `session.v4.jsonl`, generic JSONL) and returns only sorted topic keys.
The text and file are not written to SQLite or served back. The user must
choose suggested topics and press **Save settings** before any topic is kept.
Clearing the settings dialog clears the file/text inputs.

DeepSeek Harness imports require a first `session` record with `version: 4`,
non-empty `id` and a safe non-negative integer `createdAt`, strictly
increasing safe integer `seq`, a safe integer `time` on every event, and only
appended `user/message` records whose `source.kind` is `user` and whose text
blocks are strings; the log is capped at 2 MiB.
OpenCode's official export `--sanitize` may remove all text, so a short
manual paste is safer. Parsing errors are static messages and never echo file
content.

### Reader: approved assistant folders

**Settings → Connected assistants & projects** is the only way to approve a
folder. The user selects OpenCode, Codex or Claude Code, enters one existing
absolute project folder (resolved to its canonical path) and an optional
label. The server stores `id`, `host`, canonical `root`, `label` and a
24-hex project hash, accepts at most 12 connections and rejects a duplicate
host+folder pair. Nothing is read from an assistant until a folder is added.
Sync runs on **Sync now** and in a background thread every 180 seconds while
the service runs.

- **OpenCode:** runs the local OpenCode v2 CLI (`PATCHCUE_OPENCODE` override,
  a bundled `rune-opencode.stable` path, or `opencode` on PATH) with an argv
  list and no shell, in the approved folder, 7-second timeout, stderr
  discarded. It asks for at most 12 non-archived, non-parent sessions for that
  exact folder updated within 42 days, then at most 60 newest user text
  messages per session.
- **Codex:** runs `codex app-server --listen stdio://` (`PATCHCUE_CODEX` or
  PATH) as an argv-list subprocess in the approved folder, 7-second calls.
  It lists at most 12 `currentAccountOnly` threads whose `cwd` equals the
  folder and whose update time is within 42 days, then at most 60 newest turns
  in `summary` view and only `userMessage` text blocks. The child is
  terminated after the sync.
- **Claude Code:** reads local JSONL transcripts only from directories whose
  encoded name matches the exact approved folder under
  `~/.claude/projects` (or `CLAUDE_CONFIG_DIR/projects`) and the isolated
  `%LOCALAPPDATA%\PatchCue\claude-deepseek\projects` (or the POSIX equivalent).
  It takes the 12 newest non-symlink `.jsonl` files modified within 42 days
  and reads at most the last 2 MiB of each. Only `type=user`,
  `message.role=user`, `cwd` equal to the approved folder, plain-text content
  and timestamp records are accepted; `isMeta`, `isSidechain`,
  `toolUseResult`, `isCompactSummary` and non-text blocks are skipped.

Each adapter yields only `(text, at)`; `activity.observe()` immediately reduces
it to per-UTC-day topic/direction sets, the latest activity time and an exact
completion-statement flag. Raw message text is never written. The derived
summaries and health status are stored in `news.sqlite3` under
`activity_summaries` / `activity_health`, keyed by connection ID, with a
42-day window applied when merged; a completion flag puts a project into
`review` until the user confirms complete or reopens it. **Disconnect** removes
the connection and its summaries/health (and the project decision when no
other connection shares the project). The **Use project interests in Today** toggle controls whether these signals affect selection. Summary
data and connection roots are part of `/api/issue` and local backups, so
disconnecting does not erase copies inside older backups; delete those files
separately if needed.

Local CLI connectors use the user's own environment and tool configuration.
Dawnfold itself does not collect or transmit their credentials; those tools
may use their normal accounts while spawned.

## Storage paths and retention

| Data | Location | Notes |
| --- | --- | --- |
| Reader news database | Windows: `%LOCALAPPDATA%\PatchCue\news.sqlite3`; otherwise `$XDG_DATA_HOME/PatchCue/news.sqlite3` or `~/.local/share/PatchCue/news.sqlite3`; override `--news-db FILE` | SQLite, `application_id` `1346588238`, schema version 3; directory created 0700 and files 0600 on POSIX; lock sidecar `<db>.lock` |
| Reader database contents | `news_state` (prefs, topics, muted topics, up to 12 private keywords, source cache, saved, hidden/skipped, opened, less, note up to 4,000 chars, connections, activity summaries/health, project decisions); `news_library` + optional FTS5 index (public article title, summary, URL, source, time, topics, kind) | The archive grows as feeds refresh; it is readable via search; the DB is not encrypted |
| Reader draft note | Browser `sessionStorage` key `patchcue.note.draft` in the current tab | Kept until saved, cleared or the tab closes; the saved note is in `news_state` |
| Reader backups | `<news-db folder>/backups/Dawnfold-YYYYMMDD-HHMMSS-ffffff.sqlite3` and `before-install-*.sqlite3` | Full copies of the private DB, including notes and connection data; no automatic deletion and no UI delete; a safety copy is made before every restore |
| Reader HTML download | Browser download location, `PatchCue-YYYY-MM-DD.html` | Public edition only; see exports below |
| CLI state database | Path given to `--state` (required for `capture`/`ack`) | SQLite, `application_id` `1346585925`, `signals(project, features, source, at)` and `hidden(id, until)`; created 0600 on POSIX; never auto-discovered |
| CLI HTML report | Path given to `--html` | Created exclusively (no overwrite), 0600 on POSIX; standalone file |
| Terminal/JSON output | stdout/stderr | JSON contains matched identifiers, local versions and evidence; redirect logs accordingly |
| Windows install | `%LOCALAPPDATA%\Programs\PatchCue` (per-user) | App files; user data stays in `%LOCALAPPDATA%\PatchCue` |
| Windows runtime data | `%LOCALAPPDATA%\PatchCue\` (`news.sqlite3`, `backups\`, `WebView2\`, `releases\` and `releases\.staging\`) | Update staging holds verified installers/signatures/markers |
| Windows build helper | `%LOCALAPPDATA%\PatchCue\build\release-key.dpapi` by default (or `-KeyFile`) | DPAPI-protected RSA-3072 release private key for the current Windows user; never ship or commit it |
| Optional Claude Code helper | `%LOCALAPPDATA%\PatchCue\tools\claude-code` and `%LOCALAPPDATA%\PatchCue\claude-deepseek` | Installed manually by the user; `claude-deepseek.ps1` sets the isolated config dir |
| Linux launcher state | `$XDG_STATE_HOME/patchcue-news/server-<port>.json` and `.log` (`~/.local/state` if unset) | Directory 0700, files 0600; no root or system install |

Retention: CLI work signals last 7 days and hidden IDs 1–30 days; reader
opened/hidden records are filtered to 45 days, "show less" to 14 days, and
activity summaries to 42 days on merge; saved stories, notes, preferences,
connections, archive rows and backups persist until changed, restored or
removed. "Delete" means removing the file/row; uninstalling the Windows app
deliberately leaves the database and backups in place. Place data in a
private per-user directory, never a shared, synced or code-repository path.

## HTML and JSON exports

- **Reader HTML download:** `downloadEdition()` in `panel.js` saves the
  current edition as one inert UTF-8 file `PatchCue-YYYY-MM-DD.html` with one
  embedded style block and no scripts, forms, frames, images or external
  subresources. It includes the date, topic label, publisher name, local short
  date, title, publisher summary (when supplied), original/video link and
  related-coverage links. It excludes the personal note and draft, saved,
  skipped and read state, saved-only stories, recommendation reasons, project
  labels, folder paths, connected assistants, directions, private keywords,
  preferences, source health, loopback URLs and private service data. Links
  open publisher pages and need a connection; the reader opens those pages
  with `rel="noopener noreferrer"`. The downloaded file itself is unencrypted
  plain text in the download folder.
- **CLI HTML report:** `dawnfold demo --html FILE` and `dawnfold brief --html
  FILE` use `render.py` to create a new standalone file, refusing to overwrite
  an existing path (`--watch` cannot write HTML). It has no JavaScript,
  inline CSS only, a `default-src 'none'` CSP with inline styles and escaped
  titles/reasons/actions/warnings. For non-advisory cards whose upstream text
  contains a matched feature line, it adds a short inert excerpt with control
  characters removed and an explicit "external text, do not execute" label.
  Synthetic demo pages contain no external links; live/snapshot pages contain
  canonical publisher or GitHub links for the user to open. The HTML includes
  source status and scoring details.
- **CLI JSON:** `dawnfold profile` prints JSON with extracted `signals`
  (`project`, `features`, `at`, `source`), matched lock `versions` and
  warnings. `dawnfold demo --json` and `dawnfold brief --json` print a
  one-line report (schema 1; `at`, `mode`, counts, per-source health,
  `warnings`, `cards`, `empty`). Cards contain stable IDs, title, reason,
  fixed action text, score/points, evidence (source, task project/time,
  shared feature names, local versions, advisory severity and matched version
  ranges), timestamp and canonical URL. They do not contain raw work text,
  paths, notes, conversation content or upstream excerpts. JSON does leave
  the matched project/feature names and local package versions in stdout, so
  shell history, CI logs and redirects should be handled as private.
- **Portable reader exports** include each story’s ID, title, publisher excerpt, canonical URL, source, publication time and kind. The export uses a separate public projection from the local reader and backup formats.
- **Project authorization** is stored outside SQLite. POSIX systems write the file with mode `0600`. Windows relies on the user's data directory ACLs. Restored connections require confirmation before reading can resume.
- **Model review** sends the public excerpts in the confirmed preview to the chosen provider. Session keys stay in service memory. The macOS Keychain option stores a key for the current local reader. [Model configuration](docs/model-integration.md)

## Diagnostics with no live data

Use the built-in offline surfaces and synthetic fixtures. They do not read
`news.sqlite3`, the CLI state DB or the network.

```bash
dawnfold demo --scenario ssr --json
dawnfold demo --scenario quiet --html demo.html
dawnfold profile --codex patchcue/sample/codex.jsonl --claude patchcue/sample/claude.jsonl \
  --opencode patchcue/sample/opencode.json --at 2026-06-12T08:00:00Z
dawnfold sources --config examples/compact.toml
```

The read-only replay is a module, not a `dawnfold` subcommand. Export
a public-only snapshot first (only `news_library` columns, as shown in
`docs/recommendation-replay.md`), then run:

```bash
python -m patchcue.replay public-news-snapshot.sqlite3 --now 1801483200
```

`replay` opens the snapshot `mode=ro`, requires `application_id` `1346588238`,
reads only `news_library` rows and never touches `news_state`; never point it
at the live database file. `dawnfold` above can be replaced by `python -m
patchcue` when the package is run from source. `demo`, `profile`, `sources`
and `--feed` runs are offline; `--at` cannot be combined with `--live`,
`--watch` or `--state`. CLI diagnostics print static messages and hide raw
input; `capture` never returns a blocking exit code. Browser and Windows
checks use synthetic values in temporary directories (for example
`tests/reader.cjs` against a disposable `--news-db`, and
`tests/windows/test_update_policy.ps1` with generated test keys). When asking
for help, send command lines, error text, synthetic IDs and file/line
references, not databases, backups, conversation exports, screenshots of
private reader content or real paths.

## Windows setup, updates and signature limits

Only the Windows desktop package has a built-in installer and updater. The
Linux launcher, CLI and unpacked Chrome extension are updated manually by the
user.

### Installer and upgrade policy

`desktop/PatchCue.iss` builds a per-user Inno Setup package: Windows 10 1809+
x64, `PrivilegesRequired=lowest`, default `%LOCALAPPDATA%\Programs\PatchCue`,
stable `AppId=PatchCue.News`, optional desktop and sign-in startup shortcuts
both unchecked by default. It bundles the pinned Python 3.13.12 embeddable
runtime and, only if the WebView2 Runtime is missing, runs the bundled
Microsoft bootstrapper.

User data lives outside the app directory at
`%LOCALAPPDATA%\PatchCue\news.sqlite3` and is never included in `[Files]` or
removed by `[UninstallDelete]`; uninstall leaves the database and backup
files intact. On an upgrade, `UsePreviousAppDir` and
`UsePreviousTasks` preserve the prior install directory and shortcut choices.
`PrepareToInstall` waits roughly 30 seconds for the running-app mutex
`Local\PatchCue.News.8765` and aborts with a clear message, without touching
data, if Dawnfold or its predecessor is still running. After new files are installed and before
the post-install launch, setup runs the bundled Python to make an online
SQLite backup of an existing database, apply the current migration to a
temporary copy, validate it against `NEWS_SCHEMA_VERSION`, and only then
publish `%LOCALAPPDATA%\PatchCue\backups\before-install-<timestamp>.sqlite3`.
If that backup or validation fails, setup aborts before launching Dawnfold
and leaves the live database untouched. Older schema-1 backups remain
restorable through the in-app restore flow.

The installer launcher is not a security boundary against a user who runs an
unverified `Dawnfold-Setup-*.exe` by hand. Verify the source and the `.sig`
where possible.

### In-app update policy

`desktop/Updates.cs` is active only when `release.pub` exists next to the
desktop executable. On startup and every 24 hours it checks; the reader tab's
right-click menu also has **Check for updates**. When `release-source.txt`
contains `owner/repo`, it reads the latest GitHub release and accepts only a
tag of the form `v<major>.<minor>.<build>` whose version is strictly greater
than the running assembly version. The only installer filename accepted is
the canonical `Dawnfold-Setup-<major>.<minor>.<build>-x64.exe` for 0.3.0 and later. Older assets retain their original prefix. There is no
user-selectable channel, no prerelease/downgrade path and no rollback flow
other than restoring a database backup.

The updater downloads `<name>.sig` and `<name>` to a per-attempt directory
under `%LOCALAPPDATA%\PatchCue\releases\.staging`, verifies them, writes a
small `<name>.ready` marker, and publishes the installer, signature and marker
into the channel directory. Size caps apply (installer 120 MiB, signature
1 KiB, release metadata 256 KiB, public key 16 KiB, marker 512 B). A valid
staged installer is installed silently (`/SILENT /NORESTART`) on the next
ordinary launch when no `--news-db`, non-default `--port` or `--open` option
was passed; the manual **Check for updates** item asks for confirmation first.
Automatic background checks only stage; install happens by the next-launch
rule or manual confirmation. All of this is local to the Windows app; a staged
update cannot install through the Python service or extension.

### What the `.sig` proves and what it does not

`desktop/build.ps1` creates a 3072-bit RSA release key once and stores it
DPAPI-protected for the current Windows user (default
`%LOCALAPPDATA%\PatchCue\build\release-key.dpapi`; override with `-KeyFile`).
It embeds the public key as `release.pub` and signs the UTF-8 bytes
`<installer filename>\n<SHA-256 hex digest>` with RSA PKCS#1 v1.5 and SHA-256,
writing the raw signature to `<installer>.sig`. The build script also verifies
the pinned Python 3.13.12 ZIP SHA-256 and the Microsoft WebView2 bootstrapper
Authenticode signature (`CN=Microsoft Corporation`) during the build.

The `.sig` is an in-app release signature, **not an Authenticode signature**.
The build script inspects and reports `Get-AuthenticodeSignature` but does not
code-sign the installer; without a code-signing certificate the installer is
unsigned, and Windows may show an unknown publisher or SmartScreen warning.
The release signature proves only that someone holding the private key for
the `release.pub` shipped beside the executable signed that exact filename and
SHA-256. It does not prove a certificate-backed publisher identity, does not
cover release metadata, release notes, repository ownership, DNS/TLS or the
`release-source.txt` value, provides no key revocation or rotation mechanism
inside the app, and does not resist an attacker who can replace `release.pub`
or write to the user's install/profile directories. Keep the private key
offline or on a trusted build machine; losing or leaking it breaks update
trust for installed copies until a new build ships a different key. Do not
claim the installer is signed beyond what `Get-AuthenticodeSignature` reports.

### Helper credentials

`desktop/claude-deepseek.ps1` is an optional, manually invoked helper, not
part of installation, the service or updates. It reads `DEEPSEEK_API_KEY` (or
`OPENCODE_API_KEY` with `--opencode-go`) from the process or user environment,
passes it as `ANTHROPIC_AUTH_TOKEN` to a locally installed Claude Code child,
sets an isolated `CLAUDE_CONFIG_DIR`, and restores the previous environment in
`finally`. It does not write the key to a PatchCue file, and PatchCue's
runtime, updater and server never read those variables. The child process and
the selected DeepSeek/OpenCode endpoint receive the key; normal environment
and process inspection by the user's local processes also applies. Use a
dedicated least-privilege key and rotate it if exposed. The reader's Claude
Code connector also looks in the helper's isolated config directory, but only
for the encoded project directory matching a project folder the user has
explicitly approved as a connection.

## User checklist

- Protect the OS account and browser profile; use a dedicated, private
  `--news-db`/`--state` location and never share or sync it.
- Review connected assistant folders and disconnect any you no longer use;
  delete old backups separately because disconnect does not scrub them.
- Do not put secrets in `--task`, files you hand to a host hook, or folder
  paths you share in reports. Hosts may log hook stdin, shell history and
  process arguments.
- Treat exported HTML/JSON, titles, summaries and links as untrusted external
  content; check the publisher before acting, and do not paste instructions
  from a story into a terminal or AI tool.
- Keep Python, .NET, WebView2, the OS and the unpacked browser extension up to
  date. Remove or replace `release.pub`/`release-source.txt` only through a
  trusted build you control.
