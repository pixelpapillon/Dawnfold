"""Regression tests for first-observation metadata in its own SQLite table."""

import json
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest import mock

from patchcue import backup, library
from patchcue.core import DAY, Invalid
from patchcue.sidebar import DEFAULTS, NEWS_DB_ID, NEWS_SCHEMA_VERSION, Newsroom


NOW = 1_800_000_000
OBSERVATION = library.OBSERVATION_TABLE
OLD_LIBRARY_SQL = """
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
"""


def story(ident, *, title="Market update", summary="", at=NOW, source="bbc",
          topics=("world",), kind="article"):
    return {
        "id": ident,
        "title": title,
        "summary": summary,
        "at": at,
        "url": f"https://example.invalid/{ident}",
        "source": source,
        "topics": list(topics),
        "kind": kind,
    }


def table_exists(conn, name):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone() is not None


def observation_rows(conn):
    if not table_exists(conn, OBSERVATION):
        return {}
    return dict(conn.execute(
        f"SELECT id, observed_at FROM {OBSERVATION} ORDER BY id"
    ))


def put_file(path, stories, *, observed_at=None, observe=True):
    with closing(sqlite3.connect(path)) as conn, conn:
        library.put(conn, stories, observed_at=observed_at, observe=observe)


def write_v2_database(path, stories=(), *, state=None, observation=False):
    """Write a pre-observation (or optional-table) v2 database without FTS."""
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
        conn.execute(f"PRAGMA user_version = {NEWS_SCHEMA_VERSION}")
        conn.execute("CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute(OLD_LIBRARY_SQL)
        conn.execute("CREATE INDEX news_library_recent ON news_library(at DESC, id)")
        if observation:
            conn.execute(library.OBSERVATION_SQL)
        for key, value in (state or {}).items():
            conn.execute("INSERT INTO news_state VALUES (?, ?)", (key, json.dumps(value)))
        conn.executemany(
            "INSERT INTO news_library(id, title, summary, at, url, source, topics, kind) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(item["id"], item["title"], item["summary"], item["at"], item["url"],
              item["source"], json.dumps(item["topics"]), item["kind"])
             for item in stories],
        )
    return path


class ObservationMemoryTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.indexed = library.initialize(self.conn)
        self.conn.commit()
        self.indexed_modes = (True, False) if self.indexed else (False,)

    def test_separate_table_schema_and_public_story_shape(self):
        columns = [
            (row[1], (row[2] or "").upper(), row[3], row[5])
            for row in self.conn.execute(f"PRAGMA table_xinfo({OBSERVATION})")
        ]
        self.assertEqual(columns, [
            ("id", "TEXT", 1, 1),
            ("observed_at", "INTEGER", 1, 0),
        ])
        self.assertIn(OBSERVATION, library.TABLES)
        library.put(self.conn, [story("first", title="Climate bulletin")], observed_at=NOW)
        self.conn.commit()
        self.assertFalse(table_exists(self.conn, "news_state"))
        self.assertEqual(observation_rows(self.conn), {"first": NOW})
        self.assertEqual(library.first_seen(self.conn, "first"), NOW)
        self.assertEqual(library.first_seen_map(self.conn), {"first": NOW})
        self.assertEqual(library.get(self.conn, "first"),
                         story("first", title="Climate bulletin"))
        hit = library.search(self.conn, {"query": "Climate"}, NOW, indexed=self.indexed)["results"][0]
        self.assertEqual(set(hit), set(library.FIELDS) | {"topic", "reason", "coverage"})
        self.assertNotIn("first_seen", hit)
        self.assertNotIn("observed_at", hit)

    def test_explicit_and_default_clock_are_write_time_values(self):
        library.put(self.conn, [story("explicit")], observed_at=NOW)
        with mock.patch.object(library.time, "time", return_value=NOW + 0.9):
            library.put(self.conn, [story("clocked")])
        with mock.patch.object(library.time, "time", return_value=NOW + 300):
            library.put(self.conn, [story("later")])
        self.conn.commit()
        self.assertEqual(observation_rows(self.conn), {
            "explicit": NOW, "clocked": NOW, "later": NOW + 300,
        })

    def test_only_new_stories_are_observed_and_old_rows_stay_unknown(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.execute(OLD_LIBRARY_SQL)
        old = story("old", at=NOW - DAY)
        conn.execute(
            "INSERT INTO news_library(id, title, summary, at, url, source, topics, kind) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (old["id"], old["title"], old["summary"], old["at"], old["url"],
             old["source"], json.dumps(old["topics"]), old["kind"]),
        )
        conn.commit()
        self.assertIsNone(library.first_seen(conn, "old"))
        self.assertEqual(library.first_seen_map(conn), {"old": None})
        library.put(conn, [
            story("old", title="Updated old headline"),
            story("fresh", title="Fresh headline"),
        ], observed_at=NOW)
        conn.commit()
        self.assertEqual(observation_rows(conn), {"fresh": NOW})
        self.assertIsNone(library.first_seen(conn, "old"))
        self.assertEqual(library.first_seen(conn, "fresh"), NOW)
        self.assertEqual(library.first_seen_map(conn), {"fresh": NOW, "old": None})
        self.assertEqual(library.get(conn, "old")["title"], "Updated old headline")
        library.put(conn, [story("old", title="Updated again")], observed_at=NOW + 100)
        conn.commit()
        self.assertEqual(observation_rows(conn), {"fresh": NOW})
        self.assertIsNone(library.first_seen(conn, "old"))

    def test_duplicate_batch_ids_share_one_observation(self):
        library.put(self.conn, [
            story("dup", title="First copy"),
            story("dup", title="Second copy"),
        ], observed_at=NOW)
        self.conn.commit()
        self.assertEqual(observation_rows(self.conn), {"dup": NOW})
        self.assertEqual(library.first_seen(self.conn, "dup"), NOW)
        self.assertEqual(library.get(self.conn, "dup")["title"], "Second copy")
        library.put(self.conn, [story("dup", title="Third copy")], observed_at=NOW + 60)
        self.conn.commit()
        self.assertEqual(observation_rows(self.conn), {"dup": NOW})
        self.assertEqual(library.get(self.conn, "dup")["title"], "Third copy")

    def test_upsert_preserves_observation_and_updates_fts(self):
        library.put(self.conn, [story(
            "kept", title="Original headline", summary="Original wording", at=NOW - DAY,
        )], observed_at=NOW)
        self.conn.commit()
        updated = story(
            "kept", title="Updated headline", summary="Revised wording", at=NOW + DAY,
            source="former-feed", topics=("science",), kind="video",
        )
        library.put(self.conn, [updated], observed_at=NOW + 500)
        self.conn.commit()
        self.assertEqual(library.first_seen(self.conn, "kept"), NOW)
        self.assertEqual(observation_rows(self.conn), {"kept": NOW})
        self.assertEqual(library.get(self.conn, "kept"), updated)
        for indexed in self.indexed_modes:
            self.assertEqual(
                [hit["id"] for hit in library.search(
                    self.conn, {"query": "Updated"}, NOW, indexed=indexed)["results"]],
                ["kept"],
            )
            self.assertEqual(
                library.search(self.conn, {"query": "Original"}, NOW, indexed=indexed)["results"],
                [],
            )
        with mock.patch.object(library.time, "time", return_value=NOW + 1000):
            library.put(self.conn, [story("kept", title="Third headline")])
        self.conn.commit()
        self.assertEqual(library.first_seen(self.conn, "kept"), NOW)
        self.assertEqual(library.get(self.conn, "kept")["title"], "Third headline")

    def test_zero_is_known_and_invalid_observed_at_is_rejected_before_writes(self):
        library.put(self.conn, [story("zero")], observed_at=0)
        self.conn.commit()
        self.assertEqual(library.first_seen(self.conn, "zero"), 0)
        before = observation_rows(self.conn)
        for invalid in (True, False, 1.5, "1800000000", -1, [NOW], {"at": NOW}):
            with self.subTest(invalid=invalid), self.assertRaises(Invalid):
                library.put(self.conn, [story("rejected")], observed_at=invalid)
            self.assertIsNone(library.first_seen(self.conn, "rejected"))
            self.assertEqual(observation_rows(self.conn), before)
            self.assertFalse(self.conn.in_transaction)

    def test_rollback_is_coupled_for_archive_and_observation(self):
        library.put(self.conn, [story("kept", title="Committed headline")], observed_at=NOW)
        self.conn.commit()
        library.put(self.conn, [
            story("kept", title="Rolled back headline"),
            story("uncommitted", title="Uncommitted headline"),
        ], observed_at=NOW + 99)
        self.assertTrue(self.conn.in_transaction)
        self.conn.rollback()
        self.assertEqual(library.first_seen(self.conn, "kept"), NOW)
        self.assertIsNone(library.first_seen(self.conn, "uncommitted"))
        self.assertEqual(library.get(self.conn, "kept")["title"], "Committed headline")
        self.assertEqual(observation_rows(self.conn), {"kept": NOW})

        fresh = sqlite3.connect(":memory:")
        self.addCleanup(fresh.close)
        library.initialize(fresh)
        fresh.commit()
        library.put(fresh, [story("gone")], observed_at=NOW)
        fresh.rollback()
        self.assertIsNone(library.get(fresh, "gone"))
        self.assertIsNone(library.first_seen(fresh, "gone"))
        self.assertEqual(observation_rows(fresh), {})

        old = sqlite3.connect(":memory:")
        self.addCleanup(old.close)
        old.execute(OLD_LIBRARY_SQL)
        old.commit()
        library.put(old, [story("new-in-tx")], observed_at=NOW)
        self.assertTrue(old.in_transaction)
        old.rollback()
        self.assertFalse(table_exists(old, OBSERVATION))
        self.assertIsNone(library.first_seen(old, "new-in-tx"))

    def test_observe_false_imports_without_observation_rows(self):
        library.put(self.conn, [story("legacy")], observe=False)
        self.conn.commit()
        self.assertIsNotNone(library.get(self.conn, "legacy"))
        self.assertEqual(observation_rows(self.conn), {})
        self.assertIsNone(library.first_seen(self.conn, "legacy"))
        library.put(self.conn, [story("new")], observed_at=NOW)
        self.conn.commit()
        self.assertEqual(observation_rows(self.conn), {"new": NOW})

    def test_fts_and_fallback_search_parity_with_observations(self):
        library.put(self.conn, [
            story("one", title="Climate bulletin", summary="Latest report"),
            story("two", title="Morning bulletin", summary="Climate notes"),
        ], observed_at=NOW)
        self.conn.commit()
        for indexed in self.indexed_modes:
            self.assertEqual(
                [hit["id"] for hit in library.search(
                    self.conn, {"query": "climate"}, NOW, indexed=indexed)["results"]],
                ["one", "two"],
            )
        library.put(self.conn, [story("one", title="Health bulletin")], observed_at=NOW + 5)
        self.conn.commit()
        for indexed in self.indexed_modes:
            self.assertEqual(
                [hit["id"] for hit in library.search(
                    self.conn, {"query": "climate"}, NOW + 5, indexed=indexed)["results"]],
                ["two"],
            )
        self.assertEqual(library.first_seen(self.conn, "one"), NOW)
        self.assertEqual(library.first_seen(self.conn, "two"), NOW)

    def test_observation_table_is_created_lazily_when_fts_is_unavailable(self):
        class Connection(sqlite3.Connection):
            enable_fts = False

            def execute(self, sql, parameters=()):
                if not self.enable_fts and "CREATE VIRTUAL TABLE" in sql:
                    raise sqlite3.OperationalError("no such module: fts5")
                return super().execute(sql, parameters)

        conn = sqlite3.connect(":memory:", factory=Connection)
        self.addCleanup(conn.close)
        self.assertFalse(library.initialize(conn))
        self.assertFalse(table_exists(conn, OBSERVATION))
        library.put(conn, [story("archive", title="Handcrafted furniture")],
                    observed_at=NOW)
        conn.commit()
        self.assertTrue(table_exists(conn, OBSERVATION))
        self.assertEqual(library.first_seen(conn, "archive"), NOW)
        fallback = library.search(conn, {"query": "furniture"}, NOW, indexed=False)
        self.assertEqual([hit["id"] for hit in fallback["results"]], ["archive"])
        if self.indexed:
            conn.enable_fts = True
            self.assertTrue(library.initialize(conn))
            conn.commit()
            indexed = library.search(conn, {"query": "furniture"}, NOW, indexed=True)
            self.assertEqual(indexed, fallback)
            self.assertEqual(library.first_seen(conn, "archive"), NOW)

    def test_first_seen_ignores_missing_stories_and_orphan_observations(self):
        self.assertIsNone(library.first_seen(self.conn, "missing"))
        library.put(self.conn, [story("archived")], observed_at=NOW)
        self.conn.execute(
            f"INSERT INTO {OBSERVATION}(id, observed_at) VALUES ('orphan', ?)", (NOW,)
        )
        self.conn.commit()
        self.assertIsNone(library.first_seen(self.conn, "orphan"))
        self.assertEqual(library.first_seen_map(self.conn), {"archived": NOW})


class ObservationFileTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)

    def test_new_backup_roundtrip_preserves_observations_and_fts(self):
        path = self.tmp / "news.sqlite3"
        room = Newsroom(path)
        first = story("first", title="Lunar observatory report", at=NOW - 60)
        room.write(articles=[first], observed_at=NOW)
        self.assertEqual(
            [hit["id"] for hit in room.search({"query": "Lunar"})["results"]], ["first"]
        )
        first_backup = room.create_backup()
        backup_path = room.backup_dir / first_backup
        backup.validate(backup_path, NEWS_DB_ID, NEWS_SCHEMA_VERSION)
        with closing(sqlite3.connect(backup_path)) as conn:
            self.assertEqual(observation_rows(conn), {"first": NOW})
            self.assertEqual(
                conn.execute("PRAGMA user_version").fetchone()[0], NEWS_SCHEMA_VERSION
            )
            conn.execute(
                "INSERT INTO news_library_fts(news_library_fts) VALUES ('integrity-check')"
            )
        second = story("second", title="Harbor transit expansion", at=NOW - 20)
        room.write(articles=[
            story("first", title="Updated observatory report", at=NOW - 30),
            second,
        ], observed_at=NOW + 200)
        with closing(sqlite3.connect(path)) as conn:
            self.assertEqual(library.first_seen(conn, "first"), NOW)
            self.assertEqual(library.first_seen(conn, "second"), NOW + 200)
        room.restore_backup(first_backup)
        with closing(sqlite3.connect(path)) as conn:
            self.assertEqual(observation_rows(conn), {"first": NOW})
            self.assertEqual(library.first_seen(conn, "first"), NOW)
            self.assertIsNone(library.first_seen(conn, "second"))
        self.assertEqual(
            [hit["id"] for hit in room.search({"query": "Lunar"})["results"]], ["first"]
        )
        self.assertEqual(room.search({"query": "Harbor"})["results"], [])
        self.assertNotIn("library_first_seen", room.read())
        third = story("third", title="Fresh harbor report", at=NOW - 10)
        room.write(articles=[
            story("first", title="Updated again", at=NOW - 5), third,
        ], observed_at=NOW + 300)
        with closing(sqlite3.connect(path)) as conn:
            self.assertEqual(observation_rows(conn), {"first": NOW, "third": NOW + 300})
        next_backup = room.create_backup()
        backup.validate(room.backup_dir / next_backup, NEWS_DB_ID, NEWS_SCHEMA_VERSION)

    def test_refresh_uses_batch_clock_for_first_observation(self):
        path = self.tmp / "news.sqlite3"
        room = Newsroom(
            path, collector=lambda keys: {"bbc": [story("a1", source="bbc")]}
        )
        room.write(prefs=dict(DEFAULTS, sources=["bbc"]))
        calls = []

        def fake_time():
            calls.append(1)
            if len(calls) == 1:
                return NOW + 10.5
            if len(calls) == 2:
                return NOW + 42
            return NOW + 999

        class FixedDate(date):
            @classmethod
            def today(cls):
                return cls(2026, 12, 28)

        with (
            mock.patch("patchcue.sidebar.date", FixedDate),
            mock.patch("patchcue.sidebar.time.time", side_effect=fake_time),
        ):
            room.refresh(force=True)
        with closing(sqlite3.connect(path)) as conn:
            self.assertEqual(library.first_seen(conn, "a1"), NOW + 42)

    def test_old_v2_backup_without_observation_table_restores_unknown_rows(self):
        path = self.tmp / "news.sqlite3"
        room = Newsroom(path)
        room.backup_dir.mkdir(parents=True, exist_ok=True)
        name = "PatchCue-20260101-000000-000000.sqlite3"
        old = story("old-cached", title="Legacy harbor report", at=NOW - 300)
        write_v2_database(room.backup_dir / name, [old], state={"note": "kept note"})
        backup.validate(room.backup_dir / name, NEWS_DB_ID, NEWS_SCHEMA_VERSION)
        restored = room.restore_backup(name)
        self.assertEqual(restored["note"], "kept note")
        with closing(sqlite3.connect(path)) as conn:
            self.assertEqual(observation_rows(conn), {})
            self.assertIsNone(library.first_seen(conn, "old-cached"))
            self.assertEqual(library.first_seen_map(conn), {"old-cached": None})
            self.assertEqual(
                conn.execute("PRAGMA user_version").fetchone()[0], NEWS_SCHEMA_VERSION
            )
        self.assertEqual(
            [hit["id"] for hit in room.search({"query": "harbor"})["results"]],
            ["old-cached"],
        )
        room.write(articles=[
            story("old-cached", title="Rebuilt harbor report", at=NOW - 290),
            story("new-after-restore", title="Fresh lunar report", at=NOW - 280),
        ], observed_at=NOW + 401)
        with closing(sqlite3.connect(path)) as conn:
            self.assertEqual(observation_rows(conn),
                             {"new-after-restore": NOW + 401})
            self.assertIsNone(library.first_seen(conn, "old-cached"))
        next_backup = room.create_backup()
        backup.validate(room.backup_dir / next_backup, NEWS_DB_ID, NEWS_SCHEMA_VERSION)

    def test_old_v2_fts_backup_without_optional_table_validates_and_restores(self):
        path = self.tmp / "news.sqlite3"
        room = Newsroom(path)
        room.backup_dir.mkdir(parents=True, exist_ok=True)
        name = "PatchCue-20260102-000000-000000.sqlite3"
        old = story("old-fts", title="Legacy climate observatory", at=NOW - 200)
        with closing(sqlite3.connect(room.backup_dir / name)) as conn, conn:
            if not library.initialize(conn):
                self.skipTest("SQLite build has no FTS5")
            conn.execute("CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute(f"DROP TABLE {OBSERVATION}")
            conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
            conn.execute(f"PRAGMA user_version = {NEWS_SCHEMA_VERSION}")
            conn.execute(
                "INSERT INTO news_state VALUES ('note', ?)",
                (json.dumps("kept FTS note"),),
            )
            conn.execute(
                "INSERT INTO news_library(id, title, summary, at, url, source, topics, kind) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (old["id"], old["title"], old["summary"], old["at"], old["url"],
                 old["source"], json.dumps(old["topics"]), old["kind"]),
            )
        with closing(sqlite3.connect(room.backup_dir / name)) as check:
            self.assertFalse(table_exists(check, OBSERVATION))
        backup.validate(room.backup_dir / name, NEWS_DB_ID, NEWS_SCHEMA_VERSION)
        restored = room.restore_backup(name)
        self.assertEqual(restored["note"], "kept FTS note")
        with closing(sqlite3.connect(path)) as conn:
            self.assertEqual(observation_rows(conn), {})
            self.assertIsNone(library.first_seen(conn, "old-fts"))
        self.assertEqual(
            [hit["id"] for hit in room.search({"query": "observatory"})["results"]],
            ["old-fts"],
        )
        room.write(articles=[story("fresh-fts", title="Fresh observatory")],
                   observed_at=NOW + 12)
        with closing(sqlite3.connect(path)) as conn:
            self.assertEqual(observation_rows(conn), {"fresh-fts": NOW + 12})
            self.assertIsNone(library.first_seen(conn, "old-fts"))

    def test_legacy_v1_restore_does_not_infer_observation_dates(self):
        path = self.tmp / "news.sqlite3"
        room = Newsroom(path)
        room.backup_dir.mkdir(parents=True, exist_ok=True)
        name = "before-install-20260101-000000.sqlite3"
        cached = story("cached-legacy", title="Legacy cached observatory",
                       summary="Synthetic cached summary", source="bbc", at=NOW - 120)
        saved = story("saved-legacy", title="Legacy saved harbor report", source="dw",
                      at=NOW - 240)
        saved["savedAt"] = NOW - 60
        with closing(sqlite3.connect(room.backup_dir / name)) as conn, conn:
            conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
            conn.execute("PRAGMA user_version = 1")
            conn.execute("CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT)")
            conn.executemany("INSERT INTO news_state VALUES (?, ?)", [
                ("note", json.dumps("legacy note")),
                ("cache", json.dumps({"bbc": {"status": "ok", "at": NOW,
                                              "stories": [cached]}})),
                ("saved", json.dumps({saved["id"]: saved})),
            ])
        backup.validate(room.backup_dir / name, NEWS_DB_ID, NEWS_SCHEMA_VERSION)
        with mock.patch.object(library.time, "time", return_value=NOW + 5000):
            restored = room.restore_backup(name)
        self.assertEqual(restored["note"], "legacy note")
        with closing(sqlite3.connect(path)) as conn:
            self.assertEqual(observation_rows(conn), {})
            self.assertIsNone(library.first_seen(conn, "cached-legacy"))
            self.assertIsNone(library.first_seen(conn, "saved-legacy"))
        self.assertEqual(
            [hit["id"] for hit in room.search({"query": "observatory"})["results"]],
            ["cached-legacy"],
        )
        self.assertEqual(
            [hit["id"] for hit in room.search({"query": "harbor"})["results"]],
            ["saved-legacy"],
        )
        with mock.patch.object(library.time, "time", return_value=NOW + 6000):
            put_file(path, [
                story("cached-legacy", title="Updated observatory"),
                story("brand-new", title="Fresh science report"),
            ])
        with closing(sqlite3.connect(path)) as conn:
            self.assertEqual(observation_rows(conn), {"brand-new": NOW + 6000})
            self.assertIsNone(library.first_seen(conn, "cached-legacy"))
        next_backup = room.create_backup()
        backup.validate(room.backup_dir / next_backup, NEWS_DB_ID, NEWS_SCHEMA_VERSION)

    def test_old_live_v2_database_opens_without_backfilling_rows(self):
        path = self.tmp / "old-live.sqlite3"
        old = story("old-live", title="Old live climate report", at=NOW - 500)
        write_v2_database(path, [old], state={"note": "old note"})
        with closing(sqlite3.connect(path)) as conn, conn:
            before_sql = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'news_library'"
            ).fetchone()
            before_columns = conn.execute("PRAGMA table_info(news_library)").fetchall()
        room = Newsroom(path)
        with closing(sqlite3.connect(path)) as conn:
            self.assertEqual(observation_rows(conn), {})
            self.assertIsNone(library.first_seen(conn, "old-live"))
            self.assertEqual(
                conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'news_library'"
                ).fetchone(),
                before_sql,
            )
            self.assertEqual(conn.execute("PRAGMA table_info(news_library)").fetchall(),
                             before_columns)
        self.assertEqual(room.snapshot()["note"], "old note")
        self.assertEqual(
            [hit["id"] for hit in room.search({"query": "climate"})["results"]],
            ["old-live"],
        )
        room.write(articles=[
            story("old-live", title="Rewritten climate report", at=NOW - 490),
            story("fresh-live", title="Fresh climate report", at=NOW - 480),
        ], observed_at=NOW + 701)
        with closing(sqlite3.connect(path)) as conn:
            self.assertEqual(observation_rows(conn), {"fresh-live": NOW + 701})
            self.assertIsNone(library.first_seen(conn, "old-live"))
        next_backup = room.create_backup()
        backup.validate(room.backup_dir / next_backup, NEWS_DB_ID, NEWS_SCHEMA_VERSION)

    def test_failed_restore_rolls_back_observation_table(self):
        path = self.tmp / "news.sqlite3"
        room = Newsroom(path)
        put_file(path, [story("kept-story", title="Kept headline")], observed_at=NOW)
        backup_name = room.create_backup()
        put_file(path, [
            story("kept-story", title="Kept headline revised"),
            story("newer-story", title="Newer headline"),
        ], observed_at=NOW + 50)

        def damage_then_fail(target, source, *args, **kwargs):
            with closing(sqlite3.connect(target)) as conn, conn:
                conn.execute(f"DELETE FROM {OBSERVATION}")
                conn.execute("DELETE FROM news_library")
                conn.execute("DELETE FROM news_state")
            raise OSError("simulated restore failure")

        with (
            mock.patch.object(backup, "restore", side_effect=damage_then_fail),
            self.assertRaises(OSError),
        ):
            room.restore_backup(backup_name)
        with closing(sqlite3.connect(path)) as conn:
            self.assertEqual(observation_rows(conn),
                             {"kept-story": NOW, "newer-story": NOW + 50})
            self.assertEqual(library.first_seen(conn, "kept-story"), NOW)
            self.assertEqual(library.first_seen(conn, "newer-story"), NOW + 50)
        self.assertEqual(
            [hit["id"] for hit in room.search({"query": "Newer"})["results"]],
            ["newer-story"],
        )
        self.assertEqual(len(room.backups()), 2)

    def test_wal_commit_backup_and_restore_preserve_observations(self):
        path = self.tmp / "news.sqlite3"
        writer = sqlite3.connect(path)
        self.addCleanup(writer.close)
        self.assertEqual(
            writer.execute("PRAGMA journal_mode = WAL").fetchone()[0].lower(), "wal"
        )
        writer.execute("PRAGMA wal_autocheckpoint = 0")
        indexed = library.initialize(writer)
        writer.execute("CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT)")
        writer.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
        writer.execute(f"PRAGMA user_version = {NEWS_SCHEMA_VERSION}")
        library.put(writer, [story("wal-story", title="Committed WAL headline")],
                    observed_at=NOW)
        writer.commit()
        with closing(sqlite3.connect(path)) as reader:
            self.assertEqual(library.first_seen(reader, "wal-story"), NOW)
        backup_path = self.tmp / "wal-backup.sqlite3"
        backup.backup(path, backup_path)
        backup.validate(backup_path, NEWS_DB_ID, NEWS_SCHEMA_VERSION)
        with closing(sqlite3.connect(backup_path)) as copy:
            self.assertEqual(copy.execute("PRAGMA journal_mode").fetchone()[0].lower(),
                             "delete")
            self.assertEqual(observation_rows(copy), {"wal-story": NOW})
        target = self.tmp / "restored.sqlite3"
        backup.restore(target, backup_path, NEWS_DB_ID, NEWS_SCHEMA_VERSION)
        with closing(sqlite3.connect(target)) as restored:
            self.assertEqual(library.first_seen(restored, "wal-story"), NOW)
            self.assertEqual(observation_rows(restored), {"wal-story": NOW})
            for mode in ((True, False) if indexed else (False,)):
                hits = library.search(
                    restored, {"query": "Committed"}, NOW, indexed=mode
                )["results"]
                self.assertEqual([hit["id"] for hit in hits], ["wal-story"])

    def test_strict_guard_accepts_optional_table_and_rejects_forged_objects(self):
        state = "CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT);\n"
        archive = """CREATE TABLE news_library (
            rowid INTEGER PRIMARY KEY,
            id TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            summary TEXT NOT NULL,
            at INTEGER NOT NULL,
            url TEXT NOT NULL,
            source TEXT NOT NULL,
            topics TEXT NOT NULL,
            kind TEXT NOT NULL
        );\n"""
        obs = (
            "CREATE TABLE news_observation ("
            "id TEXT NOT NULL PRIMARY KEY, observed_at INTEGER NOT NULL);\n"
        )
        root = self.tmp / "guard"
        root.mkdir()

        def validate_script(label, script, version=NEWS_SCHEMA_VERSION):
            path = root / f"{label}.sqlite3"
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
                conn.execute(f"PRAGMA user_version = {version}")
                conn.executescript(script)
            backup.validate(path, NEWS_DB_ID, NEWS_SCHEMA_VERSION)

        validate_script("old-v2", state + archive)
        validate_script("with-observation", state + archive + obs)
        variants = (
            ("forged-view", state + archive +
             "CREATE VIEW news_observation AS SELECT id, 0 AS observed_at FROM news_library;\n"),
            ("extra-view", state + archive + obs + "CREATE VIEW extra_view AS SELECT 1;\n"),
            ("observation-trigger", state + archive + obs +
             "CREATE TRIGGER obs_trigger AFTER INSERT ON news_observation "
             "BEGIN DELETE FROM news_observation; END;\n"),
            ("archive-trigger", state + archive + obs +
             "CREATE TRIGGER archive_trigger AFTER INSERT ON news_library "
             "BEGIN DELETE FROM news_library; END;\n"),
            ("text-timestamp", state + archive +
             "CREATE TABLE news_observation ("
             "id TEXT NOT NULL PRIMARY KEY, observed_at TEXT NOT NULL);\n"),
            ("nullable-id", state + archive +
             "CREATE TABLE news_observation ("
             "id TEXT PRIMARY KEY, observed_at INTEGER NOT NULL);\n"),
            ("no-primary-key", state + archive +
             "CREATE TABLE news_observation ("
             "id TEXT NOT NULL, observed_at INTEGER NOT NULL);\n"),
            ("extra-column", state + archive +
             "CREATE TABLE news_observation (id TEXT NOT NULL PRIMARY KEY, "
             "observed_at INTEGER NOT NULL, extra TEXT);\n"),
            ("check-constraint", state + archive +
             "CREATE TABLE news_observation (id TEXT NOT NULL PRIMARY KEY, "
             "observed_at INTEGER NOT NULL CHECK (observed_at >= 0));\n"),
            ("unique-timestamp", state + archive +
             "CREATE TABLE news_observation (id TEXT NOT NULL PRIMARY KEY, "
             "observed_at INTEGER NOT NULL UNIQUE);\n"),
            ("without-rowid", state + archive +
             "CREATE TABLE news_observation (id TEXT NOT NULL PRIMARY KEY, "
             "observed_at INTEGER NOT NULL) WITHOUT ROWID;\n"),
            ("extra-index", state + archive + obs +
             "CREATE INDEX observation_time ON news_observation(observed_at);\n"),
            ("swapped-columns", state + archive +
             "CREATE TABLE news_observation ("
             "observed_at INTEGER NOT NULL, id TEXT NOT NULL PRIMARY KEY);\n"),
            ("other-table", state + archive + obs +
             "CREATE TABLE news_observations (id TEXT PRIMARY KEY);\n"),
        )
        for index, (label, script) in enumerate(variants, start=1):
            with self.subTest(label):
                path = root / f"forged-{index:02d}.sqlite3"
                with closing(sqlite3.connect(path)) as conn, conn:
                    conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
                    conn.execute(f"PRAGMA user_version = {NEWS_SCHEMA_VERSION}")
                    conn.executescript(script)
                with self.assertRaises(Invalid):
                    backup.validate(path, NEWS_DB_ID, NEWS_SCHEMA_VERSION)
        path = root / "v1-observation.sqlite3"
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
            conn.execute("PRAGMA user_version = 1")
            conn.executescript(state + obs)
        with self.assertRaises(Invalid):
            backup.validate(path, NEWS_DB_ID, NEWS_SCHEMA_VERSION)


class ObservationColdReadTests(unittest.TestCase):
    COUNT = 100_000

    def test_100k_observations_do_not_inflate_snapshot_or_lookup_cost(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        path = root / "news.sqlite3"
        room = Newsroom(path)
        cached = story("c" * 24, title="Cached climate bulletin", at=NOW - 30)
        room.write(
            prefs=dict(DEFAULTS, sources=["bbc"]),
            cache={"bbc": {"status": "ok", "at": NOW, "stories": [cached]}},
            checked=date.today().isoformat(),
            checked_sources=["bbc"],
            articles=[cached],
            observed_at=NOW - 20,
        )
        with closing(sqlite3.connect(path, timeout=30.0)) as conn:
            conn.execute("BEGIN")
            conn.executemany(
                "INSERT INTO news_library(id, title, summary, at, url, source, topics, kind) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    (f"{i:024x}", f"Archive story {i}", "", NOW - 1000 - i,
                     f"https://example.invalid/{i}", "bbc", '["world"]', "article")
                    for i in range(self.COUNT)
                ),
            )
            conn.executemany(
                f"INSERT INTO {OBSERVATION}(id, observed_at) VALUES (?, ?)",
                ((f"{i:024x}", NOW - 900 - i) for i in range(self.COUNT)),
            )
            conn.commit()
        last = f"{self.COUNT - 1:024x}"
        started = time.perf_counter()
        cold = sqlite3.connect(path, timeout=30.0)
        self.addCleanup(cold.close)
        plan = cold.execute(
            "EXPLAIN QUERY PLAN SELECT o.observed_at FROM news_library AS a "
            "JOIN news_observation AS o ON o.id = a.id WHERE a.id = ?",
            (last,),
        ).fetchall()
        details = " | ".join(str(row[-1]) for row in plan)
        self.assertNotIn("SCAN", details)
        self.assertIn("SEARCH", details)
        self.assertEqual(library.first_seen(cold, last), NOW - 900 - (self.COUNT - 1))
        self.assertLess(time.perf_counter() - started, 2.0)

        traced = []
        cold.set_trace_callback(traced.append)
        state = Newsroom.read_state(cold)
        cold.set_trace_callback(None)
        self.assertTrue(traced)
        self.assertTrue(any("FROM news_state" in sql for sql in traced))
        self.assertFalse(any(OBSERVATION in sql for sql in traced))
        self.assertFalse(any(
            "observation" in key or "first_seen" in key for key in state
        ))
        with closing(sqlite3.connect(path)) as conn:
            self.assertEqual(
                conn.execute(f"SELECT COUNT(*) FROM {OBSERVATION}").fetchone()[0],
                self.COUNT + 1,
            )

        started = time.perf_counter()
        snapshot = Newsroom(path).snapshot()
        self.assertLess(time.perf_counter() - started, 3.0)
        self.assertEqual(snapshot["health"]["bbc"]["count"], 1)
        self.assertLessEqual(len(snapshot["issue"]), 1)


if __name__ == "__main__":
    unittest.main()
