import json
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest import mock

from patchcue import edition
from patchcue.core import Invalid
from patchcue.news import ARCHIVED_SOURCES, DEFAULT_FEEDS, FEEDS
from patchcue.sidebar import DEFAULTS, NEWS_DB_ID, NEWS_SCHEMA_VERSION, Newsroom

DAY = "2026-12-28"
CANARIES = (
    "CANARY-NOTE-1f4c",
    "CANARY-KEYWORD-2a7b",
    "CANARY-PROJECT-3c8d",
    "CANARY-ROOT-4e9f",
    "CANARY-SAVED-5b1c",
    "CANARY-SKIPPED-6d2e",
    "CANARY-ACTIVITY-7f3a",
    "CANARY-COVERAGE-8a4b",
    "CANARY-STORY-9c5d",
    "CANARY-TOPIC-0e6f",
    "CANARY-CONNECTION-a7b8",
)


def sources():
    return {
        key: {"name": value[0], "url": value[1], "kind": value[3]}
        for key, value in FEEDS.items()
    }


def story(n, *, source="bbc", topic="world", at=None, **extra):
    item = {
        "id": f"{n:024x}",
        "title": f"Example headline {n}",
        "summary": f"Publisher summary {n}",
        "url": f"https://example.org/story/{n}",
        "source": source,
        "topics": [topic],
        "at": int(time.time()) - 60 - n if at is None else at,
        "kind": "article",
    }
    item.update(extra)
    return item


def row_without(key, n=900):
    item = story(n)
    del item[key]
    return item


def snapshot(items, *, day=DAY, **extra):
    data = {
        "day": day,
        "checked": day,
        "updated": 1_800_000_000,
        "refreshing": False,
        "prefs": {
            "topics": ["science"],
            "muted": ["culture"],
            "explore": 1,
            "sources": list(DEFAULT_FEEDS),
            "keywords": ["CANARY-KEYWORD-2a7b"],
        },
        "health": {"bbc": {"status": "ok", "lastSuccess": 1_800_000_000}},
        "issue": items,
        "saved": [{"id": "saved-1", "title": "CANARY-SAVED-5b1c"}],
        "topics": {"world": "World"},
        "sources": sources(),
        "archivedSources": ARCHIVED_SOURCES,
        "note": "CANARY-NOTE-1f4c",
        "connections": [
            {
                "id": "CANARY-CONNECTION-a7b8",
                "project": "CANARY-PROJECT-3c8d",
                "root": "C:/CANARY-ROOT-4e9f",
                "label": "CANARY-ACTIVITY-7f3a",
            }
        ],
        "connectionHealth": {"CANARY-CONNECTION-a7b8": {"status": "ready"}},
        "activity": {"projects": [{"label": "CANARY-ACTIVITY-7f3a"}]},
        "activityPersonalize": True,
        "opened": ["saved-1"],
        "less": {"society": 1_800_000_000},
        "skipped": [{"id": "skipped-1", "title": "CANARY-SKIPPED-6d2e"}],
    }
    data.update(extra)
    return data


class PortableTests(unittest.TestCase):
    def test_exact_shape_allowlist_and_public_source_labels(self):
        lead = story(
            1,
            source="bbc-business",
            topic="CANARY-TOPIC-0e6f",
            at=1_800_000_000,
            reason="keyword",
            keyword="CANARY-KEYWORD-2a7b",
            project="CANARY-PROJECT-3c8d",
            discovery="adjacent",
            via="science",
            coverage=[
                {
                    "url": "https://coverage.example/CANARY-COVERAGE-8a4b",
                    "source": "dw",
                    "title": "CANARY-COVERAGE-8a4b",
                }
            ],
            savedAt=1_800_000_001,
            note="CANARY-STORY-9c5d",
        )
        video = story(
            2,
            source="ted",
            kind="video",
            at=1_800_000_100,
            title="<A video headline>",
            summary="",
        )
        snap = snapshot([lead, video])
        before = json.dumps(snap, sort_keys=True, ensure_ascii=False)
        for canary in CANARIES:
            self.assertIn(canary, before)

        result = edition.portable(snap)

        self.assertEqual(json.dumps(snap, sort_keys=True, ensure_ascii=False), before)
        self.assertEqual(list(result), ["schema", "day", "stories"])
        self.assertEqual(result["schema"], 1)
        self.assertEqual(result["day"], DAY)
        self.assertEqual(len(result["stories"]), 2)
        first, second = result["stories"]
        self.assertEqual(list(first), list(edition.FIELDS))
        self.assertEqual(
            first,
            {
                "id": lead["id"],
                "title": lead["title"],
                "summary": lead["summary"],
                "url": lead["url"],
                "source": "BBC News · Business",
                "at": 1_800_000_000,
                "kind": "article",
            },
        )
        self.assertIs(type(first["at"]), int)
        self.assertIsNot(first, lead)
        self.assertEqual(second["source"], "TED-Ed")
        self.assertEqual(second["kind"], "video")
        self.assertEqual(second["title"], "<A video headline>")
        self.assertEqual(second["summary"], "")
        text = json.dumps(result, ensure_ascii=False)
        for canary in CANARIES:
            self.assertNotIn(canary, text)

    def test_source_label_comes_only_from_snapshot_sources(self):
        snap = snapshot([story(1, source="bbc", at=1_800_000_000)])
        snap["sources"]["bbc"]["name"] = "Custom Publisher"
        output, = edition.portable(snap)["stories"]
        self.assertEqual(output["source"], "Custom Publisher")

        archived_only = story(2, source="gcores", at=1_800_000_000)
        self.assertEqual(edition.portable(snapshot([archived_only]))["stories"], [])

    def test_invalid_rows_are_excluded_without_losing_valid_rows(self):
        first = story(1, source="bbc", at=1_800_000_000)
        last = story(2, source="dw", at=1_800_000_100)
        bad = [
            None,
            "row",
            7,
            [],
            {},
            row_without("id"),
            row_without("title"),
            row_without("summary"),
            row_without("url"),
            row_without("source"),
            row_without("at"),
            row_without("kind"),
            story(3, at=1_800_000_000, id=7),
            story(3, at=1_800_000_000, id=""),
            story(3, at=1_800_000_000, id="   "),
            story(3, at=1_800_000_000, id="x" * (edition.MAX_ID + 1)),
            story(3, at=1_800_000_000, title=""),
            story(3, at=1_800_000_000, title=" \t "),
            story(3, at=1_800_000_000, title=7),
            story(3, at=1_800_000_000, title="x" * (edition.MAX_TITLE + 1)),
            story(3, at=1_800_000_000, summary=None),
            story(3, at=1_800_000_000, summary=7),
            story(3, at=1_800_000_000, summary="x" * (edition.MAX_SUMMARY + 1)),
            story(3, at=True),
            story(3, at=False),
            story(3, at=1.5),
            story(3, at="1800000000"),
            story(3, at=-1),
            story(3, at=edition.MAX_AT + 1),
            story(3, at=1_800_000_000, kind="podcast"),
            story(3, at=1_800_000_000, kind=None),
            story(3, at=1_800_000_000, kind=["article"]),
            story(3, at=1_800_000_000, source="unknown-feed"),
            story(3, at=1_800_000_000, source=7),
            story(3, at=1_800_000_000, url="javascript:alert(1)"),
            story(3, at=1_800_000_000, url="data:text/html,<script>alert(1)</script>"),
            story(3, at=1_800_000_000, url="file:///C:/secret.txt"),
            story(3, at=1_800_000_000, url="ftp://example.org/story"),
            story(3, at=1_800_000_000, url="//example.org/story"),
            story(3, at=1_800_000_000, url="/story/3"),
            story(3, at=1_800_000_000, url="https://user:secret@example.org/story"),
            story(3, at=1_800_000_000, url="https://user@example.org/story"),
            story(3, at=1_800_000_000, url="https://@example.org/story"),
            story(3, at=1_800_000_000, url="https://example.org/a b"),
            story(3, at=1_800_000_000, url="https://example.org/\n"),
            story(3, at=1_800_000_000, url="https://[::1/story"),
            story(3, at=1_800_000_000, url="https://example.org:99999/story"),
            story(3, at=1_800_000_000, url="https:///story"),
            story(3, at=1_800_000_000, url="https://exa\x00mple.org/story"),
            story(3, at=1_800_000_000, url=17),
            story(3, at=1_800_000_000, url="https://example.org/" + "x" * 2000),
        ]
        result = edition.portable(snapshot([first, *bad, last]))
        self.assertEqual(
            [item["id"] for item in result["stories"]],
            [first["id"], last["id"]],
        )
        self.assertEqual(result["stories"][1]["source"], "DW")

    def test_valid_edge_rows_keep_values(self):
        minimal = {
            "id": "story-1",
            "title": "Edge headline",
            "summary": "",
            "url": "http://example.org/a?b=1&c=2#part",
            "source": "bbc",
            "at": 0,
            "kind": "article",
        }
        output, = edition.portable(snapshot([minimal]))["stories"]
        self.assertEqual(
            output,
            {
                "id": "story-1",
                "title": "Edge headline",
                "summary": "",
                "url": "http://example.org/a?b=1&c=2#part",
                "source": "BBC News",
                "at": 0,
                "kind": "article",
            },
        )
        self.assertEqual(list(output), list(edition.FIELDS))

    def test_untrusted_text_round_trips_as_inert_values(self):
        title = '<img src=x onerror="alert(1)"> & "quotes" — 中文'
        summary = "<script>alert(1)</script> café…"
        url = "https://example.org/news?x=1&y=2#section"
        item = story(4, at=1_800_000_000, title=title, summary=summary, url=url)
        result = edition.portable(snapshot([item]))
        output, = result["stories"]
        self.assertEqual(
            (output["title"], output["summary"], output["url"]),
            (title, summary, url),
        )
        self.assertEqual(json.loads(json.dumps(result, ensure_ascii=False)), result)

    def test_invalid_top_level_snapshots_are_rejected(self):
        for value in (
            None,
            [],
            "snapshot",
            {},
            {"day": DAY},
            {"day": DAY, "issue": None},
            {"day": DAY, "issue": "stories"},
            {"day": "2026-2-3", "issue": []},
            {"day": "2026-02-30", "issue": []},
            {"day": "2026-02-29", "issue": []},
            {"day": "2026-12-28T00:00:00Z", "issue": []},
            {"day": "2026-12-28\n", "issue": []},
            {"day": 20261228, "issue": []},
        ):
            with self.subTest(snapshot=value), self.assertRaises(Invalid):
                edition.portable(value)
        self.assertEqual(
            edition.portable({"day": "2024-02-29", "issue": []}),
            {"schema": 1, "day": "2024-02-29", "stories": []},
        )


class CachedTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.dir = Path(temporary.name)

    def seed(self, path, items, *, enabled=("bbc", "ted"), now=None, **state):
        now = int(time.time()) if now is None else now
        cache = {
            key: {
                "status": "ok",
                "at": now,
                "stories": [item for item in items if item.get("source") == key],
            }
            for key in enabled
        }
        prefs = dict(DEFAULTS, topics=["science"], sources=list(enabled), explore=0)
        room = Newsroom(path)
        room.write(
            prefs=prefs,
            cache=cache,
            checked=date.today().isoformat(),
            checked_sources=list(enabled),
            **state,
        )
        return room, now

    def test_real_database_returns_portable_edition_without_private_state(self):
        path = self.dir / "news.sqlite3"
        now = int(time.time())
        lead = story(
            1, source="bbc", topic="science", at=now - 120,
            title="Observatory finds new comet", summary="Astronomers confirmed the object.",
        )
        second = story(
            2, source="bbc", topic="science", at=now - 240,
            title="Lab shares climate model", summary="",
        )
        video = story(
            3, source="ted", topic="science", at=now - 360, kind="video",
            title="A short science video", summary="Video summary",
        )
        culture = story(
            4, source="bbc", topic="culture", at=now - 480,
            title="Museum opens new gallery", summary="Gallery summary",
        )
        connection = {
            "id": "conn-1",
            "project": "CANARY-PROJECT-3c8d",
            "host": "codex",
            "root": "C:/CANARY-ROOT-4e9f",
            "label": "CANARY-ACTIVITY-7f3a",
        }
        summaries = {
            "conn-1": {
                "days": {
                    str(now // 86400): {
                        "at": now,
                        "topics": ["culture"],
                        "directions": [],
                    }
                },
                "completion": 0,
            }
        }
        saved = story(
            90, source="bbc", topic="science", at=now - 90,
            title="CANARY-SAVED-5b1c", savedAt=now,
            keyword="CANARY-KEYWORD-2a7b", note="CANARY-STORY-9c5d",
        )
        room, _ = self.seed(
            path,
            [lead, second, video, culture],
            note="CANARY-NOTE-1f4c",
            saved={saved["id"]: saved},
            hidden={"CANARY-SKIPPED-6d2e": now},
            opened={saved["id"]: now},
            less={"society": now + 14 * 86400},
            connections=[connection],
            activity_summaries=summaries,
            activity_personalize=True,
        )
        room.write(
            prefs=dict(room.read()["prefs"], keywords=["CANARY-KEYWORD-2a7b"])
        )
        expected_snapshot = room.snapshot()
        result = edition.cached(path)

        self.assertEqual(result, edition.portable(expected_snapshot))
        self.assertEqual(list(result), ["schema", "day", "stories"])
        self.assertEqual(result["schema"], 1)
        self.assertEqual(result["day"], date.today().isoformat())
        self.assertEqual(len(result["stories"]), 4)
        by_id = {item["id"]: item for item in result["stories"]}
        self.assertEqual(set(by_id), {lead["id"], second["id"], video["id"], culture["id"]})
        labels = {key: value["name"] for key, value in expected_snapshot["sources"].items()}
        for original in expected_snapshot["issue"]:
            output = by_id[original["id"]]
            self.assertEqual(list(output), list(edition.FIELDS))
            self.assertEqual(
                output,
                {
                    "id": original["id"],
                    "title": original["title"],
                    "summary": original["summary"],
                    "url": original["url"],
                    "source": labels[original["source"]],
                    "at": original["at"],
                    "kind": original["kind"],
                },
            )
        self.assertEqual(by_id[lead["id"]]["source"], "BBC News")
        self.assertEqual(by_id[second["id"]]["summary"], "")
        self.assertEqual(by_id[video["id"]]["source"], "TED-Ed")
        self.assertEqual(by_id[video["id"]]["kind"], "video")
        selected_culture = next(
            item for item in expected_snapshot["issue"] if item["id"] == culture["id"]
        )
        self.assertEqual(selected_culture["reason"], "project")
        self.assertEqual(selected_culture["project"], "CANARY-ACTIVITY-7f3a")
        text = json.dumps(result, ensure_ascii=False)
        for canary in CANARIES:
            self.assertNotIn(canary, text)

    def test_cached_excludes_invalid_cached_rows(self):
        path = self.dir / "invalid-rows.sqlite3"
        now = int(time.time())
        valid_one = story(1, source="bbc", topic="science", at=now - 60, title="Alpha")
        valid_two = story(2, source="bbc", topic="science", at=now - 120, title="Beta")
        rows = [
            valid_one,
            valid_two,
            story(
                3, source="bbc", topic="science", at=now - 180, title="Gamma",
                url="javascript:alert(1)",
            ),
            story(
                4, source="bbc", topic="science", at=now - 240, title="Delta",
                url="https://user:secret@example.org/story/4",
            ),
            story(5, source="bbc", topic="science", at=now - 300, title="Epsilon", kind="podcast"),
            story(6, source="bbc", topic="science", at=now - 360, title="Zeta", summary=None),
        ]
        room, _ = self.seed(path, rows, enabled=("bbc",))
        result = edition.cached(path)
        self.assertEqual(len(room.snapshot()["issue"]), 6)
        self.assertEqual(
            sorted(item["id"] for item in result["stories"]),
            sorted([valid_one["id"], valid_two["id"]]),
        )
        self.assertEqual(result, edition.portable(room.snapshot()))

    def test_cached_missing_database_is_predictable_and_creates_nothing(self):
        nested = self.dir / "nested" / "news.sqlite3"
        absent = self.dir / "absent.sqlite3"
        for path in (nested, absent, self.dir, "", None, 5):
            with self.subTest(path=path), self.assertRaises(Invalid):
                edition.cached(path)
        self.assertFalse(nested.exists())
        self.assertFalse(nested.parent.exists())
        self.assertFalse(absent.exists())
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_cached_rejects_damaged_foreign_and_newer_databases(self):
        junk = self.dir / "junk.sqlite3"
        junk.write_bytes(b"not a database CANARY-JUNK")
        before = junk.read_bytes()
        with self.assertRaises(Invalid):
            edition.cached(junk)
        self.assertEqual(junk.read_bytes(), before)

        foreign = self.dir / "foreign.sqlite3"
        with closing(sqlite3.connect(foreign)) as conn, conn:
            conn.execute("CREATE TABLE notes (value TEXT)")
            conn.execute("INSERT INTO notes VALUES ('foreign')")
        before = foreign.read_bytes()
        with self.assertRaises(Invalid):
            edition.cached(foreign)
        self.assertEqual(foreign.read_bytes(), before)

        newer = self.dir / "newer.sqlite3"
        Newsroom(newer).write(prefs=DEFAULTS)
        with closing(sqlite3.connect(newer)) as conn, conn:
            conn.execute(f"PRAGMA user_version = {NEWS_SCHEMA_VERSION + 1}")
        before = newer.read_bytes()
        with self.assertRaises(Invalid):
            edition.cached(newer)
        self.assertEqual(newer.read_bytes(), before)

    def test_cached_busy_database_raises_predictable_error(self):
        path = self.dir / "busy.sqlite3"
        now = int(time.time())
        self.seed(
            path,
            [story(1, source="bbc", topic="science", at=now - 60)],
            enabled=("bbc",),
        )
        real_connect = sqlite3.connect

        def quick_connect(*args, **kwargs):
            kwargs.setdefault("timeout", 0.05)
            return real_connect(*args, **kwargs)

        blocker = real_connect(path, isolation_level=None)
        try:
            blocker.execute("BEGIN EXCLUSIVE")
            with (
                mock.patch("sqlite3.connect", side_effect=quick_connect),
                self.assertRaises(Invalid) as caught,
            ):
                edition.cached(path)
            self.assertIn("busy", str(caught.exception))
        finally:
            blocker.rollback()
            blocker.close()
        self.assertEqual(len(edition.cached(path)["stories"]), 1)

    def test_cached_reads_legacy_database_without_mutation_or_private_note(self):
        path = self.dir / "legacy.sqlite3"
        now = int(time.time())
        old = story(
            7, source="bbc", topic="science", at=now - 90,
            title="Legacy cached story", summary="Legacy summary",
        )
        prefs = dict(DEFAULTS, topics=["science"], sources=["bbc"], explore=0)
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
            conn.execute("PRAGMA user_version = 1")
            conn.execute("CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT)")
            conn.executemany(
                "INSERT INTO news_state VALUES (?, ?)",
                [
                    ("prefs", json.dumps(prefs)),
                    (
                        "cache",
                        json.dumps({"bbc": {"status": "ok", "at": now, "stories": [old]}}),
                    ),
                    ("note", json.dumps("CANARY-NOTE-1f4c")),
                ],
            )
        before = path.read_bytes()
        result = edition.cached(path)
        self.assertEqual(len(result["stories"]), 1)
        output = result["stories"][0]
        self.assertEqual(output["title"], "Legacy cached story")
        self.assertEqual(output["source"], "BBC News")
        self.assertEqual(output["at"], old["at"])
        self.assertNotIn("CANARY-NOTE-1f4c", json.dumps(result, ensure_ascii=False))
        self.assertEqual(path.read_bytes(), before)

    def test_cached_does_not_start_workers_refresh_sync_or_network(self):
        path = self.dir / "offline.sqlite3"
        now = int(time.time())
        self.seed(
            path,
            [story(1, source="bbc", topic="science", at=now - 60)],
            enabled=("bbc",),
        )
        calls = []

        def forbidden(name):
            def fail(*args, **kwargs):
                calls.append(name)
                raise AssertionError(name)

            return fail

        with (
            mock.patch.object(Newsroom, "refresh", forbidden("refresh")),
            mock.patch.object(Newsroom, "sync_activity", forbidden("sync")),
            mock.patch("patchcue.sidebar.create_server", forbidden("server")),
            mock.patch("patchcue.news.collect", forbidden("collect")),
            mock.patch("threading.Thread.start", forbidden("thread")),
            mock.patch("socket.socket.connect", forbidden("socket")),
            mock.patch("socket.create_connection", forbidden("connect")),
        ):
            result = edition.cached(path)
        self.assertEqual(calls, [])
        self.assertEqual(len(result["stories"]), 1)
        self.assertEqual(result["stories"][0]["id"], f"{1:024x}")


if __name__ == "__main__":
    unittest.main()
