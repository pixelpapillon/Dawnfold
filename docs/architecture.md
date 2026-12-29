# Dawnfold local architecture

Dawnfold runs on a loopback service with standard-library Python and SQLite. It
needs no account, cloud sync, or model for the standard edition. The macOS reader uses an AppKit panel
with WKWebView and shares its reader code with the Windows and browser hosts.

## Data flow

- **Sources.** `news.py` fetches enabled RSS and Atom feeds, normalizes URLs and
  topics, and passes public stories to the editorial pipeline. Ordinary news
  feeds start enabled. GitHub Releases feeds for Codex, Claude Code, and
  OpenCode are optional. Source health, last success, and retry times stay local.
- **Signals.** `reading.py` turns explicit reading actions into bounded topic
  affinity. `activity.py` can add aggregated project and recurring topics only
  after a user connects a particular folder and enables the separate
  personalization setting. Disconnect removes the connection's stored signals.
- **Selection.** `selection.py` groups similar headlines and ranks up to six
  stories deterministically. Up to two World slots and 0–3 exploration slots
  are reserved when suitable stories exist. Explicit mutes take precedence.
  Ranking policy takes data as input and never opens a file or network request.
- **Storage.** `sidebar.py` coordinates writes and loopback API responses.
  `library.py` stores fetched stories and uses FTS5 for local search when
  available. Daily editions, tracked stories, and feedback are bounded keys in
  `news_state`. Existing databases open with empty values for the new keys.
- **Export.** `edition.py` projects only ID, title, summary, canonical URL,
  source, publication time, and kind. Local snapshots can include selection
  reasons and follow-up links. Those fields are outside the portable schema.
  `backup.py` validates and restores SQLite with safety copies.

## Reading and tracking

A save adds 1.25 to topic affinity, reading adds 0.35, and skipping subtracts
0.6. Contributions decay linearly over 90 days. The combined weight per topic
is capped at ±1.5. The feedback map holds up to 600 read or skip events. Marking
unread, undoing a skip, or removing a saved story removes the associated signal.

Users can track up to 32 articles. Later coverage must share a topic and
specific terms with a tracked article, including one in a title. An article
with a nearly identical title is excluded. Matching surfaces a candidate with
a link back to the original. It does not classify the type of development.

Before an edition has been published, the reader can display candidates from
the cache. The first successful layout is persisted. Automatic refreshes can
fill empty positions without moving existing stories. Explicit refreshes and
changes to reading preferences can revise today's layout. Save, Read, and Track
leave the stored layout intact. Skip and Undo skip filter today's view.
The feed cache and new or revised layout are written in one transaction.
`GET /api/history?day=YYYY-MM-DD` serves 60 days of retained layouts.

## Optional model layer

The [reading model](model-integration.md) handles connection tests, article
briefs and an optional review of the published edition. The service resolves
the visible stories locally and uses `event_links.py` to find a related report
from the previous 14 days. `editorial.py` prepares a single request and checks
the returned scores and excerpts. Only public headlines and summary fragments
go to the provider. A reader can confirm one proposed swap of adjacent
ordinary articles. The service checks the active profile and snapshot again
before writing a revision. Generated text and scores stay in the review.

## Presentation

Receipt, Editorial, Terminal, Quiet, and Workspace share story actions, saved
articles, search, and past editions. Each theme has separate typography, spacing
and colors, and remembers its own summary or headline-first layout locally.
The macOS panel supports three text sizes. Its AppKit slide-and-fade transition
respects the system Reduce Motion setting. Quiet applies translucent styling
to navigation surfaces and provides an opaque fallback.

## Verification

Use synthetic stories, connections and preferences for feedback and slot
coverage, failed and retried refreshes, offline history, export privacy, and
backup recovery. Check browser widths and the AppKit panel for settings footer,
layout persistence, and opening and closing behavior.

## References

- [Horizon processing profiles and history search](https://github.com/Thysrael/Horizon/blob/main/docs/profiles.md)
- [NewsBlur architecture](https://github.com/samuelclay/NewsBlur/blob/main/ARCHITECTURE.md)
- [GitHub Primer typography](https://primer.style/product/getting-started/foundations/typography/)
- [Apple materials](https://developer.apple.com/design/human-interface-guidelines/materials)
- [Apple motion](https://developer.apple.com/design/human-interface-guidelines/motion)
- [Claude Code terminal settings](https://code.claude.com/docs/en/settings)
