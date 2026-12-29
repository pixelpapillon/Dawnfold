"""Portable, privacy-preserving Dawnfold edition (v1) of the daily receipt."""

import os
import re
import sqlite3
import unicodedata
from contextlib import closing
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from .core import Invalid, require
from .sidebar import NEWS_DB_ID, NEWS_SCHEMA_VERSION, Newsroom

SCHEMA = 1
FIELDS = ("id", "title", "summary", "url", "source", "at", "kind")
KINDS = frozenset({"article", "video"})
MAX_ID = 128
MAX_TITLE = 500
MAX_SUMMARY = 2000
MAX_LABEL = 200
MAX_URL = 2000
MAX_AT = 253402300799  # 9999-12-31T23:59:59 UTC
DAY_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


ANSI = re.compile(
    r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]"
    r"|(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c|$)"
    r"|\x1b[@-_]"
)


def clean_text(value):
    """Remove terminal and directional controls while retaining readable Unicode."""
    return "".join(" " if char.isspace() else char for char in ANSI.sub("", value)
                   if char.isspace() or unicodedata.category(char)[0] != "C")


def _text(value, limit, required=False):
    if not isinstance(value, str) or len(value) > limit:
        return None
    value = clean_text(value)
    if required and not value.strip():
        return None
    return value


def _label(value):
    if not isinstance(value, str) or len(value) > MAX_LABEL:
        return None
    if not value.strip() or CONTROL.search(value):
        return None
    return _text(value, MAX_LABEL, True)


def _source(item, sources):
    key = item.get("source")
    if not isinstance(key, str) or not key:
        return None
    entry = sources.get(key)
    name = entry.get("name") if isinstance(entry, dict) else entry
    return _label(name)


def _url(value):
    if not isinstance(value, str) or not 0 < len(value) <= MAX_URL:
        return None
    if clean_text(value) != value or " " in value or "\\" in value:
        return None
    try:
        parts = urlsplit(value)
        scheme, host = parts.scheme, parts.hostname
        username, password = parts.username, parts.password
        parts.port
    except ValueError:
        return None
    if scheme not in ("http", "https") or not host:
        return None
    if username is not None or password is not None:
        return None
    return value


def _story(item, sources):
    if not isinstance(item, dict):
        return None
    ident = _text(item.get("id"), MAX_ID, required=True)
    title = _text(item.get("title"), MAX_TITLE, required=True)
    summary = _text(item.get("summary"), MAX_SUMMARY)
    url = _url(item.get("url"))
    source = _source(item, sources)
    at = item.get("at")
    kind = item.get("kind")
    if (
        ident is None
        or title is None
        or summary is None
        or url is None
        or source is None
        or type(at) is not int
        or not 0 <= at <= MAX_AT
        or not isinstance(kind, str)
        or kind not in KINDS
    ):
        return None
    return {
        "id": ident,
        "title": title,
        "summary": summary,
        "url": url,
        "source": source,
        "at": at,
        "kind": kind,
    }


def portable(snapshot):
    """Return the exact public edition v1 projection of a Newsroom snapshot.

    Only allowlisted public fields are copied. Rows with invalid or unsafe
    data are omitted instead of failing the rest of the edition.
    """
    require(isinstance(snapshot, dict), "Invalid edition snapshot.")
    day = snapshot.get("day")
    require(
        isinstance(day, str) and DAY_PATTERN.fullmatch(day) is not None,
        "Invalid edition day.",
    )
    try:
        date.fromisoformat(day)
    except ValueError as error:
        raise Invalid("Invalid edition day.") from error
    rows = snapshot.get("issue")
    require(isinstance(rows, list), "Invalid edition snapshot.")
    sources = snapshot.get("sources")
    sources = sources if isinstance(sources, dict) else {}
    stories = []
    for item in rows:
        story = _story(item, sources)
        if story is not None:
            stories.append(story)
    return {"schema": SCHEMA, "day": day, "stories": stories}


def cached(path):
    """Return the portable edition from an existing news database, offline.

    Reads through the shared Newsroom snapshot without starting a server,
    worker thread, refresh or assistant sync. An absent path is never created.
    """
    if not isinstance(path, (str, os.PathLike)):
        raise Invalid("Choose an existing news database file.")
    location = Path(path)
    try:
        usable = not location.is_symlink() and location.is_file()
    except (OSError, ValueError):
        usable = False
    if not usable:
        raise Invalid("Choose an existing news database file.")
    try:
        uri = location.absolute().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("BEGIN")
            app_id = conn.execute("PRAGMA application_id").fetchone()[0]
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            require(app_id == NEWS_DB_ID and 1 <= version <= NEWS_SCHEMA_VERSION,
                    "Choose a supported Dawnfold news database.")
            state = Newsroom.read_state(conn)
        snapshot = Newsroom.compose(state)
    except Invalid:
        raise
    except (sqlite3.Error, OSError) as error:
        raise Invalid("This news database is busy or unreadable.") from error
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        IndexError,
        OverflowError,
        RecursionError,
    ) as error:
        raise Invalid("This news database contains unreadable data.") from error
    return portable(snapshot)
