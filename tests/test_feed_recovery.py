"""Feed refresh recovery scenarios driven by a scripted transport and fake clock."""

import socket
import unittest
from contextlib import contextmanager
from datetime import date, datetime, timezone
from email.utils import format_datetime
from http.client import BadStatusLine, IncompleteRead
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from patchcue.core import DAY, Invalid
from patchcue.news import FEEDS, FeedFailure, collect
from patchcue.sidebar import DEFAULTS, Newsroom
from patchcue.sources import NoRedirect, fetch

T0 = 1_800_000_000  # 2027-01-15T08:00:00Z
DAY_ONE = "2027-01-15"
DAY_TWO = "2027-01-16"


def http_error(code, headers=None):
    return HTTPError("https://example.test/feed", code, f"HTTP {code}", headers, None)


def http_date(timestamp):
    return format_datetime(datetime.fromtimestamp(timestamp, timezone.utc), usegmt=True)


def rss_feed(title, at, slug):
    published = http_date(at)
    return (
        "<rss><channel><item>"
        f"<title>{title}</title>"
        f"<link>https://example.test/{slug}</link>"
        f"<pubDate>{published}</pubDate>"
        "</item></channel></rss>"
    )


def settings(*sources):
    return dict(DEFAULTS, sources=list(sources))


@contextmanager
def fake_clock(timestamp):
    day = datetime.fromtimestamp(timestamp, timezone.utc).date()
    fixed_date = type(
        "FixedDate",
        (date,),
        {
            "today": classmethod(lambda cls: day),
            "fromtimestamp": classmethod(
                lambda cls, value: datetime.fromtimestamp(value, timezone.utc).date()
            ),
        },
    )
    with (
        patch("patchcue.sidebar.time.time", return_value=timestamp),
        patch("patchcue.sidebar.date", fixed_date),
    ):
        yield


class ScriptedTransport:
    """Mock feed transport returning scripted XML or raising scripted errors."""

    def __init__(self, script):
        self.script = {key: list(actions) for key, actions in script.items()}
        self.requests = []

    def __call__(self, url):
        key = next(key for key, spec in FEEDS.items() if spec[1] == url)
        self.requests.append((key, url))
        queue = self.script.get(key)
        if not queue:
            raise AssertionError(f"unexpected feed request for {key}")
        action = queue.pop(0)
        if isinstance(action, BaseException):
            raise action
        return action


def collector_for(transport, batches):
    def collector(keys):
        batches.append(list(keys))
        return collect(keys, transport)
    return collector


def refresh_at(room, timestamp, force=False):
    with fake_clock(timestamp):
        return room.refresh(force=force)


def snapshot_at(room, timestamp):
    with fake_clock(timestamp):
        return room.snapshot()


class RecoveryCase(unittest.TestCase):
    def setUp(self):
        self._directories = []
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        while self._directories:
            self._directories.pop().cleanup()

    def new_path(self):
        directory = TemporaryDirectory()
        self._directories.append(directory)
        return Path(directory.name) / "news.sqlite3"

    def open_room(self, path, transport, *, sources=("bbc", "dw"), batches=None):
        batches = [] if batches is None else batches
        room = Newsroom(path, collector_for(transport, batches))
        if sources is not None:
            room.write(prefs=settings(*sources))
        return room, batches


class FakeResponse:
    def __init__(self, body=b"", status=200):
        self.body = body
        self.status = status

    def read(self, size=-1):
        if size is None or size < 0:
            return self.body
        return self.body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


class FakeOpener:
    def __init__(self, result):
        self.result = result
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append((request, timeout))
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


class FetchTransportTests(unittest.TestCase):
    def test_fetch_sends_only_user_agent_and_strips_bom(self):
        opener = FakeOpener(FakeResponse(b"\xef\xbb\xbf<rss/>"))
        with patch("patchcue.sources.urllib.request.build_opener", return_value=opener) as build:
            self.assertEqual(fetch(FEEDS["bbc"][1]), "<rss/>")
        handlers = build.call_args[0]
        self.assertEqual(len(handlers), 1)
        self.assertIsInstance(handlers[0], NoRedirect)
        request, timeout = opener.requests[0]
        self.assertEqual(timeout, 8)
        self.assertEqual(request.full_url, FEEDS["bbc"][1])
        headers = {name.lower(): value for name, value in request.header_items()}
        self.assertEqual(headers, {"user-agent": "Dawnfold/0.3"})
        for name in (
            "if-none-match", "if-modified-since", "if-match",
            "if-unmodified-since", "range", "authorization", "cookie",
        ):
            self.assertNotIn(name, headers)

    def test_fetch_rejects_non_200_responses(self):
        for status in (201, 204, 206, 304):
            with self.subTest(status=status):
                opener = FakeOpener(FakeResponse(b"<rss/>", status=status))
                with (
                    patch("patchcue.sources.urllib.request.build_opener", return_value=opener),
                    self.assertRaises(Invalid),
                ):
                    fetch(FEEDS["bbc"][1])

    def test_conditional_and_rate_limit_errors_flow_through_collect(self):
        cases = (
            (HTTPError(FEEDS["bbc"][1], 304, "Not Modified", {"ETag": '"v1"'}, None),
             False, None),
            (HTTPError(FEEDS["bbc"][1], 412, "Precondition Failed", {}, None),
             False, None),
            (HTTPError(FEEDS["bbc"][1], 429, "Too Many Requests",
                       {"Retry-After": "900"}, None), True, "900"),
            (HTTPError(FEEDS["bbc"][1], 503, "Unavailable", None, None), True, None),
        )
        for error, retryable, retry_after in cases:
            with self.subTest(code=error.code):
                opener = FakeOpener(error)
                with patch("patchcue.sources.urllib.request.build_opener", return_value=opener):
                    result = collect(["bbc"])
                failure = result["bbc"]
                self.assertIsInstance(failure, FeedFailure)
                self.assertEqual(failure.retryable, retryable)
                self.assertEqual(failure.retry_after, retry_after)

    def test_fetch_success_is_parsed_by_collect(self):
        body = b"\xef\xbb\xbf" + rss_feed("Through transport", T0, "through").encode()
        opener = FakeOpener(FakeResponse(body))
        with patch("patchcue.sources.urllib.request.build_opener", return_value=opener):
            result = collect(["bbc"])
        story, = result["bbc"]
        self.assertEqual(story["title"], "Through transport")
        self.assertEqual(story["url"], "https://example.test/through")

    def test_transport_timeout_is_a_retryable_feed_failure(self):
        opener = FakeOpener(URLError(TimeoutError("DNS lookup timed out")))
        with patch("patchcue.sources.urllib.request.build_opener", return_value=opener):
            result = collect(["bbc"])
        failure = result["bbc"]
        self.assertIsInstance(failure, FeedFailure)
        self.assertTrue(failure.retryable)
        self.assertIsNone(failure.retry_after)


class FeedCollectionTests(unittest.TestCase):
    def test_malformed_xml_is_retryable_but_rejected_formats_are_not(self):
        transport = ScriptedTransport({
            "bbc": ["<rss><channel>"],
            "dw": ["<!DOCTYPE rss><rss/>"],
            "quanta": ["<html><body>maintenance</body></html>"],
            "ars": [""],
        })
        results = collect(["bbc", "dw", "quanta", "ars"], transport)
        for key in ("bbc", "ars"):
            with self.subTest(key=key):
                self.assertIsInstance(results[key], FeedFailure)
                self.assertTrue(results[key].retryable)
        for key in ("dw", "quanta"):
            with self.subTest(key=key):
                self.assertIsInstance(results[key], FeedFailure)
                self.assertFalse(results[key].retryable)

    def test_protocol_errors_are_retryable_feed_failures(self):
        transport = ScriptedTransport({
            "bbc": [BadStatusLine("bad status")],
            "dw": [IncompleteRead(b"partial")],
        })
        results = collect(["bbc", "dw"], transport)
        for key in ("bbc", "dw"):
            with self.subTest(key=key):
                self.assertIsInstance(results[key], FeedFailure)
                self.assertTrue(results[key].retryable)

    def test_partial_failure_keeps_successful_source(self):
        transport = ScriptedTransport({
            "bbc": [http_error(503)],
            "dw": [rss_feed("DW works", T0, "dw-works")],
        })
        results = collect(["bbc", "dw"], transport)
        self.assertIsInstance(results["bbc"], FeedFailure)
        story, = results["dw"]
        self.assertEqual(story["title"], "DW works")


class FeedRecoveryTests(RecoveryCase):
    def test_offline_dns_timeout_then_online_recovers_after_backoff(self):
        transport = ScriptedTransport({
            "bbc": [
                URLError(socket.gaierror("Temporary failure in name resolution")),
                rss_feed("BBC mountain report", T0 + 300, "bbc-mountain"),
            ],
            "dw": [
                URLError(TimeoutError("DNS lookup timed out")),
                rss_feed("DW harbour concert", T0 + 300, "dw-harbour"),
            ],
        })
        room, batches = self.open_room(self.new_path(), transport)
        offline = refresh_at(room, T0)
        self.assertEqual(batches, [["bbc", "dw"]])
        self.assertEqual(offline["day"], DAY_ONE)
        self.assertEqual(offline["checked"], DAY_ONE)
        for key in ("bbc", "dw"):
            self.assertEqual(offline["health"][key], {
                "status": "error", "lastSuccess": 0, "retryAt": T0 + 300, "count": 0,
            })
        self.assertEqual(offline["issue"], [])
        self.assertEqual(offline["updated"], 0)
        self.assertFalse(offline["refreshing"])

        self.assertFalse(snapshot_at(room, T0 + 299)["refreshing"])
        skipped = refresh_at(room, T0 + 299)
        self.assertEqual(batches, [["bbc", "dw"]])
        self.assertEqual(skipped["health"]["bbc"]["retryAt"], T0 + 300)

        self.assertTrue(snapshot_at(room, T0 + 300)["refreshing"])
        online = refresh_at(room, T0 + 300)
        self.assertEqual(batches, [["bbc", "dw"], ["bbc", "dw"]])
        for key in ("bbc", "dw"):
            self.assertEqual(online["health"][key], {
                "status": "ok", "lastSuccess": T0 + 300, "retryAt": 0, "count": 1,
            })
        self.assertEqual(
            {story["title"] for story in online["issue"]},
            {"BBC mountain report", "DW harbour concert"},
        )
        self.assertEqual(online["updated"], T0 + 300)
        self.assertFalse(online["refreshing"])
        raw_cache = room.read()["cache"]
        for key in ("bbc", "dw"):
            self.assertNotIn("failures", raw_cache[key])

    def test_manual_force_refresh_respects_pending_backoff_until_due(self):
        transport = ScriptedTransport({
            "bbc": [
                URLError(socket.gaierror("Temporary failure in name resolution")),
                rss_feed("Retried at deadline", T0 + 300, "retried-at-deadline"),
            ],
        })
        room, batches = self.open_room(self.new_path(), transport, sources=("bbc",))
        failed = refresh_at(room, T0)
        self.assertEqual(failed["health"]["bbc"]["retryAt"], T0 + 300)
        self.assertEqual(batches, [["bbc"]])

        for moment in (T0 + 1, T0 + 30, T0 + 299):
            with self.subTest(moment=moment):
                self.assertFalse(snapshot_at(room, moment)["refreshing"])
                refresh_at(room, moment)
                forced = refresh_at(room, moment, force=True)
                self.assertEqual(forced["health"]["bbc"], {
                    "status": "error", "lastSuccess": 0, "retryAt": T0 + 300, "count": 0,
                })
        self.assertEqual(batches, [["bbc"]])

        self.assertTrue(snapshot_at(room, T0 + 300)["refreshing"])
        recovered = refresh_at(room, T0 + 300, force=True)
        self.assertEqual(batches, [["bbc"], ["bbc"]])
        self.assertEqual(recovered["health"]["bbc"], {
            "status": "ok", "lastSuccess": T0 + 300, "retryAt": 0, "count": 1,
        })
        self.assertEqual([story["title"] for story in recovered["issue"]],
                         ["Retried at deadline"])

    def test_retryable_statuses_schedule_the_first_retry(self):
        for code in (408, 429, 500, 502, 503, 504, 599):
            with self.subTest(code=code):
                transport = ScriptedTransport({"bbc": [http_error(code)]})
                room, batches = self.open_room(
                    self.new_path(), transport, sources=("bbc",)
                )
                failed = refresh_at(room, T0)
                self.assertEqual(batches, [["bbc"]])
                self.assertEqual(failed["health"]["bbc"], {
                    "status": "error", "lastSuccess": 0, "retryAt": T0 + 300, "count": 0,
                })
                self.assertFalse(snapshot_at(room, T0 + 299)["refreshing"])
                self.assertTrue(snapshot_at(room, T0 + 300)["refreshing"])

    def test_repeated_transient_failures_double_backoff_until_retry(self):
        transport = ScriptedTransport({
            "bbc": [
                http_error(503),
                http_error(503),
                http_error(503),
                rss_feed("Backoff recovered", T0 + 2100, "backoff-recovered"),
            ],
        })
        room, batches = self.open_room(self.new_path(), transport, sources=("bbc",))
        refresh_at(room, T0)
        raw = room.read()["cache"]["bbc"]
        self.assertEqual((raw["failures"], raw["retryAt"]), (1, T0 + 300))

        refresh_at(room, T0 + 300)
        raw = room.read()["cache"]["bbc"]
        self.assertEqual((raw["failures"], raw["retryAt"]), (2, T0 + 900))
        self.assertEqual(batches, [["bbc"], ["bbc"]])

        refresh_at(room, T0 + 900)
        raw = room.read()["cache"]["bbc"]
        self.assertEqual((raw["failures"], raw["retryAt"]), (3, T0 + 2100))
        self.assertEqual(batches, [["bbc"], ["bbc"], ["bbc"]])

        self.assertFalse(snapshot_at(room, T0 + 2099)["refreshing"])
        refresh_at(room, T0 + 2099)
        self.assertEqual(len(batches), 3)
        self.assertTrue(snapshot_at(room, T0 + 2100)["refreshing"])
        recovered = refresh_at(room, T0 + 2100)
        self.assertEqual(len(batches), 4)
        self.assertEqual(recovered["health"]["bbc"], {
            "status": "ok", "lastSuccess": T0 + 2100, "retryAt": 0, "count": 1,
        })
        self.assertEqual([story["title"] for story in recovered["issue"]],
                         ["Backoff recovered"])
        self.assertEqual(recovered["updated"], T0 + 2100)
        self.assertNotIn("failures", room.read()["cache"]["bbc"])

    def test_retry_after_seconds_defers_next_attempt_until_due(self):
        transport = ScriptedTransport({
            "bbc": [
                http_error(429, {"Retry-After": "900"}),
                rss_feed("After seconds", T0 + 900, "after-seconds"),
            ],
        })
        room, batches = self.open_room(self.new_path(), transport, sources=("bbc",))
        failed = refresh_at(room, T0)
        self.assertEqual(failed["health"]["bbc"]["retryAt"], T0 + 900)
        self.assertFalse(snapshot_at(room, T0 + 899)["refreshing"])
        refresh_at(room, T0 + 899)
        self.assertEqual(batches, [["bbc"]])
        self.assertTrue(snapshot_at(room, T0 + 900)["refreshing"])
        recovered = refresh_at(room, T0 + 900)
        self.assertEqual(batches, [["bbc"], ["bbc"]])
        self.assertEqual(recovered["health"]["bbc"], {
            "status": "ok", "lastSuccess": T0 + 900, "retryAt": 0, "count": 1,
        })
        self.assertEqual(recovered["updated"], T0 + 900)

    def test_retry_after_http_date_defers_next_attempt_until_due(self):
        transport = ScriptedTransport({
            "bbc": [
                http_error(429, {"Retry-After": http_date(T0 + 600)}),
                rss_feed("After date", T0 + 600, "after-date"),
            ],
        })
        room, batches = self.open_room(self.new_path(), transport, sources=("bbc",))
        failed = refresh_at(room, T0)
        self.assertEqual(failed["health"]["bbc"]["retryAt"], T0 + 600)
        self.assertFalse(snapshot_at(room, T0 + 599)["refreshing"])
        refresh_at(room, T0 + 599)
        self.assertEqual(batches, [["bbc"]])
        self.assertTrue(snapshot_at(room, T0 + 600)["refreshing"])
        recovered = refresh_at(room, T0 + 600)
        self.assertEqual(batches, [["bbc"], ["bbc"]])
        self.assertEqual(recovered["health"]["bbc"], {
            "status": "ok", "lastSuccess": T0 + 600, "retryAt": 0, "count": 1,
        })

    def test_retry_after_caps_and_invalid_values_fall_back_to_backoff(self):
        cases = (
            ("120", 300),
            ("0", 300),
            ("-30", 300),
            ("not-a-date", 300),
            (http_date(T0 - 600), 300),
            ("999999", 86400),
            (http_date(T0 + 3 * DAY), 86400),
        )
        for value, delay in cases:
            with self.subTest(retry_after=value):
                transport = ScriptedTransport({
                    "bbc": [http_error(429, {"Retry-After": value})],
                })
                room, _ = self.open_room(self.new_path(), transport, sources=("bbc",))
                failed = refresh_at(room, T0)
                self.assertEqual(failed["health"]["bbc"]["retryAt"], T0 + delay)
                self.assertFalse(snapshot_at(room, T0 + delay - 1)["refreshing"])
                self.assertTrue(snapshot_at(room, T0 + delay)["refreshing"])

    def test_hard_error_with_retry_after_keeps_cache_until_next_day(self):
        transport = ScriptedTransport({
            "bbc": [
                rss_feed("Cached story", T0, "cached-story"),
                http_error(404, {"Retry-After": "900"}),
                rss_feed("Next day story", T0 + DAY, "next-day-story"),
            ],
        })
        room, batches = self.open_room(self.new_path(), transport, sources=("bbc",))
        first = refresh_at(room, T0)
        self.assertEqual(first["health"]["bbc"], {
            "status": "ok", "lastSuccess": T0, "retryAt": 0, "count": 1,
        })

        failed = refresh_at(room, T0 + 60, force=True)
        self.assertEqual(batches, [["bbc"], ["bbc"]])
        self.assertEqual(failed["health"]["bbc"], {
            "status": "error", "lastSuccess": T0, "retryAt": 0, "count": 1,
        })
        self.assertEqual(failed["updated"], T0)
        self.assertEqual([story["title"] for story in failed["issue"]], ["Cached story"])
        raw = room.read()["cache"]["bbc"]
        self.assertEqual((raw["status"], raw["failures"], raw["retryAt"]), ("error", 1, 0))
        self.assertEqual(raw["at"], T0)
        self.assertEqual([story["title"] for story in raw["stories"]], ["Cached story"])

        self.assertFalse(snapshot_at(room, T0 + 3600)["refreshing"])
        still_failed = refresh_at(room, T0 + 3600)
        self.assertEqual(batches, [["bbc"], ["bbc"]])
        self.assertEqual(still_failed["health"]["bbc"]["status"], "error")

        next_day = T0 + DAY
        self.assertTrue(snapshot_at(room, next_day)["refreshing"])
        recovered = refresh_at(room, next_day)
        self.assertEqual(batches, [["bbc"], ["bbc"], ["bbc"]])
        self.assertEqual(recovered["health"]["bbc"], {
            "status": "ok", "lastSuccess": next_day, "retryAt": 0, "count": 1,
        })
        self.assertEqual([story["title"] for story in recovered["issue"]],
                         ["Next day story"])
        self.assertEqual(recovered["updated"], next_day)
        self.assertNotIn("failures", room.read()["cache"]["bbc"])

    def test_stale_cache_is_served_after_failure_then_expires_after_seven_days(self):
        transport = ScriptedTransport({
            "bbc": [
                rss_feed("Retained cache", T0, "retained-cache"),
                http_error(404),
            ],
        })
        room, batches = self.open_room(self.new_path(), transport, sources=("bbc",))
        refresh_at(room, T0)
        failed = refresh_at(room, T0 + 60, force=True)
        self.assertEqual(batches, [["bbc"], ["bbc"]])
        self.assertEqual([story["title"] for story in failed["issue"]],
                         ["Retained cache"])

        edge = snapshot_at(room, T0 + 7 * DAY)
        self.assertEqual([story["title"] for story in edge["issue"]], ["Retained cache"])
        self.assertEqual(edge["health"]["bbc"], {
            "status": "error", "lastSuccess": T0, "retryAt": 0, "count": 1,
        })

        expired = snapshot_at(room, T0 + 7 * DAY + 1)
        self.assertEqual(expired["issue"], [])
        self.assertEqual(expired["health"]["bbc"]["lastSuccess"], T0)
        self.assertEqual(expired["health"]["bbc"]["count"], 1)
        self.assertTrue(expired["refreshing"])

    def test_transient_failure_serves_stale_cache_until_retry_due(self):
        transport = ScriptedTransport({
            "bbc": [
                rss_feed("Older cached", T0, "older-cached"),
                http_error(503),
                rss_feed("Newer fresh", T0 + 360, "newer-fresh"),
            ],
        })
        room, batches = self.open_room(self.new_path(), transport, sources=("bbc",))
        refresh_at(room, T0)
        failed = refresh_at(room, T0 + 60, force=True)
        self.assertEqual(failed["health"]["bbc"], {
            "status": "error", "lastSuccess": T0, "retryAt": T0 + 360, "count": 1,
        })
        self.assertEqual(failed["updated"], T0)
        self.assertEqual([story["title"] for story in failed["issue"]], ["Older cached"])
        raw = room.read()["cache"]["bbc"]
        self.assertEqual((raw["status"], raw["failures"], raw["retryAt"]), ("error", 1, T0 + 360))
        self.assertEqual(raw["at"], T0)

        self.assertFalse(snapshot_at(room, T0 + 359)["refreshing"])
        refresh_at(room, T0 + 359)
        self.assertEqual(len(batches), 2)
        self.assertTrue(snapshot_at(room, T0 + 360)["refreshing"])
        recovered = refresh_at(room, T0 + 360)
        self.assertEqual(batches, [["bbc"], ["bbc"], ["bbc"]])
        self.assertEqual(recovered["health"]["bbc"], {
            "status": "ok", "lastSuccess": T0 + 360, "retryAt": 0, "count": 1,
        })
        self.assertEqual(recovered["updated"], T0 + 360)
        self.assertEqual([story["title"] for story in recovered["issue"]], [
            "Older cached", "Newer fresh",
        ])
        record = room.history(DAY_ONE)
        self.assertEqual(record["publishedAt"], T0)
        self.assertEqual(record["stories"], recovered["issue"])

    def test_disabled_source_pauses_and_re_enable_resumes_pending_retry(self):
        transport = ScriptedTransport({
            "bbc": [
                http_error(503),
                rss_feed("BBC city council", T0 + 500, "bbc-city"),
            ],
            "dw": [rss_feed("DW ocean research", T0, "dw-ocean")],
        })
        room, batches = self.open_room(self.new_path(), transport)
        first = refresh_at(room, T0)
        self.assertEqual(first["health"]["bbc"]["retryAt"], T0 + 300)
        self.assertEqual(
            [story["title"] for story in first["issue"]], ["DW ocean research"]
        )

        room.write(prefs=settings("dw"))
        paused = snapshot_at(room, T0 + 150)
        self.assertEqual(set(paused["health"]), {"dw"})
        self.assertFalse(paused["refreshing"])
        self.assertEqual(
            [story["title"] for story in paused["issue"]], ["DW ocean research"]
        )

        overdue = snapshot_at(room, T0 + 400)
        self.assertEqual(set(overdue["health"]), {"dw"})
        self.assertFalse(overdue["refreshing"])
        refresh_at(room, T0 + 400)
        self.assertEqual(batches, [["bbc", "dw"]])

        room.write(prefs=settings("bbc", "dw"))
        resumed = snapshot_at(room, T0 + 500)
        self.assertEqual(set(resumed["health"]), {"bbc", "dw"})
        self.assertEqual(resumed["health"]["bbc"]["status"], "error")
        self.assertEqual(resumed["health"]["bbc"]["retryAt"], T0 + 300)
        self.assertTrue(resumed["refreshing"])
        recovered = refresh_at(room, T0 + 500)
        self.assertEqual(batches, [["bbc", "dw"], ["bbc"]])
        self.assertEqual(recovered["health"]["bbc"], {
            "status": "ok", "lastSuccess": T0 + 500, "retryAt": 0, "count": 1,
        })
        self.assertEqual(recovered["health"]["dw"]["lastSuccess"], T0)
        self.assertEqual(
            {story["title"] for story in recovered["issue"]},
            {"DW ocean research", "BBC city council"},
        )
        self.assertEqual(recovered["updated"], T0 + 500)

    def test_re_enabled_source_reuses_fresh_cache_then_refreshes_next_day(self):
        day_two = T0 + DAY
        transport = ScriptedTransport({
            "bbc": [
                rss_feed("BBC mountain report", T0, "bbc-mountain"),
                rss_feed("BBC river festival", day_two, "bbc-river"),
            ],
            "dw": [
                rss_feed("DW harbour concert", T0, "dw-harbour"),
                rss_feed("DW garden recipe", day_two, "dw-garden"),
            ],
        })
        room, batches = self.open_room(self.new_path(), transport)
        refresh_at(room, T0)

        room.write(prefs=settings("dw"))
        paused = snapshot_at(room, T0 + 30)
        self.assertEqual(set(paused["health"]), {"dw"})
        self.assertEqual(
            [story["title"] for story in paused["issue"]], ["DW harbour concert"]
        )
        self.assertIn("bbc", room.read()["cache"])

        room.write(prefs=settings("bbc", "dw"))
        restored = snapshot_at(room, T0 + 60)
        self.assertEqual(
            {story["title"] for story in restored["issue"]},
            {"BBC mountain report", "DW harbour concert"},
        )
        self.assertEqual(restored["health"]["bbc"], {
            "status": "ok", "lastSuccess": T0, "retryAt": 0, "count": 1,
        })
        self.assertFalse(restored["refreshing"])
        refresh_at(room, T0 + 60)
        self.assertEqual(batches, [["bbc", "dw"]])

        self.assertTrue(snapshot_at(room, day_two)["refreshing"])
        refreshed = refresh_at(room, day_two)
        self.assertEqual(batches, [["bbc", "dw"], ["bbc", "dw"]])
        self.assertEqual(
            {story["title"] for story in refreshed["issue"]},
            {"BBC river festival", "DW garden recipe"},
        )
        for key in ("bbc", "dw"):
            self.assertEqual(refreshed["health"][key], {
                "status": "ok", "lastSuccess": day_two, "retryAt": 0, "count": 1,
            })
        self.assertEqual(refreshed["updated"], day_two)

    def test_backoff_and_retry_schedule_persist_across_restarts(self):
        transport = ScriptedTransport({
            "bbc": [
                http_error(503),
                http_error(503),
                rss_feed("After two restarts", T0 + 900, "after-restarts"),
            ],
        })
        path = self.new_path()
        room, batches = self.open_room(path, transport, sources=("bbc",))
        refresh_at(room, T0)
        raw = room.read()["cache"]["bbc"]
        self.assertEqual((raw["failures"], raw["retryAt"]), (1, T0 + 300))

        room, batches = self.open_room(
            path, transport, sources=None, batches=batches
        )
        self.assertFalse(snapshot_at(room, T0 + 299)["refreshing"])
        refresh_at(room, T0 + 299)
        self.assertEqual(batches, [["bbc"]])
        self.assertTrue(snapshot_at(room, T0 + 300)["refreshing"])
        second = refresh_at(room, T0 + 300)
        self.assertEqual(batches, [["bbc"], ["bbc"]])
        self.assertEqual(second["health"]["bbc"]["retryAt"], T0 + 900)
        raw = room.read()["cache"]["bbc"]
        self.assertEqual((raw["failures"], raw["retryAt"]), (2, T0 + 900))

        room, batches = self.open_room(
            path, transport, sources=None, batches=batches
        )
        self.assertFalse(snapshot_at(room, T0 + 899)["refreshing"])
        refresh_at(room, T0 + 899)
        self.assertEqual(batches, [["bbc"], ["bbc"]])
        self.assertTrue(snapshot_at(room, T0 + 900)["refreshing"])
        recovered = refresh_at(room, T0 + 900)
        self.assertEqual(batches, [["bbc"], ["bbc"], ["bbc"]])
        self.assertEqual(recovered["health"]["bbc"], {
            "status": "ok", "lastSuccess": T0 + 900, "retryAt": 0, "count": 1,
        })
        self.assertEqual(recovered["updated"], T0 + 900)
        self.assertNotIn("failures", room.read()["cache"]["bbc"])

    def test_daily_schedule_after_restart_refreshes_all_sources_next_day(self):
        day_two = T0 + DAY
        transport = ScriptedTransport({
            "bbc": [
                rss_feed("BBC mountain report", T0, "bbc-mountain"),
                rss_feed("BBC river festival", day_two, "bbc-river"),
            ],
            "dw": [
                rss_feed("DW harbour concert", T0, "dw-harbour"),
                rss_feed("DW garden recipe", day_two, "dw-garden"),
            ],
        })
        path = self.new_path()
        room, batches = self.open_room(path, transport)
        first = refresh_at(room, T0)
        self.assertEqual(first["checked"], DAY_ONE)
        self.assertEqual(first["updated"], T0)

        room, batches = self.open_room(
            path, transport, sources=None, batches=batches
        )
        same_day = snapshot_at(room, T0 + 3600)
        self.assertFalse(same_day["refreshing"])
        refresh_at(room, T0 + 3600)
        self.assertEqual(batches, [["bbc", "dw"]])

        room, batches = self.open_room(
            path, transport, sources=None, batches=batches
        )
        next_day = snapshot_at(room, day_two)
        self.assertEqual(next_day["day"], DAY_TWO)
        self.assertEqual(next_day["checked"], DAY_ONE)
        self.assertTrue(next_day["refreshing"])
        refreshed = refresh_at(room, day_two)
        self.assertEqual(batches, [["bbc", "dw"], ["bbc", "dw"]])
        self.assertEqual(refreshed["checked"], DAY_TWO)
        self.assertEqual(
            {story["title"] for story in refreshed["issue"]},
            {"BBC river festival", "DW garden recipe"},
        )
        for key in ("bbc", "dw"):
            self.assertEqual(refreshed["health"][key], {
                "status": "ok", "lastSuccess": day_two, "retryAt": 0, "count": 1,
            })
        self.assertEqual(refreshed["updated"], day_two)

    def test_conditional_failures_keep_stale_cache_without_auto_retry(self):
        for code in (304, 412):
            with self.subTest(code=code):
                transport = ScriptedTransport({
                    "bbc": [
                        rss_feed("Cached before conditional", T0, "before-conditional"),
                        http_error(code, {
                            "ETag": '"v1"',
                            "Retry-After": http_date(T0 + 600),
                        }),
                        rss_feed("Manual retry success", T0 + 7200, "manual-success"),
                    ],
                })
                room, batches = self.open_room(
                    self.new_path(), transport, sources=("bbc",)
                )
                first = refresh_at(room, T0)
                self.assertEqual(first["health"]["bbc"], {
                    "status": "ok", "lastSuccess": T0, "retryAt": 0, "count": 1,
                })
                failed = refresh_at(room, T0 + 60, force=True)
                self.assertEqual(batches, [["bbc"], ["bbc"]])
                self.assertEqual(failed["health"]["bbc"], {
                    "status": "error", "lastSuccess": T0, "retryAt": 0, "count": 1,
                })
                raw = room.read()["cache"]["bbc"]
                self.assertEqual((raw["status"], raw["failures"], raw["retryAt"]),
                                 ("error", 1, 0))
                self.assertEqual(raw["at"], T0)
                self.assertEqual([story["title"] for story in raw["stories"]],
                                 ["Cached before conditional"])
                self.assertEqual(failed["updated"], T0)
                self.assertEqual([story["title"] for story in failed["issue"]],
                                 ["Cached before conditional"])

                self.assertFalse(snapshot_at(room, T0 + 7200)["refreshing"])
                refresh_at(room, T0 + 7200)
                self.assertEqual(batches, [["bbc"], ["bbc"]])
                recovered = refresh_at(room, T0 + 7200, force=True)
                self.assertEqual(batches, [["bbc"], ["bbc"], ["bbc"]])
                self.assertEqual(recovered["health"]["bbc"], {
                    "status": "ok", "lastSuccess": T0 + 7200, "retryAt": 0, "count": 1,
                })
                self.assertEqual([story["title"] for story in recovered["issue"]],
                                 ["Manual retry success"])

    def test_conditional_failure_without_cache_is_unavailable_without_auto_retry(self):
        for code in (304, 412):
            with self.subTest(code=code):
                transport = ScriptedTransport({"bbc": [http_error(code)]})
                room, batches = self.open_room(
                    self.new_path(), transport, sources=("bbc",)
                )
                failed = refresh_at(room, T0)
                self.assertEqual(failed["health"]["bbc"], {
                    "status": "error", "lastSuccess": 0, "retryAt": 0, "count": 0,
                })
                self.assertEqual(failed["issue"], [])
                self.assertEqual(failed["updated"], 0)
                self.assertFalse(failed["refreshing"])
                refresh_at(room, T0 + 600)
                self.assertEqual(batches, [["bbc"]])
                raw = room.read()["cache"]["bbc"]
                self.assertEqual((raw["status"], raw["failures"], raw["retryAt"]),
                                 ("error", 1, 0))


if __name__ == "__main__":
    unittest.main()
