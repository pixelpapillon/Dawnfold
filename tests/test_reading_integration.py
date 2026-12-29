"""Synthetic sidebar integration checks for local reading state."""

import json
import tempfile
import threading
import time
import unittest
from datetime import date
from pathlib import Path
from urllib.request import Request, urlopen

from patchcue.sidebar import DEFAULTS, Newsroom, create_server


def story(number, *, title=None, topics=("science",)):
    return {
        "id": f"{number:024x}",
        "title": title or f"Synthetic story {number}",
        "summary": "Synthetic summary.",
        "url": f"https://example.org/synthetic/{number}",
        "source": "bbc",
        "topics": list(topics),
        "at": int(time.time()) + number,
        "kind": "article",
    }


class ReadingIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "news.sqlite3"
        self.item = story(1)
        self.feeds = {}
        room = Newsroom(self.path)
        today = date.today().isoformat()
        now = int(time.time())
        prefs = dict(DEFAULTS, topics=["science"], sources=["bbc"])
        room.write(
            prefs=prefs,
            cache={"bbc": {"status": "ok", "at": now,
                            "stories": [self.item]}},
            checked=today, checked_sources=["bbc"], updated=now,
            articles=[self.item],
            daily_editions=room._edition_update({}, [self.item], today, now),
        )
        self.server = create_server(
            self.path, 0, lambda keys: {key: self.feeds.get(key, []) for key in keys}
        )
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        self.root = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.worker.join(5)
        self.server.server_close()
        self.tmp.cleanup()

    def call(self, path, payload=None):
        data = None if payload is None else json.dumps(payload).encode()
        headers = {"Origin": self.root, "Content-Type": "application/json"}
        request = Request(self.root + path, data=data, headers=headers,
                          method="POST" if data is not None else "GET")
        with urlopen(request, timeout=5) as response:
            return json.load(response)

    def test_api_actions_history_and_bounded_snapshot(self):
        issue = self.call("/api/issue")
        self.assertEqual([item["id"] for item in issue["issue"]], [self.item["id"]])
        self.assertEqual(issue["editions"][0]["count"], 1)

        tracked = self.call("/api/action", {"action": "track", "id": self.item["id"]})
        self.assertEqual(tracked["tracking"][0]["id"], self.item["id"])
        read = self.call("/api/action", {"action": "read", "id": self.item["id"]})
        self.assertEqual(read["opened"], [self.item["id"]])

        day = date.today().isoformat()
        history = self.call(f"/api/history?day={day}")
        self.assertEqual(history["day"], day)
        self.assertEqual([row["id"] for row in history["stories"]], [self.item["id"]])
        self.assertNotIn("project", history["stories"][0])
        portable = self.call(f"/api/edition?day={day}")
        self.assertEqual((portable["schema"], portable["day"]), (1, day))
        self.assertEqual(portable["stories"][0]["source"], "BBC News")
        self.assertEqual(set(portable["stories"][0]), {
            "id", "title", "summary", "url", "source", "at", "kind",
        })

        skipped = self.call("/api/action", {"action": "hide", "id": self.item["id"]})
        self.assertEqual(skipped["issue"], [])
        self.assertEqual(skipped["skipped"][0]["id"], self.item["id"])
        restored = self.call("/api/action", {"action": "undo", "id": self.item["id"]})
        self.assertEqual([row["id"] for row in restored["issue"]], [self.item["id"]])

    def test_preferences_revision_does_not_restore_disabled_source(self):
        prefs = dict(DEFAULTS, topics=["science"], sources=["dw"])
        revised = self.call("/api/preferences", prefs)
        self.assertEqual(revised["prefs"]["sources"], ["dw"])
        self.assertEqual(revised["issue"], [])
        self.assertEqual(revised["editions"][0]["count"], 0)

    def test_skip_undo_keeps_multi_story_snapshot_and_survives_reload(self):
        second = story(2, title="Ocean currents reveal a new pattern")
        self.feeds["bbc"] = [self.item, second]
        refreshed = self.call("/api/refresh", {"force": True})
        ids = [row["id"] for row in refreshed["issue"]]
        self.assertEqual(set(ids), {self.item["id"], second["id"]})

        hidden = self.call("/api/action", {"action": "hide", "id": self.item["id"]})
        self.assertEqual([row["id"] for row in hidden["issue"]], [second["id"]])
        hidden_again = self.call("/api/action", {"action": "hide", "id": second["id"]})
        self.assertEqual(hidden_again["issue"], [])
        restored = self.call("/api/action", {"action": "undo", "id": self.item["id"]})
        self.assertEqual([row["id"] for row in restored["issue"]], [self.item["id"]])

        reloaded = Newsroom(self.path)
        self.assertEqual([row["id"] for row in reloaded.snapshot()["issue"]], [self.item["id"]])
        self.assertEqual(
            {row["id"] for row in reloaded.history(date.today().isoformat())["stories"]},
            {self.item["id"], second["id"]},
        )

    def test_automatic_refresh_keeps_day_and_force_revises(self):
        today = date.today().isoformat()
        original_published = self.call(f"/api/history?day={today}").get("publishedAt")
        replacement = story(3, title="Synthetic replacement")
        self.feeds["bbc"] = [replacement]

        automatic = self.call("/api/refresh", {})
        self.assertEqual([row["id"] for row in automatic["issue"]], [self.item["id"]])
        self.assertEqual(
            self.call(f"/api/history?day={today}")["publishedAt"], original_published
        )

        revised = self.call("/api/refresh", {"force": True})
        self.assertEqual([row["id"] for row in revised["issue"]], [replacement["id"]])
        self.assertEqual(revised["editions"][0]["day"], today)

    def test_history_is_date_keyed_and_readable_after_reload(self):
        yesterday = (date.today().fromordinal(date.today().toordinal() - 1)).isoformat()
        room = Newsroom(self.path)
        room.write(daily_editions=room._edition_update(
            room.read(), [self.item], yesterday, int(time.time()) - 86400,
        ))
        self.assertEqual(room.history(yesterday)["day"], yesterday)
        self.assertEqual(
            [row["id"] for row in Newsroom(self.path).history(yesterday)["stories"]],
            [self.item["id"]],
        )

    def test_partial_refresh_respects_reserved_slots_and_deduplicates(self):
        published = [
            dict(story(1, title="Ice roads reopen in the north"), reason="world"),
            dict(story(2, title="Island parliament selects a new speaker"), reason="world"),
            dict(story(3, title="Measuring whale calls in shallow ports"), reason="explore"),
        ]
        proposed = [
            dict(story(4, title="Voters approve the regional transit plan"), reason="world"),
            dict(story(5, title="Shallow ports record whale calls"), reason="explore"),
            dict(story(6, title="Ice roads reopen in the north"), reason="edition"),
            dict(story(7, title="Long-range optical clocks enter service"), reason="edition"),
        ]
        self.assertEqual(Newsroom._fill_edition(published, proposed, 1), [
            *published, proposed[-1],
        ])


if __name__ == "__main__":
    unittest.main()
