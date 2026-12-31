"""Exercise publishing and evidence review across the loopback HTTP boundary."""

import json
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from patchcue.model_settings import DEFAULT as OFF
from patchcue.sidebar import DEFAULTS, Newsroom, create_server

PROFILE = {"provider": "openai", "model": "fixture-reader", "language": "en"}
TEST_KEY = "fixture-credential-for-http-tests"
PRIVATE_NOTE = "fixture-private-note"
BEFORE = "The North Quay bridge is closed. Councillors expect an inspection next month."
AFTER = "The North Quay bridge has reopened. Inspectors completed the safety review on Friday."
LATER = "The North Quay bridge now closes overnight for resurfacing."


def article(number, title, summary, at, topic="world"):
    return {
        "id": f"{number:024x}",
        "title": title,
        "summary": summary,
        "summaryTruncated": False,
        "at": at,
        "url": f"https://example.invalid/reports/{number}",
        "source": "bbc",
        "topics": [topic],
        "kind": "article",
    }


class VNextHttpTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "test-news.sqlite3"
        self.room = Newsroom(self.db)
        self.now = int(time.time()) - 60
        self.today = date.today().isoformat()
        yesterday = date.today() - timedelta(days=1)
        self.yesterday = yesterday.isoformat()
        self.before_at = int(datetime(yesterday.year, yesterday.month, yesterday.day, 12).timestamp())
        self.before = article(1, "North Quay bridge closed", BEFORE, self.before_at)
        self.after = {
            **self.before,
            "title": "North Quay bridge reopens",
            "summary": AFTER,
            # RSS commonly retains the original publication time on update.
        }
        self.article_request = {"id": self.after["id"], "day": self.today}
        self.server = None

    def start(self, *, stories, previous=(), profile=OFF, prefs=None, publish=True, adapters=None):
        if previous:
            self.room.write(articles=previous, observed_at=self.before_at)
        editions = {}
        if previous:
            editions = Newsroom._edition_update({}, previous, self.yesterday, self.before_at)
        if publish:
            editions = Newsroom._edition_update(
                {"daily_editions": editions}, stories, self.today, self.now,
            )
        self.room.write(
            prefs={**DEFAULTS, "sources": ["bbc"], **(prefs or {})},
            model_preferences=profile,
            note=PRIVATE_NOTE,
            cache={"bbc": {"status": "ok", "at": self.now, "stories": stories}},
            checked=self.today,
            checked_sources=["bbc"],
            updated=self.now,
            articles=stories,
            observed_at=self.now,
            daily_editions=editions,
        )
        env = patch.dict("os.environ", {"DAWNFOLD_OPENAI_API_KEY": TEST_KEY})
        env.start()
        self.addCleanup(env.stop)
        adapters = {} if adapters is None else adapters
        self.room.adapters = adapters
        self.server = create_server(self.db, 0, collector=lambda keys: {}, adapters=adapters)
        worker = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True,
        )
        worker.start()

        def close():
            self.server.shutdown()
            worker.join(5)
            self.server.server_close()

        self.addCleanup(close)

    def request(self, path, payload=None):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=8)
        try:
            if payload is None:
                connection.request("GET", path)
            else:
                connection.request("POST", path, json.dumps(payload), headers={
                    "Origin": f"http://127.0.0.1:{self.server.server_port}",
                    "Content-Type": "application/json",
                })
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def ok(self, path, payload=None):
        status, body = self.request(path, payload)
        self.assertEqual(status, 200, body)
        return body

    def start_comparison(self, profile=OFF):
        self.start(stories=[self.after], previous=[self.before], profile=profile)

    def preview(self):
        return self.ok("/api/evidence-preview", self.article_request)

    def test_published_comparison_uses_same_url_versions_and_works_without_model(self):
        self.start_comparison()
        current_export = self.ok("/api/edition")
        historical = self.ok(f"/api/edition?day={self.yesterday}")
        self.assertEqual(current_export["stories"][0]["summary"], AFTER)
        self.assertEqual(historical["stories"][0]["summary"], BEFORE)
        result = self.ok("/api/story-evidence", self.article_request)
        self.assertEqual(result["status"], "updated")
        self.assertEqual(result["before"]["summary"], BEFORE)
        self.assertEqual(result["after"]["summary"], AFTER)
        self.assertFalse(result["modelAvailable"])
        self.assertNotEqual(self.request("/api/evidence-preview", self.article_request)[0], 200)
        # An observation can advance beyond the printed issue without rewriting it.
        unprinted = {**self.after, "summary": LATER}
        self.room.write(articles=[unprinted], observed_at=self.now + 1)
        other_feed = {**self.after, "source": "dw", "summary": "The bridge is closed for a parade."}
        self.room.write(articles=[other_feed], observed_at=self.now + 2)

        updated = self.ok("/api/story-evidence", self.article_request)
        self.assertEqual(updated["before"]["summary"], AFTER)
        self.assertEqual(updated["after"]["summary"], LATER)
        yesterday = self.ok("/api/story-evidence", {**self.article_request, "day": self.yesterday})
        self.assertEqual(yesterday["after"]["summary"], BEFORE)
        self.assertEqual(self.ok("/api/edition"), current_export)
        self.assertEqual(self.ok(f"/api/edition?day={self.yesterday}"), historical)
        self.assertEqual(set(current_export), {"schema", "day", "stories"})
        self.assertEqual(set(current_export["stories"][0]), {
            "id", "title", "summary", "source", "url", "at", "kind",
        })
        self.assertNotIn(PRIVATE_NOTE, json.dumps(result))

    def test_no_earlier_material_is_explicit_and_keeps_publisher_summary(self):
        self.start(stories=[self.after])
        result = self.ok("/api/story-evidence", self.article_request)
        self.assertEqual(result["status"], "insufficient")
        self.assertIsNone(result["before"])
        self.assertEqual(result["after"]["summary"], AFTER)
        self.assertFalse(result["modelAvailable"])

    def test_reprinted_url_from_a_different_feed_is_not_a_publisher_revision(self):
        other_feed = {**self.before, "source": "dw"}
        self.start(stories=[self.after], previous=[other_feed], profile=PROFILE)
        comparison = self.ok("/api/story-evidence", self.article_request)
        self.assertEqual(comparison["status"], "insufficient")
        self.assertIsNone(comparison["before"])
        self.assertFalse(comparison["modelAvailable"])
        with patch("patchcue.model_gateway.send") as send:
            self.assertNotEqual(self.request("/api/evidence-preview", self.article_request)[0], 200)
            send.assert_not_called()

    def test_unchanged_source_blocks_cannot_be_the_only_model_evidence(self):
        self.before = {**self.before, "summary": BEFORE + " The bridge is on a river."}
        self.after = {**self.after, "summary": AFTER + " The bridge is on a river."}
        self.start_comparison(PROFILE)
        preview = self.preview()
        reply = json.dumps({"before": ["b3"], "after": ["a3"], "hint": "updated"})
        with patch("patchcue.model_gateway.send", return_value=reply):
            status, result = self.request("/api/evidence-run", {"previewId": preview["previewId"]})
        self.assertEqual(status, 400)
        self.assertIn("changed wording", result["error"])
        self.assertEqual(self.ok("/api/story-evidence", self.article_request)["status"], "updated")

    def test_replacement_requires_changed_earlier_and_current_citations(self):
        unchanged = " The bridge is on a river."
        self.before = {**self.before, "summary": BEFORE + unchanged}
        self.after = {**self.after, "summary": AFTER + unchanged}
        self.start_comparison(PROFILE)
        preview = self.preview()
        self.assertEqual(preview["reports"]["before"]["url"], self.before["url"])
        self.assertEqual(preview["reports"]["after"]["url"], self.after["url"])
        reply = json.dumps({"before": ["b3"], "after": ["a1"], "hint": "updated"})
        with patch("patchcue.model_gateway.send", return_value=reply):
            status, result = self.request("/api/evidence-run", {"previewId": preview["previewId"]})
        self.assertEqual(status, 400)
        self.assertIn("changed wording", result["error"])

    def test_a_genuine_addition_can_use_a_single_current_citation(self):
        self.after = {**self.after, "summary": BEFORE + " Ferries now stop at the bridge."}
        self.start_comparison(PROFILE)
        preview = self.preview()
        reply = json.dumps({"before": [], "after": ["a3"], "hint": "new_detail"})
        with patch("patchcue.model_gateway.send", return_value=reply):
            result = self.ok("/api/evidence-run", {"previewId": preview["previewId"]})
        self.assertEqual(result["before"], [])
        self.assertEqual(result["after"], [{"id": "a3", "text": "Ferries now stop at the bridge."}])

    def test_truncated_source_uses_local_excerpt_without_model_preview(self):
        truncated = {**self.after, "summaryTruncated": True}
        self.start(stories=[truncated], previous=[self.before], profile=PROFILE)

        with patch("patchcue.model_gateway.send") as send:
            comparison = self.ok("/api/story-evidence", self.article_request)
            self.assertEqual(comparison["status"], "insufficient")
            self.assertEqual(comparison["after"]["summary"], AFTER)
            self.assertFalse(comparison["modelAvailable"])
            self.assertNotEqual(self.request("/api/evidence-preview", self.article_request)[0], 200)
            send.assert_not_called()

    def test_strict_scope_then_allow_general_fill_through_preferences(self):
        self.start(publish=False, prefs={"topics": ["technology"], "explore": 0}, stories=[
            self.after,
            article(2, "Coastal Parliament adopts new maritime treaty", "The vote was unanimous.", self.now),
            article(3, "FTS5 search extension gains tokenizer", "The new tokenizer landed.", self.now, "technology"),
            article(4, "Silent films return to the Harlow cinema", "There are three screenings.", self.now, "culture"),
            article(5, "Mars orbiter maps polar summer clouds", "The survey covered four orbits.", self.now, "science"),
            article(6, "Regional soybean yield rises this autumn", "A new survey was released.", self.now, "economy"),
        ])

        strict = self.ok("/api/issue")
        self.assertEqual(len(strict["issue"]), 3)
        self.assertEqual(strict["editionInfo"]["missing"], 3)
        self.assertEqual(strict["editionInfo"]["reason"], "scope")
        self.assertEqual(strict["editionInfo"]["world"], 2)
        self.assertEqual(strict["editionInfo"]["explore"], 0)

        filled = self.ok("/api/preferences", {**strict["prefs"], "generalFill": True})
        self.assertTrue(filled["prefs"]["generalFill"])
        self.assertEqual(len(filled["issue"]), 6)
        self.assertEqual(filled["editionInfo"]["missing"], 0)
        self.assertIsNone(filled["editionInfo"]["reason"])
        self.assertEqual(filled["editionInfo"]["world"], 2)
        self.assertEqual(filled["editionInfo"]["explore"], 0)
        self.assertGreater(filled["editionInfo"]["revision"], strict["editionInfo"]["revision"])
        self.assertEqual(self.ok("/api/issue")["issue"], filled["issue"])

    def test_off_missing_reports_supply_when_general_fill_would_not_help(self):
        self.start(publish=False, prefs={"topics": ["technology"], "explore": 0}, stories=[
            self.after,
            article(2, "FTS5 search extension gains tokenizer", "The new tokenizer landed.", self.now, "technology"),
        ])
        issue = self.ok("/api/issue")
        self.assertEqual(issue["editionInfo"]["missing"], 4)
        self.assertEqual(issue["editionInfo"]["reason"], "supply")

    def test_project_interest_requires_grant_and_cannot_resurface_from_backup(self):
        seen = []
        directory = self.db.parent / "fixture-project"
        directory.mkdir()
        article_with_match = article(
            3, "FTS5 search extension gains tokenizer", "The new tokenizer landed.",
            self.now, "technology",
        )

        def assistant(root, now):
            seen.append(root)
            return [("Test FTS5 search behavior in the fixture.", now - 60)]

        self.start(stories=[self.after, article_with_match], adapters={"opencode": assistant})
        self.room.sync_activity()
        self.assertEqual(seen, [])
        connection = self.ok("/api/connections", {
            "operation": "add", "host": "opencode", "directory": str(directory),
            "label": "fixture-private-project",
        })["connections"][0]
        self.room.sync_activity()
        self.assertIn(str(directory.resolve()), seen)
        self.ok("/api/connections", {"operation": "personalize", "enabled": True})
        result = self.ok("/api/connections", {
            "operation": "interest", "project": connection["project"],
            "term": "FTS5", "choice": "pin",
        })
        self.assertEqual(result["connections"][0]["id"], connection["id"])
        self.assertNotIn(connection["root"], json.dumps(self.ok("/api/edition")))
        self.assertNotIn(connection["label"], json.dumps(self.ok("/api/edition")))
        backup_name = self.ok("/api/backups", {})["name"]
        self.ok("/api/connections", {"operation": "remove", "id": connection["id"]})

        restored = self.ok("/api/restore", {"name": backup_name})
        self.assertFalse(restored["activityPersonalize"])
        previous_calls = len(seen)
        self.room.sync_activity()
        self.assertEqual(len(seen), previous_calls)
        status, _ = self.request("/api/connections", {
            "operation": "interest", "project": connection["project"],
            "term": "FTS5", "choice": "pin",
        })
        self.assertEqual(status, 400)

    def test_damaged_grant_file_suspends_grant_and_keeps_today_available(self):
        self.start(stories=[self.after], previous=[self.before],
                   adapters={"opencode": lambda root, now: []})
        snapshot = self.ok("/api/connections", {
            "operation": "add", "host": "opencode", "directory": str(self.db.parent),
        })
        ident = snapshot["connections"][0]["id"]
        self.assertNotIn(ident, snapshot["pendingConnections"])
        self.room.grant_path.write_text("{corrupt", encoding="utf-8")

        snapshot = self.ok("/api/issue")
        self.assertIn(ident, snapshot["pendingConnections"])
        self.assertEqual(snapshot["issue"][0]["summary"], AFTER)
        self.assertEqual(self.ok("/api/story-evidence", self.article_request)["status"], "updated")

    def test_model_preview_never_sends_and_cancel_blocks_dispatch(self):
        self.start_comparison(PROFILE)
        with patch("patchcue.model_gateway.send") as send:
            preview = self.preview()
            self.assertEqual(preview["provider"], PROFILE["provider"])
            self.assertEqual(preview["model"], PROFILE["model"])
            self.assertEqual(self.excerpt_text(preview, "b"), BEFORE)
            self.assertEqual(self.excerpt_text(preview, "a"), AFTER)
            self.assertNotIn(PRIVATE_NOTE, json.dumps(preview))
            self.assertNotIn(TEST_KEY, json.dumps(preview))
            payload = {"previewId": preview["previewId"]}
            self.ok("/api/evidence-cancel", payload)
            self.assertNotEqual(self.request("/api/evidence-run", payload)[0], 200)
            send.assert_not_called()

    @staticmethod
    def excerpt_text(preview, prefix):
        return " ".join(row["excerpt"] for row in preview["excerpts"] if row["id"].startswith(prefix))

    @staticmethod
    def model_reply(preview):
        ids = [excerpt["id"] for excerpt in preview["excerpts"]]
        return json.dumps({
            "before": [ident for ident in ids if ident.startswith("b")],
            "after": [ident for ident in ids if ident.startswith("a")],
            "hint": "updated",
        })

    def test_explicit_send_uses_frozen_evidence_once_and_leaves_edition_untouched(self):
        self.start_comparison(PROFILE)
        edition = self.ok("/api/edition")
        preview = self.preview()
        payload = {"previewId": preview["previewId"]}
        with patch("patchcue.model_gateway.send", return_value=self.model_reply(preview)) as send:
            result = self.ok("/api/evidence-run", payload)
            send.assert_called_once()
            self.assertNotEqual(self.request("/api/evidence-run", payload)[0], 200)
            send.assert_called_once()
        transport, credential = send.call_args.args
        self.assertEqual(credential, TEST_KEY)
        wire = transport.data.decode("utf-8")
        messages = json.loads(wire)["messages"]
        transmitted = json.loads(next(message["content"] for message in messages if message["role"] == "user"))
        self.assertEqual([
            {"id": span["id"], "title": transmitted[side]["title"], "excerpt": span["text"]}
            for side in ("before", "after")
            for span in transmitted[side]["spans"]
        ], preview["excerpts"])
        self.assertNotIn(PRIVATE_NOTE, wire)
        self.assertNotIn(TEST_KEY, wire)
        self.assertEqual(" ".join(row["text"] for row in result["before"]), BEFORE)
        self.assertEqual(" ".join(row["text"] for row in result["after"]), AFTER)
        self.assertEqual(self.ok("/api/edition"), edition)

    def test_changed_published_version_requires_a_new_preview_before_sending(self):
        self.start_comparison(PROFILE)
        payload = {"previewId": self.preview()["previewId"]}
        revised = {**self.after, "summary": LATER}
        editions = Newsroom._edition_update(self.room.read(), [revised], self.today, self.now + 1)
        self.room.write(articles=[revised], observed_at=self.now + 1, daily_editions=editions)
        with patch("patchcue.model_gateway.send") as send:
            status, body = self.request("/api/evidence-run", payload)
            self.assertNotEqual(status, 200, body)
            send.assert_not_called()
        result = self.ok("/api/story-evidence", self.article_request)
        self.assertEqual(result["after"]["summary"], LATER)
        self.assertEqual(self.ok("/api/edition")["stories"][0]["summary"], LATER)

    def test_inflight_result_is_discarded_after_cancel_or_model_aba(self):
        self.start_comparison(PROFILE)
        initial = self.ok("/api/edition")

        def cancelled(payload):
            self.ok("/api/evidence-cancel", payload)

        def changed_away_and_back(_payload):
            self.ok("/api/model", {"operation": "save", "profile": OFF, "previous": PROFILE})
            self.ok("/api/model", {"operation": "save", "profile": PROFILE, "previous": OFF})

        for invalidate in (cancelled, changed_away_and_back):
            with self.subTest(action=invalidate.__name__):
                started = threading.Event()
                release = threading.Event()
                preview = self.preview()
                payload = {"previewId": preview["previewId"]}
                # An otherwise valid output tests the final acceptance guard.
                response = self.model_reply(preview)

                def send(*_args, **_kwargs):
                    started.set()
                    if not release.wait(5):
                        raise AssertionError("Timed out waiting to complete the mocked request.")
                    return response

                with patch("patchcue.model_gateway.send", side_effect=send) as transport:
                    with ThreadPoolExecutor(max_workers=1) as executor:
                        pending = executor.submit(self.request, "/api/evidence-run", payload)
                        try:
                            self.assertTrue(started.wait(5))
                            invalidate(payload)
                        finally:
                            release.set()
                        status, body = pending.result(timeout=5)
                    self.assertNotEqual(status, 200, body)
                    self.assertNotEqual(self.request("/api/evidence-run", payload)[0], 200)
                    transport.assert_called_once()
                self.assertEqual(self.ok("/api/edition"), initial)


if __name__ == "__main__":
    unittest.main()
