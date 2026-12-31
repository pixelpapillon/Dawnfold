# Dawnfold local architecture

Dawnfold runs on a loopback service with standard-library Python and SQLite. It
needs no account, cloud sync, or model for the standard edition. The macOS reader uses an AppKit panel
with WKWebView and shares its reader code with the Windows and browser hosts.

## Data flow

- **Sources.** `news.py` fetches enabled RSS and Atom feeds, normalizes URLs and
  topics, and passes public stories to the editorial pipeline. Ordinary news
  feeds start enabled. GitHub Releases feeds for Codex, Claude Code, and
  OpenCode are optional. Source health, last success, and retry times stay local.
- **Signals.** Reading actions build a bounded, decayed profile of topics and public terms. Each article contributes once. A saved article has priority over its opening history, and Skip removes the opening signal. Explicit topic reductions apply for 14 days.
- **Selection.** The planner groups coverage and reserves up to two world stories and zero to three exploration stories. It preserves a feasible focus article and considers project matches after selecting the edition. A project match can change one ordinary place. When exploration is off, readers can opt into general fill.
- **Storage.** SQLite keeps each observed article version and its source, publication time and observation time. The latest archive remains searchable with FTS5. Published entries keep their excerpts and version references. History, backup and replay can resolve the state at a specific time.
- **Export.** The portable format projects ID, title, summary, canonical URL, source, publication time and kind. Connection grants and the key for derived project terms stay outside the reader database. An imported backup needs separate approval to resume reading connected folders.

## Reading and tracking

A follow-up can surface a version of an article already read when publisher wording has changed. A related report from another URL needs specific evidence beyond a shared topic. Identical reprints are suppressed. Compare reports shows both source excerpts and labels cases where the available text is incomplete.

The first successful layout is persisted. Automatic refresh can fill empty positions. Explicit refresh and preference changes can create a new revision. Reading, saving and tracking use independent events, while Skip filters the current view. Past editions are retained for 60 days.

## Optional model layer

Compare reports is available locally. The optional reading model can identify passages in the same evidence. The request is assembled once and a preview shows its exact public excerpts. Confirmation consumes one token. The service validates each returned reference against the excerpts sent and copies the selected source text from the local input. Model configuration changes, restoration and cancellation invalidate in-flight results. [Model setup](model-integration.md)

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
