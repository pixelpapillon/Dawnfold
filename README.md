# Dawnfold

**A personal newspaper.**

Dawnfold turns public news feeds into one calm, six-story English edition for
your day, readable in about three minutes. It runs on your own computer, keeps
your reading state local, and adapts to the topics and projects you choose to
follow.

## Read your first edition

Install Python 3.11 or later. From the checkout run `python -m patchcue sidebar`
and open [your newspaper](http://127.0.0.1:8765/). Leave the process running for
daily refreshes and automatic retries. No account or API key is required for reading.

1. Open **Settings**. Follow a few topics or enter a phrase in your own words.
2. Move the exploration slider to compare a proposed lineup with today’s. Saving
   applies it. Close settings to discard it.
3. Open an original, save a story, or leave a note at the foot of the paper.

Want to use an assistant? [Choose a read-only integration](integrations/README.md).
Prefer a scheduled file? [Publish to a private folder](deploy/README.md).

## Daily edition

Each local day gets one edition built from the public feeds you have enabled.
Cached stories appear first, then Dawnfold refreshes in the background and on
demand with **Refresh**; **Sources** shows per-source status and retry times. A
full edition has six stories (fewer when suitable stories are scarce). Opening
a story marks it read, and stories read on earlier days are left out. Save
stories for later, or skip one from today's edition and restore it from the
footer. The story options (···) menu can mark a story read or unread, follow its
topic, or show less of that topic for 14 days.

The **Search** tab queries the local article archive by title or summary, with
topic, source, and date filters. The archive grows only from feeds fetched on
this device; older results can be saved too.

## Discovery

- Follow or mute topics, and set **Exploration** to Off, Light, Medium, or High.
  Exploration reserves up to three slots for stories on adjacent or unfamiliar
  topics. Up to two places are reserved for world coverage when available.
  Muting World excludes that coverage. Every pick explains why it was chosen.
- Follow up to 12 keywords or phrases under **Settings → Follow specific
  interests**; muted topics still take precedence.
- Under **Settings → Connected assistants & projects**, approve an exact folder
  for OpenCode (v2 CLI), Codex (CLI), or Claude Code. Dawnfold checks recent
  activity every three minutes and on **Sync now**, flags projects that may be
  complete so you can confirm or dismiss that, lets you mark projects complete
  or reopen them, and can use project and recurring topics in the edition.
  Disconnecting clears that connection's signals. Codex uses only history
  available to the current account. If it reports no recent messages, check that
  the folder and account match, or use the manual import.
- Paste messages or import a conversation file (Codex JSONL, Claude Code JSONL,
  OpenCode JSON, DeepSeek Harness `session.v4.jsonl`, generic JSONL, or text;
  files up to 1 MB) to get topic suggestions.

## Notes and backups

The **Personal note** at the bottom of the receipt holds up to 4,000 characters
in the local database shared by the desktop shell and browser; **Save note**
keeps it across restarts. A draft survives reloads in the same tab when session
storage is available, and a save based on a stale draft is rejected with a
conflict message instead of overwriting the note. **Settings → Backups &
recovery** creates local SQLite backups; a restore validates the backup first
and saves a copy of your current data.

## Privacy

Dawnfold is local-first and needs no account. The reading service listens only
on 127.0.0.1. It checks the Host header and requires the local origin and JSON for writes.
There is no telemetry, cloud sync, or model request in the news runtime; the
service contacts only the public feeds whose sources you enable. Notes,
keywords, project folders, assistant signals, reading state, and recommendation
reasons stay in the local database (the legacy `PatchCue` data folder and schema
are preserved; use `--news-db FILE` for another file). Imported conversations
are processed locally and discarded after analysis, and the most recent cached
edition stays readable while sources are offline.

## Export

**Download offline summaries** in the receipt footer saves the current edition
as one self-contained HTML file with the edition date, titles, publisher
summaries, original links, and related coverage. It has no scripts or external
assets and uses a responsive, printable layout. Personal notes, keywords,
project names, folder paths, recommendation reasons, and saved/read/skipped
state are left out. Opening an original article or video needs a connection.

**Settings → Take today’s edition with you** downloads the public story
fields as JSON. The same format is available over local `GET /api/edition`,
the CLI and the read-only `dawnfold_today` MCP tool. Shared editions may
reveal interests through story selection. Your notes and folder paths stay local.

```sh
dawnfold today
dawnfold today --json
python -m patchcue.mcp
```

The commands above read an existing cache. The last starts a stdio server for
an MCP host. Use `--news-db FILE` to choose the same file as the reader.
See the [DSH Go panel](integrations/dsh-go/README.md) for an experimental
same-host adapter.

## Install from source

Dawnfold needs Python 3.11 or newer. The Python runtime uses only the standard
library; the Windows desktop shell also needs the .NET 10 SDK and Microsoft Edge
WebView2 Runtime. From the repository root:

```sh
python -m pip install .
```

The Python distribution is named `dawnfold` and installs the `dawnfold`
command. The legacy `python -m patchcue` entry point remains supported and also
runs directly from a source checkout. Build isolation may download
`setuptools`; for an offline trial use the source commands without installing.

### Windows desktop

Download the installer from [GitHub Releases](https://github.com/pixelpapillon/Dawnfold/releases).
Dawnfold keeps the existing local library when upgrading from PatchCue News.
For a source build:

```powershell
dotnet run --project desktop
```

The tab opens on the right edge of the desktop. Click it to open the receipt;
use the arrow or Escape to collapse it, drag the collapsed tab to move it, and
right-click for **Open in browser**, **Reconnect**, and **Exit**. Add
`-- --open` to start expanded, `-- --port PORT` or `-- --news-db FILE` for
another port or database, and set `PATCHCUE_PYTHON` to `python.exe` if you use
a virtual environment or nonstandard Python installation.

### Linux

```sh
python3 platforms/linux/patchcue-news
```

The per-user launcher opens the same reader in your browser.
`--install-desktop` adds a per-user desktop entry; `--status` and `--stop`
inspect or stop the managed service. It needs Python 3.11 or newer, writes only
per-user XDG files, and uses no root, systemd, tray, or autostart. See the
[Linux launcher guide](platforms/linux/README.md) for all options and states.

### Browser and Chrome side panel

```sh
dawnfold sidebar
```

Open <http://127.0.0.1:8765/> and keep the command running. Open the full-size
archive from the receipt footer to browse, filter, search and save stories. Without installing,
run the legacy entry point from the repository root with
`python -m patchcue sidebar`. Use `--port PORT` for the standalone page, or
`--news-db FILE` for a dedicated database. For the Chrome side panel, load the
`extension` folder as an unpacked extension in Chrome 116 or newer and click
its toolbar icon; the extension expects port 8765.

These are the only from-source install paths covered here; native macOS and
mobile apps and packaged releases are not yet available (see the sections
below). Dawnfold is the new public name of PatchCue. Existing `patchcue`
imports, SQLite databases, CLI aliases, and `python -m patchcue` continue to
work.

## Known limitations

- Editions can have fewer than six stories or be empty. Coverage depends on the
  enabled built-in feeds: publisher summaries may be missing, and there is no
  full-article view, custom RSS, or historical backfill.
- Discovery uses topic rules. Connected folders cover
  OpenCode, Codex, and Claude Code only; DeepSeek Harness is import-only.
- Read and skipped history is kept for 45 days, and "show less" lasts 14 days.
- The offline [phone reader](platforms/mobile/reader.htm) imports portable JSON.
  Native phone apps, device sync, widgets and a LAN server are future work. Exported
  HTML is checked in browser emulation at phone sizes, not on physical phones or
  with screen readers.
- Linux checks cover Ubuntu 24.04 in WSL; GNOME and KDE desktop sessions are not
  yet verified. macOS has no native app.
- Windows prerelease installers may prompt for SmartScreen approval. See [the security policy](SECURITY.md) for update signature details.

## Roadmap

See [the release plan](docs/roadmap.md) for the boundaries of each milestone.
The [Rust grouping experiment](benchmarks/portable-rust/README.md) stays
outside the reader runtime.

## Contributing

Contributions are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) and
[SECURITY.md](SECURITY.md). Keep the Python runtime
on the standard library and use synthetic fixtures rather than real notes,
conversations, or credentials. Typical offline checks from the repository root:

```sh
python -m unittest discover -s tests -v
python evaluate.py
```

Browser checks live under `tests/` (`reader.cjs`, `variant-mobile-edition.cjs`).

## Legacy developer briefings

The earlier developer-briefing CLI (`demo`, `profile`, `brief`, `sources`,
`capture`, `ack`) still ships. Its original guide is preserved in
[docs/legacy-cli.md](docs/legacy-cli.md), along with the optional Windows helper
for launching Claude Code with DeepSeek or OpenCode Go.

## Documentation

- [Linux launcher](platforms/linux/README.md) ·
  [Offline export and phone reading](docs/mobile-reader.md)
- [Security and data boundary](SECURITY.md) · [Contributing](CONTRIBUTING.md)
- [Release plan](docs/roadmap.md) · [Portable edition](deploy/README.md)

## License

Dawnfold is released under the MIT License.
