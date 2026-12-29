"""HTTP acceptance tests for the bounded editorial review workflow."""

import json
import sqlite3
import threading
import time
import unittest
from contextlib import closing
from datetime import date
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from patchcue import editorial
from patchcue.sidebar import DEFAULTS, Newsroom, create_server

PROFILE = {"provider": "openai", "model": "preview-model", "language": "en"}
MODEL_KEY = "sk-test-editorial-key"


def story(number, title, summary, reason, **private):
    return {
        "id": f"{number:024x}",
        "title": title,
        "summary": summary,
        "url": f"https://private-source.invalid/{number}",
        "source": "bbc",
        "topics": ["world"],
        "at": int(time.time()),
        "kind": "article",
        "reason": reason,
        **private,
    }


class EditorialApi(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "news.sqlite3"
        self.day = date.today().isoformat()
        self.issue = [
            story(1, "Follow item", "The follow item has public facts.", "follow",
                  followup=True, project="private-project"),
            story(2, "World item", "The world item has public facts.", "world"),
            story(3, "Explore item", "The explore item has public facts.", "explore",
                  note="private-note"),
            story(4, "Project item", "The project item has public facts.", "project",
                  project="private-project"),
            story(5, "Reading item", "The reading item has public facts.", "reading"),
            story(6, "Edition item", "The edition item has public facts.", "edition"),
        ]
        room = Newsroom(self.path)
        now = int(time.time())
        prefs = dict(DEFAULTS, sources=["bbc"], topics=["world"])
        room.write(
            prefs=prefs,
            model_preferences=PROFILE,
            cache={"bbc": {"status": "ok", "at": now, "stories": self.issue}},
            checked=self.day,
            checked_sources=["bbc"],
            updated=now,
            articles=self.issue,
            daily_editions=room._edition_update({}, self.issue, self.day, now),
        )
        self.raw_model = json.dumps({
            "stories": [
                 {"id": "a5", "score": 2, "brief": "Reading brief generated privately.",
                 "quote": "The reading item has public facts."},
                 {"id": "a6", "score": 9, "brief": "Edition brief generated privately.",
                 "quote": "The edition item has public facts."},
            ]
        })
        self.server = create_server(self.path, 0)
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        self.addCleanup(self.stop_server)
        self.root = ("127.0.0.1", self.server.server_port)

    def stop_server(self):
        self.server.shutdown()
        self.worker.join(5)
        self.server.server_close()

    def request(self, path, payload):
        body = json.dumps(payload).encode()
        connection = HTTPConnection(*self.root, timeout=5)
        try:
            connection.request(
                "POST", path, body=body,
                headers={"Origin": f"http://{self.root[0]}:{self.root[1]}",
                         "Content-Type": "application/json"},
            )
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def review_payload(self, **changes):
        payload = {
            "profile": PROFILE,
            "allowCloud": True,
            "day": self.day,
            "ids": [item["id"] for item in self.issue],
        }
        payload.update(changes)
        return payload

    def review(self, **changes):
        return self.request("/api/edition-review", self.review_payload(**changes))

    def test_requires_current_saved_issue_confirmation_and_exact_ids(self):
        with patch.dict("os.environ", {"DAWNFOLD_OPENAI_API_KEY": MODEL_KEY}), \
                patch("patchcue.model_gateway.complete", return_value=self.raw_model) as model:
            for payload in (
                self.review_payload(allowCloud=False),
                self.review_payload(ids=[self.issue[0]["id"]]),
                self.review_payload(ids=list(reversed([item["id"] for item in self.issue]))),
            ):
                status, body = self.request("/api/edition-review", payload)
                self.assertEqual(status, 400)
                self.assertIn("error", body)
            self.assertFalse(model.called)

    def test_review_uses_public_fields_validates_rows_and_returns_bounded_order(self):
        with patch.dict("os.environ", {"DAWNFOLD_OPENAI_API_KEY": MODEL_KEY}), \
                patch("patchcue.model_gateway.complete", return_value=self.raw_model) as model:
            status, body = self.review()
        self.assertEqual(status, 200)
        self.assertEqual(body["reviews"], [
            {"id": self.issue[4]["id"], "score": 2,
              "brief": "Reading brief generated privately.",
             "quote": "The reading item has public facts."},
            {"id": self.issue[5]["id"], "score": 9,
              "brief": "Edition brief generated privately.",
             "quote": "The edition item has public facts."},
        ])
        self.assertIsInstance(body["reviewId"], str)
        self.assertEqual(body["order"], [
            self.issue[0]["id"], self.issue[1]["id"], self.issue[2]["id"],
            self.issue[3]["id"], self.issue[5]["id"], self.issue[4]["id"],
        ])
        profile, key, messages = model.call_args.args
        self.assertEqual(profile, PROFILE)
        self.assertEqual(key, MODEL_KEY)
        sent = json.dumps(messages)
        for item in self.issue:
            self.assertIn(item["summary"], sent)
            self.assertNotIn(item["url"], sent)
        self.assertNotIn("private-project", sent)
        self.assertNotIn("private-note", sent)
        self.assertNotIn(MODEL_KEY, sent)

        _, sources = editorial.prepare(self.issue, {}, self.day, "en")
        self.assertEqual(body["reviews"], editorial.validate(self.raw_model, sources))
        self.assertEqual([item["id"] for item in Newsroom(self.path).snapshot()["issue"]],
                         [item["id"] for item in self.issue])
        with closing(sqlite3.connect(self.path)) as conn:
            stored = conn.execute(
                "SELECT summary FROM news_library WHERE id = ?",
                (self.issue[5]["id"],),
            ).fetchone()
        self.assertEqual(stored[0], self.issue[5]["summary"])
        self.assertNotIn(body["reviews"][1]["brief"].encode(), self.path.read_bytes())

    def test_order_requires_review_id_rejects_tampering_and_is_single_use(self):
        with patch.dict("os.environ", {"DAWNFOLD_OPENAI_API_KEY": MODEL_KEY}), \
                patch("patchcue.model_gateway.complete", return_value=self.raw_model):
            status, review = self.review()
        self.assertEqual(status, 200)
        token = review["reviewId"]

        for payload in (
            {"order": review["order"]},
            {"reviewId": token, "order": list(reversed(review["order"]))},
            {"reviewId": "not-the-token"},
        ):
            status, body = self.request("/api/edition-order", payload)
            self.assertEqual(status, 400)
            self.assertIn("error", body)

        status, snapshot = self.request("/api/edition-order", {"reviewId": token})
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in snapshot["issue"]], review["order"])
        status, body = self.request("/api/edition-order", {"reviewId": token})
        self.assertEqual(status, 400)
        self.assertIn("error", body)

    def test_review_token_is_invalid_after_snapshot_changes(self):
        with patch.dict("os.environ", {"DAWNFOLD_OPENAI_API_KEY": MODEL_KEY}), \
                patch("patchcue.model_gateway.complete", return_value=self.raw_model):
            status, first = self.review()
        self.assertEqual(status, 200)
        room = Newsroom(self.path)
        state = room.read()
        edition = state["daily_editions"][self.day]
        room.write(daily_editions={
            **state["daily_editions"],
            self.day: {**edition, "revision": edition.get("revision", 1) + 1},
        })
        status, body = self.request("/api/edition-order", {"reviewId": first["reviewId"]})
        self.assertEqual(status, 400)
        self.assertIn("error", body)

    def test_review_token_is_invalid_after_profile_changes(self):
        with patch.dict("os.environ", {"DAWNFOLD_OPENAI_API_KEY": MODEL_KEY}), \
                patch("patchcue.model_gateway.complete", return_value=self.raw_model):
            status, review = self.review()
        self.assertEqual(status, 200)
        room = Newsroom(self.path)
        changed = {**PROFILE, "model": "another-preview-model"}
        room.change_model({"operation": "save", "profile": changed, "previous": PROFILE})
        status, body = self.request("/api/edition-order", {"reviewId": review["reviewId"]})
        self.assertEqual(status, 400)
        self.assertIn("error", body)

    def test_in_flight_review_rejects_profile_change(self):
        started = threading.Event()
        release = threading.Event()

        def complete(*args, **kwargs):
            started.set()
            release.wait(5)
            return self.raw_model

        result = []
        with patch.dict("os.environ", {"DAWNFOLD_OPENAI_API_KEY": MODEL_KEY}), \
                patch("patchcue.model_gateway.complete", side_effect=complete):
            thread = threading.Thread(
                target=lambda: result.append(self.review()),
                daemon=True,
            )
            thread.start()
            self.assertTrue(started.wait(5))
            room = Newsroom(self.path)
            changed = {**PROFILE, "model": "another-preview-model"}
            room.change_model({"operation": "save", "profile": changed, "previous": PROFILE})
            release.set()
            thread.join(5)

        self.assertEqual(len(result), 1)
        status, body = result[0]
        self.assertEqual(status, 400)
        self.assertIn("error", body)

    def test_invalid_provider_output_keeps_edition_and_disables_old_proposal(self):
        with patch.dict("os.environ", {"DAWNFOLD_OPENAI_API_KEY": MODEL_KEY}), patch(
            "patchcue.model_gateway.complete", side_effect=[self.raw_model, "invalid JSON"],
        ):
            status, review = self.review()
            self.assertEqual(status, 200)
            self.assertEqual(self.review()[0], 400)
        self.assertEqual(self.request("/api/edition-order", {"reviewId": review["reviewId"]})[0], 400)
        self.assertEqual([row["id"] for row in Newsroom(self.path).snapshot()["issue"]],
                         [row["id"] for row in self.issue])

    def test_concurrent_apply_allows_only_one_commit(self):
        with patch.dict("os.environ", {"DAWNFOLD_OPENAI_API_KEY": MODEL_KEY}), \
                patch("patchcue.model_gateway.complete", return_value=self.raw_model):
            status, review = self.review()
        self.assertEqual(status, 200)
        results = []
        barrier = threading.Barrier(2)

        def apply():
            barrier.wait()
            results.append(self.request("/api/edition-order", {"reviewId": review["reviewId"]})[0])

        threads = [threading.Thread(target=apply) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        self.assertEqual(sorted(results), [200, 400])


if __name__ == "__main__":
    unittest.main()
