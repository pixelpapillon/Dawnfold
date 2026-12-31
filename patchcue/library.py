"""Local search over public stories, immutable versions and timed observations."""

import hashlib
import json
import re
import sqlite3
import time

from .core import DAY, Invalid

OBSERVATION_TABLE = "news_observation"
VERSION_TABLE = "news_library_version"
HISTORY_TABLE = "news_library_observation"
OBSERVATION_SQL = """
    CREATE TABLE IF NOT EXISTS news_observation (
        id TEXT NOT NULL PRIMARY KEY,
        observed_at INTEGER NOT NULL
    )
"""
VERSION_SQL = """
    CREATE TABLE IF NOT EXISTS news_library_version (
        version_id INTEGER PRIMARY KEY,
        id TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT '',
        content_hash TEXT NOT NULL,
        material TEXT NOT NULL,
        published_at INTEGER NOT NULL,
        summary_truncated INTEGER
    )
"""
HISTORY_SQL = """
    CREATE TABLE IF NOT EXISTS news_library_observation (
        observation_id INTEGER PRIMARY KEY,
        article_id TEXT NOT NULL,
        version_id INTEGER NOT NULL,
        observed_at INTEGER NOT NULL,
        last_seen INTEGER NOT NULL
    )
"""
VERSION_INDEX_NAME = "news_library_version_article"
VERSION_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS news_library_version_article "
    "ON news_library_version(id, source, version_id)"
)
VERSION_PUBLISHED_INDEX_NAME = "news_library_version_published"
VERSION_PUBLISHED_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS news_library_version_published "
    "ON news_library_version(published_at, id)"
)
HISTORY_ARTICLE_INDEX_NAME = "news_library_observation_article"
HISTORY_ARTICLE_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS news_library_observation_article "
    "ON news_library_observation(article_id, observed_at DESC, observation_id DESC)"
)
HISTORY_TIME_INDEX_NAME = "news_library_observation_time"
HISTORY_TIME_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS news_library_observation_time "
    "ON news_library_observation(observed_at, observation_id)"
)
METADATA_SQL = (
    OBSERVATION_SQL,
    VERSION_SQL,
    HISTORY_SQL,
    VERSION_INDEX_SQL,
    VERSION_PUBLISHED_INDEX_SQL,
    HISTORY_ARTICLE_INDEX_SQL,
    HISTORY_TIME_INDEX_SQL,
)
TABLES = frozenset({
    "news_library",
    OBSERVATION_TABLE,
    VERSION_TABLE,
    HISTORY_TABLE,
    "news_library_fts",
    "news_library_fts_data",
    "news_library_fts_idx",
    "news_library_fts_docsize",
    "news_library_fts_config",
})
FIELDS = ("id", "title", "summary", "at", "url", "source", "topics", "kind")
PAGE_SIZE = 20
MAX_OFFSET = 10_000
OBSERVATION_LOOKBACK = 7 * DAY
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
ARCHIVE_SQL = """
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
"""
ARCHIVE_INDEX_SQL = "CREATE INDEX IF NOT EXISTS news_library_recent ON news_library(at DESC, id)"


def initialize_metadata(conn):
    """Create the observation/version schema without touching the archive."""
    for statement in METADATA_SQL:
        conn.execute(statement)


def initialize(conn):
    """Create the archive, returning whether this connection supports FTS5."""
    conn.execute(ARCHIVE_SQL)
    conn.execute(ARCHIVE_INDEX_SQL)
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
    initialize_metadata(conn)
    return True


def _table_exists(conn, name):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,),
    ).fetchone() is not None


def _observations_exist(conn):
    return _table_exists(conn, OBSERVATION_TABLE)


def _ensure_metadata(conn):
    if not (_observations_exist(conn)
            and _table_exists(conn, VERSION_TABLE)
            and _table_exists(conn, HISTORY_TABLE)):
        initialize_metadata(conn)


def _material_json(fields):
    material = {name: fields[name] for name in FIELDS}
    material["topics"] = list(material["topics"])
    return json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _content_hash(material):
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _record(story):
    fields = {name: story[name] for name in FIELDS}
    fields["topics"] = list(fields["topics"])
    truncated = story.get("summaryTruncated")
    return {"fields": fields, "truncated": truncated if type(truncated) is bool else None}


def _load_existing(conn, ids):
    """Return existing archive IDs and parsed current projections."""
    existing_ids = set()
    existing_rows = {}
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(f"""
            SELECT id, title, summary, at, url, source, topics, kind
            FROM news_library WHERE id IN ({marks})
        """, chunk):
            existing_ids.add(row[0])
            try:
                topics = json.loads(row[6])
            except (TypeError, ValueError):
                continue
            if not isinstance(topics, list):
                continue
            fields = dict(zip(FIELDS, row))
            fields["topics"] = topics
            existing_rows[fields["id"]] = fields
    return existing_ids, existing_rows


def _primary(fields):
    return (fields["title"], fields["summary"], fields["at"],
            fields["url"], fields["kind"])


def _dedupe(records, existing_rows):
    """Choose one stable record per article ID.

    A repeated ID inside one feed keeps the last copy for compatibility.
    Cross-feed copies choose the lexicographically lowest feed-specific
    source, or the already archived winner, so refresh order never churns
    sources or versions.
    """
    groups = {}
    order = []
    for record in records:
        ident = record["fields"]["id"]
        if ident not in groups:
            groups[ident] = []
            order.append(ident)
        groups[ident].append(record)
    chosen = []
    for ident in order:
        candidates = groups[ident]
        sources = {record["fields"]["source"] for record in candidates}
        existing = existing_rows.get(ident)
        if len(sources) == 1:
            record = candidates[-1]
        elif existing is not None and existing["source"] in sources:
            record = [item for item in candidates
                      if item["fields"]["source"] == existing["source"]][-1]
        else:
            winner = min(sources)
            record = [item for item in candidates
                      if item["fields"]["source"] == winner][-1]
        if (existing is not None
                and _primary(record["fields"]) == _primary(existing)
                and record["fields"]["source"] != existing["source"]):
            fields = {name: existing[name] for name in FIELDS}
            fields["topics"] = list(fields["topics"])
            record = {"fields": fields, "truncated": record["truncated"]}
        chosen.append(record)
    return chosen


def _insert_version(conn, ident, source, material, truncated, published_at):
    digest = _content_hash(material)
    cursor = conn.execute(f"""
        INSERT INTO {VERSION_TABLE}
            (id, source, content_hash, material, published_at, summary_truncated)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (ident, source, digest, material, published_at,
          None if truncated is None else int(truncated)))
    return cursor.lastrowid


def _latest_observation(conn, ident, source):
    return conn.execute(f"""
        SELECT h.observation_id, h.version_id, h.last_seen
        FROM {HISTORY_TABLE} AS h
        JOIN {VERSION_TABLE} AS v ON v.version_id = h.version_id
        WHERE h.article_id = ? AND v.source = ?
        ORDER BY h.observed_at DESC, h.observation_id DESC LIMIT 1
    """, (ident, source)).fetchone()


def _record_versions(conn, records, *, observe, stamp, existing_rows):
    accepted = []
    for record in records:
        fields = record["fields"]
        ident, source = fields["id"], fields["source"]
        previous_observation = _latest_observation(conn, ident, source) if observe else None
        if previous_observation is not None and stamp < previous_observation[2]:
            continue
        accepted.append(record)
        material = _material_json(fields)
        truncated = record["truncated"]
        previous = conn.execute(f"""
            SELECT version_id, material, content_hash, summary_truncated
            FROM {VERSION_TABLE} WHERE id = ? AND source = ?
            ORDER BY version_id DESC LIMIT 1
        """, (ident, source)).fetchone()
        existing = existing_rows.get(ident)
        if previous is None and existing is not None and existing["source"] == source:
            existing_material = _material_json(existing)
            if existing_material != material:
                _insert_version(conn, ident, source, existing_material, None, existing["at"])
        if (previous is None or previous[1] != material or previous[2] != _content_hash(material)
                or (truncated is not None and previous[3] != int(truncated))):
            version_id = _insert_version(conn, ident, source, material, truncated, fields["at"])
        else:
            version_id = previous[0]
        if not observe:
            continue
        if previous_observation is None or previous_observation[1] != version_id:
            conn.execute(f"""
                INSERT INTO {HISTORY_TABLE}
                    (article_id, version_id, observed_at, last_seen)
                VALUES (?, ?, ?, ?)
            """, (ident, version_id, stamp, stamp))
        elif stamp > previous_observation[2]:
            conn.execute(
                f"UPDATE {HISTORY_TABLE} SET last_seen = ? WHERE observation_id = ?",
                (stamp, previous_observation[0]),
            )
    return accepted


def put(conn, stories, observed_at=None, *, observe=True):
    """Upsert stories and atomically record immutable versions and observations.

    Existing rows without observation metadata stay unknown in the legacy
    first-observation projection. ``observe=False`` imports archive/version
    material without timed observation rows. Consecutive identical refreshes
    advance the last-seen time of the current observation instead of creating
    a duplicate version.
    """
    if observed_at is not None and (type(observed_at) is not int or observed_at < 0):
        raise Invalid("Observation time must be a non-negative integer.")
    per_feed = {(story["id"], story["source"]): _record(story) for story in stories}
    if not per_feed:
        return
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    ids = list(dict.fromkeys(ident for ident, _ in per_feed))
    existing_ids, existing_rows = _load_existing(conn, ids)
    _ensure_metadata(conn)
    stamp = int(time.time()) if observed_at is None else observed_at
    records = _record_versions(conn, (per_feed[key] for key in sorted(per_feed)),
                               observe=observe, stamp=stamp, existing_rows=existing_rows)
    records = _dedupe(records, existing_rows)
    rows = [
        (
            record["fields"]["id"], record["fields"]["title"], record["fields"]["summary"],
            record["fields"]["at"], record["fields"]["url"], record["fields"]["source"],
            json.dumps(record["fields"]["topics"]), record["fields"]["kind"],
        )
        for record in records
    ]
    conn.executemany("""
        INSERT INTO news_library(id, title, summary, at, url, source, topics, kind)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            title = excluded.title, summary = excluded.summary, at = excluded.at,
            url = excluded.url, source = excluded.source, topics = excluded.topics,
            kind = excluded.kind
    """, rows)
    fresh = [record["fields"]["id"] for record in records
             if observe and record["fields"]["id"] not in existing_ids]
    if fresh:
        conn.executemany(
            "INSERT OR IGNORE INTO news_observation(id, observed_at) VALUES (?, ?)",
            ((ident, stamp) for ident in fresh),
        )


def seed_versions(conn):
    """Create unknown-observation version material for existing archive rows."""
    _ensure_metadata(conn)
    rows = conn.execute(f"""
        SELECT a.id, a.title, a.summary, a.at, a.url, a.source, a.topics, a.kind
        FROM news_library AS a
        WHERE NOT EXISTS (
            SELECT 1 FROM {VERSION_TABLE} AS v WHERE v.id = a.id AND v.source = a.source
        )
    """)
    for row in rows:
        try:
            fields = story_from_row(row)
        except (TypeError, ValueError):
            continue
        if not isinstance(fields["topics"], list):
            continue
        _insert_version(
            conn, fields["id"], fields["source"], _material_json(fields), None, fields["at"],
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


def _decode_version(row, expected_ident, *, cutoff=None):
    (observation_id, version_id, observed_at, last_seen, version_article, material_json,
     content_hash, published_at, truncated, source) = row
    if (not isinstance(version_article, str) or version_article != expected_ident
            or type(observation_id) is not int or type(version_id) is not int
            or type(observed_at) is not int
            or type(last_seen) is not int or observed_at < 0
            or last_seen < observed_at or type(published_at) is not int
            or truncated not in (None, 0, 1)):
        raise Invalid("This news database contains unreadable data.")
    try:
        if not isinstance(material_json, str) or not isinstance(content_hash, str):
            raise ValueError
        if hashlib.sha256(material_json.encode("utf-8")).hexdigest() != content_hash:
            raise ValueError
        material = json.loads(material_json)
    except (TypeError, ValueError, RecursionError, OverflowError) as error:
        raise Invalid("This news database contains unreadable data.") from error
    if (not isinstance(material, dict) or set(material) != set(FIELDS)
            or material.get("id") != expected_ident
            or material.get("at") != published_at
            or not isinstance(material.get("title"), str)
            or not isinstance(material.get("summary"), str)
            or type(material.get("at")) is not int
            or not isinstance(material.get("url"), str)
            or not isinstance(source, str) or material.get("source") != source
            or not isinstance(material.get("kind"), str)
            or not isinstance(material.get("topics"), list)
            or not all(isinstance(topic, str) for topic in material["topics"])):
        raise Invalid("This news database contains unreadable data.")
    story = {name: material[name] for name in FIELDS}
    story["observationId"] = observation_id
    story["versionId"] = int(version_id)
    story["observedAt"] = int(observed_at)
    story["summaryTruncated"] = None if truncated is None else bool(truncated)
    story["firstSeen"] = int(observed_at)
    story["lastSeen"] = last_seen if cutoff is None else min(last_seen, cutoff)
    return story


def observations(conn, ident, *, source=None, before=None, limit=12):
    """Return newest-first immutable observations for one archived article.

    ``versionId`` is the stable integer primary key of
    ``news_library_version``. ``observedAt`` is when that version was first
    observed and ``lastSeen`` advances on consecutive identical refreshes.
    Legacy rows without known truncation metadata return ``summaryTruncated``
    as ``None``.
    """
    if not isinstance(ident, str):
        raise Invalid("Invalid story ID.")
    if source is not None and not isinstance(source, str):
        raise Invalid("Invalid story source.")
    if before is not None and (type(before) is not int or before < 0):
        raise Invalid("Observation cutoff must be a non-negative integer.")
    if type(limit) is not int or not 0 <= limit <= 1000:
        raise Invalid("Invalid observation limit.")
    has_versions = _table_exists(conn, VERSION_TABLE)
    has_history = _table_exists(conn, HISTORY_TABLE)
    if not has_versions and not has_history:
        return []
    if not (has_versions and has_history):
        raise Invalid("This news database contains unreadable data.")
    if limit == 0:
        return []
    where = "h.article_id = ?"
    params = [ident]
    if source is not None:
        where += " AND v.source = ?"
        params.append(source)
    if before is not None:
        where += " AND h.observed_at < ?"
        params.append(before)
    params.append(limit)
    rows = conn.execute(f"""
        SELECT h.observation_id, h.version_id, h.observed_at, h.last_seen,
               v.id, v.material, v.content_hash, v.published_at, v.summary_truncated, v.source
        FROM {HISTORY_TABLE} AS h
        LEFT JOIN {VERSION_TABLE} AS v ON v.version_id = h.version_id
        WHERE {where}
        ORDER BY h.observed_at DESC, h.observation_id DESC
        LIMIT ?
    """, params).fetchall()
    cutoff = None if before is None else before - 1
    return [_decode_version(row, ident, cutoff=cutoff) for row in rows]


def observed_versions(conn, start, end):
    """Return chronological version observations received in a bounded window.

    Include observations received by ``end``, with a seven-day lookback before
    ``start`` on either the receipt or publication timeline. Each change has
    a separate observation. Repeated identical refreshes advance ``lastSeen``.
    """
    if type(start) is not int or type(end) is not int or start < 0 or end < 0:
        raise Invalid("Observation bounds must be non-negative integers.")
    if start > end:
        return []
    has_versions = _table_exists(conn, VERSION_TABLE)
    has_history = _table_exists(conn, HISTORY_TABLE)
    if not has_versions and not has_history:
        return []
    if not (has_versions and has_history):
        raise Invalid("This news database contains unreadable data.")
    oldest = start - OBSERVATION_LOOKBACK
    rows = conn.execute(f"""
        WITH selected AS (
            SELECT observation_id FROM {HISTORY_TABLE} WHERE observed_at BETWEEN ? AND ?
            UNION ALL
            SELECT h.observation_id FROM {VERSION_TABLE} AS v
            JOIN {HISTORY_TABLE} AS h ON h.article_id = v.id AND h.version_id = v.version_id
            WHERE v.published_at BETWEEN ? AND ? AND h.observed_at < ?
        )
        SELECT h.observation_id, h.version_id, h.observed_at, h.last_seen,
               v.id, v.material, v.content_hash, v.published_at, v.summary_truncated, v.source,
               h.article_id
        FROM selected
        JOIN {HISTORY_TABLE} AS h USING (observation_id)
        LEFT JOIN {VERSION_TABLE} AS v ON v.version_id = h.version_id
        ORDER BY h.observed_at ASC, h.observation_id ASC
    """, (max(0, oldest), end, oldest, end, oldest)).fetchall()
    return [_decode_version(row[:-1], row[-1], cutoff=end) for row in rows]


def prune_versions(conn, cutoff, *, protected=()):
    """Trim old change history, retaining current material and protected version IDs."""
    if type(cutoff) is not int or cutoff < 0:
        raise Invalid("Observation bounds must be non-negative integers.")
    protected_ids = json.dumps(sorted({value for value in protected if type(value) is int}))
    conn.execute(f"""
        WITH ranked AS (
            SELECT h.observation_id, ROW_NUMBER() OVER (
                PARTITION BY h.article_id, v.source
                ORDER BY h.observed_at DESC, h.observation_id DESC
            ) AS position
            FROM {HISTORY_TABLE} AS h
            JOIN {VERSION_TABLE} AS v ON v.version_id = h.version_id
        )
        DELETE FROM {HISTORY_TABLE}
        WHERE last_seen < ? AND version_id NOT IN (SELECT value FROM json_each(?))
          AND observation_id IN (SELECT observation_id FROM ranked WHERE position > 1)
    """, (cutoff, protected_ids))
    conn.execute(f"""
        DELETE FROM {VERSION_TABLE}
        WHERE version_id NOT IN (SELECT value FROM json_each(?))
          AND version_id NOT IN (SELECT version_id FROM {HISTORY_TABLE})
          AND version_id NOT IN (
              SELECT MAX(version_id) FROM {VERSION_TABLE} GROUP BY id, source
          )
    """, (protected_ids,))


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
