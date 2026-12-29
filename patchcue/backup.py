"""Online SQLite backup and validated restore for the Dawnfold news database."""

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
AUTO_INDEX = re.compile(
    r"sqlite_autoindex_(?:news_state_1|news_library_1|news_observation_1|"
    r"news_library_fts_(?:data|idx|docsize|config)_\d+)"
)
LEGACY_SCHEMA_VERSION = 1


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


def _validate_schema(conn, legacy=False):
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
    if "news_state" not in tables or not _plain_table_sql(tables["news_state"]):
        raise Invalid("Backup is missing the essential news_state schema.")
    if legacy:
        _validate_legacy_schema(conn, tables, indexes, triggers)
        return
    if "news_library" not in tables or not _plain_table_sql(tables["news_library"]):
        raise Invalid("This backup is missing the news archive.")
    has_fts = "news_library_fts" in tables
    has_observation = library.OBSERVATION_TABLE in tables
    allowed_tables = {"news_state", "news_library"}
    if has_observation:
        allowed_tables.add(library.OBSERVATION_TABLE)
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
    conn.execute("SELECT rowid FROM news_library LIMIT 0").fetchall()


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
    elif version == max_version:
        _validate_schema(conn)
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
    """Create the archive schema and import legacy cached and saved stories."""
    indexed = library.initialize(conn)
    if version < max_version:
        library.put(conn, _legacy_stories(conn), observe=False)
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
