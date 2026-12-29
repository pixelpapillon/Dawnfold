#!/usr/bin/env python3
"""One-shot Dawnfold self-host publisher (standard library only).

Run manually or from a systemd user timer. The task refreshes the normally
enabled feeds in the user-selected Dawnfold/PatchCue news database through the
production Newsroom/collect path, converts the snapshot with
``edition.portable(snapshot)``, and atomically replaces ``<out>/edition.json``
only when a complete, fresh edition is available. It never starts a listener
and makes no network request except the enabled feeds' normal fetch.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from patchcue import sidebar  # noqa: E402
from patchcue.core import Invalid  # noqa: E402
from patchcue.news import ISSUE_SIZE, collect  # noqa: E402

from patchcue import edition as portable_edition  # noqa: E402

OUTPUT_NAME = "edition.json"
MAX_OUTPUT = 1024 * 1024
PUBLIC_KEYS = ("id", "title", "summary", "url", "source", "at", "kind")
EXIT_OK = 0
EXIT_ERROR = 2
EXIT_SKIPPED = 3


@dataclass(frozen=True)
class Outcome:
    status: str
    reason: str = ""
    day: str = ""
    stories: int = 0


def _argument_path(raw):
    if not raw.strip():
        raise argparse.ArgumentTypeError("Choose a non-empty path.")
    return Path(raw)


def parser():
    command = argparse.ArgumentParser(
        prog="dawnfold-publish",
        description=(
            "One-shot Dawnfold self-host task: normally refresh enabled feeds in the "
            "selected local news database and atomically publish edition.json to a "
            "chosen folder. No server is started or exposed."
        ),
        epilog=(
            "Dawnfold reader commands use the public `dawnfold` CLI; from a source "
            "checkout the fallback is `python -m patchcue`. This publisher is a "
            "standalone standard-library task."
        ),
    )
    command.add_argument(
        "--db", required=True, type=_argument_path, metavar="FILE",
        help="user-selected Dawnfold/PatchCue news SQLite database",
    )
    command.add_argument(
        "--out", required=True, type=_argument_path, metavar="DIR",
        help=f"chosen folder that receives {OUTPUT_NAME}",
    )
    return command


def _ready(snapshot, state, today, started, due):
    """Return a static skip reason, or empty string when content is publishable."""
    prefs = state.get("prefs")
    enabled = prefs.get("sources", []) if isinstance(prefs, dict) else []
    if not isinstance(enabled, list) or not enabled:
        return "no enabled feeds"
    health = snapshot.get("health")
    if not isinstance(health, dict):
        return "offline or partial feed refresh"
    for key in enabled:
        item = health.get(key)
        if not isinstance(item, dict) or item.get("status") != "ok":
            return "offline or partial feed refresh"
    if state.get("checked") != today:
        return "no completed refresh today"
    updated = state.get("updated", 0)
    if type(updated) is not int or updated <= 0:
        return "no completed refresh today"
    if due and updated < started:
        # A due refresh returned no successful source (for example an empty
        # collector result); do not publish yesterday's cache as today's.
        return "no fresh update from this run"
    return ""


def _validate(candidate):
    """Validate the public-only portable edition contract and return its day."""
    if not isinstance(candidate, dict) or set(candidate) != {"schema", "day", "stories"}:
        raise ValueError("Unexpected portable edition shape.")
    if type(candidate["schema"]) is not int or candidate["schema"] != 1:
        raise ValueError("Unsupported portable edition schema.")
    day = candidate["day"]
    if not isinstance(day, str):
        raise ValueError("Invalid portable edition day.")
    try:
        parsed = date.fromisoformat(day)
    except ValueError as exc:
        raise ValueError("Invalid portable edition day.") from exc
    if parsed.isoformat() != day:
        raise ValueError("Invalid portable edition day.")
    stories = candidate["stories"]
    if not isinstance(stories, list):
        raise ValueError("Invalid portable edition stories.")
    for item in stories:
        if not isinstance(item, dict) or set(item) != set(PUBLIC_KEYS):
            raise ValueError("Invalid portable edition story.")
        for key in ("id", "title", "kind"):
            if not isinstance(item[key], str) or not item[key]:
                raise ValueError("Invalid portable edition story.")
        if not isinstance(item["summary"], str) or not isinstance(item["source"], str):
            raise ValueError("Invalid portable edition story.")
        if not item["source"].strip():
            raise ValueError("Invalid portable edition story.")
        if not isinstance(item["url"], str) or not item["url"].startswith(("http://", "https://")):
            raise ValueError("Invalid portable edition story.")
        if type(item["at"]) is not int:
            raise ValueError("Invalid portable edition story.")
    return day


def _ordered(candidate):
    """Return the candidate with the documented key order for stable bytes."""
    return {
        "schema": 1,
        "day": candidate["day"],
        "stories": [{key: item[key] for key in PUBLIC_KEYS} for item in candidate["stories"]],
    }


def _same_file(path, payload):
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_OUTPUT + 1)
    except OSError:
        return False
    return len(raw) <= MAX_OUTPUT and raw == payload


def _sync_directory(directory):
    if os.name == "nt":
        return
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _atomic_write(path, payload):
    """Write a sibling temp file, flush it, then replace ``path`` atomically."""
    fd, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        try:
            handle = os.fdopen(fd, "wb")
        except BaseException:
            os.close(fd)
            raise
        with handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    # The replacement is already visible; directory fsync is best effort.
    _sync_directory(path.parent)


def publish(db, out, *, collector=None):
    """Refresh normally and return an Outcome; writes only a complete edition."""
    db_path = Path(db)
    folder = Path(out)
    room = sidebar.Newsroom(db_path, collect if collector is None else collector)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / OUTPUT_NAME
    if target.is_dir():
        raise IsADirectoryError("The edition output path is a directory.")

    started = int(sidebar.time.time())
    today = sidebar.date.today().isoformat()
    due = sidebar.due_sources(room.read(), started, today=today)
    snapshot = room.refresh()
    state = room.read()
    today = sidebar.date.today().isoformat()

    blocker = _ready(snapshot, state, today, started, due)
    if blocker:
        return Outcome("skipped", blocker)

    candidate = portable_edition.portable(snapshot)
    day = _validate(candidate)
    if day != today:
        return Outcome("skipped", "stale edition day", day=day)
    stories = candidate["stories"]
    if not stories:
        return Outcome("skipped", "empty edition", day=day)
    if len(stories) != ISSUE_SIZE:
        return Outcome("skipped", "incomplete edition", day=day, stories=len(stories))

    ordered = _ordered(candidate)
    payload = (json.dumps(ordered, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(payload) > MAX_OUTPUT:
        raise ValueError("Portable edition is too large.")
    if _same_file(target, payload):
        return Outcome("unchanged", "already up to date", day=day, stories=len(stories))
    _atomic_write(target, payload)
    return Outcome("published", "", day=day, stories=len(stories))


def _report(outcome):
    if outcome.status == "published":
        return (
            f"dawnfold publish: published {outcome.day} "
            f"({outcome.stories} stories) as {OUTPUT_NAME}."
        )
    if outcome.status == "unchanged":
        return f"dawnfold publish: {outcome.day} is already up to date in {OUTPUT_NAME}."
    return f"dawnfold publish: kept last good edition ({outcome.reason})."


def main(argv=None):
    command = parser()
    args = command.parse_args(argv)
    try:
        outcome = publish(args.db, args.out)
    except KeyboardInterrupt:
        print("dawnfold publish: interrupted.", file=sys.stderr)
        return 130
    except Invalid as exc:
        print(f"dawnfold publish: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        print(
            "dawnfold publish: could not publish; check the database, feed data, "
            "output folder and permissions. The last good edition was kept.",
            file=sys.stderr,
        )
        return EXIT_ERROR
    print(_report(outcome), flush=True)
    return EXIT_SKIPPED if outcome.status == "skipped" else EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
