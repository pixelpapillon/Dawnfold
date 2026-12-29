"""Backup lock ordering, validation, HTTP races, and restore round trips."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from patchcue import backup, library, sidebar
from patchcue.core import Invalid
from patchcue.sidebar import (
    DEFAULTS,
    NEWS_DB_ID,
    NEWS_SCHEMA_VERSION,
    Newsroom,
    create_server,
    preferences,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
CHILD_WRITER = """
import sys
from pathlib import Path
from patchcue.sidebar import Newsroom

db, ready, done, note = sys.argv[1:5]
ready = Path(ready)
done = Path(done)
ready.write_text("ready", encoding="utf-8")
Newsroom(Path(db)).save_note(note)
done.write_text("done", encoding="utf-8")
"""
SNAPSHOT_FIELDS = (
    "note", "prefs", "saved", "opened", "less", "skipped", "connections",
    "activityPersonalize", "issue", "health", "checked", "updated", "refreshing",
)


def make_story(number, title, source="bbc", topics=("science",), at=None):
    return {
        "id": f"{number:024x}",
        "title": title,
        "url": f"https://example.invalid/{number}",
        "summary": f"Synthetic summary {number}",
        "at": int(time.time()) - 60 if at is None else at,
        "topics": list(topics),
        "kind": "article",
        "source": source,
    }


def read_state(path):
    with closing(sqlite3.connect(path)) as conn:
        return {key: json.loads(value) for key, value in conn.execute(
            "SELECT key, value FROM news_state")}


def assert_integrity(test, path):
    with closing(sqlite3.connect(path)) as conn:
        test.assertEqual(conn.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
        test.assertEqual(conn.execute("PRAGMA application_id").fetchone()[0], NEWS_DB_ID)
        test.assertEqual(
            conn.execute("PRAGMA user_version").fetchone()[0], NEWS_SCHEMA_VERSION
        )
        test.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])


def make_sqlite_backup(path, *, application_id=NEWS_DB_ID, version=NEWS_SCHEMA_VERSION,
                       state_schema="CREATE TABLE news_state "
                                    "(key TEXT PRIMARY KEY, value TEXT)",
                       archive=True):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(f"PRAGMA application_id = {int(application_id)}")
        conn.execute(f"PRAGMA user_version = {int(version)}")
        if state_schema:
            conn.execute(state_schema)
        if archive:
            conn.execute(
                "CREATE TABLE news_library (id TEXT PRIMARY KEY, title TEXT, summary TEXT, "
                "at INTEGER, url TEXT, source TEXT, topics TEXT, kind TEXT)"
            )


class ObservedLock:
    """Wrap a real lock and record every attempt, grant, and release."""

    def __init__(self, inner, name, events):
        self._inner = inner
        self.name = name
        self.events = events
        self.held = 0

    def acquire(self, *args, **kwargs):
        events = self.events
        events.append(("try", self.name, threading.current_thread().name))
        acquired = self._inner.acquire(*args, **kwargs)
        if acquired:
            self.held += 1
            events.append(("acquired", self.name, threading.current_thread().name))
        return acquired

    def release(self):
        self.held -= 1
        self.events.append(("released", self.name, threading.current_thread().name))
        self._inner.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()


def wait_until(test, predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    test.fail("Timed out waiting for background work.")


def has_event(events, wanted_kind, wanted_name, thread_name):
    return any(kind == wanted_kind and name == wanted_name and thread == thread_name
               for kind, name, thread in events)


def assert_balanced_scopes(test, events, lock_name):
    """Check acquire/release events form balanced per-thread reentrant scopes."""
    depths = {}
    peak = 0
    for kind, name, thread in events:
        if name != lock_name or kind not in ("acquired", "released"):
            continue
        if kind == "acquired":
            depth = depths.get(thread, 0) + 1
            depths[thread] = depth
            peak = max(peak, depth)
        else:
            test.assertGreater(
                depths.get(thread, 0), 0,
                f"Released {lock_name} without an acquisition on {thread}: {events}",
            )
            depths[thread] -= 1
    test.assertEqual(
        {thread: depth for thread, depth in depths.items() if depth}, {},
        f"Unbalanced {lock_name} lock scopes: {depths}",
    )
    return peak


class RestoreLockTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.room = Newsroom(self.tmp / "news.sqlite3")
        self.room.write(note="before restore",
                        prefs=preferences(dict(DEFAULTS, sources=["bbc"])))
        self.backup_name = self.room.create_backup()

    def observe_locks(self):
        events = []
        activity = ObservedLock(threading.Lock(), "activity", events)
        refresh = ObservedLock(threading.Lock(), "refresh", events)
        state = ObservedLock(threading.RLock(), "state", events)
        self.room.activity_lock = activity
        self.room.refresh_lock = refresh
        self.room.lock = state
        return events, activity, refresh, state

    def backup_files(self):
        return sorted(path.name for path in self.room.backup_dir.iterdir())

    def test_restore_acquires_activity_refresh_state_in_order(self):
        events, activity, refresh, state = self.observe_locks()
        entered, release = threading.Event(), threading.Event()
        waiter_finished = threading.Event()
        failures = []
        probes = {"backup": [], "restore": []}
        original_backup = backup.backup
        original_restore = backup.restore

        def observed_backup(*args):
            probes["backup"].append((activity.held, refresh.held, state.held))
            return original_backup(*args)

        def observed_restore(*args):
            probes["restore"].append((activity.held, refresh.held, state.held))
            entered.set()
            if not release.wait(5):
                raise RuntimeError("restore gate was not released")
            return original_restore(*args)

        def restore_worker():
            try:
                probes["restored"] = self.room.restore_backup(self.backup_name)
            except BaseException as error:
                failures.append(error)

        def state_waiter():
            try:
                self.room.snapshot()
            except BaseException as error:
                failures.append(error)
            finally:
                waiter_finished.set()

        def spawn(name, operation):
            thread = threading.Thread(target=operation, name=name, daemon=True)
            thread.start()
            return thread

        with (
            mock.patch.object(backup, "backup", side_effect=observed_backup),
            mock.patch.object(backup, "restore", side_effect=observed_restore),
        ):
            threads = [spawn("restore-worker", restore_worker)]
            try:
                self.assertTrue(entered.wait(5), "Restore never reached backup.restore.")
                self.assertTrue(probes["backup"], "Safety backup was not created.")
                self.assertTrue(probes["restore"])
                for held in probes["backup"]:
                    self.assertGreaterEqual(
                        held[2], 1, f"State lock was not held during backup: {held}"
                    )
                for held in probes["backup"] + probes["restore"]:
                    self.assertTrue(all(count >= 1 for count in held), held)
                threads.append(spawn("state-waiter", state_waiter))
                wait_until(
                    self,
                    lambda: has_event(events, "try", "state", "state-waiter"),
                )
                self.assertFalse(
                    has_event(events, "acquired", "state", "state-waiter"),
                    "State waiter acquired the lock while restore held it.",
                )
                self.assertFalse(waiter_finished.wait(0.05))
                self.assertFalse(
                    has_event(events, "acquired", "state", "state-waiter"),
                )
                self.assertGreaterEqual(state.held, 1)
                self.assertEqual((activity.held, refresh.held), (1, 1))
            finally:
                release.set()
                for thread in threads:
                    thread.join(5)

        for thread in threads:
            self.assertFalse(thread.is_alive(), thread.name)
        self.assertEqual(failures, [])
        self.assertEqual(probes["restored"]["note"], "before restore")
        self.assertEqual((activity.held, refresh.held, state.held), (0, 0, 0))

        peaks = {
            name: assert_balanced_scopes(self, events, name)
            for name in ("activity", "refresh", "state")
        }
        self.assertGreater(
            peaks["state"], 1, "Restore should exercise nested reentrant state scopes."
        )

        def positions(kind, name):
            return [
                index for index, (event_kind, event_name, thread) in enumerate(events)
                if event_kind == kind and event_name == name and thread == "restore-worker"
            ]

        activity_in = positions("acquired", "activity")
        refresh_in = positions("acquired", "refresh")
        state_in = positions("acquired", "state")
        state_out = positions("released", "state")
        refresh_out = positions("released", "refresh")
        activity_out = positions("released", "activity")
        self.assertEqual(len(activity_in), 1)
        self.assertEqual(len(activity_out), 1)
        self.assertEqual(len(refresh_in), 1)
        self.assertEqual(len(refresh_out), 1)
        self.assertTrue(state_in and state_out)
        self.assertLess(activity_in[0], refresh_in[0])
        self.assertLess(refresh_in[0], state_in[0])
        self.assertLess(state_out[-1], refresh_out[0])
        self.assertLess(refresh_out[0], activity_out[0])

        waiter_in = next(
            index for index, (kind, name, thread) in enumerate(events)
            if kind == "acquired" and name == "state" and thread == "state-waiter"
        )
        self.assertLess(state_out[-1], waiter_in)

    def test_restore_waits_for_refresh_without_creating_safety_snapshot(self):
        self.room.write(note="latest before restore")
        entered = threading.Event()
        release = threading.Event()
        failures = []

        def collector(keys):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("refresh gate was not released")
            return {key: [make_story(1, "Lunar observatory report")]
                    if key == "bbc" else None for key in keys}

        self.room.collector = collector
        events, activity, refresh, state = self.observe_locks()

        def spawn(name, operation):
            def target():
                try:
                    operation()
                except Exception as error:
                    failures.append((name, error))
            thread = threading.Thread(target=target, name=name, daemon=True)
            thread.start()
            return thread

        threads = [spawn("refresh-worker", lambda: self.room.refresh(force=True))]
        try:
            self.assertTrue(entered.wait(5), "refresh never reached its collector")
            self.assertEqual((activity.held, refresh.held, state.held), (0, 1, 0))
            threads.append(spawn("restore-worker",
                                 lambda: self.room.restore_backup(self.backup_name)))
            wait_until(self, lambda: has_event(
                events, "acquired", "activity", "restore-worker"))
            self.assertNotIn(("acquired", "refresh", "restore-worker"), events)
            threads.append(spawn("sync-worker", self.room.sync_activity))
            wait_until(self, lambda: has_event(
                events, "try", "activity", "sync-worker"))
            self.assertNotIn(("acquired", "activity", "sync-worker"), events)
            self.assertEqual((activity.held, refresh.held, state.held), (1, 1, 0))
            self.assertEqual(self.backup_files(), [self.backup_name])
        finally:
            release.set()
            for thread in threads:
                thread.join(5)

        for thread in threads:
            self.assertFalse(thread.is_alive(), thread.name)
        self.assertEqual(failures, [])
        restored = self.room.snapshot()
        self.assertEqual(restored["note"], "before restore")
        self.assertEqual(self.room.search({"query": "Lunar"})["results"], [])
        new_names = set(self.backup_files()) - {self.backup_name}
        self.assertEqual(len(new_names), 1)
        safety = read_state(self.room.backup_dir / new_names.pop())
        self.assertEqual(safety["note"], "latest before restore")
        self.assertEqual(
            [item["title"] for item in safety["cache"]["bbc"]["stories"]],
            ["Lunar observatory report"],
        )
        ordered = list(events)
        self.assertLess(
            ordered.index(("released", "refresh", "refresh-worker")),
            ordered.index(("acquired", "refresh", "restore-worker")),
        )
        self.assertLess(
            ordered.index(("released", "activity", "restore-worker")),
            ordered.index(("acquired", "activity", "sync-worker")),
        )
        self.assertEqual((activity.held, refresh.held, state.held), (0, 0, 0))

    def test_restore_waits_for_activity_without_blocking_refresh(self):
        events, activity, refresh, state = self.observe_locks()
        entered = threading.Event()
        release = threading.Event()
        failures = []

        def adapter(root, now):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("adapter gate was not released")
            return [("I follow climate and public transit.", now)]

        self.room.adapters = {"opencode": adapter}
        self.room.write(note="latest before restore", connections=[{
            "id": "synthetic-connection",
            "project": "synthetic-project",
            "host": "opencode",
            "root": str(self.tmp),
            "label": "Synthetic project",
        }])
        def climate_collector(keys):
            return {key: [make_story(2, "Climate policy update")]
                    if key == "bbc" else None for key in keys}

        self.room.collector = climate_collector

        def spawn(name, operation):
            def target():
                try:
                    operation()
                except Exception as error:
                    failures.append((name, error))
            thread = threading.Thread(target=target, name=name, daemon=True)
            thread.start()
            return thread

        threads = [spawn("sync-worker", self.room.sync_activity)]
        try:
            self.assertTrue(entered.wait(5), "sync_activity never reached its adapter")
            self.assertEqual((activity.held, refresh.held, state.held), (1, 0, 0))
            threads.append(spawn("restore-worker",
                                 lambda: self.room.restore_backup(self.backup_name)))
            wait_until(self, lambda: has_event(
                events, "try", "activity", "restore-worker"))
            self.assertNotIn(("acquired", "activity", "restore-worker"), events)
            self.assertNotIn(("acquired", "refresh", "restore-worker"), events)
            self.assertNotIn(("acquired", "state", "restore-worker"), events)
            refreshed = self.room.refresh(force=True)
            self.assertEqual(refreshed["health"]["bbc"]["status"], "ok")
            self.assertEqual((activity.held, refresh.held, state.held), (1, 0, 0))
            self.assertNotIn(("acquired", "refresh", "restore-worker"), events)
            self.assertEqual(self.backup_files(), [self.backup_name])
        finally:
            release.set()
            for thread in threads:
                thread.join(5)

        for thread in threads:
            self.assertFalse(thread.is_alive(), thread.name)
        self.assertEqual(failures, [])
        restored = self.room.snapshot()
        self.assertEqual(restored["note"], "before restore")
        self.assertEqual(restored["connections"], [])
        self.assertEqual(self.room.search({"query": "Climate"})["results"], [])
        new_names = set(self.backup_files()) - {self.backup_name}
        self.assertEqual(len(new_names), 1)
        safety = read_state(self.room.backup_dir / new_names.pop())
        self.assertEqual(safety["note"], "latest before restore")
        self.assertEqual(safety["connections"][0]["id"], "synthetic-connection")
        self.assertTrue(safety["activity_summaries"]["synthetic-connection"]["days"])
        self.assertEqual(
            safety["cache"]["bbc"]["stories"][0]["title"], "Climate policy update"
        )
        ordered = list(events)
        self.assertLess(
            ordered.index(("try", "activity", "restore-worker")),
            ordered.index(("acquired", "refresh", "MainThread")),
        )
        self.assertLess(
            ordered.index(("released", "refresh", "MainThread")),
            ordered.index(("acquired", "activity", "restore-worker")),
        )
        self.assertLess(
            ordered.index(("released", "activity", "sync-worker")),
            ordered.index(("acquired", "activity", "restore-worker")),
        )
        self.assertEqual((activity.held, refresh.held, state.held), (0, 0, 0))


class RejectedRestoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.room = Newsroom(self.tmp / "news.sqlite3")
        self.prefs = preferences(dict(
            DEFAULTS, topics=["science"], muted=["culture"], explore=2,
            sources=["bbc"], keywords=["Observatory"],
        ))
        self.story = make_story(1, "Lunar observatory report")
        self.room.write(note="Synthetic note kept", prefs=self.prefs,
                        articles=[self.story])
        self.room.action({"action": "save", "id": self.story["id"]})
        self.room.action({"action": "read", "id": self.story["id"]})
        self.valid = self.room.create_backup()
        self.before = self.room.snapshot()

    def backup_files(self):
        return sorted((path.name, path.stat().st_size)
                      for path in self.room.backup_dir.iterdir())

    def assert_live_unchanged(self):
        self.assertEqual(self.room.snapshot(), self.before)
        assert_integrity(self, self.room.path)

    def test_invalid_names_fail_before_any_safety_snapshot(self):
        outside = self.room.backup_dir / "manual.sqlite3"
        outside.write_bytes((self.room.backup_dir / self.valid).read_bytes())
        baseline = self.backup_files()
        invalid_names = (
            None, 0, False, self.valid.encode(), [self.valid], {"name": self.valid},
            Path(self.valid), "", ".", "..", "../news.sqlite3", "..\\news.sqlite3",
            f"backups/{self.valid}", str(self.room.backup_dir / self.valid),
            self.valid + " ", self.valid.upper(), self.valid.removesuffix(".sqlite3"),
            "manual.sqlite3", "PatchCue-20260101-010203.sqlite3",
            "before-install-20260101-010203.sqlite3", f"{self.valid}\0",
        )
        for candidate in invalid_names:
            with self.subTest(candidate=repr(candidate)):
                with self.assertRaises(Invalid) as caught:
                    self.room.restore_backup(candidate)
                self.assertEqual(str(caught.exception),
                                 "Select an existing Dawnfold backup.")
                self.assertEqual(self.backup_files(), baseline)
                self.assert_live_unchanged()

    def test_unusable_backups_fail_before_any_safety_snapshot(self):
        def truncated(path):
            content = (self.room.backup_dir / self.valid).read_bytes()
            path.write_bytes(content[: len(content) // 2])

        fixtures = [
            ("PatchCue-20260101-010200-000001.sqlite3",
             lambda path: path.write_bytes(b"not a sqlite database"),
             "This backup is damaged or unreadable."),
            ("PatchCue-20260101-010200-000002.sqlite3", truncated, None),
            ("PatchCue-20260101-010200-000003.sqlite3",
             lambda path: make_sqlite_backup(path, application_id=NEWS_DB_ID + 1),
             "Backup belongs to a different application."),
            ("PatchCue-20260101-010200-000004.sqlite3",
             lambda path: make_sqlite_backup(path, version=NEWS_SCHEMA_VERSION - 1),
             "Backup database version is not supported."),
            ("PatchCue-20260101-010200-000005.sqlite3",
             lambda path: make_sqlite_backup(path, version=NEWS_SCHEMA_VERSION + 1),
             "Backup database version is not supported."),
            ("PatchCue-20260101-010200-000006.sqlite3",
             lambda path: make_sqlite_backup(path, state_schema=None),
             "Backup is missing the essential news_state schema."),
            ("PatchCue-20260101-010200-000007.sqlite3",
             lambda path: make_sqlite_backup(
                 path, state_schema="CREATE TABLE news_state (key TEXT, value TEXT)"),
             "Backup is missing the essential news_state schema."),
            ("PatchCue-20260101-010200-000008.sqlite3",
             lambda path: make_sqlite_backup(
                 path, state_schema="CREATE TABLE news_state (key TEXT PRIMARY KEY)"),
             "Backup is missing the essential news_state schema."),
            ("PatchCue-20260101-010200-000009.sqlite3",
             lambda path: make_sqlite_backup(path, archive=False),
             "This backup is missing the news archive."),
        ]
        for name, create, message in fixtures:
            with self.subTest(backup=name):
                path = self.room.backup_dir / name
                create(path)
                files_before = self.backup_files()
                with self.assertRaises(Invalid) as caught:
                    self.room.restore_backup(name)
                if message is not None:
                    self.assertEqual(str(caught.exception), message)
                self.assertEqual(self.backup_files(), files_before)
                self.assert_live_unchanged()


class BackupRoundTripTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.now = int(time.time())
        self.stories = []
        self.room = Newsroom(self.tmp / "news.sqlite3", collector=self.collect)

    def collect(self, keys):
        return {key: [item for item in self.stories if item["source"] == key]
                for key in keys}

    def backup_files(self):
        return sorted(path.name for path in self.room.backup_dir.iterdir())

    def test_archive_notes_settings_and_safety_snapshot_round_trip(self):
        one = make_story(1, "Lunar observatory report", source="bbc", at=self.now - 60)
        two = make_story(2, "Harbor transit expansion", source="dw",
                         topics=["society"], at=self.now - 120)
        self.stories = [one, two]
        prefs_one = preferences(dict(
            DEFAULTS, topics=["science"], muted=["culture"], explore=2,
            sources=["bbc", "dw"], keywords=["Observatory", "Comet"],
        ))
        self.room.write(prefs=prefs_one)
        self.room.refresh(force=True)
        self.room.save_note("Synthetic note version one")
        self.room.action({"action": "save", "id": one["id"]})
        self.room.action({"action": "read", "id": two["id"]})
        self.room.action({"action": "hide", "id": two["id"]})
        expected = self.room.snapshot()
        first_backup = self.room.create_backup()
        before_files = set(self.backup_files())

        three = make_story(3, "Comet discovery report", source="bbc", at=self.now - 20)
        four = make_story(4, "Harbor transit follow-up", source="dw",
                          topics=["society"], at=self.now - 30)
        self.stories = [three, four]
        self.room.refresh(force=True)
        self.room.save_note("Synthetic note version two",
                            previous="Synthetic note version one")
        prefs_two = preferences(dict(
            DEFAULTS, topics=["world"], muted=["science"], explore=0,
            sources=["dw"], keywords=["Changed phrase"],
        ))
        self.room.write(prefs=prefs_two)
        self.room.action({"action": "unsave", "id": one["id"]})
        self.room.action({"action": "unread", "id": two["id"]})
        self.room.action({"action": "undo", "id": two["id"]})
        self.room.action({"action": "save", "id": three["id"]})
        mutated = self.room.snapshot()
        self.assertEqual(mutated["note"], "Synthetic note version two")
        self.assertEqual(mutated["prefs"], prefs_two)
        self.assertEqual([item["id"] for item in mutated["saved"]], [three["id"]])
        self.assertEqual(
            [hit["id"] for hit in self.room.search({"query": "Comet"})["results"]],
            [three["id"]],
        )

        restored = self.room.restore_backup(first_backup)
        for field in SNAPSHOT_FIELDS:
            self.assertEqual(restored[field], expected[field], field)
        after_files = set(self.backup_files())
        safety_names = after_files - before_files
        self.assertEqual(len(safety_names), 1)
        safety_name = safety_names.pop()
        self.assertIn(first_backup, after_files)
        self.assertEqual(
            [hit["id"] for hit in self.room.search({"query": "Comet"})["results"]], []
        )
        self.assertEqual(
            [hit["id"] for hit in self.room.search({"query": "Lunar"})["results"]],
            [one["id"]],
        )
        self.assertEqual(
            [hit["id"] for hit in self.room.search({"query": "Harbor"})["results"]],
            [two["id"]],
        )
        dw_results = self.room.search({"source": "dw"})["results"]
        self.assertEqual([hit["id"] for hit in dw_results], [two["id"]])

        assert_integrity(self, self.room.path)
        with closing(sqlite3.connect(self.room.path)) as conn:
            expected_tables = {"news_state"} | (
                library.TABLES if self.room.indexed else {"news_library"}
            )
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'")}
            self.assertEqual(tables, expected_tables)
            if self.room.indexed:
                conn.execute(
                    "INSERT INTO news_library_fts(news_library_fts) "
                    "VALUES ('integrity-check')"
                )

        safety_path = self.room.backup_dir / safety_name
        backup.validate(safety_path, NEWS_DB_ID, NEWS_SCHEMA_VERSION)
        assert_integrity(self, safety_path)
        safety_state = read_state(safety_path)
        self.assertEqual(safety_state["note"], "Synthetic note version two")
        self.assertEqual(safety_state["prefs"], prefs_two)
        self.assertEqual(safety_state["saved"][three["id"]]["id"], three["id"])
        with closing(sqlite3.connect(safety_path)) as conn:
            archived_ids = {row[0] for row in conn.execute("SELECT id FROM news_library")}
        self.assertTrue({one["id"], two["id"], three["id"], four["id"]}
                        <= archived_ids)

        recovered = self.room.restore_backup(safety_name)
        self.assertEqual(recovered["note"], "Synthetic note version two")
        self.assertEqual(recovered["prefs"], prefs_two)
        self.assertEqual([item["id"] for item in recovered["saved"]], [three["id"]])
        self.assertEqual(
            [hit["id"] for hit in self.room.search({"query": "Comet"})["results"]],
            [three["id"]],
        )
        assert_integrity(self, self.room.path)


class BackupDestinationRaceTests(unittest.TestCase):
    def test_parallel_backups_never_overwrite_shared_destination(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        room = Newsroom(root / "news.sqlite3")
        room.save_note("Synthetic atomic backup")
        destination = root / "shared.sqlite3"
        workers = 6
        barrier = threading.Barrier(workers)
        results = []
        guard = threading.Lock()

        def create():
            try:
                barrier.wait(10)
                backup.backup(room.path, destination)
                outcome = "created"
            except FileExistsError:
                outcome = "exists"
            except BaseException as error:
                outcome = f"error: {type(error).__name__}: {error}"
            with guard:
                results.append(outcome)

        threads = [threading.Thread(target=create, name=f"backup-{index}", daemon=True)
                   for index in range(workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)

        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertEqual(results.count("created"), 1, results)
        self.assertEqual(sorted(results), ["created"] + ["exists"] * (workers - 1))
        self.assertEqual([path.name for path in root.iterdir() if ".tmp" in path.name], [])
        backup.validate(destination, NEWS_DB_ID, NEWS_SCHEMA_VERSION)
        self.assertEqual(read_state(destination)["note"], "Synthetic atomic backup")
        assert_integrity(self, destination)


class CrossProcessLockTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.room = Newsroom(self.tmp / "news.sqlite3")
        self.room.save_note("baseline")
        self.baseline = self.room.create_backup()
        self.room.save_note("current")

    def spawn_writer(self, note, ready, done):
        return subprocess.Popen(
            [sys.executable, "-B", "-X", "utf8", "-c", CHILD_WRITER,
             str(self.room.path), str(ready), str(done), note],
            cwd=REPO_ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )

    def finish_writer(self, child):
        try:
            _, stderr = child.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            child.kill()
            child.communicate()
            self.fail("Child writer did not finish after the database lock was released.")
        self.assertEqual(child.returncode, 0, stderr)
        return stderr

    def test_cross_process_write_waits_for_restore_and_survives(self):
        entered, release = threading.Event(), threading.Event()
        outcome = {}
        real_replace = os.replace

        def slow_replace(source, target):
            entered.set()
            if not release.wait(10):
                raise RuntimeError("timed out waiting for restore")
            return real_replace(source, target)

        def restore():
            try:
                outcome["note"] = self.room.restore_backup(self.baseline)["note"]
            except BaseException as error:
                outcome["error"] = error

        child = None
        writer_done = self.tmp / "cross-process-done"
        with mock.patch("patchcue.backup.os.replace", side_effect=slow_replace):
            restorer = threading.Thread(target=restore)
            restorer.start()
            try:
                self.assertTrue(entered.wait(10))
                ready = self.tmp / "cross-process-ready"
                child = self.spawn_writer("written by another process", ready, writer_done)
                wait_until(self, lambda: ready.exists() or child.poll() is not None, timeout=15)
                if not ready.exists():
                    exited, child = child, None
                    stderr = self.finish_writer(exited)
                    self.fail(f"Child writer exited before waiting for the lock: {stderr}")
                time.sleep(0.5)
                self.assertFalse(writer_done.exists())
                self.assertIsNone(child.poll())
            finally:
                release.set()
                restorer.join(15)
                if child is not None:
                    self.finish_writer(child)
        self.assertFalse(restorer.is_alive())
        self.assertNotIn("error", outcome)
        self.assertEqual(outcome.get("note"), "baseline")
        self.assertTrue(writer_done.exists())
        self.assertEqual(self.room.snapshot()["note"], "written by another process")
        assert_integrity(self, self.room.path)

    def test_cross_process_write_survives_failed_restore_rollback(self):
        ready = self.tmp / "failed-restore-ready"
        done = self.tmp / "failed-restore-done"
        holder = {}

        def fail_restore(target, source, *args, **kwargs):
            child = self.spawn_writer("written during failed restore", ready, done)
            holder["child"] = child
            wait_until(self, lambda: ready.exists() or child.poll() is not None, timeout=15)
            if not ready.exists():
                holder.pop("child", None)
                stderr = self.finish_writer(child)
                self.fail(f"Child writer exited before waiting for the lock: {stderr}")
            time.sleep(0.5)
            self.assertFalse(done.exists())
            self.assertIsNone(child.poll())
            raise OSError("simulated restore failure before touching target")

        with (
            mock.patch.object(backup, "restore", side_effect=fail_restore),
            self.assertRaises(OSError),
        ):
            try:
                self.room.restore_backup(self.baseline)
            finally:
                if "child" in holder:
                    self.finish_writer(holder.pop("child"))
        self.assertTrue(done.exists())
        self.assertEqual(self.room.snapshot()["note"], "written during failed restore")
        self.assertEqual(len(self.room.backups()), 2)
        assert_integrity(self, self.room.path)


class BackupHttpTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        now = int(time.time())
        stories = [make_story(1, "Lunar observatory report", at=now - 30)]

        def collector(keys):
            return {key: list(stories) if key == "bbc" else None for key in keys}

        self.server = create_server(self.tmp / "news.sqlite3", 0, collector)
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        self.addCleanup(self.stop_server)
        self.root = f"http://127.0.0.1:{self.server.server_port}"

    def stop_server(self):
        self.server.shutdown()
        self.worker.join(5)
        self.server.server_close()

    def request(self, path, data=None, *, raw=None, method=None, origin=None,
                content_type="application/json"):
        if raw is not None:
            payload = raw
        elif data is None:
            payload = None
        else:
            payload = json.dumps(data).encode()
        headers = {"Origin": origin or self.root}
        if payload is not None:
            headers["Content-Type"] = content_type
        request = Request(self.root + path, data=payload, method=method, headers=headers)
        try:
            with urlopen(request, timeout=15) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            raw_body = error.read()
            status = error.code
            error.close()
            try:
                return status, json.loads(raw_body)
            except ValueError:
                return status, raw_body.decode("utf-8", "replace")

    def backup_files(self, directory):
        return sorted((path.name, path.stat().st_size) for path in directory.iterdir())

    def test_invalid_restore_requests_do_not_create_safety_backups(self):
        self.assertEqual(self.request("/api/note", {"text": "Synthetic note kept"})[0], 200)
        self.assertEqual(self.request("/api/refresh", {})[0], 200)
        status, created = self.request("/api/backups", {})
        self.assertEqual(status, 200)
        valid = created["name"]
        backup_dir = self.tmp / "backups"
        damaged = backup_dir / "PatchCue-20260101-010200-000001.sqlite3"
        damaged.write_bytes(b"not a sqlite database")
        files_before = self.backup_files(backup_dir)
        _, backups_before = self.request("/api/backups")
        _, issue_before = self.request("/api/issue")
        cases = (
            ({"name": None}, 400, "Select an existing Dawnfold backup."),
            ({}, 400, "Select an existing Dawnfold backup."),
            ({"name": "../news.sqlite3"}, 400, "Select an existing Dawnfold backup."),
            ({"name": ["x"]}, 400, "Select an existing Dawnfold backup."),
            ({"name": valid + "/"}, 400, "Select an existing Dawnfold backup."),
            ({"name": damaged.name}, 400, "This backup is damaged or unreadable."),
        )
        for payload, expected_status, expected_error in cases:
            with self.subTest(payload=payload):
                status, body = self.request("/api/restore", payload)
                self.assertEqual(status, expected_status)
                self.assertEqual(body, {"error": expected_error})
                self.assertEqual(self.backup_files(backup_dir), files_before)
                self.assertEqual(self.request("/api/backups")[1], backups_before)
                self.assertEqual(self.request("/api/issue")[1], issue_before)
        assert_integrity(self, self.tmp / "news.sqlite3")

    def test_restore_requires_reading_page_origin_and_json_body(self):
        self.assertEqual(self.request("/api/note", {"text": "Synthetic note kept"})[0], 200)
        status, _ = self.request("/api/backups", {})
        self.assertEqual(status, 200)
        backup_dir = self.tmp / "backups"
        files_before = self.backup_files(backup_dir)
        _, backups_before = self.request("/api/backups")
        for options in ({"origin": "https://example.invalid"},
                        {"content_type": "text/plain"}):
            with self.subTest(options=options):
                # Rejected headers are handled before the body is read. A zero-length
                # body avoids a TCP reset on Windows when the server closes that socket.
                status, body = self.request("/api/restore", raw=b"", method="POST", **options)
                self.assertEqual(status, 403)
                self.assertEqual(body, {
                    "error": "Requests must come from the Dawnfold reading page.",
                })
                self.assertEqual(self.backup_files(backup_dir), files_before)
                self.assertEqual(self.request("/api/backups")[1], backups_before)
        for raw, expected in ((b"{", "Invalid data."), (b"[]", "Invalid request.")):
            with self.subTest(raw=raw):
                status, body = self.request("/api/restore", raw=raw)
                self.assertEqual(status, 400)
                self.assertEqual(body, {"error": expected})
                self.assertEqual(self.backup_files(backup_dir), files_before)
                self.assertEqual(self.request("/api/backups")[1], backups_before)
        assert_integrity(self, self.tmp / "news.sqlite3")

    def test_concurrent_http_backups_and_restores_serialize(self):
        self.assertEqual(self.request("/api/note", {"text": "Synthetic note base"})[0], 200)
        status, created = self.request("/api/backups", {})
        self.assertEqual(status, 200)
        base = created["name"]
        self.assertEqual(
            self.request("/api/note", {"text": "Synthetic note changed"})[0], 200
        )
        before_names = {item["name"] for item in self.request("/api/backups")[1]["backups"]}
        barrier = threading.Barrier(5)
        outcomes = []
        guard = threading.Lock()
        operations = [("backup", "/api/backups", {})] * 3 + [
            ("restore", "/api/restore", {"name": base}),
            ("restore", "/api/restore", {"name": base}),
        ]

        class IncreasingDateTime(datetime):
            clock = threading.Lock()
            last = None

            @classmethod
            def now(cls, tz=None):
                with cls.clock:
                    current = datetime.now(tz)
                    if cls.last is not None and current <= cls.last:
                        current = cls.last + timedelta(microseconds=1)
                    cls.last = current
                    return current

        def worker(kind, path, payload):
            try:
                barrier.wait(10)
                status, body = self.request(path, payload)
            except BaseException as error:
                status, body = "error", f"{type(error).__name__}: {error}"
            with guard:
                outcomes.append((kind, status, body))

        threads = [threading.Thread(target=worker, args=operation, daemon=True)
                   for operation in operations]
        with mock.patch.object(sidebar, "datetime", IncreasingDateTime):
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(15)

        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertEqual(len(outcomes), 5)
        for kind, status, body in outcomes:
            self.assertEqual(status, 200, (kind, body))
            if kind == "restore":
                self.assertEqual(body["note"], "Synthetic note base")
            else:
                self.assertRegex(
                    body["name"], r"^Dawnfold-\d{8}-\d{6}-\d{6}\.sqlite3$"
                )
        after_names = {item["name"]
                       for item in self.request("/api/backups")[1]["backups"]}
        self.assertEqual(len(after_names - before_names), 5)
        self.assertEqual(len(after_names), len(before_names) + 5)
        for name in after_names - before_names:
            path = self.tmp / "backups" / name
            backup.validate(path, NEWS_DB_ID, NEWS_SCHEMA_VERSION)
            assert_integrity(self, path)
        self.assertEqual(self.request("/api/issue")[1]["note"], "Synthetic note base")
        assert_integrity(self, self.tmp / "news.sqlite3")
        self.assertEqual(
            [path.name for path in (self.tmp / "backups").iterdir() if ".tmp" in path.name],
            [],
        )

    def test_legacy_schema_v1_backup_restores_and_migrates_through_http(self):
        backup_dir = self.tmp / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        malformed = backup_dir / "before-install-20260101-000000.sqlite3"
        with closing(sqlite3.connect(malformed)) as conn, conn:
            conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
            conn.execute("PRAGMA user_version = 1")
            conn.execute("CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT UNIQUE)")
        name = "before-install-20260101-000001.sqlite3"
        story = make_story(7, "Legacy synthetic archive story", source="bbc")
        with closing(sqlite3.connect(backup_dir / name)) as conn, conn:
            conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
            conn.execute("PRAGMA user_version = 1")
            conn.execute("CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT)")
            conn.executemany("INSERT INTO news_state VALUES (?, ?)", [
                ("note", json.dumps("Synthetic legacy HTTP note")),
                ("prefs", json.dumps(dict(DEFAULTS, explore=0, sources=[]))),
                ("cache", json.dumps({"bbc": {"status": "ok", "at": int(time.time()),
                                              "stories": [story]}})),
            ])
        files_before = self.backup_files(backup_dir)
        status, body = self.request("/api/restore", {"name": malformed.name})
        self.assertEqual(status, 400)
        self.assertEqual(body, {"error": "Backup is missing the essential news_state schema."})
        self.assertEqual(self.backup_files(backup_dir), files_before)
        self.assertEqual(self.request("/api/issue")[1]["note"], "")
        status, restored = self.request("/api/restore", {"name": name})
        self.assertEqual(status, 200)
        self.assertEqual(restored["note"], "Synthetic legacy HTTP note")
        self.assertEqual(restored["prefs"]["explore"], 0)
        matching = self.request("/api/search", {"query": "synthetic"})[1]["results"]
        self.assertEqual([item["id"] for item in matching], [story["id"]])
        after = self.request("/api/backups")[1]["backups"]
        self.assertEqual(len(after), len(files_before) + 1)
        assert_integrity(self, self.tmp / "news.sqlite3")


if __name__ == "__main__":
    unittest.main()
