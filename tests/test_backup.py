import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from patchcue import backup, library
from patchcue.core import Invalid
from patchcue.sidebar import DEFAULTS, NEWS_DB_ID, NEWS_SCHEMA_VERSION, Newsroom


class BackupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.room = Newsroom(Path(temporary.name) / "news.sqlite3")

    def test_mixed_backup_names_sort_by_date(self):
        names = ["Dawnfold-20261228-123456-000123.sqlite3",
                 "before-install-20261228-123456.sqlite3",
                 "PatchCue-20261227-103456-012345.sqlite3"]
        self.room.backup_dir.mkdir(exist_ok=True)
        for name in reversed(names):
            (self.room.backup_dir / name).touch()
        self.assertEqual([item["name"] for item in self.room.backups()], names)

    def test_restore_and_recover_previous_state(self):
        self.room.save_note("first")
        first = self.room.create_backup()
        self.room.save_note("second")
        self.room.write(prefs=dict(DEFAULTS, explore=3))
        second = self.room.create_backup()
        self.assertNotEqual(first, second)
        restored = self.room.restore_backup(first)
        self.assertEqual(restored["note"], "first")
        self.assertEqual(restored["prefs"], DEFAULTS)
        copies = self.room.backups()
        self.assertEqual(len(copies), 3)
        self.assertTrue(all(item["size"] > 0 for item in copies))
        previous = self.room.restore_backup(copies[0]["name"])
        self.assertEqual(previous["note"], "second")
        self.assertEqual(previous["prefs"]["explore"], 3)

    def test_rejects_invalid_paths_and_damaged_files(self):
        self.room.save_note("keep me")
        name = self.room.create_backup()
        path = self.room.backup_dir / name
        for invalid in (str(path), "../news.sqlite3", "..\\news.sqlite3", "", ".", ".."):
            with self.assertRaises(Invalid):
                self.room.restore_backup(invalid)
        path.write_bytes(b"not a database")
        with self.assertRaises(Invalid):
            self.room.restore_backup(name)
        self.assertEqual(self.room.snapshot()["note"], "keep me")

    def test_rejects_newer_schema(self):
        name = self.room.create_backup()
        with closing(sqlite3.connect(self.room.backup_dir / name)) as conn, conn:
            conn.execute(f"PRAGMA user_version = {NEWS_SCHEMA_VERSION + 1}")
        with self.assertRaises(Invalid):
            self.room.restore_backup(name)

    def test_backup_is_healthy_v2_and_never_overwrites(self):
        self.room.save_note("healthy state")
        name = self.room.create_backup()
        path = self.room.backup_dir / name
        with closing(sqlite3.connect(path)) as conn:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(conn.execute("PRAGMA application_id").fetchone()[0], NEWS_DB_ID)
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], NEWS_SCHEMA_VERSION)
            self.assertEqual(dict(conn.execute("SELECT key, value FROM news_state"))["note"],
                             json.dumps("healthy state"))
        with self.assertRaises(FileExistsError):
            backup.backup(self.room.path, path)
        self.assertEqual(self.room.backups(), [{"name": name, "size": path.stat().st_size}])
        leftovers = [item.name for item in self.room.backup_dir.iterdir()
                     if item.name.startswith(f".{name}.")]
        self.assertEqual(leftovers, [])

    def test_failed_backup_leaves_no_destination_or_temporary_file(self):
        damaged = self.room.path.parent / "damaged.sqlite3"
        damaged.write_bytes(b"not a database")
        destination = self.room.backup_dir / "PatchCue-20260101-000000-000000.sqlite3"
        with self.assertRaises(Invalid):
            backup.backup(damaged, destination)
        self.assertFalse(destination.exists())
        leftovers = [item.name for item in destination.parent.iterdir()
                     if item.name.startswith(f".{destination.name}.")]
        self.assertEqual(leftovers, [])

    def test_rejects_corrupt_or_unsupported_backups_without_changes(self):
        self.room.save_note("keep me")
        name = self.room.create_backup()
        path = self.room.backup_dir / name
        original = path.read_bytes()
        mutations = (
            ("wrong application", lambda conn: conn.execute("PRAGMA application_id = 7")),
            ("older schema", lambda conn: conn.execute(
                f"PRAGMA user_version = {NEWS_SCHEMA_VERSION - 1}")),
            ("newer schema", lambda conn: conn.execute(
                f"PRAGMA user_version = {NEWS_SCHEMA_VERSION + 1}")),
            ("missing archive table", lambda conn: conn.execute(
                "DROP TABLE news_library")),
            ("extra table", lambda conn: conn.execute("CREATE TABLE extra (value TEXT)")),
            ("unexpected view", lambda conn: conn.execute("CREATE VIEW extra_view AS SELECT 1")),
            ("malicious trigger", lambda conn: conn.execute(
                "CREATE TRIGGER backup_must_not_run AFTER INSERT ON news_state "
                "BEGIN DELETE FROM news_state; END")),
        )
        for label, mutate in mutations:
            with self.subTest(label):
                path.write_bytes(original)
                with closing(sqlite3.connect(path)) as conn, conn:
                    mutate(conn)
                before = len(self.room.backups())
                with self.assertRaises(Invalid):
                    self.room.restore_backup(name)
                self.assertEqual(self.room.snapshot()["note"], "keep me")
                self.assertEqual(len(self.room.backups()), before)

    def test_restores_minimal_trusted_schema_v2_backup(self):
        self.room.backup_dir.mkdir(parents=True, exist_ok=True)
        name = "PatchCue-20260101-000000-000000.sqlite3"
        with closing(sqlite3.connect(self.room.backup_dir / name)) as conn, conn:
            conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
            conn.execute(f"PRAGMA user_version = {NEWS_SCHEMA_VERSION}")
            conn.executescript("""
                CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT);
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
                );
            """)
            conn.execute("INSERT INTO news_state VALUES ('note', ?)",
                         (json.dumps("from synthetic backup"),))
        restored = self.room.restore_backup(name)
        self.assertEqual(restored["note"], "from synthetic backup")
        with closing(sqlite3.connect(self.room.path)) as conn:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(conn.execute("PRAGMA application_id").fetchone()[0], NEWS_DB_ID)
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], NEWS_SCHEMA_VERSION)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(news_library)")}
            self.assertTrue({"id", "title", "summary", "at", "url", "source", "topics",
                             "kind"} <= columns)
        self.assertEqual(self.room.search({"query": "missing"})["results"], [])

    def test_rejects_untrusted_schema_variants(self):
        self.room.backup_dir.mkdir(parents=True, exist_ok=True)
        state = "CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT);\n"
        library = """CREATE TABLE news_library (
            rowid INTEGER PRIMARY KEY,
            id TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            summary TEXT NOT NULL,
            at INTEGER NOT NULL,
            url TEXT NOT NULL,
            source TEXT NOT NULL,
            topics TEXT NOT NULL,
            kind TEXT NOT NULL
        );"""
        variants = (
            ("missing columns", state + "CREATE TABLE news_library (id TEXT, title TEXT);"),
            ("wrong column type", state + library.replace("at INTEGER", "at TEXT")),
            ("extra table", state + library + "CREATE TABLE extra (x TEXT);"),
            ("missing key constraint",
             "CREATE TABLE news_state (key TEXT, value TEXT);\n" + library),
        )
        for index, (label, script) in enumerate(variants, start=1):
            with self.subTest(label):
                name = f"PatchCue-20260101-0000{index:02d}-0000{index:02d}.sqlite3"
                with closing(sqlite3.connect(self.room.backup_dir / name)) as conn, conn:
                    conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
                    conn.execute(f"PRAGMA user_version = {NEWS_SCHEMA_VERSION}")
                    conn.executescript(script)
                with self.assertRaises(Invalid):
                    self.room.restore_backup(name)

    def test_failed_restore_rolls_back_after_partial_damage(self):
        self.room.save_note("before")
        self.room.write(prefs=dict(DEFAULTS, explore=3))
        older = self.room.create_backup()
        with closing(sqlite3.connect(self.room.backup_dir / older)) as conn, conn:
            conn.execute("UPDATE news_state SET value = ? WHERE key = 'note'",
                         (json.dumps("older"),))
        self.room.save_note("current")
        real_restore = backup.restore
        attempts = []

        def damaging_restore(target, source, *args, **kwargs):
            attempts.append(Path(source).name)
            if len(attempts) == 1:
                with closing(sqlite3.connect(target)) as conn, conn:
                    conn.execute("DELETE FROM news_state")
                raise OSError("simulated restore failure")
            return real_restore(target, source, *args, **kwargs)

        with (
            mock.patch.object(backup, "restore", side_effect=damaging_restore),
            self.assertRaises(OSError),
        ):
            self.room.restore_backup(older)
        self.assertEqual(attempts, [older])
        state = self.room.snapshot()
        self.assertEqual(state["note"], "current")
        self.assertEqual(state["prefs"]["explore"], 3)
        self.assertEqual(len(self.room.backups()), 2)

    def test_post_restore_initialization_failure_rolls_back(self):
        self.room.save_note("current")
        older = self.room.create_backup()
        with closing(sqlite3.connect(self.room.backup_dir / older)) as conn, conn:
            conn.execute("UPDATE news_state SET value = ? WHERE key = 'note'",
                         (json.dumps("older"),))
        with (
            mock.patch("patchcue.sidebar.library.initialize",
                       side_effect=RuntimeError("simulated initialization failure")),
            self.assertRaises(RuntimeError),
        ):
            self.room.restore_backup(older)
        self.assertEqual(self.room.snapshot()["note"], "current")
        self.assertEqual(len(self.room.backups()), 2)
        backup.validate(self.room.backup_dir / self.room.backups()[0]["name"],
                        NEWS_DB_ID, NEWS_SCHEMA_VERSION)

    def test_restore_rejects_source_aliased_to_target(self):
        self.room.save_note("keep")
        with self.assertRaises(ValueError):
            backup.restore(self.room.path, self.room.path, NEWS_DB_ID, NEWS_SCHEMA_VERSION)
        with self.assertRaises(ValueError):
            backup.restore(self.room.path, self.room.path.parent / "." / self.room.path.name,
                           NEWS_DB_ID, NEWS_SCHEMA_VERSION)
        self.assertEqual(self.room.snapshot()["note"], "keep")

    def test_backup_and_restore_serialize_with_concurrent_writers(self):
        self.room.save_note("baseline")
        baseline = self.room.create_backup()
        stopping = threading.Event()
        errors = []

        def writer():
            count = 0
            try:
                while not stopping.is_set():
                    count += 1
                    self.room.save_note(f"draft-{count}")
            except BaseException as error:
                errors.append(error)

        workers = [threading.Thread(target=writer, daemon=True) for _ in range(2)]
        for worker in workers:
            worker.start()
        try:
            for _ in range(3):
                self.room.create_backup()
                self.room.restore_backup(baseline)
        finally:
            stopping.set()
            for worker in workers:
                worker.join(timeout=10)
        self.assertEqual(errors, [])
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        for item in self.room.backups():
            self.assertGreater(item["size"], 0)
            backup.validate(self.room.backup_dir / item["name"],
                            NEWS_DB_ID, NEWS_SCHEMA_VERSION)
        with closing(sqlite3.connect(self.room.path)) as conn:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(conn.execute("PRAGMA application_id").fetchone()[0], NEWS_DB_ID)
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], NEWS_SCHEMA_VERSION)
        self.assertIsInstance(self.room.snapshot()["note"], str)

    def test_rejects_archive_and_state_constraint_variants(self):
        self.room.save_note("keep")
        self.room.backup_dir.mkdir(parents=True, exist_ok=True)
        state = "CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT);\n"
        library = """CREATE TABLE news_library (
            rowid INTEGER PRIMARY KEY,
            id TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            summary TEXT NOT NULL,
            at INTEGER NOT NULL,
            url TEXT NOT NULL,
            source TEXT NOT NULL,
            topics TEXT NOT NULL,
            kind TEXT NOT NULL
        );"""
        implicit = library.replace("            rowid INTEGER PRIMARY KEY,\n", "")
        without_rowid = implicit.replace(
            "id TEXT NOT NULL UNIQUE", "id TEXT PRIMARY KEY").replace(
            "        );", "        ) WITHOUT ROWID;")
        variants = (
            ("archive without id constraint", state + implicit.replace(
                "id TEXT NOT NULL UNIQUE", "id TEXT NOT NULL")),
            ("archive without rowid", state + without_rowid),
            ("state with extra unique", state.replace("value TEXT", "value TEXT UNIQUE") + library),
            ("state with check", state.replace(
                "value TEXT", "value TEXT CHECK (length(value) < 10)") + library),
        )
        for index, (label, script) in enumerate(variants, start=1):
            with self.subTest(label):
                name = f"PatchCue-20260102-0000{index:02d}-0000{index:02d}.sqlite3"
                with closing(sqlite3.connect(self.room.backup_dir / name)) as conn, conn:
                    conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
                    conn.execute(f"PRAGMA user_version = {NEWS_SCHEMA_VERSION}")
                    conn.executescript(script)
                before = len(self.room.backups())
                with self.assertRaises(Invalid):
                    self.room.restore_backup(name)
                self.assertEqual(self.room.snapshot()["note"], "keep")
                self.assertEqual(len(self.room.backups()), before)

    def test_malformed_state_is_reported_as_invalid_and_rolled_back(self):
        self.room.save_note("keep")
        name = self.room.create_backup()
        with closing(sqlite3.connect(self.room.backup_dir / name)) as conn, conn:
            conn.execute("INSERT OR REPLACE INTO news_state VALUES ('saved', '[]')")
        with self.assertRaises(Invalid):
            self.room.restore_backup(name)
        self.assertEqual(self.room.snapshot()["note"], "keep")
        self.assertEqual(len(self.room.backups()), 2)

    def test_duplicate_session_write_is_serialized_with_restore(self):
        self.room.save_note("baseline")
        older = self.room.create_backup()
        self.room.save_note("current")
        other = Newsroom(self.room.path)
        entered, release, written = threading.Event(), threading.Event(), threading.Event()
        outcome = {}
        real_replace = os.replace

        def slow_replace(source, target):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("timed out waiting for restore")
            return real_replace(source, target)

        def restore():
            try:
                outcome["note"] = self.room.restore_backup(older)["note"]
            except BaseException as error:
                outcome["error"] = error

        def writer():
            try:
                other.save_note("written during restore")
            finally:
                written.set()

        scribe = None
        with mock.patch("patchcue.backup.os.replace", side_effect=slow_replace):
            restorer = threading.Thread(target=restore)
            restorer.start()
            try:
                self.assertTrue(entered.wait(5))
                scribe = threading.Thread(target=writer)
                scribe.start()
                self.assertFalse(written.wait(0.1))
            finally:
                release.set()
                restorer.join(10)
                if scribe is not None:
                    scribe.join(10)
        self.assertNotIn("error", outcome)
        self.assertFalse(restorer.is_alive())
        self.assertEqual(outcome.get("note"), "baseline")
        self.assertEqual(other.snapshot()["note"], "written during restore")

    def test_duplicate_session_write_survives_failed_restore_rollback(self):
        self.room.save_note("before")
        older = self.room.create_backup()
        self.room.save_note("current")
        other = Newsroom(self.room.path)
        errors = []

        def writer():
            try:
                other.save_note("written during failed restore")
            except BaseException as error:
                errors.append(error)

        scribe = threading.Thread(target=writer)

        def fail_during_duplicate_write(target, source, *args, **kwargs):
            scribe.start()
            raise OSError("simulated restore failure before touching target")

        with (
            mock.patch.object(backup, "restore", side_effect=fail_during_duplicate_write),
            self.assertRaises(OSError),
        ):
            try:
                self.room.restore_backup(older)
            finally:
                if scribe.ident is not None:
                    scribe.join(10)
        self.assertEqual(errors, [])
        self.assertFalse(scribe.is_alive())
        self.assertEqual(other.snapshot()["note"], "written during failed restore")
        self.assertEqual(len(self.room.backups()), 2)

    def test_failed_rollback_is_reported(self):
        self.room.save_note("keep")
        older = self.room.create_backup()
        self.room.save_note("current")

        def damage_then_fail(target, source, *args, **kwargs):
            with closing(sqlite3.connect(target)) as conn, conn:
                conn.execute("DELETE FROM news_state")
            raise OSError("primary restore failed")

        def rollback_fails(target, source, *args, **kwargs):
            raise OSError("rollback restore failed")

        with (
            mock.patch.object(backup, "restore", side_effect=damage_then_fail),
            mock.patch.object(backup, "_restore", side_effect=rollback_fails),
            self.assertRaises(RuntimeError) as caught,
        ):
            self.room.restore_backup(older)
        self.assertIn("rollback", str(caught.exception).lower())
        self.assertIsInstance(caught.exception, Invalid)
        self.assertIsInstance(caught.exception.__cause__, OSError)
        self.assertEqual(self.room.snapshot()["note"], "")

    def test_restores_legacy_schema_v1_backup_and_migrates_archive(self):
        now = int(time.time())
        cached = {
            "id": "a" * 24,
            "title": "Legacy cached observatory report",
            "summary": "Synthetic legacy cached summary",
            "at": now - 120,
            "url": "https://example.invalid/legacy-cache",
            "source": "bbc",
            "topics": ["science"],
            "kind": "article",
        }
        saved = {
            "id": "b" * 24,
            "title": "Legacy saved harbor report",
            "summary": "Synthetic legacy saved summary",
            "at": now - 240,
            "url": "https://example.invalid/legacy-save",
            "source": "dw",
            "topics": ["society"],
            "kind": "article",
            "savedAt": now - 60,
        }
        self.room.write(note="current note", prefs=dict(DEFAULTS, explore=3))
        self.room.backup_dir.mkdir(parents=True, exist_ok=True)
        name = "before-install-20260101-000000.sqlite3"
        legacy = self.room.backup_dir / name
        with closing(sqlite3.connect(legacy)) as conn, conn:
            conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
            conn.execute("PRAGMA user_version = 1")
            conn.execute("CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT)")
            conn.executemany("INSERT INTO news_state VALUES (?, ?)", [
                ("note", json.dumps("legacy note")),
                ("prefs", json.dumps(dict(DEFAULTS, explore=0, sources=[]))),
                ("cache", json.dumps({"bbc": {"status": "ok", "at": now,
                                              "stories": [cached]}})),
                ("saved", json.dumps({saved["id"]: saved})),
            ])
        backup.validate(legacy, NEWS_DB_ID, NEWS_SCHEMA_VERSION)
        restored = self.room.restore_backup(name)
        self.assertEqual(restored["note"], "legacy note")
        self.assertEqual(restored["prefs"]["explore"], 0)
        self.assertEqual(restored["prefs"]["sources"], [])
        self.assertEqual([item["id"] for item in restored["saved"]], [saved["id"]])
        self.assertEqual(
            [hit["id"] for hit in self.room.search({"query": "observatory"})["results"]],
            [cached["id"]],
        )
        self.assertEqual(
            [hit["id"] for hit in self.room.search({"query": "harbor"})["results"]],
            [saved["id"]],
        )
        with closing(sqlite3.connect(self.room.path)) as conn:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(conn.execute("PRAGMA application_id").fetchone()[0], NEWS_DB_ID)
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], NEWS_SCHEMA_VERSION)
        with closing(sqlite3.connect(legacy)) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 1)
        names = {item["name"] for item in self.room.backups()}
        self.assertEqual(len(names), 2)
        self.assertIn(name, names)
        safety_name = (names - {name}).pop()
        self.assertRegex(safety_name, r"^Dawnfold-\d{8}-\d{6}-\d{6}\.sqlite3$")
        backup.validate(self.room.backup_dir / safety_name,
                        NEWS_DB_ID, NEWS_SCHEMA_VERSION)
        with closing(sqlite3.connect(self.room.backup_dir / safety_name)) as conn:
            safety = dict(conn.execute("SELECT key, value FROM news_state"))
        self.assertEqual(json.loads(safety["note"]), "current note")
        self.assertEqual(json.loads(safety["prefs"])["explore"], 3)
        recovered = self.room.restore_backup(safety_name)
        self.assertEqual(recovered["note"], "current note")
        self.assertEqual(recovered["prefs"]["explore"], 3)

    def test_rejects_untrusted_legacy_schema_v1_variants_before_safety_snapshot(self):
        self.room.save_note("keep")
        self.room.backup_dir.mkdir(parents=True, exist_ok=True)
        state = "CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT);\n"
        archive = (
            "CREATE TABLE news_library (id TEXT PRIMARY KEY, title TEXT, summary TEXT, "
            "at INTEGER, url TEXT, source TEXT, topics TEXT, kind TEXT);\n"
        )
        variants = (
            ("missing state", "", None),
            ("extra table", state + "CREATE TABLE extra (value TEXT);\n", None),
            ("unexpected view", state + "CREATE VIEW extra_view AS SELECT 1;\n", None),
            ("extra index", state + "CREATE INDEX news_state_value ON news_state(value);\n",
             None),
            ("extra trigger", state + "CREATE TRIGGER legacy_trigger AFTER INSERT ON "
             "news_state BEGIN DELETE FROM news_state; END;\n", None),
            ("archive table", state + archive, "Backup database version is not supported."),
            ("state unique", "CREATE TABLE news_state (key TEXT PRIMARY KEY, "
             "value TEXT UNIQUE);\n", None),
            ("state check", "CREATE TABLE news_state (key TEXT PRIMARY KEY, "
             "value TEXT CHECK (length(value) < 100));\n", None),
            ("state missing primary key", "CREATE TABLE news_state (key TEXT, value TEXT);\n",
             None),
            ("state extra column", "CREATE TABLE news_state (key TEXT PRIMARY KEY, "
             "value TEXT, extra TEXT);\n", None),
        )
        for index, (label, script, message) in enumerate(variants, start=1):
            with self.subTest(label):
                name = f"before-install-20260102-{index:06d}.sqlite3"
                path = self.room.backup_dir / name
                with closing(sqlite3.connect(path)) as conn, conn:
                    conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
                    conn.execute("PRAGMA user_version = 1")
                    conn.executescript(script)
                files_before = sorted(item.name for item in self.room.backup_dir.iterdir())
                with self.assertRaises(Invalid) as caught:
                    self.room.restore_backup(name)
                if message is not None:
                    self.assertEqual(str(caught.exception), message)
                self.assertEqual(
                    sorted(item.name for item in self.room.backup_dir.iterdir()),
                    files_before,
                )
                self.assertEqual(self.room.snapshot()["note"], "keep")

    def test_malformed_legacy_state_is_reported_as_invalid_and_rolled_back(self):
        self.room.save_note("keep")
        self.room.backup_dir.mkdir(parents=True, exist_ok=True)
        cases = (
            ("saved list", "saved", "[]"),
            ("cache list", "cache", "[]"),
            ("cache stories", "cache", '{"bbc": {"stories": "bad"}}'),
            ("invalid json", "saved", "{bad"),
        )
        for index, (label, key, value) in enumerate(cases, start=1):
            with self.subTest(label):
                name = f"before-install-20260104-{index:06d}.sqlite3"
                path = self.room.backup_dir / name
                with closing(sqlite3.connect(path)) as conn, conn:
                    conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
                    conn.execute("PRAGMA user_version = 1")
                    conn.execute("CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT)")
                    conn.execute("INSERT INTO news_state VALUES (?, ?)", (key, value))
                before = {item["name"] for item in self.room.backups()}
                with self.assertRaises(Invalid) as caught:
                    self.room.restore_backup(name)
                self.assertEqual(str(caught.exception),
                                 "This backup contains unreadable data.")
                after = {item["name"] for item in self.room.backups()}
                new = after - before
                self.assertEqual(len(new), 1)
                self.assertRegex(new.pop(), r"^Dawnfold-\d{8}-\d{6}-\d{6}\.sqlite3$")
                self.assertEqual(self.room.snapshot()["note"], "keep")
        with self.assertRaises(Invalid) as caught:
            backup.restore(self.room.path, self.room.backup_dir / name,
                           NEWS_DB_ID, NEWS_SCHEMA_VERSION)
        self.assertEqual(str(caught.exception), "This backup contains unreadable data.")
        self.assertEqual(self.room.snapshot()["note"], "keep")

    def test_legacy_restore_failure_after_replace_rolls_back_and_retains_snapshot(self):
        self.room.save_note("current")
        self.room.backup_dir.mkdir(parents=True, exist_ok=True)
        name = "before-install-20260103-000000.sqlite3"
        with closing(sqlite3.connect(self.room.backup_dir / name)) as conn, conn:
            conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
            conn.execute("PRAGMA user_version = 1")
            conn.execute("CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute("INSERT INTO news_state VALUES ('note', ?)",
                         (json.dumps("legacy"),))
        real_initialize = library.initialize
        calls = []

        def initialize(conn):
            calls.append(conn)
            if len(calls) == 2:
                raise RuntimeError("simulated post-restore initialization failure")
            return real_initialize(conn)

        with (
            mock.patch("patchcue.sidebar.library.initialize", side_effect=initialize),
            self.assertRaises(RuntimeError),
        ):
            self.room.restore_backup(name)
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.room.snapshot()["note"], "current")
        names = {item["name"] for item in self.room.backups()}
        self.assertEqual(len(names), 2)
        safety = (names - {name}).pop()
        backup.validate(self.room.backup_dir / safety, NEWS_DB_ID, NEWS_SCHEMA_VERSION)
