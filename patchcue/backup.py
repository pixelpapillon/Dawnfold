"""Online SQLite backup and validated restore for the Dawnfold news database."""

import hashlib
import json
import os
import re
import sqlite3
import tempfile
import time
from contextlib import closing
from pathlib import Path

from . import library
from .core import Invalid

LIBRARY_COLUMNS = (
    ("id", "TEXT"),
    ("title", "TEXT"),
    ("summary", "TEXT"),
    ("at", "INTEGER"),
    ("url", "TEXT"),
    ("source", "TEXT"),
    ("topics", "TEXT"),
    ("kind", "TEXT"),
)
VERSION_COLUMNS = [
    ("version_id", "INTEGER", 1),
    ("id", "TEXT", 0),
    ("source", "TEXT", 0),
    ("content_hash", "TEXT", 0),
    ("material", "TEXT", 0),
    ("published_at", "INTEGER", 0),
    ("summary_truncated", "INTEGER", 0),
]
HISTORY_COLUMNS = [
    ("observation_id", "INTEGER", 1),
    ("article_id", "TEXT", 0),
    ("version_id", "INTEGER", 0),
    ("observed_at", "INTEGER", 0),
    ("last_seen", "INTEGER", 0),
]
STATE_SQL = "CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT)"
LIBRARY_TABLE_TEMPLATES = (
    """
    CREATE TABLE news_library (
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
    """,
    """
    CREATE TABLE news_library (
        id TEXT NOT NULL UNIQUE,
        title TEXT NOT NULL,
        summary TEXT NOT NULL,
        at INTEGER NOT NULL,
        url TEXT NOT NULL,
        source TEXT NOT NULL,
        topics TEXT NOT NULL,
        kind TEXT NOT NULL
    )
    """,
)
LIBRARY_ID_CONSTRAINTS = (
    "id TEXT NOT NULL UNIQUE",
    "id TEXT UNIQUE NOT NULL",
    "id TEXT UNIQUE",
    "id TEXT PRIMARY KEY",
    "id TEXT NOT NULL PRIMARY KEY",
    "id TEXT PRIMARY KEY NOT NULL",
)
FTS_TABLES = frozenset({
    "news_library_fts",
    "news_library_fts_data",
    "news_library_fts_idx",
    "news_library_fts_docsize",
    "news_library_fts_config",
})
FTS_SQL = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS news_library_fts "
    "USING fts5(title, summary, content='news_library', content_rowid='rowid')"
)
INDEX_SQL = "CREATE INDEX IF NOT EXISTS news_library_recent ON news_library(at DESC, id)"
VNEXT_INDEXES = {
    library.VERSION_INDEX_NAME: library.VERSION_INDEX_SQL,
    library.VERSION_PUBLISHED_INDEX_NAME: library.VERSION_PUBLISHED_INDEX_SQL,
    library.HISTORY_ARTICLE_INDEX_NAME: library.HISTORY_ARTICLE_INDEX_SQL,
    library.HISTORY_TIME_INDEX_NAME: library.HISTORY_TIME_INDEX_SQL,
}
AUTO_INDEX = re.compile(
    r"sqlite_autoindex_(?:news_state_1|news_library_1|news_observation_1|"
    r"news_library_fts_(?:data|idx|docsize|config)_\d+)"
)
LEGACY_SCHEMA_VERSION = 1
ARCHIVE_SCHEMA_VERSION = 2
VERSION_SCHEMA_VERSION = 3


def _compact(sql):
    compact = "".join(str(sql or "").split()).lower().rstrip(";")
    return compact.replace("ifnotexists", "", 1)


STATE_SCHEMA = _compact(STATE_SQL)
LIBRARY_SCHEMAS = frozenset(
    _compact(template.replace("id TEXT NOT NULL UNIQUE", constraint, 1))
    for template in LIBRARY_TABLE_TEMPLATES
    for constraint in LIBRARY_ID_CONSTRAINTS
)


def _plain_table_sql(sql):
    return _compact(sql).startswith("createtable")


def _columns(conn, name):
    rows = conn.execute(f"PRAGMA table_xinfo({name})").fetchall()
    if any(row[6] for row in rows):
        return None
    return [(row[1], (row[2] or "").upper(), row[5]) for row in rows]


def _legacy_stories(conn):
    stored = dict(conn.execute("SELECT key, value FROM news_state"))
    try:
        cache = json.loads(stored.get("cache", "{}"))
        saved = json.loads(stored.get("saved", "{}"))
    except (TypeError, ValueError, RecursionError, OverflowError) as error:
        raise Invalid("This backup contains unreadable data.") from error
    if not isinstance(cache, dict) or not isinstance(saved, dict):
        raise Invalid("This backup contains unreadable data.")
    stories = []
    for feed in cache.values():
        if not isinstance(feed, dict):
            raise Invalid("This backup contains unreadable data.")
        cached = feed.get("stories", [])
        if not isinstance(cached, list):
            raise Invalid("This backup contains unreadable data.")
        stories.extend(cached)
    stories.extend(saved.values())
    for story in stories:
        if not isinstance(story, dict) or any(field not in story for field in library.FIELDS):
            raise Invalid("This backup contains unreadable data.")
    return stories


def _validate_legacy_schema(conn, tables, indexes, triggers):
    if "news_library" in tables:
        raise Invalid("Backup database version is not supported.")
    if set(tables) != {"news_state"}:
        raise Invalid("Backup contains an unexpected database object.")
    if _compact(tables["news_state"]) != STATE_SCHEMA:
        raise Invalid("Backup is missing the essential news_state schema.")
    if _columns(conn, "news_state") != [
        ("key", "TEXT", 1),
        ("value", "TEXT", 0),
    ]:
        raise Invalid("Backup is missing the essential news_state schema.")
    if set(indexes) - {"sqlite_autoindex_news_state_1"}:
        raise Invalid("Backup contains an unexpected database object.")
    if triggers:
        raise Invalid("Backup contains an unexpected database object.")
    conn.execute("SELECT key, value FROM news_state LIMIT 0").fetchall()


def _validate_version_data(conn):
    for ident, source, content_hash, material_json, published_at, truncated in conn.execute(
        f"SELECT id, source, content_hash, material, published_at, summary_truncated "
        f"FROM {library.VERSION_TABLE}"
    ):
        try:
            if (not isinstance(ident, str) or not isinstance(content_hash, str)
                    or not isinstance(material_json, str)
                    or type(published_at) is not int
                    or (truncated is not None and truncated not in (0, 1))):
                raise ValueError
            if hashlib.sha256(material_json.encode("utf-8")).hexdigest() != content_hash:
                raise ValueError
            material = json.loads(material_json)
        except (TypeError, ValueError, RecursionError, OverflowError) as error:
            raise Invalid("Backup contains inconsistent article version data.") from error
        if (not isinstance(material, dict) or set(material) != set(library.FIELDS)
                or material.get("id") != ident
                or material.get("at") != published_at
                or not isinstance(material.get("title"), str)
                or not isinstance(material.get("summary"), str)
                or type(material.get("at")) is not int
                or not isinstance(material.get("url"), str)
                or not isinstance(source, str) or material.get("source") != source
                or not isinstance(material.get("kind"), str)
                or not isinstance(material.get("topics"), list)
                or not all(isinstance(topic, str) for topic in material["topics"])):
            raise Invalid("Backup contains inconsistent article version data.")
    bad_history = conn.execute(f"""
        SELECT 1 FROM {library.HISTORY_TABLE}
        WHERE typeof(observation_id) != 'integer'
           OR typeof(article_id) != 'text'
           OR typeof(version_id) != 'integer'
           OR typeof(observed_at) != 'integer'
           OR typeof(last_seen) != 'integer'
           OR observed_at < 0 OR last_seen < observed_at
        LIMIT 1
    """).fetchone()
    if bad_history is not None:
        raise Invalid("Backup contains inconsistent article version data.")
    inconsistent = conn.execute(f"""
        SELECT 1 FROM {library.HISTORY_TABLE} AS h
        LEFT JOIN {library.VERSION_TABLE} AS v
            ON v.version_id = h.version_id AND v.id = h.article_id
        WHERE v.version_id IS NULL LIMIT 1
    """).fetchone()
    if inconsistent is not None:
        raise Invalid("Backup contains inconsistent article version data.")


def _validate_archive_schema(conn, tables, indexes, triggers, *, allow_vnext):
    if "news_state" not in tables or not _plain_table_sql(tables["news_state"]):
        raise Invalid("Backup is missing the essential news_state schema.")
    if "news_library" not in tables or not _plain_table_sql(tables["news_library"]):
        raise Invalid("This backup is missing the news archive.")
    has_fts = "news_library_fts" in tables
    has_observation = library.OBSERVATION_TABLE in tables
    has_versions = library.VERSION_TABLE in tables
    has_history = library.HISTORY_TABLE in tables
    if has_versions != has_history:
        raise Invalid("Backup contains an unexpected database object.")
    has_vnext = has_versions and has_history
    if has_vnext and not allow_vnext:
        raise Invalid("Backup contains an unexpected database object.")
    allowed_tables = {"news_state", "news_library"}
    if has_observation:
        allowed_tables.add(library.OBSERVATION_TABLE)
    if has_vnext:
        allowed_tables |= {library.VERSION_TABLE, library.HISTORY_TABLE}
    if has_fts:
        allowed_tables |= FTS_TABLES
    if set(tables) - allowed_tables:
        raise Invalid("Backup contains an unexpected database object.")
    if _compact(tables["news_state"]) != STATE_SCHEMA:
        raise Invalid("Backup is missing the essential news_state schema.")
    if _compact(tables["news_library"]) not in LIBRARY_SCHEMAS:
        raise Invalid("This backup is missing the news archive.")
    if has_observation and (
        not _plain_table_sql(tables[library.OBSERVATION_TABLE])
        or _compact(tables[library.OBSERVATION_TABLE]) != _compact(library.OBSERVATION_SQL)
        or _columns(conn, library.OBSERVATION_TABLE) != [
            ("id", "TEXT", 1),
            ("observed_at", "INTEGER", 0),
        ]
    ):
        raise Invalid("Backup contains an unexpected database object.")
    if has_vnext and (
        not _plain_table_sql(tables[library.VERSION_TABLE])
        or _compact(tables[library.VERSION_TABLE]) != _compact(library.VERSION_SQL)
        or _columns(conn, library.VERSION_TABLE) != VERSION_COLUMNS
        or not _plain_table_sql(tables[library.HISTORY_TABLE])
        or _compact(tables[library.HISTORY_TABLE]) != _compact(library.HISTORY_SQL)
        or _columns(conn, library.HISTORY_TABLE) != HISTORY_COLUMNS
    ):
        raise Invalid("Backup contains an unexpected database object.")
    state_columns = _columns(conn, "news_state")
    if state_columns != [
        ("key", "TEXT", 1),
        ("value", "TEXT", 0),
    ]:
        raise Invalid("Backup is missing the essential news_state schema.")
    library_columns = _columns(conn, "news_library")
    library_names = (
        None if library_columns is None
        else [(name, kind) for name, kind, _ in library_columns]
    )
    if library_names not in (
        list(LIBRARY_COLUMNS),
        [("rowid", "INTEGER"), *LIBRARY_COLUMNS],
    ):
        raise Invalid("This backup is missing the news archive.")
    for name, sql in indexes.items():
        if name == "news_library_recent":
            if _compact(sql) != _compact(INDEX_SQL):
                raise Invalid("Backup contains an unexpected database object.")
        elif name in VNEXT_INDEXES and has_vnext:
            if _compact(sql) != _compact(VNEXT_INDEXES[name]):
                raise Invalid("Backup contains an unexpected database object.")
        elif not AUTO_INDEX.fullmatch(name):
            raise Invalid("Backup contains an unexpected database object.")
    if triggers:
        if not has_fts or set(triggers) - set(library.TRIGGERS):
            raise Invalid("Backup contains an unexpected database object.")
        for name, sql in triggers.items():
            expected = _compact(
                f"CREATE TRIGGER IF NOT EXISTS {name} {library.TRIGGERS[name]}"
            )
            if _compact(sql) != expected:
                raise Invalid("Backup contains an unexpected database object.")
    if has_fts:
        if (not FTS_TABLES <= set(tables)
                or _compact(tables["news_library_fts"]) != _compact(FTS_SQL)):
            raise Invalid("This backup is missing the news archive.")
        conn.execute("SELECT rowid, title, summary FROM news_library_fts LIMIT 0").fetchall()
    if has_observation:
        conn.execute(
            f"SELECT id, observed_at FROM {library.OBSERVATION_TABLE} LIMIT 0"
        ).fetchall()
    if has_vnext:
        conn.execute(
            f"SELECT version_id, id, content_hash, material, published_at, "
            f"summary_truncated FROM {library.VERSION_TABLE} LIMIT 0"
        ).fetchall()
        conn.execute(
            f"SELECT observation_id, article_id, version_id, observed_at, last_seen "
            f"FROM {library.HISTORY_TABLE} LIMIT 0"
        ).fetchall()
        _validate_version_data(conn)
    conn.execute("SELECT rowid FROM news_library LIMIT 0").fetchall()


def _validate_schema(conn, legacy=False, allow_vnext=False):
    objects = conn.execute(
        "SELECT type, name, sql FROM sqlite_master"
    ).fetchall()
    tables = {}
    indexes = {}
    triggers = {}
    for kind, name, sql in objects:
        if kind == "table":
            tables[name] = sql
        elif kind == "index":
            indexes[name] = sql
        elif kind == "trigger":
            triggers[name] = sql
        else:
            raise Invalid("Backup contains an unexpected database object.")
    if legacy:
        _validate_legacy_schema(conn, tables, indexes, triggers)
        return
    _validate_archive_schema(
        conn, tables, indexes, triggers, allow_vnext=allow_vnext,
    )


def _open_readonly(path):
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(path)
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30.0)
    conn.execute("PRAGMA trusted_schema = OFF")
    return conn


def _validate(conn, application_id, max_version):
    if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise Invalid("Backup failed SQLite integrity check.")
    if conn.execute("PRAGMA application_id").fetchone()[0] != application_id:
        raise Invalid("Backup belongs to a different application.")
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version == LEGACY_SCHEMA_VERSION:
        _validate_schema(conn, legacy=True)
    elif version == ARCHIVE_SCHEMA_VERSION and max_version >= ARCHIVE_SCHEMA_VERSION:
        _validate_schema(conn, allow_vnext=max_version == ARCHIVE_SCHEMA_VERSION)
    elif version == VERSION_SCHEMA_VERSION and max_version >= VERSION_SCHEMA_VERSION:
        _validate_schema(conn, allow_vnext=True)
    else:
        raise Invalid("Backup database version is not supported.")
    return version


def validate(source, application_id, max_version):
    try:
        with closing(_open_readonly(source)) as conn:
            _validate(conn, application_id, max_version)
    except sqlite3.DatabaseError as error:
        raise Invalid("This backup is damaged or unreadable.") from error


def _prepare_temp(parent, name):
    fd, temp_name = tempfile.mkstemp(prefix=f".{name}.", suffix=".tmp", dir=parent)
    os.close(fd)
    return Path(temp_name)


def _copy_database(source, destination):
    with closing(_open_readonly(source)) as src, closing(
        sqlite3.connect(destination, isolation_level=None)
    ) as dst:
        src.execute("BEGIN")
        src.backup(dst)
        dst.execute("PRAGMA journal_mode = DELETE")


def migrate(conn, version, max_version):
    """Create the current schema and migrate older archives without backdating."""
    indexed = library.initialize(conn)
    if max_version >= VERSION_SCHEMA_VERSION:
        library.initialize_metadata(conn)
    if version < max_version:
        if version < ARCHIVE_SCHEMA_VERSION:
            library.put(conn, _legacy_stories(conn), observe=False)
        elif version == ARCHIVE_SCHEMA_VERSION and max_version >= VERSION_SCHEMA_VERSION:
            library.seed_versions(conn)
        conn.execute(f"PRAGMA user_version = {int(max_version)}")
    return indexed


def _sync_file(path):
    try:
        fd = os.open(path, os.O_RDWR)
    except OSError:
        return
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _sync_directory(path):
    if os.name == "nt" or not hasattr(os, "O_DIRECTORY"):
        return
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return
    try:
        try:
            os.fsync(fd)
        except OSError:
            pass
    finally:
        os.close(fd)


def backup(path, destination):
    source = Path(path)
    destination = Path(destination)
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"Backup already exists: {destination}")
    if not source.is_file():
        raise FileNotFoundError(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = _prepare_temp(destination.parent, destination.name)
    try:
        try:
            _copy_database(source, temp)
        except sqlite3.DatabaseError as error:
            raise Invalid("This database could not be backed up safely.") from error
        with closing(_open_readonly(temp)) as check:
            if check.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise Invalid("Backup failed SQLite integrity check.")
        _sync_file(temp)
        os.link(temp, destination)
        _sync_directory(destination.parent)
    finally:
        temp.unlink(missing_ok=True)


def _install_copy(target, source):
    with closing(sqlite3.connect(target, timeout=30.0)) as dst:
        source.backup(dst)


def _replace_or_copy(temp, target, source):
    if any(Path(f"{target}{suffix}").exists() for suffix in ("-wal", "-shm")):
        _install_copy(target, source)
        return
    if os.name != "nt":
        os.replace(temp, target)
        return
    deadline = time.monotonic() + 1.0
    while True:
        try:
            os.replace(temp, target)
            return
        except PermissionError as error:
            if time.monotonic() < deadline:
                time.sleep(0.05)
                continue
            try:
                _install_copy(target, source)
            except sqlite3.Error:
                raise error
            return


def _upgrade_copy(conn, version, max_version):
    conn.execute("BEGIN IMMEDIATE")
    try:
        migrate(conn, version, max_version)
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def _restore(path, source, application_id, max_version):
    target = Path(path)
    source = Path(source)
    try:
        with closing(_open_readonly(source)) as src:
            if target.exists() and target.samefile(source):
                raise ValueError("Source and target must be different databases.")
            src.execute("BEGIN")
            version = _validate(src, application_id, max_version)
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = _prepare_temp(target.parent, f"{target.name}.restore")
            try:
                with closing(sqlite3.connect(temp, isolation_level=None)) as dst:
                    src.backup(dst)
                    dst.execute("PRAGMA journal_mode = DELETE")
                    if version < max_version:
                        _upgrade_copy(dst, version, max_version)
                with closing(_open_readonly(temp)) as check:
                    _validate(check, application_id, max_version)
                _sync_file(temp)
                _replace_or_copy(temp, target, src)
            finally:
                temp.unlink(missing_ok=True)
    except sqlite3.DatabaseError as error:
        raise Invalid("This backup is damaged or unreadable.") from error


def restore(path, source, application_id, max_version):
    return _restore(path, source, application_id, max_version)
