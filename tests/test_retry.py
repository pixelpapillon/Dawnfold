import json
import socket
import threading
import time
import unittest
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from email.message import Message
from http.client import BadStatusLine, IncompleteRead, InvalidURL
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from patchcue.news import FeedFailure, collect
from patchcue.retry import is_transient, retry_delay
from patchcue.sidebar import DEFAULTS, Newsroom, create_server, due_sources, next_refresh_delay

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def http_error(code, headers=None):
    return HTTPError("http://example.test", code, "error", headers, None)


def http_failure(code, headers=None):
    def load(url):
        raise HTTPError(url, code, "error", {} if headers is None else headers, None)

    return load


def story(n, source="bbc", at=1_800_000_000):
    return {
        "id": f"{n:024x}", "title": f"Story {n}", "url": f"https://example.com/{n}",
        "summary": "Summary", "at": at, "topics": ["world"], "kind": "article",
        "source": source,
    }


class RetryDelayTests(unittest.TestCase):

    def test_backoff_doubles_and_caps(self):
        self.assertEqual([retry_delay(n) for n in (1, 3, 20)], [300, 1200, 21600])

    def test_retry_after_and_invalid_fallback(self):
        self.assertEqual(retry_delay(1, retry_after="900"), 900)
        self.assertEqual(retry_delay(3, retry_after=0), 1200)
        for bad in ("not-a-date", "NaN", True, object()):
            with self.subTest(retry_after=bad):
                self.assertEqual(retry_delay(2, retry_after=bad), 600)

    def test_utc_date_and_cap(self):
        self.assertEqual(retry_delay(1, "Thu, 01 Jan 2026 12:10:00 GMT", NOW), 600)
        self.assertEqual(retry_delay(1, "Thu, 01 Jan 2026 11:00:00 GMT", NOW), 300)
        self.assertEqual(retry_delay(1, "Sat, 03 Jan 2026 12:00:00 GMT", NOW), 86400)

    def test_backoff_sequence_grows_to_six_hours(self):
        self.assertEqual(
            [retry_delay(n) for n in range(1, 11)],
            [300, 600, 1200, 2400, 4800, 9600, 19200, 21600, 21600, 21600],
        )
        for bad in ("many", None, object(), float("inf")):
            with self.subTest(failures=bad):
                self.assertEqual(retry_delay(bad), 300)

    def test_retry_after_seconds_caps_and_never_shortens_backoff(self):
        self.assertEqual(retry_delay(1, retry_after="120"), 300)
        self.assertEqual(retry_delay(1, retry_after="600"), 600)
        self.assertEqual(retry_delay(1, retry_after="600.25"), 601)
        self.assertEqual(retry_delay(2, retry_after="120"), 600)
        self.assertEqual(retry_delay(1, retry_after="999999"), 86400)
        self.assertEqual(retry_delay(1, retry_after="-20"), 300)
        self.assertEqual(retry_delay(1, retry_after=" 900 "), 900)
        for bad in ("inf", "-inf", "1e400", None, False, "soon"):
            with self.subTest(retry_after=bad):
                self.assertEqual(retry_delay(1, retry_after=bad), 300)

    def test_http_date_and_alternate_now_forms(self):
        header = "Thu, 01 Jan 2026 12:10:00 GMT"
        self.assertEqual(retry_delay(1, header, NOW), 600)
        self.assertEqual(retry_delay(1, header, NOW.timestamp()), 600)
        self.assertEqual(retry_delay(1, header, NOW.replace(tzinfo=None)), 600)


class IsTransientTests(unittest.TestCase):

    def test_429_and_5xx_are_transient(self):
        for code in (429, 500, 503, 599):
            with self.subTest(code=code):
                self.assertTrue(is_transient(http_error(code)))
        self.assertTrue(is_transient(429))

    def test_timeouts_and_url_errors_are_transient(self):
        self.assertTrue(is_transient(TimeoutError()))
        self.assertTrue(is_transient(socket.timeout()))
        self.assertTrue(is_transient(URLError("timed out")))

    def test_client_errors_are_not_transient(self):
        self.assertFalse(is_transient(http_error(404)))
        self.assertFalse(is_transient(ValueError("bad")))

    def test_408_boundaries_and_non_retryable_statuses(self):
        for code in (408, 500, 501, 505, 599):
            with self.subTest(code=code):
                self.assertTrue(is_transient(http_error(code)))
        for code in (300, 304, 400, 401, 403, 410, 412, 413, 418, 422, 499, 600):
            with self.subTest(code=code):
                self.assertFalse(is_transient(http_error(code)))

    def test_url_error_wrappers_are_transient(self):
        self.assertTrue(is_transient(URLError(socket.gaierror("dns failure"))))
        self.assertTrue(is_transient(URLError(TimeoutError("timed out"))))
        self.assertFalse(is_transient(http_error(404, {"Retry-After": "60"})))

    def test_dns_and_protocol_errors_are_transient(self):
        self.assertTrue(is_transient(socket.gaierror("dns failure")))
        self.assertTrue(is_transient(ConnectionResetError("reset by peer")))
        self.assertTrue(is_transient(BadStatusLine("bad status")))
        self.assertTrue(is_transient(IncompleteRead(b"partial")))
        self.assertFalse(is_transient(InvalidURL("bad url")))


class FeedFailureTests(unittest.TestCase):

    def test_http_error_retryability_and_retry_after(self):
        limited = FeedFailure(http_error(429, {"Retry-After": "900"}))
        self.assertTrue(limited.retryable)
        self.assertEqual(limited.retry_after, "900")
        unavailable = FeedFailure(http_error(503))
        self.assertTrue(unavailable.retryable)
        self.assertIsNone(unavailable.retry_after)
        missing = FeedFailure(http_error(404, {"Retry-After": "900"}))
        self.assertFalse(missing.retryable)
        self.assertEqual(missing.retry_after, "900")

    def test_real_message_headers_are_case_insensitive(self):
        headers = Message()
        headers["retry-after"] = "120"
        failure = FeedFailure(HTTPError("http://example.test", 429, "busy", headers, None))
        self.assertTrue(failure.retryable)
        self.assertEqual(failure.retry_after, "120")

    def test_network_and_parse_failures_are_retryable(self):
        for error in (
            URLError(socket.gaierror("temporary dns failure")),
            URLError(TimeoutError("dns timeout")),
            TimeoutError("socket timed out"),
            socket.gaierror("temporary dns failure"),
            ConnectionResetError("connection reset"),
            ConnectionRefusedError("connection refused"),
            ET.ParseError("malformed xml"),
            BadStatusLine("bad status"),
            IncompleteRead(b"partial"),
        ):
            with self.subTest(error=type(error).__name__):
                failure = FeedFailure(error)
                self.assertTrue(failure.retryable)
                self.assertIsNone(failure.retry_after)

    def test_data_and_protocol_errors_are_hard_failures(self):
        for error in (
            ValueError("bad value"),
            InvalidURL("bad url"),
            http_error(304),
            http_error(400),
            http_error(403),
            http_error(404),
            http_error(410),
            http_error(412),
        ):
            with self.subTest(error=error):
                failure = FeedFailure(error)
                self.assertFalse(failure.retryable)
                self.assertIsNone(failure.retry_after)


class SchedulingTests(unittest.TestCase):

    def test_next_refresh_delay_matches_due_sources_without_checked_edition(self):
        class FixedDate(date):
            @classmethod
            def today(cls):
                return date(2026, 12, 28)

        with patch("patchcue.sidebar.date", FixedDate):
            state = {"checked": "", "checked_sources": [],
                     "prefs": {"sources": ["bbc"]}, "cache": {}}
            self.assertEqual(due_sources(state, 1000, today="2026-12-28"), ["bbc"])
            self.assertEqual(next_refresh_delay(state, 1000), 0)
            blocked = {"checked": "", "checked_sources": [],
                       "prefs": {"sources": ["bbc"]},
                       "cache": {"bbc": {"retryAt": 1500}}}
            self.assertEqual(due_sources(blocked, 1000, today="2026-12-28"), [])
            self.assertEqual(next_refresh_delay(blocked, 1000), 500)
            settled = {"checked": "2026-12-28", "checked_sources": ["bbc"],
                       "prefs": {"sources": ["bbc"]},
                       "cache": {"bbc": {"status": "ok", "retryAt": 0}}}
            self.assertEqual(due_sources(settled, 1000, today="2026-12-28"), [])
            self.assertIsNone(next_refresh_delay(settled, 1000))

    def test_implausible_deadline_after_clock_rollback_is_due(self):
        class FixedDate(date):
            @classmethod
            def today(cls):
                return date(2026, 12, 28)

        now = 1_700_000_000
        state = {"checked": "2026-12-28", "checked_sources": ["bbc"],
                 "prefs": {"sources": ["bbc"]},
                 "cache": {"bbc": {"status": "error", "failures": 1,
                                   "retryAt": 4_102_444_800}}}
        edge = {"checked": "2026-12-28", "checked_sources": ["bbc"],
                "prefs": {"sources": ["bbc"]},
                "cache": {"bbc": {"status": "error", "retryAt": now + 86400}}}
        with patch("patchcue.sidebar.date", FixedDate):
            self.assertEqual(due_sources(state, now, today="2026-12-28"), ["bbc"])
            self.assertEqual(next_refresh_delay(state, now), 0)
            self.assertEqual(due_sources(edge, now, today="2026-12-28"), [])
            self.assertEqual(next_refresh_delay(edge, now), 86400)

    def test_refresh_records_date_after_midnight_rollover(self):
        class MovingDate(date):
            calls = 0

            @classmethod
            def today(cls):
                cls.calls += 1
                return date(2026, 12, 28) if cls.calls == 1 else date(2026, 12, 29)

        with TemporaryDirectory() as tmp, patch("patchcue.sidebar.date", MovingDate):
            calls = []

            def collector(keys):
                calls.append(list(keys))
                return {key: [] for key in keys}

            room = Newsroom(Path(tmp) / "news.sqlite3", collector)
            room.write(prefs=dict(DEFAULTS, sources=["bbc"]))
            result = room.refresh()
            self.assertEqual(result["checked"], "2026-12-29")
            self.assertEqual(result["day"], "2026-12-29")
            self.assertFalse(result["refreshing"])
            self.assertEqual(calls, [["bbc"]])
            second = room.refresh()
            self.assertFalse(second["refreshing"])
            self.assertEqual(calls, [["bbc"]])

    def test_disabled_sources_are_excluded_and_deadlines_use_the_earliest_source(self):
        class FixedDate(date):
            @classmethod
            def today(cls):
                return date(2026, 12, 28)

        now = 10_000
        state = {"checked": "2026-12-28", "checked_sources": ["bbc", "dw"],
                 "prefs": {"sources": ["bbc", "dw"]},
                 "cache": {"bbc": {"status": "error", "retryAt": now + 300},
                           "dw": {"status": "ok", "retryAt": 0}}}
        with patch("patchcue.sidebar.date", FixedDate):
            self.assertEqual(due_sources(state, now, today="2026-12-28"), [])
            self.assertEqual(next_refresh_delay(state, now), 300)
            self.assertEqual(due_sources(state, now + 300, today="2026-12-28"), ["bbc"])
            self.assertEqual(next_refresh_delay(state, now + 300), 0)
            disabled = {"checked": "2026-12-28", "checked_sources": ["dw"],
                        "prefs": {"sources": ["dw"]},
                        "cache": {"bbc": {"status": "error", "retryAt": now + 300},
                                  "dw": {"status": "ok", "retryAt": 0}}}
            self.assertEqual(due_sources(disabled, now, today="2026-12-28"), [])
            self.assertIsNone(next_refresh_delay(disabled, now))

    def test_scheduler_refreshes_persisted_empty_edition(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "news.sqlite3"
            calls = []
            collected = threading.Event()

            def collector(keys):
                calls.append(list(keys))
                collected.set()
                return {key: [story(1, source=key, at=int(time.time()))] for key in keys}

            room = Newsroom(path, collector)
            room.write(prefs=dict(DEFAULTS, sources=["bbc"]), checked="", checked_sources=[])
            server = None
            try:
                server = create_server(path, 0, collector)
                self.assertTrue(collected.wait(3), "persisted empty edition did not refresh")
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    if room.snapshot()["health"]["bbc"]["status"] == "ok":
                        break
                    threading.Event().wait(0.02)
                snapshot = room.snapshot()
                self.assertEqual(snapshot["health"]["bbc"]["status"], "ok")
                self.assertFalse(snapshot["refreshing"])
                self.assertEqual(calls, [["bbc"]])
            finally:
                if server is not None:
                    server.server_close()


class RetryIntegration(unittest.TestCase):

    def test_only_failed_source_retries_after_restart(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "news.sqlite3"
            calls = []

            def loader(url):
                if "bbci" in url and len(calls) == 1:
                    raise HTTPError(url, 429, "rate limited", {"Retry-After": "900"}, None)
                return "<rss><channel/></rss>"

            def fetch(keys):
                calls.append(keys)
                return collect(keys, loader)

            room = Newsroom(path, fetch)
            room.write(prefs=dict(DEFAULTS, sources=["bbc", "dw"]))
            at = 1_800_000_000
            with patch("patchcue.sidebar.time.time", return_value=at):
                first = room.refresh()
            self.assertEqual(first["health"]["bbc"]["retryAt"], at + 900)
            self.assertEqual(first["health"]["dw"]["status"], "ok")
            room = Newsroom(path, fetch)
            with patch("patchcue.sidebar.time.time", return_value=at + 899):
                room.refresh()
            with patch("patchcue.sidebar.time.time", return_value=at + 900):
                result = room.refresh()
            self.assertEqual(calls, [["bbc", "dw"], ["bbc"]])
            self.assertEqual(result["health"]["bbc"]["retryAt"], 0)

    def test_manual_and_automatic_refresh_respect_retry_after(self):
        at = 1_800_000_000
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "news.sqlite3"
            calls = []

            def fetch(keys):
                calls.append(list(keys))
                if len(calls) == 1:
                    return collect(keys, http_failure(429, {"retry-after": "900"}))
                return {key: [] for key in keys}

            room = Newsroom(path, fetch)
            room.write(prefs=dict(DEFAULTS, sources=["bbc"]))
            with patch("patchcue.sidebar.time.time", return_value=at):
                first = room.refresh()
            self.assertEqual(first["health"]["bbc"]["status"], "error")
            self.assertEqual(first["health"]["bbc"]["retryAt"], at + 900)
            for moment in (at + 1, at + 899):
                with patch("patchcue.sidebar.time.time", return_value=moment):
                    room.refresh()
                    room.refresh(force=True)
                    self.assertFalse(room.snapshot()["refreshing"])
            self.assertEqual(calls, [["bbc"]])
            with patch("patchcue.sidebar.time.time", return_value=at + 900):
                self.assertTrue(room.snapshot()["refreshing"])
                result = room.refresh(force=True)
            self.assertEqual(calls, [["bbc"], ["bbc"]])
            self.assertEqual(result["health"]["bbc"]["status"], "ok")
            self.assertEqual(result["health"]["bbc"]["retryAt"], 0)

    def test_cache_is_preserved_and_success_resets_failures(self):
        at = 1_800_000_000
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "news.sqlite3"
            calls = []
            base = story(1, at=at)

            def fetch(keys):
                calls.append(list(keys))
                if len(calls) in (1, 3):
                    return {key: [dict(base, source=key, at=int(time.time()))] for key in keys}
                if len(calls) == 2:
                    return collect(keys, http_failure(429, {"Retry-After": "900"}))
                return collect(keys, http_failure(500))

            room = Newsroom(path, fetch)
            room.write(prefs=dict(DEFAULTS, sources=["bbc"]))
            with patch("patchcue.sidebar.time.time", return_value=at):
                first = room.refresh()
            self.assertEqual(first["health"]["bbc"]["status"], "ok")
            with patch("patchcue.sidebar.time.time", return_value=at + 10):
                second = room.refresh(force=True)
            self.assertEqual(second["health"]["bbc"]["status"], "error")
            self.assertEqual(second["health"]["bbc"]["retryAt"], at + 910)
            self.assertEqual(second["health"]["bbc"]["lastSuccess"], at)
            self.assertEqual(second["health"]["bbc"]["count"], 1)
            self.assertEqual([item["id"] for item in second["issue"]], [base["id"]])
            cached = room.read()["cache"]["bbc"]
            self.assertEqual(cached["stories"][0]["id"], base["id"])
            self.assertEqual(cached["at"], at)
            with patch("patchcue.sidebar.time.time", return_value=at + 910):
                third = room.refresh()
            self.assertEqual(third["health"]["bbc"]["status"], "ok")
            self.assertEqual(third["health"]["bbc"]["retryAt"], 0)
            self.assertEqual(third["health"]["bbc"]["lastSuccess"], at + 910)
            self.assertNotIn("failures", room.read()["cache"]["bbc"])
            with patch("patchcue.sidebar.time.time", return_value=at + 920):
                fourth = room.refresh(force=True)
            self.assertEqual(fourth["health"]["bbc"]["retryAt"], at + 920 + 300)
            self.assertEqual(fourth["health"]["bbc"]["lastSuccess"], at + 910)
            self.assertEqual(fourth["health"]["bbc"]["count"], 1)

    def test_disabled_source_is_not_scheduled_or_retried(self):
        at = 1_800_000_000
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "news.sqlite3"
            calls = []

            def fetch(keys):
                calls.append(list(keys))
                if len(calls) == 1:
                    return {
                        **collect(["bbc"], http_failure(429, {"Retry-After": "900"})),
                        **collect(["dw"], http_failure(500)),
                    }
                return {key: [story(2, source=key, at=at)] for key in keys}

            room = Newsroom(path, fetch)
            room.write(prefs=dict(DEFAULTS, sources=["bbc", "dw"]))
            with patch("patchcue.sidebar.time.time", return_value=at):
                first = room.refresh()
            self.assertEqual(first["health"]["bbc"]["retryAt"], at + 900)
            self.assertEqual(first["health"]["dw"]["retryAt"], at + 300)
            room.write(prefs=dict(DEFAULTS, sources=["dw"]))
            with patch("patchcue.sidebar.time.time", return_value=at + 300):
                second = room.refresh()
            self.assertEqual(calls, [["bbc", "dw"], ["dw"]])
            self.assertEqual(second["health"]["dw"]["status"], "ok")
            with patch("patchcue.sidebar.time.time", return_value=at + 950):
                disabled = room.snapshot()
            self.assertEqual(set(disabled["health"]), {"dw"})
            self.assertFalse(disabled["refreshing"])
            with patch("patchcue.sidebar.time.time", return_value=at + 900):
                room.refresh()
            self.assertEqual(calls, [["bbc", "dw"], ["dw"]])
            with patch("patchcue.sidebar.time.time", return_value=at + 901):
                forced = room.refresh(force=True)
            self.assertEqual(calls, [["bbc", "dw"], ["dw"], ["dw"]])
            self.assertNotIn("bbc", forced["health"])

    def test_disabled_during_collection_does_not_leave_retry_state(self):
        at = 1_800_000_000
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "news.sqlite3"
            calls = []

            def collector(keys):
                calls.append(list(keys))
                if len(calls) == 1:
                    room.write(prefs=dict(DEFAULTS, sources=["dw"]))
                    failed = collect(["bbc"], http_failure(429, {"Retry-After": "3600"}))
                    return {"bbc": failed["bbc"], "dw": [story(2, source="dw", at=at)]}
                return {key: [story(3, source=key, at=at)] for key in keys}

            room = Newsroom(path, collector)
            room.write(prefs=dict(DEFAULTS, sources=["bbc", "dw"]))
            with patch("patchcue.sidebar.time.time", return_value=at):
                first = room.refresh()
            self.assertEqual(set(room.read()["cache"]), {"dw"})
            self.assertEqual(set(first["health"]), {"dw"})
            room.write(prefs=dict(DEFAULTS, sources=["bbc", "dw"]))
            with patch("patchcue.sidebar.time.time", return_value=at + 100):
                second = room.refresh()
            self.assertEqual(calls, [["bbc", "dw"], ["bbc"]])
            self.assertEqual(second["health"]["bbc"]["status"], "ok")

    def test_concurrent_refreshes_coalesce_on_refresh_lock(self):
        at = 1_800_000_000
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "news.sqlite3"
            started = threading.Event()
            release = threading.Event()
            calls = []

            def fetch(keys):
                calls.append(list(keys))
                started.set()
                release.wait(5)
                return {key: [story(1, source=key, at=at)] for key in keys}

            room = Newsroom(path, fetch)
            room.write(prefs=dict(DEFAULTS, sources=["bbc"]))
            failures = []

            def run(force):
                try:
                    room.refresh(force=force)
                except BaseException as exc:
                    failures.append(exc)

            with patch("patchcue.sidebar.time.time", return_value=at):
                first = threading.Thread(target=run, args=(False,))
                first.start()
                self.assertTrue(started.wait(2))
                second = threading.Thread(target=run, args=(False,))
                second.start()
                threading.Event().wait(0.05)
                release.set()
                first.join(5)
                second.join(5)
                result = room.snapshot()
            self.assertEqual(failures, [])
            self.assertFalse(first.is_alive())
            self.assertFalse(second.is_alive())
            self.assertEqual(calls, [["bbc"]])
            self.assertEqual(result["health"]["bbc"]["status"], "ok")
            self.assertEqual([item["id"] for item in result["issue"]], [story(1)["id"]])

    def test_concurrent_manual_refresh_respects_inflight_retry_deadline(self):
        at = 1_800_000_000
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "news.sqlite3"
            started = threading.Event()
            release = threading.Event()
            calls = []

            def fetch(keys):
                calls.append(list(keys))
                started.set()
                release.wait(5)
                return collect(keys, http_failure(429, {"Retry-After": "900"}))

            room = Newsroom(path, fetch)
            room.write(prefs=dict(DEFAULTS, sources=["bbc"]))
            results = []
            failures = []

            def run(force):
                try:
                    results.append(room.refresh(force=force))
                except BaseException as exc:
                    failures.append(exc)

            with patch("patchcue.sidebar.time.time", return_value=at):
                first = threading.Thread(target=run, args=(False,))
                first.start()
                self.assertTrue(started.wait(2))
                second = threading.Thread(target=run, args=(True,))
                second.start()
                threading.Event().wait(0.05)
                release.set()
                first.join(5)
                second.join(5)
                cached = room.read()["cache"]["bbc"]
            self.assertEqual(failures, [])
            self.assertFalse(first.is_alive())
            self.assertFalse(second.is_alive())
            self.assertEqual(calls, [["bbc"]])
            self.assertEqual(len(results), 2)
            for result in results:
                self.assertEqual(result["health"]["bbc"]["status"], "error")
                self.assertEqual(result["health"]["bbc"]["retryAt"], at + 900)
            self.assertEqual(cached["failures"], 1)

    def test_retry_scheduler_is_independent_of_blocked_assistant_polling(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            path = root / "news.sqlite3"
            polling = threading.Event()
            release = threading.Event()
            finished = threading.Event()
            collected = threading.Event()
            calls = []
            base = story(1, at=int(time.time()) - 60)

            def blocked_adapter(directory, now):
                polling.set()
                release.wait(30)
                finished.set()
                return []

            def collector(keys):
                calls.append(list(keys))
                collected.set()
                return {key: [dict(base, source=key)] for key in keys}

            room = Newsroom(path, collector, adapters={"opencode": blocked_adapter})
            room.change_connections({"operation": "add", "host": "opencode",
                                     "directory": str(root)})
            today = date.today().isoformat()
            retry_at = int(time.time()) + 1
            room.write(
                prefs=dict(DEFAULTS, sources=["bbc"]),
                cache={"bbc": {"status": "error", "failures": 1, "retryAt": retry_at,
                               "at": base["at"], "stories": [base]}},
                checked=today, checked_sources=["bbc"],
            )
            server = None
            try:
                with patch("patchcue.sidebar.ACTIVITY_INTERVAL", 3600):
                    server = create_server(path, 0, collector,
                                           adapters={"opencode": blocked_adapter})
                    self.assertTrue(polling.wait(3))
                    self.assertTrue(collected.wait(5), "retry waited for assistant polling")
                    deadline = time.monotonic() + 3
                    while time.monotonic() < deadline:
                        snapshot = room.snapshot()
                        if snapshot["health"]["bbc"]["status"] == "ok":
                            break
                        threading.Event().wait(0.02)
                    snapshot = room.snapshot()
                    self.assertEqual(snapshot["health"]["bbc"]["status"], "ok")
                    self.assertEqual(snapshot["health"]["bbc"]["retryAt"], 0)
                    self.assertEqual(calls, [["bbc"]])
                    self.assertFalse(release.is_set())
                    self.assertFalse(finished.is_set(), "polling adapter timed out instead of staying blocked")
            finally:
                if server is not None:
                    server.server_close()
                release.set()
                finished.wait(3)
                threading.Event().wait(0.05)

    def test_scheduler_wakes_for_due_source_only_after_restart(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "news.sqlite3"
            now = int(time.time())
            today = date.today().isoformat()
            old = story(1, at=now - 600)
            cached_dw = story(3, "dw", at=now - 30)
            calls = []
            collected = threading.Event()

            def feed(keys):
                calls.append(list(keys))
                collected.set()
                return {key: [story(2, source=key, at=int(time.time()))] for key in keys}

            room = Newsroom(path, feed)
            room.write(
                prefs=dict(DEFAULTS, sources=["bbc", "dw"]),
                cache={
                    "bbc": {"status": "error", "failures": 1, "retryAt": int(time.time()) + 1,
                            "at": old["at"], "stories": [old]},
                    "dw": {"status": "ok", "at": cached_dw["at"], "stories": [cached_dw]},
                },
                checked=today, checked_sources=["bbc", "dw"],
            )
            server = None
            try:
                server = create_server(path, 0, feed)
                self.assertTrue(collected.wait(5), "scheduler did not wake for retry deadline")
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    if room.snapshot()["health"]["bbc"]["status"] == "ok":
                        break
                    threading.Event().wait(0.02)
                snapshot = room.snapshot()
                self.assertEqual(snapshot["health"]["bbc"]["status"], "ok")
                self.assertEqual(snapshot["health"]["bbc"]["retryAt"], 0)
                self.assertEqual(snapshot["health"]["dw"]["lastSuccess"], cached_dw["at"])
                self.assertEqual(calls, [["bbc"]])
            finally:
                if server is not None:
                    server.server_close()
                threading.Event().wait(0.05)

    def test_scheduler_wakes_when_preferences_enable_new_source(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "news.sqlite3"
            now = int(time.time())
            today = date.today().isoformat()
            cached = story(1, at=now - 60)
            calls = []
            collected = threading.Event()

            def feed(keys):
                calls.append(list(keys))
                collected.set()
                return {key: [story(9, source=key, at=int(time.time()))] for key in keys}

            room = Newsroom(path, feed)
            room.write(
                prefs=dict(DEFAULTS, sources=["bbc"]),
                cache={"bbc": {"status": "ok", "at": cached["at"], "stories": [cached]}},
                checked=today, checked_sources=["bbc"],
            )
            server = None
            try:
                server = create_server(path, 0, feed)
                request_thread = threading.Thread(target=server.serve_forever, daemon=True)
                request_thread.start()
                try:
                    origin = f"http://127.0.0.1:{server.server_port}"
                    request = Request(
                        origin + "/api/preferences",
                        data=json.dumps(dict(DEFAULTS, sources=["bbc", "dw"])).encode(),
                        headers={"Content-Type": "application/json", "Origin": origin},
                    )
                    with urlopen(request, timeout=3) as response:
                        self.assertEqual(response.status, 200)
                finally:
                    server.shutdown()
                    request_thread.join()
                self.assertTrue(collected.wait(5), "enabling a source did not wake the scheduler")
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    if room.snapshot()["health"]["dw"]["status"] == "ok":
                        break
                    threading.Event().wait(0.02)
                snapshot = room.snapshot()
                self.assertEqual(snapshot["health"]["dw"]["status"], "ok")
                self.assertEqual(snapshot["health"]["bbc"]["lastSuccess"], cached["at"])
                self.assertEqual(calls, [["dw"]])
            finally:
                if server is not None:
                    server.server_close()
                threading.Event().wait(0.05)

    def test_scheduler_backs_off_without_spinning_after_failed_retry(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "news.sqlite3"
            today = date.today().isoformat()
            now = int(time.time())
            old = story(1, at=now - 600)
            calls = []
            collected = threading.Event()

            def feed(keys):
                calls.append(list(keys))
                collected.set()
                return collect(keys, http_failure(503))

            room = Newsroom(path, feed)
            room.write(
                prefs=dict(DEFAULTS, sources=["bbc"]),
                cache={"bbc": {"status": "error", "failures": 1, "retryAt": int(time.time()) + 1,
                               "at": old["at"], "stories": [old]}},
                checked=today, checked_sources=["bbc"],
            )
            server = None
            try:
                server = create_server(path, 0, feed)
                self.assertTrue(collected.wait(5), "scheduler did not wake for failed retry")
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    if room.read()["cache"]["bbc"].get("failures") == 2:
                        break
                    threading.Event().wait(0.02)
                cached = room.read()["cache"]["bbc"]
                self.assertEqual(cached["failures"], 2)
                self.assertEqual(calls, [["bbc"]])
                self.assertEqual(cached["stories"][0]["id"], old["id"])
                self.assertEqual(cached["at"], old["at"])
                self.assertGreater(cached["retryAt"], int(time.time()) + 300)
                snapshot = room.snapshot()
                self.assertEqual(snapshot["health"]["bbc"]["status"], "error")
                self.assertFalse(snapshot["refreshing"])
                self.assertEqual([item["id"] for item in snapshot["issue"]], [old["id"]])
                threading.Event().wait(0.3)
                self.assertEqual(calls, [["bbc"]])
            finally:
                if server is not None:
                    server.server_close()
                threading.Event().wait(0.05)

    def test_scheduler_does_not_spin_when_refresh_makes_no_scheduling_progress(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "news.sqlite3"
            today = date.today().isoformat()
            calls = []
            first = threading.Event()

            def feed(keys):
                calls.append(list(keys))
                first.set()
                return {}

            room = Newsroom(path, feed)
            room.write(prefs=dict(DEFAULTS, sources=["bbc"]),
                       checked=today, checked_sources=[])
            server = None
            try:
                server = create_server(path, 0, feed)
                self.assertTrue(first.wait(5), "scheduler did not attempt the due source")
                threading.Event().wait(0.3)
                self.assertEqual(calls, [["bbc"]])
            finally:
                if server is not None:
                    server.server_close()
                threading.Event().wait(0.05)

    def test_stopping_service_skips_write_after_slow_collection(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "news.sqlite3"
            collecting = threading.Event()
            release = threading.Event()
            calls = []

            def collector(keys):
                calls.append(list(keys))
                collecting.set()
                release.wait(5)
                return {key: [story(1, source=key, at=int(time.time()))] for key in keys}

            room = Newsroom(path, collector)
            room.write(prefs=dict(DEFAULTS, sources=["bbc"]), checked="", checked_sources=[])
            baseline = room.read()
            before_threads = set(threading.enumerate())
            server = None
            watcher = None
            try:
                server = create_server(path, 0, collector)
                watchers = [thread for thread in threading.enumerate()
                            if thread not in before_threads and thread.name == "patchcue-refresh"]
                self.assertEqual(len(watchers), 1)
                watcher = watchers[0]
                self.assertTrue(collecting.wait(3), "background refresh did not start")
                server.server_close()
                release.set()
                watcher.join(3)
                self.assertFalse(watcher.is_alive(), "refresh watcher did not stop")
                self.assertEqual(calls, [["bbc"]])
                after = room.read()
                self.assertEqual(after["cache"], baseline["cache"])
                self.assertEqual(after["checked"], baseline["checked"])
                self.assertEqual(after["checked_sources"], baseline["checked_sources"])
                self.assertEqual(after["updated"], baseline["updated"])
            finally:
                if server is not None:
                    server.server_close()
                release.set()
                if watcher is not None:
                    watcher.join(3)


if __name__ == "__main__":
    unittest.main()
