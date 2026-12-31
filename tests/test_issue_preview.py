"""Read-only issue preview checks with synthetic state and a fixed clock."""

import http.client
import json
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from patchcue import sidebar as sidebar_module
from patchcue.core import DAY, Invalid
from patchcue.sidebar import DEFAULTS, MAX_INPUT, Newsroom, create_server, preview_level

NOW = 1_800_000_000  # 2027-01-15T08:00:00Z
DAY_ONE = "2027-01-15"
DEFAULT = object()
OMIT = object()
TITLES = (
    "Amber", "Basalt", "Cobalt", "Dahlia", "Ember", "Fjord", "Granite",
    "Harbor", "Ivory", "Juniper", "Kestrel", "Lantern", "Marble", "Nimbus",
)


@contextmanager
def fake_clock(timestamp=NOW):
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
    clock = SimpleNamespace(time=lambda: timestamp, sleep=time.sleep, monotonic=time.monotonic)
    with (
        patch("patchcue.sidebar.time", clock),
        patch("patchcue.sidebar.date", fixed_date),
    ):
        yield


def story(number, topic, source, *, at):
    return {
        "id": f"{number:024x}",
        "title": TITLES[(number - 1) % len(TITLES)],
        "url": f"https://example.invalid/{number}",
        "summary": f"Synthetic summary {number}.",
        "at": at,
        "topics": [topic],
        "kind": "article",
        "source": source,
    }


class PreviewValidationTests(unittest.TestCase):
    def test_accepts_only_a_plain_integer_explore_field(self):
        for level in range(4):
            with self.subTest(level=level):
                self.assertEqual(preview_level({"explore": level}), level)
        invalid = (
            None, [], "explore", {}, {"topics": ["science"]},
            {"explore": None}, {"explore": True}, {"explore": False},
            {"explore": -1}, {"explore": 4}, {"explore": 1.0}, {"explore": "1"},
            {"explore": [1]}, {"explore": {"level": 1}},
            {"explore": 1, "topics": ["science"]},
            {"explore": 0, "previous": DEFAULTS},
            {"explore": 0, "world_slots": 2},
        )
        for payload in invalid:
            with self.subTest(payload=payload):
                with self.assertRaises(Invalid) as caught:
                    preview_level(payload)
                self.assertEqual(str(caught.exception),
                                 "Choose an exploration level from 0 to 3.")


class PreviewContractTests(unittest.TestCase):
    def test_preview_keeps_defaults_and_unrelated_future_preferences_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp, fake_clock():
            path = Path(tmp) / "news.sqlite3"
            room = Newsroom(path)
            original_defaults = dict(DEFAULTS)

            preview = room.preview({"explore": 3})
            self.assertEqual(preview, {"day": DAY_ONE, "issue": []})
            self.assertEqual(room.read()["prefs"], original_defaults)
            self.assertEqual(DEFAULTS, original_defaults)

            # A later world-slot preference must pass through the same snapshot
            # override untouched while only explore changes for the preview.
            future_prefs = dict(
                DEFAULTS, topics=["science"], muted=[], explore=1,
                keywords=["synthetic phrase"], world_slots=2,
            )
            item = story(1, "science", "bbc", at=NOW - 60)
            room.write(
                prefs=future_prefs,
                cache={"bbc": {"status": "ok", "at": NOW, "stories": [item]}},
                checked=DAY_ONE,
                checked_sources=sorted(future_prefs["sources"]),
            )
            full_before = room.snapshot()
            files_before = path.read_bytes()
            with patch.object(sidebar_module.selection, "plan_issue",
                              wraps=sidebar_module.selection.plan_issue) as select:
                preview = room.preview({"explore": 2})
            self.assertEqual(select.call_count, 1)
            selected_prefs = select.call_args.args[1]
            self.assertEqual(selected_prefs, {**future_prefs, "explore": 2})
            self.assertEqual(selected_prefs["world_slots"], 2)
            self.assertEqual(selected_prefs["keywords"], ["synthetic phrase"])
            self.assertEqual(preview["day"], full_before["day"])
            self.assertNotEqual(preview["issue"], [])
            self.assertEqual(room.snapshot(), full_before)
            self.assertEqual(room.read()["prefs"], future_prefs)
            self.assertEqual(path.read_bytes(), files_before)


class PreviewHttpTests(unittest.TestCase):
    def setUp(self):
        self.clock = fake_clock()
        self.clock.__enter__()
        self.addCleanup(self.clock.__exit__, None, None, None)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.collector_calls = []

        def collector(keys):
            self.collector_calls.append(list(keys))
            return {key: None for key in keys}

        self.sources = ["bbc", "dw", "quanta", "ars", "guardian-culture"]
        stories = [
            story(1, "science", "quanta", at=NOW - 60),
            story(2, "science", "bbc", at=NOW - 120),
            story(3, "science", "dw", at=NOW - 180),
            story(4, "science", "ars", at=NOW - 240),
            story(5, "science", "quanta", at=NOW - 300),
            story(6, "science", "bbc", at=NOW - 360),
            story(7, "science", "dw", at=NOW - 420),
            story(8, "science", "quanta", at=NOW - 50),
            story(10, "technology", "ars", at=NOW - 30),
            story(11, "culture", "guardian-culture", at=NOW - 40),
            story(12, "society", "bbc", at=NOW - 50),
        ]
        self.read_id = f"{8:024x}"
        cache = {key: {"status": "ok", "at": NOW, "stories": []} for key in self.sources}
        for item in stories:
            cache[item["source"]]["stories"].append(item)
        prefs = dict(
            DEFAULTS, topics=["science"], muted=["world"], explore=0,
            sources=self.sources,
        )
        self.path = self.tmp / "news.sqlite3"
        room = Newsroom(self.path, collector)
        room.write(
            prefs=prefs, cache=cache, checked=DAY_ONE,
            checked_sources=sorted(self.sources), updated=NOW,
            opened={self.read_id: NOW - DAY}, note="Synthetic preview fixture.",
        )
        self.server = create_server(self.path, 0, collector)
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        self.addCleanup(self.stop_server)
        self.root = f"http://127.0.0.1:{self.server.server_port}"

    def stop_server(self):
        self.server.shutdown()
        self.worker.join(5)
        self.server.server_close()

    def files(self):
        return {item.name: item.read_bytes() for item in self.tmp.iterdir() if item.is_file()}

    def request(self, path, data=None, *, raw=None, method="POST", origin=DEFAULT,
                content_type=DEFAULT, host=OMIT, content_length=OMIT):
        if raw is None and data is not None:
            raw = json.dumps(data).encode()
        headers = {}
        if host is not OMIT:
            headers["Host"] = host
        if origin is OMIT:
            pass
        elif origin is DEFAULT:
            if method == "POST":
                headers["Origin"] = self.root
        else:
            headers["Origin"] = origin
        if content_type is OMIT:
            pass
        elif content_type is DEFAULT:
            if method == "POST":
                headers["Content-Type"] = "application/json"
        else:
            headers["Content-Type"] = content_type
        if content_length is not OMIT:
            headers["Content-Length"] = str(content_length)
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.server.server_port, timeout=10
        )
        try:
            connection.request(method, path, body=raw, headers=headers)
            response = connection.getresponse()
            status, body = response.status, response.read()
        finally:
            connection.close()
        try:
            return status, json.loads(body)
        except ValueError:
            return status, body.decode("utf-8", "replace")

    def test_preview_is_deterministic_matches_snapshot_and_leaves_state_untouched(self):
        status, issue_before = self.request("/api/issue", method="GET")
        self.assertEqual(status, 200)
        self.assertFalse(issue_before["refreshing"])
        files_before = self.files()

        previews = {}
        for level in range(4):
            with self.subTest(level=level):
                status, first = self.request("/api/preview", {"explore": level})
                self.assertEqual(status, 200)
                self.assertEqual(set(first), {"day", "issue"})
                self.assertEqual(first["day"], DAY_ONE)
                status, second = self.request(
                    "/api/preview", {"explore": level},
                    content_type="application/json; charset=utf-8",
                )
                self.assertEqual(status, 200)
                self.assertEqual(first, second)
                previews[level] = first

        self.assertEqual(previews[0], {"day": issue_before["day"], "issue": issue_before["issue"]})
        for level in range(4):
            issue = previews[level]["issue"]
            self.assertEqual(len(issue), 6)
            self.assertNotIn(self.read_id, [item["id"] for item in issue])
            self.assertEqual(len({item["id"] for item in issue}), 6)
        self.assertEqual([item["reason"] for item in previews[0]["issue"]], ["follow"] * 6)
        exploration = {
            level: [(item["reason"], item.get("discovery")) for item in preview["issue"]
                    if item["reason"] == "explore"]
            for level, preview in previews.items()
        }
        self.assertEqual(exploration[0], [])
        self.assertEqual(exploration[1], [("explore", "adjacent")])
        self.assertEqual(exploration[2], [("explore", "adjacent"), ("explore", "outside")])
        self.assertEqual(exploration[3], [
            ("explore", "adjacent"), ("explore", "outside"), ("explore", "outside"),
        ])
        topics = [item["topic"] for item in previews[3]["issue"]
                  if item["reason"] == "explore"]
        self.assertEqual(topics, ["technology", "culture", "society"])

        status, issue_after = self.request("/api/issue", method="GET")
        self.assertEqual(status, 200)
        self.assertEqual(issue_after, issue_before)
        self.assertEqual(issue_after["prefs"]["explore"], 0)
        self.assertEqual(self.files(), files_before)
        self.assertEqual(self.collector_calls, [])

    def test_bad_preview_payloads_are_rejected_without_state_changes(self):
        status, issue_before = self.request("/api/issue", method="GET")
        self.assertEqual(status, 200)
        files_before = self.files()
        error = {"error": "Choose an exploration level from 0 to 3."}
        invalid = (
            {}, {"explore": -1}, {"explore": 4}, {"explore": True}, {"explore": False},
            {"explore": "1"}, {"explore": 1.0}, {"explore": None}, {"explore": [1]},
            {"topics": ["science"]}, {"explore": 1, "topics": ["science"]},
            {"explore": 0, "previous": issue_before["prefs"]},
        )
        for payload in invalid:
            with self.subTest(payload=payload):
                self.assertEqual(self.request("/api/preview", payload), (400, error))
        for raw, expected in (
            (b"{", {"error": "Invalid data."}),
            (b"[]", {"error": "Invalid request."}),
            (b"null", {"error": "Invalid request."}),
            (b"", {"error": "Request is empty or exceeds 2 MiB."}),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(self.request("/api/preview", raw=raw), (400, expected))
        self.assertEqual(
            self.request("/api/preview", content_length=MAX_INPUT + 1),
            (400, {"error": "Request is empty or exceeds 2 MiB."}),
        )

        status, issue_after = self.request("/api/issue", method="GET")
        self.assertEqual(status, 200)
        self.assertEqual(issue_after, issue_before)
        self.assertEqual(self.files(), files_before)
        self.assertEqual(self.collector_calls, [])

    def test_preview_requires_local_host_origin_json_and_post(self):
        status, issue_before = self.request("/api/issue", method="GET")
        self.assertEqual(status, 200)
        files_before = self.files()
        denied = {"error": "Requests must come from the Dawnfold reading page."}
        cases = (
            {"origin": "https://example.invalid"},
            {"origin": "null"},
            {"origin": OMIT},
            {"content_type": "text/plain"},
            {"content_type": "application/x-www-form-urlencoded"},
            {"content_type": OMIT},
            {"host": "localhost:" + str(self.server.server_port)},
            {"host": "127.0.0.1:" + str(self.server.server_port + 1)},
            {"host": "example.invalid"},
        )
        for options in cases:
            with self.subTest(options=options):
                # Rejected headers return before the body is read; an empty
                # body avoids a TCP reset on Windows when the socket closes.
                self.assertEqual(
                    self.request("/api/preview", raw=b"", **options), (403, denied)
                )
        self.assertEqual(
            self.request("/api/preview", method="GET"),
            (404, {"error": "Page not found."}),
        )
        self.assertEqual(
            self.request("/api/preview/", raw=b""),
            (404, {"error": "Page not found."}),
        )

        status, issue_after = self.request("/api/issue", method="GET")
        self.assertEqual(status, 200)
        self.assertEqual(issue_after, issue_before)
        self.assertEqual(self.files(), files_before)
        self.assertEqual(self.collector_calls, [])
