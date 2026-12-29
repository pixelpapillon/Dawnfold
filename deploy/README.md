# Dawnfold self-hosted daily edition

Dawnfold ("A personal newspaper") can hand today's six-story edition to another
device without any hosted service. `deploy/publish.py` is a one-shot,
standard-library Python 3.11+ task: it refreshes the normally enabled feeds in a
news database you select, converts the production snapshot through
`edition.portable(snapshot)`, and atomically replaces `edition.json` in a folder
you choose.

Use the public `dawnfold` CLI name for reader/settings commands (source
checkout fallback: `python -m patchcue`, for example
`python -m patchcue sidebar --news-db FILE`). The publisher itself is the
standalone task below; it does not add or rename package roots.

## Quick start

```sh
python3 deploy/publish.py --help
python3 deploy/publish.py \
  --db "$HOME/.local/share/PatchCue/news.sqlite3" \
  --out "$HOME/Dawnfold/handoff"
```

- `--db FILE` is the user-selected local news SQLite database. Use the same
  dedicated database as the reader (the legacy `PatchCue/news.sqlite3` location
  and schema are kept). A new path gets the normal production Newsroom database
  with the default enabled public English feeds. Change feeds, followed topics,
  exploration and followed words in the reader before the first run if you want
  different settings.
- `--out DIR` is the chosen handoff folder. It is created with mode `0700` if
  missing; `edition.json` is written with mode `0600` on POSIX.
- No environment variables or auth secrets are required. `--db` and `--out` are
  the only inputs.

The task calls the production `patchcue.sidebar.Newsroom` /
`patchcue.sidebar.due_sources` and `patchcue.news.collect` paths. It therefore
uses the normal enabled-feed selection, the once-per-local-day gate, the
per-source `Retry-After`/exponential backoff deadline, the production selector
and the production `Newsroom.snapshot()` shape. `edition.portable(snapshot)` is
shared by the CLI, the local reader and this publisher.

## Output and last-good rules

The only output is `<out>/edition.json`, portable edition v1:

```json
{
  "schema": 1,
  "day": "YYYY-MM-DD",
  "stories": [
    {"id": "…", "title": "…", "summary": "…", "url": "https://…",
     "source": "Publisher display name", "at": 0, "kind": "article"}
  ]
}
```

`source` is the public publisher display name (for example `BBC News`, not an
internal feed key), `at` is integer epoch seconds, and each story has exactly
those seven keys. No other file is produced apart from a short-lived hidden
temporary sibling while a replace is in progress.

`edition.json` is replaced by writing a sibling temporary file, flushing and
`fsync`-ing it, then `os.replace` in the same folder (plus a best-effort
directory `fsync` on POSIX). A failure before the replacement removes the
temporary file and leaves the old `edition.json` byte-for-byte untouched.

A new edition replaces the last good file only when all of these hold:

1. Every enabled feed's latest refresh status is `ok` (no offline or partial
   refresh, and no enabled feed left in error/backoff).
2. The database records a completed refresh for today. If the reader already
   completed today's refresh, the timer publishes that completed edition without
   contacting the feeds again.
3. A due refresh in this run actually produced a successful update.
4. `edition.portable(snapshot)` returns a valid public-only v1 object for today
   with exactly six stories (`ISSUE_SIZE`).
5. Its canonical bytes differ from the existing `edition.json`.

Otherwise the last good file is kept unchanged. In particular:

- offline feeds, a partial set of successful feeds, empty feeds, an edition
  with fewer than six stories, no enabled feeds, or a stale day never overwrite
  the last good file;
- an identical candidate is left alone, so its modification time does not churn
  and file-sync tools do not see hourly changes;
- an invalid portable object, bad database, or failed replace is an error and
  also preserves the last good file.

Exit status:

| Status | Meaning |
| --- | --- |
| `0` | `edition.json` published, or already up to date. |
| `3` | Last good edition kept because no fresh complete edition was available (empty/offline/partial/stale/no enabled feeds). |
| `2` | Usage, database, feed-data, validation or write error; last good edition kept. |
| `130` | Interrupted. |

Status lines and static error diagnostics go to standard output/error; feed
text, private values and database contents are not echoed. Portable output
contains only public feed fields: no note, saved/skipped/read state, assistant
or project connections, activity, followed keywords, topic preferences,
recommendation reasons, coverage extras, local paths or reasons. Feed text is
untrusted data and is copied as JSON string values only.

## No server is started or exposed

`deploy/publish.py` opens no listening socket and serves no HTTP endpoint. It
does not import or call `patchcue.sidebar.create_server` or `serve`, and it
starts no background threads or daemon. The only network traffic is the
existing production feed fetch (`patchcue.news.collect` ->
`patchcue.sources.fetch`) for the enabled public feed URLs, exactly as in the
reader; there is no telemetry, cloud upload, redirect handling change or other
network call.

The browser reader's loopback server is separate: start it with the public
`dawnfold` command when needed (source fallback:
`python -m patchcue sidebar --news-db FILE`). The timer described below does
not start that server either.

## Private cross-device file handoff

Point `--out` at a folder that your own private file-sync or transfer method
replicates to your other device, for example a Syncthing folder, a private
cloud-drive folder you control, a USB copy, or an `rsync`/`scp` pull over SSH.
On the other device, read or copy `edition.json`; there is no Dawnfold server,
account, port, token or public URL to expose. Keep the folder readable only by
your user on both ends, and do not place it in a public web root or public
share: even though the file has just public feed fields, the selection itself
can say something about your interests. Syncing, mounting and access control
are entirely user-operated; the publisher never uploads anything.

The atomic replace means a sync tool sees either the complete previous JSON or
the complete new JSON, not a half-written file. If two devices write the same
folder independently, resolve conflicts in your sync tool; the publisher keeps
one stable filename (`edition.json`) and does not create dated history files.

## Example systemd user timer and service

Two example unit files are included:

- `deploy/dawnfold-publish.service` - one-shot `Type=oneshot` service. Edit
  `ExecStart` so the checkout path, Python 3.11+ interpreter, database and
  handoff folder match your account. `%h` expands to your home directory.
- `deploy/dawnfold-publish.timer` - user timer that triggers the service
  hourly. The normal daily gate still prevents repeat checks for a healthy
  source once today's pass is complete; hourly checks let failed sources retry
  when the production backoff/`Retry-After` deadline passes and wake up after a
  suspended laptop. `Persistent=true` catches a missed run after boot/login.

```sh
mkdir -p ~/.config/systemd/user
cp deploy/dawnfold-publish.service deploy/dawnfold-publish.timer ~/.config/systemd/user/
# Edit ~/.config/systemd/user/dawnfold-publish.service: checkout, Python, DB, --out.
systemctl --user daemon-reload
systemctl --user enable --now dawnfold-publish.timer
systemctl --user list-timers dawnfold-publish.timer
journalctl --user -u dawnfold-publish.service -n 50 --no-pager
```

The example service uses `SuccessExitStatus=0 3`, so an offline/partial day
(exit 3, last good kept) is a clean no-op rather than a failed unit; the
journal line still records which reason kept the last good file. It also sets
`UMask=0077`, `NoNewPrivileges=yes`, `PYTHONUTF8=1` and a low `Nice` value.
Remove the example with `systemctl --user disable --now
dawnfold-publish.timer` and delete the two unit files from
`~/.config/systemd/user/`. To run the timer while logged out, enable lingering
for your own user (`loginctl enable-linger "$USER"`), which is a host policy
choice and is not required to test the timer interactively.

If you prefer a single fixed daily time, change `OnCalendar=` in the timer (for
example `OnCalendar=*-*-* 06:30:00`) and keep `Persistent=true`; the publisher's
own gates and last-good rules are unchanged.

## Checks

```sh
python3 -m unittest tests.test_publish_edition -v
python3 -m unittest discover -s tests -v
```

`tests/test_publish_edition.py` uses synthetic fixtures only: mocked RSS feeds
through the real parser/collector, offline and partial feed failures, empty
and incomplete editions, privacy-field stripping, unchanged reruns, atomic
replace failure (including no previous file), CLI exit statuses, a no-socket
assertion, and direct `python deploy/publish.py` execution from another working
directory without refetching. It does not touch real feeds, a real user
database, systemd or a network listener.
