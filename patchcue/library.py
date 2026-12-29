"""Local search over public stories that Dawnfold has already seen."""

import json
import re
import sqlite3
import time

from .core import DAY, Invalid


OBSERVATION_TABLE = "news_observation"
OBSERVATION_SQL = """
    CREATE TABLE IF NOT EXISTS news_observation (
        id TEXT NOT NULL PRIMARY KEY,
        observed_at INTEGER NOT NULL
    )
"""
TABLES = frozenset({
    "news_library",
    OBSERVATION_TABLE,
    "news_library_fts",
    "news_library_fts_data",
    "news_library_fts_idx",
    "news_library_fts_docsize",
    "news_library_fts_config",
})
FIELDS = ("id", "title", "summary", "at", "url", "source", "topics", "kind")
PAGE_SIZE = 20
MAX_OFFSET = 10_000
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
WORD = re.compile(r"[^\W_]+")
CJK = re.compile(
    r"[\u1100-\u11ff\u2e80-\u2fff\u3000-\u318f\u31a0-\u31ff\u3400-\u9fff"
    r"\ua960-\ua97f\uac00-\ud7ff\uf900-\ufaff\U00020000-\U000323af]"
)
TRIGGERS = {
    "news_library_fts_insert": """
        AFTER INSERT ON news_library BEGIN
            INSERT INTO news_library_fts(rowid, title, summary)
            VALUES (new.rowid, new.title, new.summary);
        END
    """,
    "news_library_fts_update": """
        AFTER UPDATE OF title, summary ON news_library
        WHEN old.title <> new.title OR old.summary <> new.summary BEGIN
            INSERT INTO news_library_fts(news_library_fts, rowid, title, summary)
            VALUES ('delete', old.rowid, old.title, old.summary);
            INSERT INTO news_library_fts(rowid, title, summary)
            VALUES (new.rowid, new.title, new.summary);
        END
    """,
    "news_library_fts_delete": """
        AFTER DELETE ON news_library BEGIN
            INSERT INTO news_library_fts(news_library_fts, rowid, title, summary)
            VALUES ('delete', old.rowid, old.title, old.summary);
        END
    """,
}


def initialize(conn):
    """Create the archive, returning whether this connection supports FTS5."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS news_library (
            rowid INTEGER PRIMARY KEY,
            id TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            summary TEXT NOT NULL,
            at INTEGER NOT NULL,
            url TEXT NOT NULL,
            source TEXT NOT NULL,
            topics TEXT NOT NULL,
            kind TEXT NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS news_library_recent ON news_library(at DESC, id)")
    schema = {
        row[0] for row in conn.execute("""
            SELECT name FROM sqlite_master WHERE name LIKE 'news_library_fts%'
        """)
    }
    try:
        conn.execute("""
            CREATE VIRTUAL TABLE IF NOT EXISTS news_library_fts
            USING fts5(title, summary, content='news_library', content_rowid='rowid')
        """)
        conn.execute("SELECT rowid FROM news_library_fts LIMIT 0").fetchall()
    except sqlite3.OperationalError as exc:
        if "no such module: fts5" not in str(exc):
            raise
        for name in TRIGGERS:
            conn.execute(f"DROP TRIGGER IF EXISTS {name}")
        return False

    for name, body in TRIGGERS.items():
        conn.execute(f"CREATE TRIGGER IF NOT EXISTS {name} {body}")
    if "news_library_fts" not in schema or not TRIGGERS.keys() <= schema:
        conn.execute("INSERT INTO news_library_fts(news_library_fts) VALUES ('rebuild')")
    conn.execute(OBSERVATION_SQL)
    return True


def _observations_exist(conn):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (OBSERVATION_TABLE,),
    ).fetchone() is not None


def put(conn, stories, observed_at=None, *, observe=True):
    """Upsert stories; record ``observed_at`` for new archive IDs only.

    Existing rows, including older rows without an observation entry, never get
    an inferred time. ``observe=False`` imports rows without observation rows.
    """
    if observed_at is not None and (type(observed_at) is not int or observed_at < 0):
        raise Invalid("Observation time must be a non-negative integer.")
    rows = [
        (
            story["id"], story["title"], story["summary"], story["at"], story["url"],
            story["source"], json.dumps(story["topics"]), story["kind"],
        )
        for story in stories
    ]
    ids = list(dict.fromkeys(row[0] for row in rows))
    existing = set()
    if observe:
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            marks = ",".join("?" for _ in chunk)
            existing.update(row[0] for row in conn.execute(
                f"SELECT id FROM news_library WHERE id IN ({marks})", chunk))
    conn.executemany("""
        INSERT INTO news_library(id, title, summary, at, url, source, topics, kind)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            title = excluded.title, summary = excluded.summary, at = excluded.at,
            url = excluded.url, source = excluded.source, topics = excluded.topics,
            kind = excluded.kind
    """, rows)
    if not observe:
        return
    fresh = [ident for ident in ids if ident not in existing]
    if not fresh:
        return
    stamp = int(time.time()) if observed_at is None else observed_at
    conn.execute(OBSERVATION_SQL)
    conn.executemany(
        "INSERT OR IGNORE INTO news_observation(id, observed_at) VALUES (?, ?)",
        ((ident, stamp) for ident in fresh),
    )


def first_seen(conn, ident):
    """Return the first observation time for an archived story, or None."""
    if not _observations_exist(conn):
        return None
    row = conn.execute("""
        SELECT o.observed_at FROM news_library AS a
        JOIN news_observation AS o ON o.id = a.id WHERE a.id = ?
    """, (ident,)).fetchone()
    return None if row is None else row[0]


def first_seen_map(conn):
    """Return first observation times for archived stories (O(N), not hot path)."""
    if not _observations_exist(conn):
        return {
            ident: None
            for (ident,) in conn.execute("SELECT id FROM news_library ORDER BY id")
        }
    return dict(conn.execute("""
        SELECT a.id, o.observed_at FROM news_library AS a
        LEFT JOIN news_observation AS o ON o.id = a.id ORDER BY a.id
    """))


def story_from_row(row):
    story = dict(zip(FIELDS, row))
    story["topics"] = json.loads(story["topics"])
    return story


def get(conn, ident):
    """Read an archived story by ID."""
    row = conn.execute("""
        SELECT id, title, summary, at, url, source, topics, kind
        FROM news_library WHERE id = ?
    """, (ident,)).fetchone()
    return story_from_row(row) if row is not None else None


def titles(conn, ids):
    """Read display labels for skipped articles in one query."""
    placeholders = ",".join("?" for _ in ids)
    return dict(conn.execute(f"SELECT id, title FROM news_library WHERE id IN ({placeholders})",
                             tuple(ids)))


def search(conn, payload, now, *, indexed):
    """Return a page of matching stories, or recent stories for a blank query."""
    if not isinstance(payload, dict):
        raise Invalid("Invalid search request.")
    query = payload.get("query", "")
    topic = payload.get("topic", "")
    source = payload.get("source", "")
    days = payload.get("days", 0)
    offset = payload.get("offset", 0)
    if not isinstance(query, str) or "\0" in query or len(query) > 200:
        raise Invalid("Search query must be at most 200 characters.")
    if any(not isinstance(value, str) or (value and not SLUG.fullmatch(value))
           for value in (topic, source)):
        raise Invalid("Invalid topic or source filter.")
    if type(days) is not int or days not in (0, 7, 30, 90):
        raise Invalid("Search date range must be 0, 7, 30 or 90 days.")
    if type(offset) is not int or not 0 <= offset <= MAX_OFFSET:
        raise Invalid("Invalid search offset.")

    terms = query.split()
    if len(terms) > 24:
        raise Invalid("Search query must contain at most 24 words.")
    filters = []
    params = []
    if topic:
        filters.append("instr(a.topics, ?) > 0")
        params.append(json.dumps(topic))
    if source:
        filters.append("a.source = ?")
        params.append(source)
    if days:
        filters.append("a.at >= ?")
        params.append(now - days * DAY)

    table = "news_library AS a"
    order = "a.at DESC, a.id ASC"
    if terms and indexed and not CJK.search(query) and all(WORD.fullmatch(term) for term in terms):
        table += " JOIN news_library_fts ON a.rowid = news_library_fts.rowid"
        filters.append("news_library_fts MATCH ?")
        params.append(" AND ".join(f'"{term}"' for term in terms))
        order = f"bm25(news_library_fts, 5.0, 1.0), {order}"
    elif terms:
        # unicode61 groups unsegmented CJK, and drops punctuation in terms such as C++.
        filters.extend("instr(lower(a.title || ' ' || a.summary), lower(?)) > 0" for _ in terms)
        params.extend(terms)
        title_hits = " + ".join("(instr(lower(a.title), lower(?)) > 0)" for _ in terms)
        order = f"({title_hits}) DESC, {order}"
        params.extend(terms)

    where = f"WHERE {' AND '.join(filters)}" if filters else ""
    params.extend((PAGE_SIZE + 1, offset))
    rows = conn.execute(f"""
        SELECT a.id, a.title, a.summary, a.at, a.url, a.source, a.topics, a.kind
        FROM {table} {where}
        ORDER BY {order}
        LIMIT ? OFFSET ?
    """, params).fetchall()
    results = []
    for row in rows[:PAGE_SIZE]:
        story = story_from_row(row)
        story.update(topic=topic or next(iter(story["topics"]), ""), reason="search", coverage=[])
        results.append(story)
    return {"results": results, "hasMore": len(rows) > PAGE_SIZE and offset + PAGE_SIZE <= MAX_OFFSET}
