"""Loopback server for the news sidebar and its local reading state."""

import json
import os
import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path

from . import activity, backup, connectors, library
from .core import DAY, Invalid
from .news import WORLD_SLOTS, ARCHIVED_SOURCES, DEFAULT_FEEDS, FEEDS, TOPICS, FeedFailure, collect, import_text, select_issue
from .retry import MAX_RETRY_AFTER, retry_delay

ASSETS = {
    "/": ("index.html", "text/html"),
    "/desktop": ("index.html", "text/html"),
    "/desk": ("desk.htm", "text/html"),
    "/desk.js": ("desk.js", "text/javascript"),
    "/desk.css": ("desk.css", "text/css"),
    "/panel.js": ("panel.js", "text/javascript"),
    "/layout.css": ("layout.css", "text/css"),
    "/receipt.css": ("receipt.css", "text/css"),
    "/receipt-paper.webp": ("receipt-paper.webp", "image/webp"),
}
DEFAULTS = {"topics": [], "muted": [], "explore": 1, "sources": DEFAULT_FEEDS}
MAX_INPUT = 2 * 1024 * 1024
MAX_NOTE_LENGTH = 4000
NEWS_DB_ID = 1346588238
NEWS_SCHEMA_VERSION = 2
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
    for field, options in (("topics", TOPICS), ("muted", TOPICS), ("sources", FEEDS)):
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
    due = []
    for key in state.get("prefs", {}).get("sources", ()):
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
    deadlines = []
    for key in enabled:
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


class Newsroom:
    def __init__(self, path, collector=collect, adapters=None):
        self.path = path
        self.backup_dir = path.parent / "backups"
        self.collector = collector
        self.lock = _database_lock(path)
        self.refresh_lock = threading.Lock()
        self.adapters = connectors.ADAPTERS if adapters is None else adapters
        self.activity_lock = threading.Lock()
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
            return self.read_state(conn)

    @staticmethod
    def read_state(conn):
        state = {key: json.loads(value) for key, value in
                 conn.execute("SELECT key,value FROM news_state")}
        return {
            "prefs": DEFAULTS, "cache": {}, "saved": {}, "hidden": {}, "opened": {}, "less": {},
            "checked": "", "checked_sources": [], "updated": 0, **state,
        }

    def write(self, *, articles=(), observed_at=None, **changes):
        with self.lock, closing(sqlite3.connect(self.path)) as conn, conn:
            conn.executemany("REPLACE INTO news_state VALUES (?,?)", [
                (key, json.dumps(value, ensure_ascii=False)) for key, value in changes.items()
            ])
            library.put(conn, articles, observed_at=observed_at)
        if {"cache", "checked", "checked_sources", "prefs"} & changes.keys():
            self.refresh_changed.set()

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
                if not any(row["id"] == ident for row in self.read().get("connections", [])):
                    continue
                try:
                    messages = self.adapters[connection["host"]](connection["root"], now)
                    evidence = activity.observe(messages, now)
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
                    if not any(row["id"] == ident for row in state.get("connections", [])):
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
                connections.append(entry)
                self.write(connections=connections)
            elif operation == "remove":
                ident = payload.get("id")
                entry = next((row for row in connections if ident == row["id"]), None)
                if entry is None:
                    raise Invalid("This connection is no longer available.")
                connections.remove(entry)
                summaries, health = state.get("activity_summaries", {}), state.get("activity_health", {})
                summaries.pop(ident, None)
                health.pop(ident, None)
                decisions = state.get("project_decisions", {})
                if not any(row["project"] == entry["project"] for row in connections):
                    decisions.pop(entry["project"], None)
                self.write(connections=connections, activity_summaries=summaries, activity_health=health,
                           project_decisions=decisions)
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

    def preview(self, payload):
        """Return the day and issue for an ephemeral exploration level."""
        level = preview_level(payload)
        with self.lock:
            preview = self._snapshot(prefs_override={"explore": level})
        return {"day": preview["day"], "issue": preview["issue"]}

    def _snapshot(self, prefs_override=None):
        return self.compose(self.read(), prefs_override, self.skipped)

    @staticmethod
    def compose(state, prefs_override=None, skipped=None):
        """Select the same issue for the sidebar, previews and offline readers."""
        clock = time.time()
        today, now = date.today().isoformat(), int(clock)
        prefs = state["prefs"]
        if prefs_override is not None:
            prefs = {**prefs, **prefs_override}
        enabled = prefs["sources"]
        needs_refresh = bool(due_sources(state, clock, today=today))
        active = {key: state["cache"].get(key, {}) for key in enabled}
        health = {key: {
            "status": item.get("status", "pending"),
            "lastSuccess": item.get("at", 0),
            "retryAt": _active_retry_at(item, now),
            "count": len(item.get("stories", [])),
        } for key, item in active.items()}
        stories = [story for item in active.values() if now - item.get("at", 0) <= 7 * DAY
                   for story in item.get("stories", [])]
        hidden = {key: at for key, at in state["hidden"].items() if now - at <= 45 * DAY}
        connections = state.get("connections", [])
        work = activity.profile(connections, state.get("activity_summaries", {}),
                                state.get("project_decisions", {}), now)
        personalize = state.get("activity_personalize", True)
        less = {key: until for key, until in state["less"].items() if until > now}
        opened = {key: at for key, at in state["opened"].items() if now - at <= 45 * DAY}
        previously_read = {key for key, at in opened.items() if date.fromtimestamp(at).isoformat() < today}
        issue = select_issue(stories, prefs, hidden, now, context=work if personalize else None,
                             less=less, previously_read=previously_read, world_slots=WORLD_SLOTS)
        return {
            "day": today, "checked": state["checked"], "updated": state["updated"],
            "refreshing": needs_refresh, "prefs": prefs, "health": health, "issue": issue,
            "saved": sorted(state["saved"].values(), key=lambda story: -story["savedAt"]),
            "topics": {key: label for key, (label, _) in TOPICS.items()},
            "sources": {key: {"name": value[0], "url": value[1], "kind": value[3]}
                        for key, value in FEEDS.items()},
            "archivedSources": ARCHIVED_SOURCES,
            "note": state.get("note", ""),
            "connections": connections,
            "connectionHealth": state.get("activity_health", {}),
            "activity": work,
            "activityPersonalize": personalize,
            "opened": list(opened),
            "less": less,
            "skipped": skipped(hidden) if skipped else [],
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
                self.write(cache=cache, checked=today, checked_sources=sorted(checked),
                           hidden={key: at for key, at in state["hidden"].items() if now - at <= 45 * DAY},
                           opened={key: at for key, at in state["opened"].items() if now - at <= 45 * DAY},
                           less={key: until for key, until in state["less"].items() if until > now},
                           articles=(story for stories in successful.values() for story in stories),
                           observed_at=now,
                           updated=now if successful else state["updated"])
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

    def action(self, payload):
        action, ident = payload.get("action"), payload.get("id")
        if not isinstance(ident, str) or not re.fullmatch("[a-f0-9]{24}", ident):
            raise Invalid("Invalid story ID.")
        now = int(time.time())
        with self.lock:
            state = self.read()
            saved = state["saved"]
            hidden = {key: at for key, at in state["hidden"].items() if now - at <= 45 * DAY}
            if action in ("read", "unread"):
                opened = {key: at for key, at in state["opened"].items() if now - at <= 45 * DAY}
                if action == "read":
                    with closing(sqlite3.connect(self.path)) as conn:
                        if not library.get(conn, ident) and ident not in saved:
                            raise Invalid("This story is no longer available on this device.")
                    opened[ident] = now
                else:
                    opened.pop(ident, None)
                self.write(opened=opened)
                return self.snapshot()
            if action == "save":
                candidate = next((item for item in self.snapshot()["issue"] if item["id"] == ident),
                                 None)
                if candidate is None:
                    with closing(sqlite3.connect(self.path)) as conn:
                        archived = library.get(conn, ident)
                    if archived is not None:
                        candidate = dict(archived, topic=next(iter(archived["topics"]), ""),
                                         reason="search", coverage=[])
                if not candidate:
                    raise Invalid("This story is no longer available on this device.")
                saved[ident] = dict(candidate, savedAt=now)
            elif action == "unsave":
                saved.pop(ident, None)
            elif action == "hide":
                hidden[ident] = now
            elif action == "undo":
                hidden.pop(ident, None)
            else:
                raise Invalid("Unknown action.")
            self.write(saved=saved, hidden=hidden)
        return self.snapshot()


def create_server(state_path, port=8765, collector=collect, adapters=None):
    room = Newsroom(Path(state_path), collector, adapters)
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
            elif self.path == "/api/edition":
                from .edition import portable
                self.respond(lambda: portable(room.snapshot()))
            elif self.path == "/api/backups":
                self.respond(lambda: {"backups": room.backups()})
            else:
                self.reply({"error": "Page not found."}, status=404)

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
                    return {"suggestions": import_text(payload)}
                if self.path == "/api/action":
                    return room.action(payload)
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
                    if payload.get("operation") in ("add", "sync"):
                        activity_changed.set()
                    return response
                with room.lock:
                    if "previous" in payload and room.read()["prefs"] != payload["previous"]:
                        raise Invalid("Settings changed in another window. Reopen settings to review them.")
                    room.write(prefs=preferences(payload))
                    return room.snapshot()

            if self.path not in (
                "/api/preview", "/api/refresh", "/api/interest", "/api/action",
                "/api/preferences", "/api/note", "/api/search", "/api/connections",
                "/api/feedback", "/api/backups", "/api/restore",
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
