"""Synthetic regressions for deploy/publish.py."""

import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import date, datetime, timezone
from email.utils import format_datetime
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from xml.sax.saxutils import escape

from deploy import publish
from patchcue.news import FEEDS, FeedFailure, collect
from patchcue.sidebar import DEFAULTS, Newsroom

ROOT = Path(__file__).resolve().parents[1]
DAY1 = date(2026, 12, 28)
DAY2 = date(2026, 12, 29)
PUBLIC_KEYS = {"id", "title", "summary", "url", "source", "at", "kind"}
BY_URL = {spec[1]: key for key, spec in FEEDS.items()}
TITLES = [
    "Harbour ferry trial expands to three islands",
    "Parliament approves new wetland protection budget",
    "Observatory reports unusual comet brightness",
    "Museum reopens restored mosaic gallery",
    "Regional rail adds late evening services",
    "Coastal wind farm reaches final construction stage",
    "Library archive digitises nineteenth century maps",
    "University team tests low energy cooling design",
    "City market introduces reusable container scheme",
    "River commission publishes annual water quality data",
    "Botanical garden opens extended winter walk",
    "Independent cinema restores silent film archive",
]


def epoch(day):
    return int(datetime(day.year, day.month, day.day, 12, 0, 0).timestamp())


@contextmanager
def at_day(day):
    class FixedDate(date):
        @classmethod
        def today(cls):
            return day

    with patch("patchcue.sidebar.date", FixedDate), patch(
        "patchcue.sidebar.time.time", return_value=float(epoch(day))
    ):
        yield


def story(number, source, at, **extra):
    item = {
        "id": f"{number:024x}",
        "title": TITLES[number % len(TITLES)],
        "url": f"https://example.invalid/reports/{number}",
        "summary": f"Publisher summary {number}.",
        "at": at,
        "topics": ["world"],
        "kind": "article",
        "source": source,
    }
    item.update(extra)
    return item


def seed(db, sources=("bbc", "dw"), prefs=None, **state):
    room = Newsroom(db)
    settings = dict(DEFAULTS, sources=list(sources), explore=0, **(prefs or {}))
    room.write(prefs=settings, **state)
    return room


def story_collector(day, per=3, failed=()):
    base = epoch(day)

    def collector(keys):
        result = {}
        for key in keys:
            if key in failed:
                result[key] = FeedFailure(TimeoutError("synthetic offline"))
                continue
            offset = {"bbc": 0, "dw": 3}.get(key, 6)
            result[key] = [
                story(offset + index + 1, key, base - 120 * (offset + index + 1))
                for index in range(per)
            ]
        return result

    return collector


def rss_loader(day, per=3, failed=()):
    base = epoch(day)

    def load(url):
        key = BY_URL[url]
        if key in failed:
            raise TimeoutError("synthetic offline")
        offset = {"bbc": 0, "dw": 3}.get(key, 6)
        items = []
        for index in range(per):
            number = offset + index
            published = format_datetime(
                datetime.fromtimestamp(base - 120 * (number + 1), timezone.utc),
                usegmt=True,
            )
            items.append(
                f"<item><title>{escape(TITLES[number % len(TITLES)])}</title>"
                f"<link>https://example.invalid/{key}/{number}</link>"
                f"<pubDate>{published}</pubDate>"
                f"<description>Publisher summary {number}.</description></item>"
            )
        return f"<rss><channel>{''.join(items)}</channel></rss>"

    return load


def rss_collector(day, per=3, failed=()):
    loader = rss_loader(day, per=per, failed=failed)
    return lambda keys: collect(keys, loader)


def unexpected_collector(keys):
    raise AssertionError("publisher contacted feeds when no refresh was due")


class PortableContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "news.sqlite3"

    def test_portable_snapshot_exposes_only_public_fields(self):
        seed(
            self.db,
            sources=("bbc-business", "guardian-culture"),
            prefs={"topics": ["science"], "keywords": ["SECRET-INTEREST"]},
            note="SECRET-NOTE",
            connections=[{
                "id": "SECRET-ID", "host": "opencode", "project": "SECRET-PROJECT",
                "root": "SECRET-PATH", "label": "SECRET-LABEL",
            }],
        )
        base = epoch(DAY1)
        room = Newsroom(self.db)
        first = story(1, "bbc-business", base - 60, topics=["science"])
        second = story(2, "guardian-culture", base - 120, topics=["science"])
        room.write(
            cache={
                "bbc-business": {"status": "ok", "at": base, "stories": [first]},
                "guardian-culture": {"status": "ok", "at": base, "stories": [second]},
            },
            checked="2026-12-28",
            checked_sources=["bbc-business", "guardian-culture"],
            updated=base,
            saved={
                first["id"]: dict(
                    first, savedAt=base,
                    coverage=[{
                        "url": "https://example.invalid/other", "source": "dw",
                        "title": "SECRET-COVERAGE",
                    }],
                )
            },
        )
        with at_day(DAY1):
            snapshot = room.snapshot()
            result = publish.portable_edition.portable(snapshot)
        self.assertEqual(set(result), {"schema", "day", "stories"})
        self.assertEqual(result["schema"], 1)
        self.assertEqual(result["day"], "2026-12-28")
        self.assertEqual(len(result["stories"]), 2)
        for item in result["stories"]:
            self.assertEqual(set(item), PUBLIC_KEYS)
            self.assertIsInstance(item["at"], int)
        self.assertEqual(
            [item["source"] for item in result["stories"]],
            ["BBC News · Business", "The Guardian · Culture"],
        )
        text = json.dumps(result)
        for secret in (
            "SECRET-INTEREST", "SECRET-NOTE", "SECRET-PROJECT", "SECRET-PATH",
            "SECRET-LABEL", "SECRET-COVERAGE", "SECRET-ID", "reason", "keyword",
            "coverage", "savedAt", "connections",
        ):
            self.assertNotIn(secret, text)


class PublishFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.tmp = Path(self.temp.name)
        self.db = self.tmp / "news.sqlite3"
        self.out = self.tmp / "handoff"
        self.target = self.out / "edition.json"

    def test_mocked_feeds_publish_complete_public_edition_without_sockets(self):
        seed(self.db, prefs={"keywords": ["SECRET-INTEREST"]}, note="SECRET-NOTE")
        with at_day(DAY1), patch(
            "socket.socket", side_effect=AssertionError("network socket opened")
        ), patch(
            "patchcue.sidebar.create_server", side_effect=AssertionError("server started")
        ):
            result = publish.publish(self.db, self.out, collector=rss_collector(DAY1))
        self.assertEqual(result.status, "published")
        self.assertEqual((result.day, result.stories), ("2026-12-28", 6))
        raw = self.target.read_text(encoding="utf-8")
        payload = json.loads(raw)
        self.assertEqual(set(payload), {"schema", "day", "stories"})
        self.assertEqual(payload["schema"], 1)
        self.assertEqual(payload["day"], "2026-12-28")
        self.assertEqual(len(payload["stories"]), 6)
        for item in payload["stories"]:
            self.assertEqual(set(item), PUBLIC_KEYS)
            self.assertIsInstance(item["at"], int)
            self.assertIn(item["source"], {"BBC News", "DW"})
        self.assertEqual(
            {item["source"] for item in payload["stories"]}, {"BBC News", "DW"}
        )
        for secret in ("SECRET-INTEREST", "SECRET-NOTE", "reason", "keyword", "coverage"):
            self.assertNotIn(secret, raw)
        self.assertEqual([path.name for path in self.out.iterdir()], ["edition.json"])
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o600)

    def test_completed_reader_snapshot_publishes_without_refetching(self):
        seed(self.db)
        base = epoch(DAY1)
        room = Newsroom(self.db)
        room.write(
            cache={
                "bbc": {
                    "status": "ok", "at": base,
                    "stories": [story(1 + i, "bbc", base - 60 * (i + 1)) for i in range(3)],
                },
                "dw": {
                    "status": "ok", "at": base,
                    "stories": [story(4 + i, "dw", base - 60 * (4 + i)) for i in range(3)],
                },
            },
            checked="2026-12-28",
            checked_sources=["bbc", "dw"],
            updated=base,
        )
        with at_day(DAY1):
            outcome = publish.publish(self.db, self.out, collector=unexpected_collector)
        self.assertEqual(outcome.status, "published")
        payload = json.loads(self.target.read_text(encoding="utf-8"))
        self.assertEqual(len(payload["stories"]), 6)
        self.assertEqual(payload["day"], "2026-12-28")

    def test_second_run_same_day_is_unchanged(self):
        seed(self.db)
        with at_day(DAY1):
            first = publish.publish(self.db, self.out, collector=rss_collector(DAY1))
            self.assertEqual(first.status, "published")
            before = self.target.read_bytes()
            stamp = self.target.stat().st_mtime_ns
            second = publish.publish(self.db, self.out, collector=unexpected_collector)
        self.assertEqual(second.status, "unchanged")
        self.assertEqual(self.target.read_bytes(), before)
        self.assertEqual(self.target.stat().st_mtime_ns, stamp)

    def test_no_result_refresh_does_not_publish_yesterdays_cache(self):
        seed(self.db)
        with at_day(DAY1):
            self.assertEqual(
                publish.publish(self.db, self.out, collector=rss_collector(DAY1)).status,
                "published",
            )
        before = self.target.read_bytes()
        with at_day(DAY2):
            outcome = publish.publish(self.db, self.out, collector=lambda keys: {})
        self.assertEqual(outcome.status, "skipped")
        self.assertEqual(outcome.reason, "no fresh update from this run")
        self.assertEqual(self.target.read_bytes(), before)

    def test_offline_next_day_keeps_last_good_and_schedules_retries(self):
        seed(self.db)
        with at_day(DAY1):
            self.assertEqual(
                publish.publish(self.db, self.out, collector=rss_collector(DAY1)).status,
                "published",
            )
        before = self.target.read_bytes()
        stamp = self.target.stat().st_mtime_ns

        def offline(keys):
            return {key: FeedFailure(TimeoutError("synthetic offline")) for key in keys}

        with at_day(DAY2):
            outcome = publish.publish(self.db, self.out, collector=offline)
        self.assertEqual(outcome.status, "skipped")
        self.assertIn("offline", outcome.reason)
        self.assertEqual(self.target.read_bytes(), before)
        self.assertEqual(self.target.stat().st_mtime_ns, stamp)
        self.assertEqual([path.name for path in self.out.iterdir()], ["edition.json"])
        cached = Newsroom(self.db).read()["cache"]
        for key in ("bbc", "dw"):
            self.assertEqual(cached[key]["status"], "error")
            self.assertEqual(cached[key]["retryAt"], epoch(DAY2) + 300)

    def test_partial_feed_failure_never_replaces_last_good(self):
        seed(self.db)
        with at_day(DAY1):
            self.assertEqual(
                publish.publish(self.db, self.out, collector=rss_collector(DAY1)).status,
                "published",
            )
        before = self.target.read_bytes()

        def partial(keys):
            return {
                "bbc": story_collector(DAY2, per=6)(["bbc"])["bbc"],
                "dw": FeedFailure(TimeoutError("synthetic offline")),
            }

        with at_day(DAY2):
            outcome = publish.publish(self.db, self.out, collector=partial)
        self.assertEqual(outcome.status, "skipped")
        self.assertEqual(outcome.reason, "offline or partial feed refresh")
        self.assertEqual(self.target.read_bytes(), before)

        fresh = self.tmp / "partial.sqlite3"
        out = self.tmp / "partial-out"
        seed(fresh)
        with at_day(DAY2):
            first = publish.publish(fresh, out, collector=partial)
        self.assertEqual(first.status, "skipped")
        self.assertFalse((out / "edition.json").exists())
        self.assertEqual(list(out.iterdir()), [])

    def test_empty_refresh_keeps_last_good(self):
        seed(self.db)
        with at_day(DAY1):
            publish.publish(self.db, self.out, collector=rss_collector(DAY1))
        before = self.target.read_bytes()
        with at_day(DAY2):
            outcome = publish.publish(
                self.db, self.out, collector=lambda keys: {key: [] for key in keys}
            )
        self.assertEqual(outcome.status, "skipped")
        self.assertEqual(outcome.reason, "empty edition")
        self.assertEqual(self.target.read_bytes(), before)
        self.assertEqual(Newsroom(self.db).read()["cache"]["bbc"]["status"], "ok")

        fresh = self.tmp / "empty.sqlite3"
        out = self.tmp / "empty-out"
        seed(fresh)
        with at_day(DAY2):
            first = publish.publish(
                fresh, out, collector=lambda keys: {key: [] for key in keys}
            )
        self.assertEqual(first.status, "skipped")
        self.assertFalse((out / "edition.json").exists())

    def test_incomplete_edition_keeps_full_last_good(self):
        seed(self.db)
        with at_day(DAY1):
            publish.publish(self.db, self.out, collector=rss_collector(DAY1))
        before = self.target.read_bytes()
        with at_day(DAY2):
            outcome = publish.publish(self.db, self.out, collector=story_collector(DAY2, per=2))
        self.assertEqual(outcome.status, "skipped")
        self.assertEqual(outcome.reason, "incomplete edition")
        self.assertEqual(self.target.read_bytes(), before)

    def test_unexpected_portable_shape_is_rejected_and_last_good_kept(self):
        seed(self.db)
        with at_day(DAY1):
            publish.publish(self.db, self.out, collector=rss_collector(DAY1))
        before = self.target.read_bytes()
        bad = {
            "schema": 1, "day": "2026-12-29",
            "stories": [{
                "id": "x", "title": "t", "summary": "", "url": "https://example.invalid/x",
                "source": "BBC News", "at": 1, "kind": "article", "private": "SECRET-LEAK",
            }],
        }
        with at_day(DAY2), patch.object(
            publish.portable_edition, "portable", return_value=bad
        ), self.assertRaises(ValueError):
            publish.publish(self.db, self.out, collector=rss_collector(DAY2))
        self.assertEqual(self.target.read_bytes(), before)
        self.assertEqual([path.name for path in self.out.iterdir()], ["edition.json"])

    def test_atomic_replace_failure_keeps_last_good_and_cleans_temp(self):
        seed(self.db)
        with at_day(DAY1):
            self.assertEqual(
                publish.publish(self.db, self.out, collector=rss_collector(DAY1)).status,
                "published",
            )
        before = self.target.read_bytes()
        stamp = self.target.stat().st_mtime_ns
        with at_day(DAY2):
            with patch(
                "deploy.publish.os.replace", side_effect=OSError("synthetic failure")
            ), self.assertRaises(OSError):
                publish.publish(self.db, self.out, collector=rss_collector(DAY2))
            err = StringIO()
            with patch(
                "deploy.publish.os.replace", side_effect=OSError("synthetic failure")
            ), redirect_stderr(err), redirect_stdout(StringIO()):
                code = publish.main(["--db", str(self.db), "--out", str(self.out)])
        self.assertEqual(code, 2)
        self.assertEqual(self.target.read_bytes(), before)
        self.assertEqual(self.target.stat().st_mtime_ns, stamp)
        self.assertEqual([path.name for path in self.out.iterdir()], ["edition.json"])
        self.assertIn("last good", err.getvalue())
        self.assertNotIn("synthetic failure", err.getvalue())

    def test_atomic_replace_failure_without_previous_output_leaves_no_file(self):
        seed(self.db)
        with at_day(DAY1), patch(
            "deploy.publish.os.replace", side_effect=OSError("synthetic failure")
        ), self.assertRaises(OSError):
            publish.publish(self.db, self.out, collector=rss_collector(DAY1))
        self.assertFalse(self.target.exists())
        self.assertEqual(list(self.out.iterdir()), [])

    def test_cli_returns_3_and_keeps_last_good_when_offline(self):
        seed(self.db)
        with at_day(DAY1):
            publish.publish(self.db, self.out, collector=rss_collector(DAY1))
        before = self.target.read_bytes()

        def offline(keys):
            return {key: FeedFailure(TimeoutError("synthetic offline")) for key in keys}

        out, err = StringIO(), StringIO()
        with at_day(DAY2), patch("deploy.publish.collect", offline), redirect_stdout(
            out
        ), redirect_stderr(err):
            code = publish.main(["--db", str(self.db), "--out", str(self.out)])
        self.assertEqual(code, 3)
        self.assertEqual(self.target.read_bytes(), before)
        self.assertIn("kept last good", out.getvalue())
        self.assertEqual(err.getvalue(), "")

    def test_cli_all_disabled_skips_without_network(self):
        seed(self.db, sources=())
        out, err = StringIO(), StringIO()
        with at_day(DAY1), patch(
            "socket.socket", side_effect=AssertionError("network socket opened")
        ), redirect_stdout(out), redirect_stderr(err):
            code = publish.main(["--db", str(self.db), "--out", str(self.out)])
        self.assertEqual(code, 3)
        self.assertIn("no enabled feeds", out.getvalue())
        self.assertFalse(self.target.exists())

    def test_direct_script_execution_without_repository_cwd(self):
        now = int(time.time())
        today = date.today().isoformat()
        room = Newsroom(self.db)
        room.write(prefs=dict(DEFAULTS, sources=["bbc", "dw"], explore=0))
        room.write(
            cache={
                key: {
                    "status": "ok", "at": now,
                    "stories": [
                        story(offset + index + 1, key, now - 120 * (offset + index + 1))
                        for index in range(3)
                    ],
                }
                for key, offset in (("bbc", 0), ("dw", 3))
            },
            checked=today,
            checked_sources=["bbc", "dw"],
            updated=now,
            note="SECRET-NOTE",
        )
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        process = subprocess.run(
            [
                sys.executable, "-B", str(ROOT / "deploy" / "publish.py"),
                "--db", str(self.db), "--out", str(self.out),
            ],
            cwd=str(self.tmp), env=env, text=True, encoding="utf-8",
            capture_output=True, timeout=30, check=False,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        raw = self.target.read_text(encoding="utf-8")
        payload = json.loads(raw)
        self.assertEqual(payload["schema"], 1)
        self.assertEqual(payload["day"], today)
        self.assertEqual(len(payload["stories"]), 6)
        self.assertEqual(
            {item["source"] for item in payload["stories"]}, {"BBC News", "DW"}
        )
        self.assertNotIn("SECRET-NOTE", raw)
        self.assertIn("published", process.stdout)


if __name__ == "__main__":
    unittest.main()
