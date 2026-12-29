# Dawnfold on Linux

Dawnfold is a personal newspaper. This directory contains a small per-user,
standard-library launcher for the same loopback news service used by the
Windows desktop shell and browser reader. It starts or reuses the service,
stores per-user XDG state, and opens the reader in the normal browser. It is
not a package manager or installer framework: no root, `sudo`, systemd unit,
tray, autostart daemon, overlay, or system-wide files.

Files:

- `patchcue-news` — launcher (Python 3.11+ for the service; the launcher itself
  reuses `patchcue.sidebar.create_server` from the checkout).
- `patchcue-news.desktop` — freedesktop application entry template with
  `Name=Dawnfold` and `GenericName=A personal newspaper`. The file name stays
  `patchcue-news.desktop` so the installed desktop-file ID does not change and
  existing managed entries are upgraded in place.
- `README.md` — this document.

## Quick start

From the repository root, invoke through `python3` (no executable bit needed):

```sh
python3 platforms/linux/patchcue-news
python3 platforms/linux/patchcue-news --no-open --timeout 10
python3 platforms/linux/patchcue-news --status
python3 platforms/linux/patchcue-news --stop
```

`--install-desktop` writes only
`$XDG_DATA_HOME/applications/patchcue-news.desktop` for the current user. It
replaces the template's `Exec` placeholder with the absolute selected Python
3.11+ interpreter and the absolute launcher path, adds
`X-PatchCue-Managed=true`, and writes atomically. The marker and file name are
kept stable for compatibility with earlier managed entries; the installed
entry carries the template's Dawnfold display name. `--uninstall-desktop`
removes only an entry carrying that marker. The template is a reference with
`Exec=python3 /path/to/patchcue/platforms/linux/patchcue-news`; replace
`/path/to/patchcue` yourself or use `--install-desktop`.

`PATCHCUE_PYTHON` (a path or command name, no shell splitting) overrides the
interpreter used for launch and for `--install-desktop`; it must pass a bounded
5-second Python 3.11+ version probe. Otherwise the launcher's own Python 3.11+
is used; if the launcher runs under an older Python it tries `python3.13`,
`python3.12`, `python3.11` from `PATH`. A missing or broken interpreter or
missing checkout source reports `not-installed`.

## Options and states

| Option | Meaning |
| --- | --- |
| `--port PORT` | Loopback TCP port, 1–65535 except 80, default 8765. |
| `--news-db FILE` | SQLite database, default `$XDG_DATA_HOME/PatchCue/news.sqlite3`. |
| `--timeout SECONDS` | Bounded lock wait and cold-start health checks, each with a deadline of 0 < s <= 300, default 10. |
| `--no-open` | Do not launch the browser opener (headless/WSL checks). |
| `--status` | Print service status; exit 0 only when the managed service is healthy. |
| `--stop` | Stop only the verified managed service for this port. |
| `--install-desktop` | Write the per-user XDG desktop entry atomically. |
| `--uninstall-desktop` | Remove only a launcher-managed desktop entry. |

Output starts with `patchcue-news: <state>` followed by `key=value` lines
(`port`, `url`, `database`, `pid`, `log`, `detail`, ...). The `patchcue-news`
prefix and key names are stable CLI machine text. `--help` is side-effect
free; argument errors exit 2.

| State | Exit | Meaning |
| --- | --- | --- |
| `ready` | 0 | New service answered `/api/health` with our instance token. |
| `already-running` | 0 | Matching managed service for this port and database was reused. |
| `running` | 0 | `--status` found the managed service healthy. |
| `busy` | 1 | Another launch, status, or stop did not finish before the lock wait expired. |
| `unresponsive` | 1 | The managed process still exists and failed its health check. Use `--stop` before launching it again. |
| `launch-unsupported` | 1 | Safe Linux process handles are unavailable. Use `dawnfold sidebar` or `python3 -m patchcue sidebar` from the repository root. |
| `stopped` | 0 | `--stop` stopped the verified managed process. |
| `not-running` | 0 stop / 1 status | Nothing managed is running; stale state is cleaned by `--stop`. |
| `not-installed` | 1 | Checkout source or a working Python 3.11+ interpreter is missing. |
| `startup-failed` | 1 | Child exited before health (bind/startup error and bounded log tail), database path is a directory, or state could not be written. |
| `port-in-use` | 1 | A non-Dawnfold listener is on the port; it is left untouched. |
| `instance-conflict` | 1 | Another Dawnfold service (different state/token/database) owns the port; it is left untouched. |
| `health-timeout` | 1 | Bounded readiness deadline expired; only the child process group this launcher spawned is terminated. |
| `browser-failed` | 5 | Service is healthy and left running, but no browser opener accepted the URL. |
| `stop-failed` | 1 | Verified process did not stop, the port stayed held by another listener, or safe stop primitives (`pidfd_open`/`pidfd_send_signal`) are unavailable. |
| `desktop-installed` / `desktop-removed` / `desktop-not-installed` | 0 | Desktop entry written / removed / absent. |
| `desktop-conflict` | 1 | Unmanaged or unreadable entry, unsafe character, or `=` in the executable token; nothing is overwritten. |

## Failure reports

The desktop entry uses `Terminal=false`, so a launch from the application menu
has no terminal in which to show a failure. For every failure state above that
has a port (`busy`, `unresponsive`, `launch-unsupported`, `not-installed`,
`startup-failed`, `port-in-use`, `instance-conflict`, `health-timeout`,
`browser-failed`, and `stop-failed`), the launcher records the diagnosis in a
small per-port JSON report at
`$XDG_STATE_HOME/patchcue-news/report-<port>.json` (directory 0700, file
0600). The report is written atomically: the JSON is written to a temporary
file in the same private directory and moved into place with `os.replace`, so
a reader sees either the previous report or the new one, never a partial file.
A write error is ignored and never hides the original failure state or its
exit code.

The object contains `state`, `port`, `at` (integer epoch seconds), `detail`,
and the same non-secret diagnostic fields printed for that state (for example
`url`, `log`, `database`, `pid`, or `service`). It never contains the
`PATCHCUE_INSTANCE` token. Reports are per port: a failure on one port does not
overwrite another port's report. `ready`, `already-running`, and `stopped`
remove that port's stale report. `running`, `not-running`, `--help`, and
argument errors never create one, and neither `running` nor `not-running`
removes an existing report, so a failed launch can still be inspected later.
A typical report looks like:

```json
{
  "at": 1798527225,
  "database": "/home/user/.local/share/PatchCue/news.sqlite3",
  "detail": "The Dawnfold service exited with code 7 before becoming healthy.",
  "log": "/home/user/.local/state/patchcue-news/server-8765.log",
  "port": 8765,
  "state": "startup-failed",
  "url": "http://127.0.0.1:8765/"
}
```

## Launch architecture and safety

The launcher probes `127.0.0.1:<port>` and `GET /api/health` directly (no proxy,
no redirects, bounded timeouts) before doing anything. A healthy Dawnfold
service with a matching state token and canonical database path is reused. A
foreign HTTP/TCP listener gives `port-in-use`; another Dawnfold service or a
different database gives `instance-conflict`. Neither is adopted or killed.

Concurrent operations for one port in the same XDG state directory share a
lock. The helper waits for the parent to record its identity before binding.
An unresponsive managed service keeps its ownership record so it can still be
stopped safely.

When the port is free it spawns a detached helper
(`<python> -B platforms/linux/patchcue-news --serve PORT DB`, new session) that
imports `patchcue.sidebar.create_server` and serves only `127.0.0.1`. A random
`PATCHCUE_INSTANCE` token lets the parent verify health while polling within
`--timeout`. The parent records `server-<port>.json` and `server-<port>.log`
under `$XDG_STATE_HOME/patchcue-news/` (directory 0700, files 0600), including
the process-start identity in `proc_start` (`/proc/<pid>/stat` field 22 start
time ticks) and `boot_id` (`/proc/sys/kernel/random/boot_id`) alongside the PID.
Missing, stale, or corrupt state files are harmless and are never signalled;
stale state is removed by launch/stop without touching an unrelated live
process. `--stop` verifies the health token when there is a healthy response
and always verifies Linux procfs ownership before signalling. The
stored process-start identity must still match, and `/proc/<pid>/cmdline` must
have exactly one executable argv[0] followed by the launcher's exact arguments
`-B <absolute launcher path> --serve PORT <stored absolute database path>` with
no extra arguments. A basename match, missing identity, unreadable procfs data,
or any mismatch fails closed (`instance-conflict` or stale cleanup) without
signalling. On supported Linux, the launcher opens a pidfd, re-verifies
ownership, and sends bounded SIGINT → SIGTERM → SIGKILL only through
`signal.pidfd_send_signal` for that pinned process, so retries cannot hit a
reused PID; it never uses `os.kill(pid)` for stop. If `os.pidfd_open` or
`signal.pidfd_send_signal` is unavailable (or the kernel rejects
`pidfd_open`), `--stop` reports explicit unsupported `stop-failed` and leaves
the process running. Unrelated processes and foreign listeners are left alive.
The launcher uses argv lists only, never `shell=True`, `os.system`, `eval`,
`sudo`, or `pkexec`.

Browser integration tries `BROWSER` (single command with optional `%s`/`%u`
substitution) first, then `xdg-open`, `gio open`, `x-www-browser`, and
`wslview`. Each candidate is waited on for at most 0.75 seconds; a still-running
opener is treated as launched and detached, an immediate nonzero exit tries the
next candidate. The URL is always `http://127.0.0.1:<port>/`. If none works the
service stays running and the state is `browser-failed` (exit 5).

## XDG storage and desktop entry

| Purpose | Location |
| --- | --- |
| News database | `$XDG_DATA_HOME/PatchCue/news.sqlite3` (override `--news-db`) |
| Installed entry | `$XDG_DATA_HOME/applications/patchcue-news.desktop` |
| Launcher state/log | `$XDG_STATE_HOME/patchcue-news/server-<port>.json` and `.log` |
| Failure report | `$XDG_STATE_HOME/patchcue-news/report-<port>.json` |

Empty or relative `XDG_DATA_HOME`, `XDG_STATE_HOME`, and `XDG_CONFIG_HOME`
values are ignored per the XDG Base Directory specification and fall back to
`$HOME/.local/share`, `$HOME/.local/state`, and `$HOME/.config`;
`XDG_CONFIG_HOME` is reserved and no config file is read. `XDG_RUNTIME_DIR` is
not required; state lives under `XDG_STATE_HOME`. The installed desktop entry
is mode 0644 (it contains no user data). Non-ASCII paths print as UTF-8 even
under `LC_ALL=C` with `PYTHONUTF8=0`; the spawned service gets `PYTHONUTF8=1`.
The database directory, `patchcue-news` state directory, environment variables,
and loopback `/api/health` service identifier (`patchcue-news`) keep their
existing names.

Desktop `Exec` quoting follows the Desktop Entry specification: reserved
characters force double-quoting, `"`, `` ` ``, `$`, and `\` are backslash
escaped, `%` is doubled, and the result is key-file escaped. Spaces, quotes,
`$`, backticks, `%`, and non-ASCII characters in checkout or data paths are
supported; `=` in the executable program token is rejected with
`desktop-conflict`. The browser reader page itself still comes from the
`patchcue/panel/index.html` source asset, which renders the old PatchCue
masthead until the UI identity integration lands; the Linux contract tests
compare the served `<title>` with that source asset instead of hard-coding
either brand. No desktop-session menu launch was run for this copy, and no
compatibility claim is made for any specific desktop environment.

## Tests and Ubuntu/WSL check

Static contract tests run on Windows and Linux. Dynamic lifecycle tests
require Linux procfs (`/proc/self/cmdline`) and skip on Windows/macOS. They use
synthetic temporary XDG directories and cover: start/reuse/status/stop, spaces
and quotes in checkout/data/state paths with an installed desktop `Exec`
launch, missing source/interpreter, failing startup log tail, bounded
`health-timeout` with child cleanup, foreign HTTP and raw TCP listeners left
untouched, managed/foreign Dawnfold instances, stale state with an unrelated
process, desktop install/uninstall/conflict, `PATCHCUE_PYTHON` wrapper and `=`
rejection, `LC_ALL=C` UTF-8 output, bounded browser opening/`browser-failed`,
and the offline archive across restart. The Windows-runnable static contract
also covers the Dawnfold desktop and launcher prose, preserved machine
identifiers, managed-entry upgrade in place, and atomic private per-port
failure reports (including write-failure isolation and stale report cleanup).
Unconditional synthetic `/proc` ownership tests use a temporary proc tree and
mocked pidfd calls to verify exact launcher argv/process-start identity,
fail-closed corrupt state, PID reuse during stop, pidfd-pinned retries, and
explicit missing-pidfd unsupported reporting without sending real signals or
using host proc data.

```sh
python3 -m unittest tests.test_linux_launcher -v
python3 -m unittest discover -s tests -v
```

Headless Ubuntu 24.04 or WSL smoke (disposable XDG dirs, no root):

```sh
tmp="$(mktemp -d)"; mkdir -p "$tmp/run" "$tmp/dir with spaces"
export XDG_DATA_HOME="$tmp/data" XDG_STATE_HOME="$tmp/state" XDG_CONFIG_HOME="$tmp/config"
export XDG_RUNTIME_DIR="$tmp/run" PYTHONDONTWRITEBYTECODE=1
python3 platforms/linux/patchcue-news --port 18765 --timeout 10 --no-open \
  --news-db "$tmp/dir with spaces/news archive.sqlite3"
python3 platforms/linux/patchcue-news --port 18765 --status
python3 platforms/linux/patchcue-news --port 18765 --install-desktop
python3 platforms/linux/patchcue-news --port 18765 --stop
```

Expected: `patchcue-news: ready` with the spaced database path, `running`,
`desktop-installed`, `stopped`, then `not-running` from `--status`. These are
expected checks for Ubuntu 24.04.

## Offline archive and limits

The launcher itself performs only loopback TCP and HTTP health checks and
never fetches a feed. Starting the service does start the existing
`patchcue.sidebar` refresh watcher, and the reader can call `/api/refresh`, so
the service may contact enabled sources when the database is stale or empty.
The synthetic offline regression in `tests/test_linux_launcher.py` seeds a
future `retryAt` and dead proxies to prove cached/saved archive data is served
and survives stop/restart; it does not claim that a stale or empty database
never tries a feed connection. No tray, autostart, global shortcut, package,
or cross-desktop session test is included.
