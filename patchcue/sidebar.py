"""Loopback server for the news sidebar and its local reading state."""

import json
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import closing
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import (
    activity,
    backup,
    connectors,
    editor_tasks,
    editorial,
    event_links,
    library,
    model_settings,
    reading,
    selection,
)
from .core import DAY, Invalid
from .news import (
    ARCHIVED_SOURCES,
    DEFAULT_FEEDS,
    EXPLORATION,
    FEEDS,
    ISSUE_SIZE,
    TOPICS,
    WORLD_SLOTS,
    FeedFailure,
    collect,
    configured_feeds,
    group_stories,
    import_text,
    rank_topics,
)
from .publication import prior_coverage
from .retry import MAX_RETRY_AFTER, retry_delay

ASSETS = {
    "/": ("index.html", "text/html"),
    "/desktop": ("index.html", "text/html"),
    "/desk": ("desk.htm", "text/html"),
    "/desk.js": ("desk.js", "text/javascript"),
    "/desk.css": ("desk.css", "text/css"),
    "/panel.js": ("panel.js", "text/javascript"),
    "/model-panel.js": ("model-panel.js", "text/javascript"),
    "/report-panel.js": ("report-panel.js", "text/javascript"),
    "/layout.css": ("layout.css", "text/css"),
    "/receipt.css": ("receipt.css", "text/css"),
    "/receipt-paper.webp": ("receipt-paper.webp", "image/webp"),
}
DEFAULTS = {"topics": [], "muted": [], "explore": 1, "sources": DEFAULT_FEEDS}
MAX_INPUT = 2 * 1024 * 1024
MAX_NOTE_LENGTH = 4000
NEWS_DB_ID = 1346588238
NEWS_SCHEMA_VERSION = 3
ACTIVITY_INTERVAL = 180
REFRESH_HEARTBEAT = 60
REFRESH_RETRY_FLOOR = 1
SHUTDOWN_TIMEOUT = 1.0
LOCK_TIMEOUT = 30.0
_PATH_LOCKS = {}
_PATH_LOCKS_GUARD = threading.Lock()


class RollbackError(Invalid, RuntimeError):
    """Restore failed and the safety snapshot could not be recovered."""


class _DatabaseLock:
    """Reentrant lock shared by same-path sessions and other processes."""

    def __init__(self, path):
        self.lock_file = path.parent / f"{path.name}.lock"
        self.thread_lock = threading.RLock()
        self.depth = 0
        self.fd = None

    def __enter__(self):
        self.thread_lock.acquire()
        try:
            if self.depth == 0:
                self._lock_file()
            self.depth += 1
        except BaseException:
            self.thread_lock.release()
            raise
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            self.depth -= 1
            if self.depth == 0:
                self._unlock_file()
        finally:
            self.thread_lock.release()
        return False

    def _lock_file(self):
        self.lock_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_BINARY", 0)
        fd = os.open(self.lock_file, flags, 0o600)
        try:
            if os.name == "nt":
                import msvcrt
                deadline = time.monotonic() + LOCK_TIMEOUT
                while True:
                    os.lseek(fd, 0, os.SEEK_SET)
                    try:
                        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(0.01)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX)
        except BaseException:
            os.close(fd)
            raise
        self.fd = fd

    def _unlock_file(self):
        fd, self.fd = self.fd, None
        if fd is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _database_lock(path):
    resolved = Path(path).resolve()
    key = os.path.normcase(str(resolved))
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = _DatabaseLock(resolved)
            _PATH_LOCKS[key] = lock
        return lock


def default_state_path():
    base = Path(os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME")
                or Path.home() / ".local" / "share")
    return base / "PatchCue" / "news.sqlite3"


def preferences(payload):
    result = {}
    feeds = configured_feeds()
    for field, options in (("topics", TOPICS), ("muted", TOPICS), ("sources", feeds)):
        choice = payload.get(field)
        if not isinstance(choice, list) or any(
            not isinstance(key, str) or key not in options for key in choice
        ):
            raise Invalid("The settings contain an unknown option.")
        result[field] = list(dict.fromkeys(choice))
    level = payload.get("explore")
    if type(level) is not int or not 0 <= level <= 3:
        raise Invalid("Choose an exploration level from 0 to 3.")
    result["explore"] = level
    fill = payload.get("generalFill", False)
    if type(fill) is not bool:
        raise Invalid("Choose whether regular news may fill open places.")
    if fill:
        result["generalFill"] = True
    result["topics"] = [key for key in result["topics"] if key not in result["muted"]]
    terms = payload.get("keywords", [])
    if not isinstance(terms, list) or len(terms) > 12:
        raise Invalid("Follow up to 12 keywords or phrases.")
    keywords = {}
    for term in terms:
        if not isinstance(term, str) or not 2 <= len(term.strip()) <= 60 or not term.isprintable():
            raise Invalid("Each keyword or phrase must contain 2 to 60 characters.")
        clean = " ".join(term.split())
        keywords.setdefault(clean.casefold(), clean)
    if keywords:
        result["keywords"] = list(keywords.values())
    return result


def preview_level(payload):
    """Return the exploration level from a preview request with no extra fields."""
    if (not isinstance(payload, dict) or set(payload) != {"explore"}
            or type(payload["explore"]) is not int or not 0 <= payload["explore"] <= 3):
        raise Invalid("Choose an exploration level from 0 to 3.")
    return payload["explore"]


def _active_retry_at(item, now):
    """Return the stored retry deadline when it is plausible for the current clock.

    Deadlines further than ``MAX_RETRY_AFTER`` ahead can only come from a
    backward wall-clock jump or corrupt state; treating them as expired keeps a
    source from being blocked for years.
    """
    retry_at = (item or {}).get("retryAt", 0) or 0
    if retry_at > now + MAX_RETRY_AFTER:
        return 0
    return retry_at


def due_sources(state, now, force=False, today=None):
    """Return enabled source keys due for refresh, respecting per-source retry deadlines.

    ``force`` bypasses only the once-per-day gate: a source whose ``retryAt``
    (exponential backoff or server ``Retry-After``) is still in the future is
    skipped by both automatic and manual refreshes.
    """
    today = date.today().isoformat() if today is None else today
    checked_today = state.get("checked") == today
    checked = set(state.get("checked_sources", ())) if checked_today else set()
    cache = state.get("cache", {})
    available = configured_feeds()
    due = []
    for key in state.get("prefs", {}).get("sources", ()):
        if key not in available:
            continue
        cached = cache.get(key) or {}
        stored_retry_at = cached.get("retryAt", 0) or 0
        retry_at = _active_retry_at(cached, now)
        if retry_at > now:
            continue
        if force or not checked_today or key not in checked or stored_retry_at > 0:
            due.append(key)
    return due


def next_refresh_delay(state, now):
    """Return seconds until the earliest enabled source deadline, or None when idle."""
    enabled = state.get("prefs", {}).get("sources", ())
    if not enabled:
        return None
    today = date.today().isoformat()
    checked_today = state.get("checked") == today
    checked = set(state.get("checked_sources", ())) if checked_today else set()
    cache = state.get("cache", {})
    available = configured_feeds()
    deadlines = []
    for key in enabled:
        if key not in available:
            continue
        cached = cache.get(key) or {}
        stored_retry_at = cached.get("retryAt", 0) or 0
        retry_at = _active_retry_at(cached, now)
        if retry_at > now:
            deadlines.append(retry_at)
        elif stored_retry_at > 0 or not checked_today or key not in checked:
            return 0
    return max(0, min(deadlines) - now) if deadlines else None


def _schedule_signature(state):
    """Return the persisted scheduling fields used to detect refresh progress."""
    return (state.get("prefs", {}), state.get("cache", {}),
            state.get("checked", ""), state.get("checked_sources", []))


def _today():
    return date.today().isoformat()


class Newsroom:
    def __init__(self, path, collector=collect, adapters=None):
        self.path = path
        self.backup_dir = path.parent / "backups"
        self.collector = collector
        self.lock = _database_lock(path)
        self.refresh_lock = threading.Lock()
        self.adapters = connectors.ADAPTERS if adapters is None else adapters
        self.activity_lock = threading.Lock()
        self.model_slot = threading.BoundedSemaphore(1)
        self.model_key = None
        self.pending_review = None
        self.review_generation = 0
        self.model_generation = 0
        self.evidence_tasks = editor_tasks.Registry(ttl=300)
        self.evidence_input = None
        self.refresh_changed = threading.Event()
        self.refresh_after_restore = False
        with self.lock:
            self._initialize()

    def _initialize(self):
        path = self.path
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not path.exists():
            try:
                os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            except FileExistsError:
                pass
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            existing_id = conn.execute("PRAGMA application_id").fetchone()[0]
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )}
            if existing_id not in (0, NEWS_DB_ID) or tables - ({"news_state"} | library.TABLES):
                raise Invalid("Choose a dedicated Dawnfold news database.")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > NEWS_SCHEMA_VERSION:
                raise Invalid("Update Dawnfold to read this news database.")
            conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
            conn.execute("CREATE TABLE IF NOT EXISTS news_state (key TEXT PRIMARY KEY, value TEXT)")
            if version == 0:
                stored = dict(conn.execute("SELECT key, value FROM news_state"))
                if "prefs" in stored:
                    prefs = json.loads(stored["prefs"])
                    old_defaults = {"bbc", "dw", *ARCHIVED_SOURCES}
                    chosen = set(prefs["sources"])
                    if old_defaults <= chosen or (chosen and not chosen.intersection(FEEDS)):
                        prefs["sources"] = list(DEFAULT_FEEDS) + (["ted"] if "ted" in chosen else [])
                    else:
                        prefs["sources"] = [key for key in prefs["sources"] if key in FEEDS]
                    conn.execute("UPDATE news_state SET value = ? WHERE key = 'prefs'",
                                 (json.dumps(prefs),))
                conn.execute("DELETE FROM news_state WHERE key IN "
                             "('cache', 'checked', 'checked_sources', 'updated')")
            self.indexed = backup.migrate(conn, version, NEWS_SCHEMA_VERSION)

    def read(self):
        with self.lock, closing(sqlite3.connect(self.path)) as conn:
            state = self.read_state(conn)
        state["_active_grants"] = sorted(self._active_grants(state))
        return state

    @staticmethod
    def read_state(conn):
        state = {key: json.loads(value) for key, value in
                 conn.execute("SELECT key,value FROM news_state")}
        return {
            "prefs": DEFAULTS, "cache": {}, "saved": {}, "hidden": {}, "opened": {}, "less": {},
            "checked": "", "checked_sources": [], "updated": 0, "paused_connections": [],
            "activity_epochs": {}, "reading_feedback": {}, "tracked_stories": {},
            "daily_editions": {}, "edition_revisions": {}, **state,
        }

    def write(self, *, articles=(), observed_at=None, **changes):
        with self.lock, closing(sqlite3.connect(self.path)) as conn, conn:
            library.put(conn, articles, observed_at=observed_at)
            edition = changes.get("daily_editions", {}).get(_today())
            if edition and "committedAt" in edition:
                for story in edition["stories"]:
                    if "versionId" in story:
                        continue
                    for observed in library.observations(conn, story["id"], before=edition["committedAt"] + 1):
                        if all(story.get(key) == observed.get(key)
                               for key in ("title", "summary", "source", "at")):
                            story.update({key: observed[key] for key in
                                          ("versionId", "observedAt", "observationId", "summaryTruncated")
                                          if key in observed})
                            break
            if observed_at is not None and observed_at > 60 * DAY:
                self._prune_article_versions(conn, changes, observed_at)
            conn.executemany("REPLACE INTO news_state VALUES (?,?)", [
                (key, json.dumps(value, ensure_ascii=False)) for key, value in changes.items()
            ])
        if {"cache", "checked", "checked_sources", "prefs"} & changes.keys():
            self.refresh_changed.set()

    @staticmethod
    def _prune_article_versions(conn, changes, now):
        day = now // DAY
        previous = conn.execute(
            "SELECT value FROM news_state WHERE key = 'last_version_trim'",
        ).fetchone()
        if previous and json.loads(previous[0]) == day:
            return
        protected = set()
        for key in ("daily_editions", "edition_revisions", "saved", "tracked_stories"):
            stored = conn.execute("SELECT value FROM news_state WHERE key = ?", (key,)).fetchone()
            data = changes.get(key, json.loads(stored[0]) if stored else {})
            def visit(value):
                if isinstance(value, dict):
                    if type(value.get("versionId")) is int:
                        protected.add(value["versionId"])
                    for item in value.values():
                        visit(item)
                elif isinstance(value, list):
                    for item in value:
                        visit(item)
            visit(data)
        library.prune_versions(conn, now - 60 * DAY, protected=protected)
        changes["last_version_trim"] = day

    def has_refresh_state(self):
        """Return True when preferences or edition state have been persisted."""
        with closing(sqlite3.connect(self.path)) as conn:
            return conn.execute(
                "SELECT 1 FROM news_state WHERE key IN "
                "('prefs', 'cache', 'checked', 'checked_sources') LIMIT 1"
            ).fetchone() is not None

    def search(self, payload):
        with self.lock, closing(sqlite3.connect(self.path)) as conn:
            return library.search(conn, payload, int(time.time()), indexed=self.indexed)

    @property
    def grant_path(self):
        return self.path.with_suffix(".grants.json")

    def _active_grants(self, state):
        from . import grants

        try:
            entries = grants.load(self.grant_path) or {}
        except Invalid:
            return set()
        return {
            row["id"] for row in state.get("connections", ())
            if grants.entry_matches(entries.get(row["id"]), row)
        }

    def _project_term_key(self):
        path = self.path.with_suffix(".terms.key")
        with self.lock:
            try:
                if path.is_symlink():
                    return None
                with path.open("rb") as stream:
                    key = stream.read(33)
                return key if len(key) == 32 else None
            except FileNotFoundError:
                try:
                    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(fd, "wb") as stream:
                        key = secrets.token_bytes(32)
                        stream.write(key)
                        stream.flush()
                        os.fsync(stream.fileno())
                    return key
                except OSError:
                    return None
            except OSError:
                return None

    def sync_activity(self, stopping=None):
        with self.activity_lock:
            if stopping is not None and stopping.is_set():
                return
            now = int(time.time())
            connected = self.read().get("connections", [])
            for connection in connected:
                if stopping is not None and stopping.is_set():
                    break
                ident = connection["id"]
                with self.lock:
                    state = self.read()
                    if (ident in state.get("paused_connections", ()) or
                            ident not in state["_active_grants"]):
                        continue
                    epoch = state.get("activity_epochs", {}).get(ident, 0)
                    term_key = self._project_term_key()
                try:
                    messages = self.adapters[connection["host"]](connection["root"], now)
                    evidence = activity.observe(messages, now, term_key=term_key)
                    if term_key is None:
                        for row in evidence["days"].values():
                            row["terms"] = {key: value for key, value in row.get("terms", {}).items()
                                            if key in activity.KNOWN_TERMS}
                    status = "ready" if evidence["days"] else "empty"
                except connectors.UNAVAILABLE:
                    evidence = None
                    status = "unavailable"
                if stopping is not None and stopping.is_set():
                    break
                with self.lock:
                    if stopping is not None and stopping.is_set():
                        break
                    state = self.read()
                    if (ident in state.get("paused_connections", ()) or
                            state.get("activity_epochs", {}).get(ident, 0) != epoch or
                            ident not in state["_active_grants"]):
                        continue
                    summaries = state.get("activity_summaries", {})
                    health = state.get("activity_health", {})
                    previous = health.get(ident, {})
                    health[ident] = {"status": status, "checked": now,
                                     "lastSuccess": now if evidence is not None else previous.get("lastSuccess", 0)}
                    if evidence is not None or ident in summaries:
                        summaries[ident] = activity.merge(summaries.get(ident, {}),
                                                          evidence or {"days": {}, "completion": 0}, now)
                    self.write(activity_summaries=summaries, activity_health=health)

    def change_connections(self, payload):
        from . import grants

        operation = payload.get("operation")
        with self.lock:
            state = self.read()
            connections = state.get("connections", [])
            if operation == "add":
                entry = activity.new_connection(payload.get("host"), payload.get("directory"),
                                                payload.get("label", ""))
                if len(connections) >= activity.MAX_CONNECTIONS:
                    raise Invalid("Disconnect a folder before adding another connection.")
                if any(row["host"] == entry["host"] and row["project"] == entry["project"] for row in connections):
                    raise Invalid("This assistant is already connected for that folder.")
                entries = grants.load(self.grant_path) or {}
                grants.save(self.grant_path, {**entries, entry["id"]: entry})
                connections.append(entry)
                self.write(connections=connections)
            elif operation == "remove":
                ident = payload.get("id")
                entry = next((row for row in connections if ident == row["id"]), None)
                if entry is None:
                    raise Invalid("This connection is no longer available.")
                entries = grants.load(self.grant_path) or {}
                entries.pop(ident, None)
                grants.save(self.grant_path, entries)
                connections.remove(entry)
                epochs = state.get("activity_epochs", {})
                epochs.pop(ident, None)
                paused = [key for key in state.get("paused_connections", ()) if key != ident]
                summaries, health = state.get("activity_summaries", {}), state.get("activity_health", {})
                summaries.pop(ident, None)
                health.pop(ident, None)
                decisions = state.get("project_decisions", {})
                if not any(row["project"] == entry["project"] for row in connections):
                    decisions.pop(entry["project"], None)
                self.write(connections=connections, paused_connections=paused,
                           activity_epochs=epochs,
                           activity_summaries=summaries, activity_health=health,
                           project_decisions=decisions)
            elif operation == "authorize":
                ident = payload.get("id")
                existing = next((row for row in connections if row["id"] == ident), None)
                if not existing or ident in state["_active_grants"]:
                    raise Invalid("Choose a connection awaiting confirmation.")
                entry = activity.new_connection(existing["host"], existing["root"], existing["label"])
                entries = grants.load(self.grant_path) or {}
                entries.pop(ident, None)
                grants.save(self.grant_path, {**entries, entry["id"]: entry})
                self.write(connections=[entry if row["id"] == ident else row for row in connections])
            elif operation in ("pause", "resume"):
                ident = payload.get("id")
                if not any(row["id"] == ident for row in connections):
                    raise Invalid("This connection is no longer available.")
                paused = [key for key in state.get("paused_connections", ())
                          if any(row["id"] == key for row in connections)]
                is_paused = ident in paused
                if operation == "pause" and not is_paused:
                    paused.append(ident)
                elif operation == "resume" and is_paused:
                    paused.remove(ident)
                else:
                    return self.snapshot()
                epochs = state.get("activity_epochs", {})
                epochs[ident] = epochs.get(ident, 0) + 1
                self.write(paused_connections=paused, activity_epochs=epochs)
            elif operation in ("complete", "reopen"):
                ident = payload.get("id")
                if not any(row["project"] == ident for row in connections):
                    raise Invalid("This project is no longer available.")
                decisions = state.get("project_decisions", {})
                decisions[ident] = {"status": "completed" if operation == "complete" else "open",
                                    "at": int(time.time())}
                self.write(project_decisions=decisions)
            elif operation == "personalize":
                enabled = payload.get("enabled")
                if type(enabled) is not bool:
                    raise Invalid("Choose whether to use conversation topics in the edition.")
                self.write(activity_personalize=enabled)
            elif operation == "interest":
                project = payload.get("project")
                if not any(row["project"] == project and row["id"] in state["_active_grants"]
                           for row in connections):
                    raise Invalid("Choose an authorized project.")
                edits = activity.edit_interest(state.get("interest_edits", {}), project,
                                               payload.get("term"), payload.get("choice"))
                self.write(interest_edits=edits)
            elif operation != "sync":
                raise Invalid("Unknown assistant connection action.")
        return self.snapshot()

    def backups(self):
        pattern = re.compile(r"(?:Dawnfold|PatchCue|before-install)-(\d{8}-\d{6}(?:-\d{6})?)\.sqlite3")
        with self.lock:
            found = []
            for item in self.backup_dir.glob("*.sqlite3"):
                if not pattern.fullmatch(item.name):
                    continue
                try:
                    if item.is_file() and not item.is_symlink():
                        found.append({"name": item.name, "size": item.stat().st_size})
                except OSError:
                    continue
            # Timestamp, independent of product name or installer prefix.
            return sorted(found, key=lambda row: pattern.fullmatch(row["name"])[1], reverse=True)

    def create_backup(self):
        with self.lock:
            for _ in range(100):
                name = datetime.now().strftime("Dawnfold-%Y%m%d-%H%M%S-%f.sqlite3")
                destination = self.backup_dir / name
                if destination.exists() or destination.is_symlink():
                    time.sleep(0.001)
                    continue
                try:
                    backup.backup(self.path, destination)
                except FileExistsError:
                    time.sleep(0.001)
                    continue
                return name
            raise FileExistsError(f"Backup already exists: {destination}")

    def restore_backup(self, name):
        with self.activity_lock, self.refresh_lock, self.lock:
            if not isinstance(name, str) or name not in {item["name"] for item in self.backups()}:
                raise Invalid("Select an existing Dawnfold backup.")
            source = self.backup_dir / name
            backup.validate(source, NEWS_DB_ID, NEWS_SCHEMA_VERSION)
            safety = self.backup_dir / self.create_backup()
            previous_indexed = self.indexed
            try:
                backup.restore(self.path, source, NEWS_DB_ID, NEWS_SCHEMA_VERSION)
                with closing(sqlite3.connect(self.path)) as conn, conn:
                    self.indexed = library.initialize(conn)
                restored = self.read()
                if restored.get("connections") or restored.get("activity_summaries"):
                    self.write(
                        connections=[{**row, "id": secrets.token_hex(16)}
                                     for row in restored.get("connections", ())],
                        activity_summaries={}, activity_health={}, activity_epochs={},
                        paused_connections=[], activity_personalize=False, interest_edits={},
                    )
                self.write(restore_revision=secrets.token_hex(16))
                result = self.snapshot()
            except (
                ValueError, KeyError, TypeError, UnicodeError, RecursionError,
                AttributeError, IndexError, OverflowError,
            ) as error:
                self._rollback_restore(safety, previous_indexed)
                if isinstance(error, Invalid):
                    raise
                raise Invalid("This backup contains unreadable data.") from error
            except BaseException:
                self._rollback_restore(safety, previous_indexed)
                raise
            self.model_key = None
            self.pending_review = None
            self.model_generation += 1
            self.review_generation += 1
            self.evidence_tasks.invalidate()
            self.evidence_input = None
            self.refresh_after_restore = True
            self.refresh_changed.set()
            return result

    def _rollback_restore(self, safety, indexed):
        try:
            backup._restore(self.path, safety, NEWS_DB_ID, NEWS_SCHEMA_VERSION)
        except BaseException as error:
            raise RollbackError(
                "Restore failed and rollback could not recover the previous state."
            ) from error
        finally:
            self.indexed = indexed

    def snapshot(self):
        with self.lock:
            return self._snapshot()

    def _model_credential(self, provider):
        if provider not in model_settings.KEY_ENV:
            return None, "none"
        if self.model_key is not None and self.model_key[0] == provider:
            return self.model_key[1], "session"
        from . import keychain

        try:
            stored = keychain.get(provider, self.path)
        except Invalid:
            stored = None
        if stored:
            return stored, "keychain"
        key = os.environ.get(model_settings.KEY_ENV[provider])
        if key:
            try:
                return model_settings.key_value(key), "environment"
            except Invalid:
                pass
        return None, "missing"

    def model_configuration(self):
        with self.lock:
            from . import keychain

            profile = model_settings.saved_preferences(self.read())
            return {**profile, "credential": self._model_credential(profile["provider"])[1],
                    "keychainAvailable": keychain.available()}

    def _run_model(self, profile, key, messages, *, max_tokens, json_output=False):
        from .model_gateway import complete

        if profile["provider"] == "off":
            raise Invalid("Choose a provider in Reading model first.")
        if profile["provider"] in model_settings.KEY_ENV and not key:
            raise Invalid("Enter an API key or set the Dawnfold environment variable for this provider.")
        if not self.model_slot.acquire(blocking=False):
            raise Invalid("A model request is already running. Try again when it finishes.")
        try:
            return complete(profile, key, messages, max_tokens=max_tokens, json_output=json_output)
        finally:
            self.model_slot.release()

    def change_model(self, payload):
        operation = payload.get("operation")
        if operation not in ("test", "save"):
            raise Invalid("Choose how to update the reading model.")
        profile = model_settings.preferences(payload.get("profile"))
        provider = profile["provider"]
        key_input = payload.get("key")
        if key_input is not None and provider not in model_settings.KEY_ENV:
            raise Invalid("This model provider does not use an API key.")
        key = model_settings.key_value(key_input) if key_input is not None else None
        with self.lock:
            state = self.read()
            current = model_settings.saved_preferences(state)
            if operation == "save":
                if payload.get("previous") != current:
                    raise Invalid("The reading model changed in another window. Reopen this panel.")
                from . import keychain

                scope = str(self.path.resolve())
                if payload.get("rememberKey") is True:
                    if not key or payload.get("forgetKey") is True:
                        raise Invalid("Enter a key to save it in the macOS Keychain.")
                    keychain.store(provider, scope, key)
                elif payload.get("forgetKey") is True and provider in model_settings.KEY_ENV:
                    keychain.forget(provider, scope)
                self.write(model_preferences=profile, model_revision=state.get("model_revision", 0) + 1)
                if key:
                    self.model_key = (provider, key)
                elif provider != current["provider"] or payload.get("forgetKey") is True:
                    self.model_key = None
                self.pending_review = None
                self.model_generation += 1
                self.evidence_tasks.invalidate()
                self.evidence_input = None
                return self.model_configuration()
            if key is None:
                key, _ = self._model_credential(provider)
        self._run_model(profile, key, model_settings.test_messages(), max_tokens=128)
        return {"connected": True}

    def story_brief(self, payload):
        ident = payload.get("id")
        if not isinstance(ident, str) or not re.fullmatch("[a-f0-9]{24}", ident):
            raise Invalid("Choose an article from your Dawnfold reader.")
        with self.lock:
            state = self.read()
            profile = model_settings.saved_preferences(state)
            if payload.get("profile") != profile:
                raise Invalid("The reading model changed. Reopen this story's options and try again.")
            if profile["provider"] in model_settings.KEY_ENV and payload.get("allowCloud") is not True:
                raise Invalid("Confirm sending the headline and publisher summary before generating.")
            key, _ = self._model_credential(profile["provider"])
            story = state["saved"].get(ident)
            if story is None:
                story = next((row for row in self._snapshot(state=state)["issue"]
                              if row["id"] == ident), None)
            if story is None:
                with closing(sqlite3.connect(self.path)) as conn:
                    story = library.get(conn, ident)
            if not story:
                raise Invalid("This story is no longer available on this device.")
            messages = model_settings.briefing_messages(story, profile["language"])
        brief = self._run_model(profile, key, messages, max_tokens=400)
        return {"brief": brief, "provider": profile["provider"], "model": profile["model"]}

    def _review_context(self, state):
        snapshot = self._snapshot(state=state)
        day = snapshot["day"]
        edition = self._edition(state, day)
        if not edition or not snapshot["issue"]:
            raise Invalid("Open a published edition before requesting a review.")
        return snapshot["readingModel"], edition, snapshot["issue"]

    def review_edition(self, payload):
        """Review a frozen issue outside the database lock. Keep only a proposed order."""
        with self.lock:
            state = self.read()
            context = self._review_context(state)
            profile, edition, visible = context
            ids = [story["id"] for story in visible]
            if (payload.get("profile") != profile or payload.get("day") != edition["day"]
                    or payload.get("ids") != ids):
                raise Invalid("The edition or model changed. Reopen the review.")
            if profile["provider"] in model_settings.KEY_ENV and payload.get("allowCloud") is not True:
                raise Invalid("Confirm sending the articles and related excerpts first.")
            key, _ = self._model_credential(profile["provider"])
            messages, sources = editorial.prepare(
                visible, state["daily_editions"], edition["day"], profile["language"],
            )
            self.pending_review = None
            self.review_generation += 1
            generation = self.review_generation
            model_revision = state.get("model_revision", 0)
        raw = self._run_model(profile, key, messages, max_tokens=2400, json_output=True)
        reviews = editorial.validate(raw, sources)
        if not reviews:
            raise Invalid("No supported briefs were returned. Your edition is unchanged.")
        order = editorial.proposed_order(visible, reviews) if visible == edition["stories"] else ids
        review_id = None
        with self.lock:
            latest = self.read()
            if (self.review_generation != generation or latest.get("model_revision", 0) != model_revision
                    or self._review_context(latest) != context):
                raise Invalid("The edition or model changed during review. Try again.")
            if order != ids:
                review_id = secrets.token_urlsafe(24)
                self.pending_review = (review_id, context, order)
        return {"reviews": reviews, "order": order, "reviewId": review_id}

    def apply_review(self, payload):
        with self.lock:
            pending = self.pending_review
            if not pending or payload != {"reviewId": pending[0]}:
                raise Invalid("This proposal has expired. Review the current edition again.")
            self.pending_review = None
            state = self.read()
            if self._review_context(state) != pending[1]:
                raise Invalid("The edition or model changed. Review the current edition again.")
            _, edition, stories = pending[1]
            by_id = {story["id"]: story for story in stories}
            revised = {**edition, "stories": [by_id[key] for key in pending[2]]}
            revised["revision"] = edition.get("revision", 1) + 1
            revised["orderedBy"] = "confirmed-review"
            editions = {**state["daily_editions"], edition["day"]: revised}
            self.write(daily_editions=editions)
            return self._snapshot(state={**state, "daily_editions": editions})

    def _story_comparison(self, state, ident, day):
        from . import evidence

        if not isinstance(ident, str) or not re.fullmatch("[a-f0-9]{24}", ident):
            raise Invalid("Choose an article from your Dawnfold reader.")
        if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
            raise Invalid("Choose a calendar day.")
        edition = self._edition(state, day)
        editions = state["daily_editions"]
        current = next((row for row in (edition or {}).get("stories", ()) if row["id"] == ident), None)
        if current is None and day == _today():
            current = next((row for row in self._snapshot(state=state)["issue"] if row["id"] == ident),
                           state["saved"].get(ident))
        with closing(sqlite3.connect(self.path)) as conn:
            if current is None and day == _today():
                current = library.get(conn, ident)
            if current is None:
                raise Invalid("This story is no longer available in that edition.")
            earlier = next((dict(row, day=key) for key in sorted(editions, reverse=True)
                            if key < day and 0 < (date.fromisoformat(day) - date.fromisoformat(key)).days <= 14
                            for row in editions[key]["stories"]
                            if row["id"] == ident and row["source"] == current["source"]), None)
            if earlier is None:
                earlier = event_links.earlier(current, editions, day)
            current_issue = day == _today()
            limit = 12 if earlier is None else 1
            observations = library.observations(
                conn, ident, source=current["source"],
                before=None if current_issue else (edition or {}).get(
                    "committedAt", (edition or {}).get("publishedAt", 0)) + 1,
                limit=limit,
            )
        if observations:
            latest = observations[0]
            stamp = (edition or {}).get("committedAt", (edition or {}).get("publishedAt", 0))
            same_text = (latest["title"], latest["summary"]) == (current["title"], current["summary"])
            if current_issue and not same_text and latest["observedAt"] > stamp:
                earlier, current = current, latest
            elif earlier is None and same_text:
                newest = latest["observedAt"]
                earlier = next((row for row in observations[1:]
                                if 0 < newest - row["observedAt"] <= 14 * DAY
                                and (row["title"], row["summary"]) != (current["title"], current["summary"])),
                               None)
        return evidence.compare(earlier, current)

    def story_evidence(self, payload):
        with self.lock:
            state = self.read()
            result = self._story_comparison(state, payload.get("id"), payload.get("day", _today()))
            profile = model_settings.saved_preferences(state)
            available = profile["provider"] != "off" and result.get("status") == "updated"
            return {**result, "modelAvailable": available}

    def _evidence_context(self, state, day, comparison):
        edition = self._edition(state, day) or {}
        return (self.model_generation, state.get("model_revision", 0),
                model_settings.saved_preferences(state), edition.get("revision", 0), comparison,
                state.get("restore_revision"))

    def evidence_preview(self, payload):
        from . import evidence, model_gateway

        ident, day = payload.get("id"), payload.get("day", _today())
        with self.lock:
            state = self.read()
            comparison = self._story_comparison(state, ident, day)
            context = self._evidence_context(state, day, comparison)
            profile = context[2]
            if profile["provider"] == "off":
                raise Invalid("Choose a provider in Reading model first.")
            messages, sources, excerpts = evidence.prepare(comparison)
            request = model_gateway.prepare(profile, messages, max_tokens=384, json_output=True)
            token = self.evidence_tasks.reserve(context, request, sources, excerpts)
            self.evidence_input = (token, ident, day)
            reports = {side: {field: comparison[side].get(field, "")
                              for field in ("title", "url", "source", "day")}
                       for side in ("before", "after")}
            return {"previewId": token, "provider": profile["provider"], "model": profile["model"],
                    "excerpts": excerpts, "reports": reports}

    def evidence_review(self, payload):
        from . import evidence, model_gateway

        token = payload.get("previewId")
        if not isinstance(token, str):
            raise Invalid("Open the evidence preview again.")
        if not self.model_slot.acquire(blocking=False):
            raise Invalid("A model request is already running. Try again when it finishes.")
        try:
            with self.lock:
                target = self.evidence_input
                if target is None or target[0] != token:
                    raise Invalid("This evidence preview expired. Open it again.")
                _, ident, day = target
                state = self.read()
                comparison = self._story_comparison(state, ident, day)
                context = self._evidence_context(state, day, comparison)
                preview = self.evidence_tasks.claim(token, context)
                self.evidence_input = None
                provider = context[2]["provider"]
                key, _ = self._model_credential(provider)
                if provider in model_settings.KEY_ENV and not key:
                    raise Invalid("Enter an API key in Reading model first.")
            reply = model_gateway.send(preview.request, key)
            result = evidence.validate(reply, preview.whitelist)
            with self.lock:
                state = self.read()
                comparison = self._story_comparison(state, ident, day)
                if not self.evidence_tasks.accept(preview, self._evidence_context(state, day, comparison)):
                    raise Invalid("This evidence review is no longer current.")
                if not result or not evidence.includes_change(result, comparison):
                    raise Invalid("The model did not cite the changed wording on each relevant side. The publisher excerpts are still available.")
                return result
        finally:
            with self.lock:
                self.evidence_tasks.cancel(token)
            self.model_slot.release()

    def evidence_cancel(self, payload):
        token = payload.get("previewId")
        if not isinstance(token, str):
            raise Invalid("Choose the evidence review to cancel.")
        with self.lock:
            self.evidence_tasks.cancel(token)
            if self.evidence_input and self.evidence_input[0] == token:
                self.evidence_input = None
        return {"cancelled": True}

    def adopt_cached_edition(self):
        """Publish today's cache once when upgrading from a pre-snapshot reader."""
        with self.lock:
            state = self.read()
            today = _today()
            if state["checked"] != today or not state["updated"] or self._edition(state, today):
                return
            plan = self._snapshot(state=state, use_saved=False)
            if plan["issue"]:
                changes = self._edition_changes(state, plan["issue"], today, int(time.time()))
                changes["daily_editions"][today]["missingReason"] = plan["editionInfo"]["reason"]
                self.write(**changes)

    def preview(self, payload):
        """Return the day and issue for an ephemeral exploration level."""
        level = preview_level(payload)
        with self.lock:
            preview = self._snapshot(prefs_override={"explore": level})
        return {"day": preview["day"], "issue": preview["issue"]}

    def _snapshot(self, prefs_override=None, *, use_saved=True, state=None):
        state = self.read() if state is None else state
        term_key = self._project_term_key() if state.get("_active_grants") else None
        return self.compose(state, prefs_override, self.skipped, use_saved=use_saved, term_key=term_key)

    @staticmethod
    def _edition(state, day=None):
        editions = state.get("daily_editions", {})
        day = _today() if day is None else day
        record = editions.get(day)
        return (record if isinstance(record, dict) and record.get("day") == day
                and isinstance(record.get("stories"), list) else None)

    @staticmethod
    def _edition_update(state, stories, day, now, *, published_at=None):
        editions = {
            key: value for key, value in state.get("daily_editions", {}).items()
            if isinstance(key, str) and isinstance(value, dict)
            and value.get("publishedAt", 0) >= now - 60 * DAY
        }
        editions[day] = reading.edition_record(
            stories[:ISSUE_SIZE], day, now if published_at is None else published_at,
        )
        previous = Newsroom._edition(state, day)
        editions[day]["revision"] = previous.get("revision", 1) + 1 if previous else 1
        editions[day]["committedAt"] = now
        editions[day]["policyVersion"] = 2
        for copy, story in zip(editions[day]["stories"], stories):
            copy.update({key: story[key] for key in
                         ("role", "summaryTruncated", "observedAt", "versionId")
                         if key in story})
        return editions

    @staticmethod
    def _edition_changes(state, stories, day, now, *, published_at=None):
        editions = Newsroom._edition_update(state, stories, day, now, published_at=published_at)
        revisions = {key: value for key, value in state.get("edition_revisions", {}).items()
                     if key in editions}
        old = Newsroom._edition(state, day)
        if old:
            revisions[day] = [*revisions.get(day, []), old][-12:]
        return {"daily_editions": editions, "edition_revisions": revisions}

    @staticmethod
    def _fill_edition(stored, candidates, exploration):
        """Leave published positions intact while filling genuinely new slots."""
        issue = list(stored)
        known = {story["id"] for story in issue}
        limits = {"world": WORLD_SLOTS, "explore": EXPLORATION[exploration], "project": 1}
        remaining = {
            reason: limit - sum(story.get("reason") == reason for story in issue)
            for reason, limit in limits.items()
        }
        for candidate in candidates:
            if len(issue) >= ISSUE_SIZE:
                break
            reason = candidate.get("reason")
            if candidate["id"] in known or remaining.get(reason, 1) <= 0:
                continue
            if len(group_stories([*issue, candidate])) <= len(issue):
                continue
            issue.append(candidate)
            known.add(candidate["id"])
            if reason in remaining:
                remaining[reason] -= 1
        return issue

    def history(self, day):
        if not isinstance(day, str):
            raise Invalid("Choose a calendar day.")
        try:
            date.fromisoformat(day)
        except ValueError as error:
            raise Invalid("Choose a calendar day.") from error
        with self.lock:
            record = self._edition(self.read(), day)
        return record or {"day": day, "publishedAt": 0, "stories": []}

    @staticmethod
    def compose(state, prefs_override=None, skipped=None, *, use_saved=True, term_key=None):
        """Select the same issue for the sidebar, previews and offline readers."""
        clock = time.time()
        today, now = date.today().isoformat(), int(clock)
        prefs = state["prefs"]
        if prefs_override is not None:
            prefs = {**prefs, **prefs_override}
        feeds = configured_feeds()
        enabled = [key for key in prefs["sources"] if key in feeds]
        needs_refresh = bool(due_sources(state, clock, today=today))
        active = {key: state["cache"].get(key, {}) for key in enabled}
        health = {key: {
            "status": item.get("status", "pending"),
            "lastSuccess": item.get("at", 0),
            "retryAt": _active_retry_at(item, now),
            "count": len(item.get("stories", [])),
        } for key, item in active.items()}
        hidden = {key: at for key, at in state["hidden"].items() if now - at <= 45 * DAY}
        connections = state.get("connections", [])
        active_ids = state.get("_active_grants", set())
        authorized = [row for row in connections if row["id"] in active_ids]
        paused = [ident for ident in state.get("paused_connections", ())
                  if ident in active_ids]
        summaries = state.get("activity_summaries", {})
        decisions = state.get("project_decisions", {})
        edits = state.get("interest_edits", {})
        work = activity.profile(authorized, summaries, decisions, now)
        interest_rows = activity.project_interests(authorized, summaries, decisions, now,
                                                   edits=edits, term_key=term_key)
        for project in work["projects"]:
            project["interests"] = interest_rows.get(project["id"], [])
        personalize = state.get("activity_personalize", False)
        less = {key: until for key, until in state["less"].items() if until > now}
        opened = {key: at for key, at in state["opened"].items() if now - at <= 45 * DAY}
        tracked = state.get("tracked_stories", {})
        tracked_rows = list(tracked.values()) if isinstance(tracked, dict) else []
        stored = Newsroom._edition(state) if use_saved and prefs_override is None else None
        stories = [
            story for item in active.values() if now - item.get("at", 0) <= 7 * DAY
            for story in item.get("stories", [])
        ]
        supply_restricted = False
        if stored is None:
            previously_read = {
                key for key, at in opened.items() if date.fromtimestamp(at).isoformat() < today
            }
            selection_options = {
                "less": less,
                "previously_read": previously_read,
                "world_slots": WORLD_SLOTS,
                "feeds": feeds,
                "affinity": reading.personalization(state, now),
                "project_matches": activity.project_matches(
                    authorized, summaries, decisions, stories, now, edits=edits, term_key=term_key,
                ) if personalize else None,
            }
            duplicates, updates = prior_coverage(state["daily_editions"], stories, today, now)
            previously_read.difference_update(updates)
            if updates:
                stories = [story for story in stories if story["id"] not in updates
                           or story["source"] == updates[story["id"]].get("source")]
            followup_rows = {**updates, **reading.followups(stories, tracked_rows, now)}
            if followup_rows:
                selection_options["followups"] = followup_rows
            excluded = set(hidden) | duplicates
            issue = selection.plan_issue(stories, prefs, excluded, now, **selection_options)
            if (len(issue) < ISSUE_SIZE and prefs["explore"] == 0 and prefs["topics"]
                    and not prefs.get("generalFill")):
                expanded = selection.plan_issue(stories, {**prefs, "generalFill": True}, excluded,
                                                now, **selection_options)
                supply_restricted = len(expanded) > len(issue)
        else:
            muted = set(prefs.get("muted", ()))
            hidden_today = {
                key for key, at in hidden.items()
                if date.fromtimestamp(at).isoformat() == today
            }
            issue = [
                story for story in stored["stories"]
                if story.get("source") in enabled
                and not muted.intersection(story.get("topics", ()))
                and story.get("id") not in hidden_today
            ]
            if personalize and any(story.get("reason") == "project" for story in issue):
                matches = activity.project_matches(authorized, summaries, decisions, issue, now,
                                                   edits=edits, term_key=term_key)
                issue = [dict(story, projectMatch=matches[story["id"]])
                         if story.get("reason") == "project" and story["id"] in matches
                         else story for story in issue]
            supply_restricted = stored.get("missingReason") == "scope"
        missing = ISSUE_SIZE - len(issue)
        issue_info = {
            "missing": missing,
            "reason": ("scope" if supply_restricted else "supply") if missing else None,
            "world": sum(row.get("role", row.get("reason")) == "world" for row in issue),
            "explore": sum(row.get("role", row.get("reason")) == "explore" for row in issue),
            "revision": stored.get("revision", 1) if stored else 0,
        }
        return {
            "day": today, "checked": state["checked"], "updated": state["updated"],
            "refreshing": needs_refresh, "prefs": prefs, "health": health, "issue": issue,
            "editionInfo": issue_info,
            "saved": sorted(state["saved"].values(), key=lambda story: -story["savedAt"]),
            "topics": {key: label for key, (label, _) in TOPICS.items()},
            "sources": {key: {"name": value[0], "url": value[1], "kind": value[3]}
                        for key, value in feeds.items()},
            "archivedSources": ARCHIVED_SOURCES,
            "note": state.get("note", ""),
            "connections": connections,
            "pendingConnections": [row["id"] for row in connections if row["id"] not in active_ids],
            "pausedConnections": paused,
            "connectionHealth": state.get("activity_health", {}),
            "activity": work,
            "activityPersonalize": personalize,
            "readingModel": model_settings.saved_preferences(state),
            "opened": list(opened),
            "less": less,
            "skipped": skipped(hidden) if skipped else [],
            "editions": [
                {"day": key, "publishedAt": value.get("publishedAt", 0),
                 "count": len(value.get("stories", []))}
                for key, value in sorted(state.get("daily_editions", {}).items())
                if isinstance(value, dict) and isinstance(value.get("stories"), list)
            ],
            "tracking": sorted(
                (value for value in tracked_rows if isinstance(value, dict)),
                key=lambda item: item.get("followedAt", 0), reverse=True,
            ),
        }

    def skipped(self, hidden):
        if not hidden:
            return []
        with self.lock, closing(sqlite3.connect(self.path)) as conn:
            titles = library.titles(conn, hidden)
        return [{"id": key, "title": titles[key]}
                for key in sorted(hidden, key=hidden.get, reverse=True) if key in titles]

    def save_note(self, text, previous=None):
        if not isinstance(text, str) or len(text) > MAX_NOTE_LENGTH:
            raise Invalid("A note can contain up to 4,000 characters.")
        with self.lock:
            if previous is not None and self.read().get("note", "") != previous:
                raise Invalid("This note changed in another window. Copy your draft before reloading.")
            self.write(note=text)
        return {"note": text}

    def refresh(self, force=False, *, stopping=None):
        """Refresh due enabled sources; ``force`` skips only the daily gate.

        A source with a future ``retryAt`` (server ``Retry-After`` or backoff)
        is skipped for automatic and manual refreshes until its deadline. Hard
        failures clear ``retryAt`` so they wait for the next day or a later
        explicit refresh. When ``stopping`` is supplied by the background
        scheduler and becomes set, an in-flight refresh returns without
        writing, including after a slow collector returns; synchronous callers
        leave it unset and keep returning a snapshot.
        """
        with self.refresh_lock:
            if stopping is not None and stopping.is_set():
                return None
            state = self.read()
            today = date.today().isoformat()
            due = due_sources(state, time.time(), force=force, today=today)
            if stopping is not None and stopping.is_set():
                return None
            if not due:
                return self.snapshot()
            results = self.collector(due)
            if stopping is not None and stopping.is_set():
                return None
            now = int(time.time())
            with self.lock:
                if stopping is not None and stopping.is_set():
                    return None
                state = self.read()
                today = date.today().isoformat()
                cache = state["cache"]
                enabled = set(state["prefs"]["sources"])
                results = {key: stories for key, stories in results.items() if key in enabled}
                checked = set(state["checked_sources"]) if state["checked"] == today else set()
                checked.update(results)
                successful = {}
                for key, stories in results.items():
                    if stories is None or isinstance(stories, FeedFailure):
                        previous = cache.setdefault(key, {})
                        failures = previous.get("failures", 0) + 1
                        retryable = stories is None or stories.retryable
                        delay = retry_delay(failures, getattr(stories, "retry_after", None), now)
                        previous.update(status="error", failures=failures,
                                        retryAt=now + delay if retryable else 0)
                    else:
                        cache[key] = {"status": "ok", "at": now, "stories": stories}
                        successful[key] = stories
                if stopping is not None and stopping.is_set():
                    return None
                hidden = {key: at for key, at in state["hidden"].items()
                          if now - at <= 45 * DAY}
                opened = {key: at for key, at in state["opened"].items()
                          if now - at <= 45 * DAY}
                less = {key: until for key, until in state["less"].items() if until > now}
                changes = {
                    "cache": cache, "checked": today, "checked_sources": sorted(checked),
                    "hidden": hidden, "opened": opened, "less": less,
                    "updated": now if successful else state["updated"],
                }
                # Compose against the post-fetch state, not the persisted
                # edition.  A regular refresh can only append missing slots;
                # force is the explicit revision path.
                stored = self._edition(state)
                published = stored["stories"] if stored else []
                if any(successful.values()) and (force or len(published) < ISSUE_SIZE):
                    plan = self._snapshot(state={**state, **changes}, use_saved=False)
                    candidate = plan["issue"]
                    issue = candidate if force else self._fill_edition(
                        published, candidate, state["prefs"]["explore"],
                    )
                    if issue and issue != published:
                        changes.update(self._edition_changes(
                            state, issue, today, now,
                            published_at=stored.get("publishedAt") if stored and not force else None,
                        ))
                        changes["daily_editions"][today]["missingReason"] = plan["editionInfo"]["reason"]
                changes["articles"] = (story for stories in successful.values() for story in stories)
                changes["observed_at"] = now
                self.write(**changes)
            return self.snapshot()

    def topic_feedback(self, payload):
        topic, action = payload.get("topic"), payload.get("action")
        if not isinstance(topic, str) or topic not in TOPICS:
            raise Invalid("Choose a topic from this edition.")
        with self.lock:
            state = self.read()
            prefs = state["prefs"].copy()
            less = state["less"]
            if action == "less":
                less[topic] = int(time.time()) + 14 * DAY
            elif action in ("reset", "follow"):
                less.pop(topic, None)
                if action == "follow":
                    prefs["muted"] = [key for key in prefs["muted"] if key != topic]
                    prefs["topics"] = list(dict.fromkeys([*prefs["topics"], topic]))
            else:
                raise Invalid("Choose how to adjust this topic.")
            self.write(prefs=prefs, less=less)
            return self.snapshot()

    def set_preferences(self, payload, previous=None):
        """Persist server preferences and revise the edition only on change."""
        revised_prefs = preferences(payload)
        with self.lock:
            state = self.read()
            if previous is not None and state["prefs"] != previous:
                raise Invalid("Settings changed in another window. Reopen settings to review them.")
            if state["prefs"] == revised_prefs:
                return self._snapshot(state=state)
            now = int(time.time())
            today = date.today().isoformat()
            revised_state = {**state, "prefs": revised_prefs}
            revised = self._snapshot(state=revised_state, use_saved=False)
            changes = self._edition_changes(state, revised["issue"], today, now)
            changes["daily_editions"][today]["missingReason"] = revised["editionInfo"]["reason"]
            self.write(prefs=revised_prefs, **changes)
            return self._snapshot(state={**revised_state, **changes})

    def action(self, payload):
        action, ident = payload.get("action"), payload.get("id")
        if not isinstance(ident, str) or not re.fullmatch("[a-f0-9]{24}", ident):
            raise Invalid("Invalid story ID.")
        now = int(time.time())
        with self.lock:
            state = self.read()
            saved = state["saved"]
            hidden = {key: at for key, at in state["hidden"].items() if now - at <= 45 * DAY}
            tracked = state.get("tracked_stories", {})
            feedback = state.get("reading_feedback", {})
            current = self._snapshot(state=state)
            candidate = next((item for item in current["issue"] if item["id"] == ident), None)
            if candidate is None:
                candidate = saved.get(ident)
            if candidate is None:
                edition = self._edition(state)
                candidate = next((item for item in (edition or {}).get("stories", ())
                                  if item.get("id") == ident), None)
            if candidate is None and action in ("read", "save", "track", "undo"):
                with closing(sqlite3.connect(self.path)) as conn:
                    candidate = library.get(conn, ident)
            if action in ("read", "unread"):
                opened = {key: at for key, at in state["opened"].items() if now - at <= 45 * DAY}
                if action == "read":
                    if candidate is None:
                        raise Invalid("This story is no longer available on this device.")
                    opened[ident] = now
                else:
                    opened.pop(ident, None)
                feedback = reading.record_feedback(feedback, candidate or {"id": ident}, action, now)
                self.write(opened=opened, reading_feedback=feedback)
                return self.snapshot()
            if action == "save":
                if not candidate:
                    raise Invalid("This story is no longer available on this device.")
                saved[ident] = dict(reading.edition_record([candidate], "", now)["stories"][0],
                                    savedAt=now)
            elif action == "unsave":
                saved.pop(ident, None)
            elif action == "hide":
                hidden[ident] = now
            elif action == "undo":
                hidden.pop(ident, None)
            elif action in ("track", "untrack"):
                if action == "untrack":
                    tracked.pop(ident, None)
                    self.write(tracked_stories=tracked)
                    return self.snapshot()
                if candidate is None:
                    raise Invalid("This story is no longer available on this device.")
                if ident not in tracked and len(tracked) >= reading.MAX_TRACKED:
                    raise Invalid("Track up to 32 stories.")
                if ident not in tracked:
                    tracked[ident] = reading.track_story(candidate, now)
                self.write(tracked_stories=tracked)
                return self.snapshot()
            else:
                raise Invalid("Unknown action.")
            if candidate is not None or action == "undo":
                feedback = reading.record_feedback(feedback, candidate or {"id": ident}, action, now)
            self.write(saved=saved, hidden=hidden, reading_feedback=feedback)
        return self.snapshot()


def create_server(state_path, port=8765, collector=collect, adapters=None):
    room = Newsroom(Path(state_path), collector, adapters)
    room.adopt_cached_edition()
    assets = files("patchcue").joinpath("panel")
    activity_changed = threading.Event()
    stopping = threading.Event()

    def watch_activity():
        while not stopping.is_set():
            activity_changed.clear()
            if stopping.is_set():
                break
            try:
                room.sync_activity(stopping)
            except (sqlite3.Error, OSError):
                pass
            if stopping.is_set():
                break
            activity_changed.wait(ACTIVITY_INTERVAL)

    def watch_refreshes():
        while not stopping.is_set():
            room.refresh_changed.clear()
            if stopping.is_set():
                break
            delay = None
            try:
                state = room.read()
                if state.get("checked") or room.refresh_after_restore or room.has_refresh_state():
                    delay = next_refresh_delay(state, time.time())
                if delay is not None and delay <= 0:
                    if stopping.is_set():
                        break
                    before = _schedule_signature(state)
                    room.refresh(stopping=stopping)
                    if stopping.is_set():
                        break
                    after = room.read()
                    remaining = next_refresh_delay(after, time.time())
                    if remaining is not None and remaining <= 0 and _schedule_signature(after) == before:
                        # A refresh that persisted no scheduling progress must not spin.
                        stopping.wait(REFRESH_RETRY_FLOOR)
                    continue
            except (sqlite3.Error, OSError, ValueError):
                delay = None
            if stopping.is_set():
                break
            wait = REFRESH_HEARTBEAT if delay is None else min(delay, REFRESH_HEARTBEAT)
            room.refresh_changed.wait(wait)

    watchers = [
        threading.Thread(target=watch_activity, name="patchcue-activity", daemon=True),
        threading.Thread(target=watch_refreshes, name="patchcue-refresh", daemon=True),
    ]

    class NewsServer(ThreadingHTTPServer):
        def server_close(self):
            stopping.set()
            activity_changed.set()
            room.refresh_changed.set()
            super().server_close()
            current = threading.current_thread()
            for worker in watchers:
                if worker is not current and worker.is_alive():
                    worker.join(SHUTDOWN_TIMEOUT)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def reply(self, body, media="application/json", status=200):
            if isinstance(body, dict):
                body = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", media if media.startswith("image/") else
                             media + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store" if media == "application/json" else "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; script-src 'self'; style-src 'self'; "
                             "connect-src 'self'; img-src 'self'; base-uri 'none'; "
                             "form-action 'none'; frame-ancestors 'self' chrome-extension:")
            try:
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                pass

        def trusted_host(self):
            return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

        def do_GET(self):
            if not self.trusted_host():
                self.reply({"error": "Use the local Dawnfold address."}, status=403)
            elif self.path in ASSETS:
                filename, media = ASSETS[self.path]
                self.reply(assets.joinpath(filename).read_bytes(), media)
            elif self.path == "/api/health":
                response = {"service": "patchcue-news"}
                if token := os.environ.get("PATCHCUE_INSTANCE"):
                    response["instance"] = token
                self.reply(response)
            elif self.path == "/api/issue":
                self.respond(room.snapshot)
            elif self.path == "/api/model":
                self.respond(room.model_configuration)
            elif urlsplit(self.path).path == "/api/history":
                query = parse_qs(urlsplit(self.path).query)
                self.respond(lambda: room.history(query.get("day", [None])[0]))
            elif urlsplit(self.path).path == "/api/edition":
                query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                self.respond(lambda: self.portable_edition(query.get("day", [None])[0]))
            elif self.path == "/api/backups":
                self.respond(lambda: {"backups": room.backups()})
            else:
                self.reply({"error": "Page not found."}, status=404)

        def portable_edition(self, day):
            from .edition import portable

            if day is None:
                return portable(room.snapshot())
            edition = room.history(day)
            return portable({
                "day": edition["day"],
                "issue": edition["stories"],
                "sources": {key: value[0] for key, value in configured_feeds().items()},
            })

        def parse_body(self):
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_INPUT:
                raise Invalid("Request is empty or exceeds 2 MiB.")
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise Invalid("Invalid request.")
            return payload

        def respond(self, operation):
            try:
                result = operation()
            except Invalid as exc:
                self.reply({"error": str(exc)}, status=400)
            except (ValueError, UnicodeError, RecursionError):
                self.reply({"error": "Invalid data."}, status=400)
            except (sqlite3.Error, OSError):
                self.reply({"error": "Dawnfold couldn't read or write its local data."}, status=503)
            else:
                self.reply(result)

        def do_POST(self):
            if (not self.trusted_host() or
                    self.headers.get("Origin") != f"http://127.0.0.1:{self.server.server_port}" or
                    self.headers.get_content_type() != "application/json"):
                self.reply({"error": "Requests must come from the Dawnfold reading page."}, status=403)
                return

            def handle():
                payload = self.parse_body()
                if self.path == "/api/preview":
                    return room.preview(payload)
                if self.path == "/api/refresh":
                    return room.refresh(payload.get("force") is True)
                if self.path == "/api/interest":
                    if payload.get("source") == "dsh":
                        from .dsh import user_events

                        events = list(user_events(payload.get("text")))
                        observed = activity.observe(events, int(time.time()))["days"]
                        result = {"suggestions": rank_topics(message for message, _ in events)}
                        if observed:
                            result["days"] = len(observed)
                            result["directions"] = sorted({direction for row in observed.values()
                                                           for direction in row["directions"]})
                        return result
                    return {"suggestions": import_text(payload)}
                if self.path == "/api/action":
                    return room.action(payload)
                if self.path == "/api/model":
                    return room.change_model(payload)
                if self.path == "/api/edition-review":
                    return room.review_edition(payload)
                if self.path == "/api/edition-order":
                    return room.apply_review(payload)
                if self.path == "/api/story-brief":
                    return room.story_brief(payload)
                if self.path == "/api/story-evidence":
                    return room.story_evidence(payload)
                if self.path == "/api/evidence-preview":
                    return room.evidence_preview(payload)
                if self.path == "/api/evidence-run":
                    return room.evidence_review(payload)
                if self.path == "/api/evidence-cancel":
                    return room.evidence_cancel(payload)
                if self.path == "/api/note":
                    return room.save_note(payload.get("text"), payload.get("previous"))
                if self.path == "/api/feedback":
                    return room.topic_feedback(payload)
                if self.path == "/api/backups":
                    return {"name": room.create_backup()}
                if self.path == "/api/restore":
                    return room.restore_backup(payload.get("name"))
                if self.path == "/api/search":
                    return room.search(payload)
                if self.path == "/api/connections":
                    response = room.change_connections(payload)
                    if payload.get("operation") in ("add", "sync", "resume", "authorize"):
                        activity_changed.set()
                    return response
                if self.path == "/api/preferences":
                    return room.set_preferences(payload, payload.get("previous"))
                raise Invalid("Page not found.")

            if self.path not in (
                "/api/preview", "/api/refresh", "/api/interest", "/api/action",
                "/api/preferences", "/api/note", "/api/search", "/api/connections",
                "/api/feedback", "/api/backups", "/api/restore",
                "/api/model", "/api/story-brief", "/api/edition-review", "/api/edition-order",
                "/api/story-evidence", "/api/evidence-preview", "/api/evidence-run", "/api/evidence-cancel",
            ):
                self.reply({"error": "Page not found."}, status=404)
            else:
                self.respond(handle)

    server = NewsServer(("127.0.0.1", port), Handler)
    for worker in watchers:
        worker.start()
    return server


def serve(port, state_path=None):
    with create_server(state_path or default_state_path(), port) as server:
        print(f"Dawnfold · http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()
