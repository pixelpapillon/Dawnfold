import json
import re
import tempfile
import threading
import time
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from patchcue import activity, connectors
from patchcue.core import DAY
from patchcue.news import select_issue
from patchcue.sidebar import DEFAULTS, Newsroom, create_server


class Activity(unittest.TestCase):
    def test_replays_and_cross_host_activity_do_not_count_as_independent_days(self):
        now = 1_798_460_000
        with tempfile.TemporaryDirectory() as tmp:
            codex = activity.new_connection("codex", tmp)
            opencode = activity.new_connection("opencode", tmp)
            prompt = "I want to read science news about telescopes."
            daily = activity.observe([(prompt, now)] * 10, now)
            worked = activity.profile([codex, opencode], {codex["id"]: daily, opencode["id"]: daily}, {}, now)
            self.assertEqual(len(worked["projects"]), 1)
            self.assertEqual(worked["recurring"], [])
            previous = activity.observe([(prompt, now - 9 * DAY), (prompt, now - 5 * DAY)], now)
            result = activity.merge(daily, previous, now)
            worked = activity.profile([codex], {codex["id"]: result}, {}, now)
            self.assertEqual(worked["recurring"], ["science"])
            self.assertNotIn(prompt, json.dumps(result))

    def test_completion_requires_review_and_later_activity_is_visible(self):
        now = 1_798_460_000
        with tempfile.TemporaryDirectory() as tmp:
            connection = activity.new_connection("codex", tmp)
            ident = connection["project"]
            irrelevant = activity.observe([("Which projects have completed?", now - 200)], now)
            self.assertEqual(irrelevant["completion"], 0)
            signals = activity.observe([("这个项目已经完成。", now - 30),
                                        ("Now back to public transit research", now - 5)], now)
            summaries = {connection["id"]: signals}
            review = activity.profile([connection], summaries, {}, now)
            self.assertEqual(review["projects"][0]["status"], "review")
            self.assertEqual(review["recent"], {})
            done = activity.profile([connection], summaries, {ident: {"status":"completed", "at":now - 20}}, now)
            self.assertTrue(done["projects"][0]["newActivity"])
            open_project = activity.profile([connection], summaries, {ident: {"status":"open", "at":now}}, now)
            self.assertEqual(open_project["projects"][0]["status"], "recent")
            self.assertIn("society", open_project["recent"])

    def test_expired_completion_cue_does_not_mask_recent_activity_from_another_host(self):
        now = 1_798_460_000
        with tempfile.TemporaryDirectory() as tmp:
            old = activity.new_connection("codex", tmp)
            new = activity.new_connection("opencode", tmp)
            completed_at = now - (activity.KEEP_DAYS + 1) * DAY
            stored = {old["id"]: activity.observe([("This project is complete.", completed_at)], completed_at),
                      new["id"]: activity.observe([("I read about public transit.", now - 5)], now)}
            summary = activity.profile([old, new], stored, {}, now)
            self.assertEqual(summary["projects"][0]["status"], "recent")
            self.assertEqual(summary["projects"][0]["completionAt"], 0)

    def test_folder_check_fails_closed_when_resolution_fails(self):
        candidate = str(Path(tempfile.gettempdir()) / "candidate")
        with patch.object(Path, "resolve", side_effect=OSError("access denied")):
            self.assertFalse(activity.same_folder(candidate, candidate))

    def test_conversation_topics_preserve_following_and_discovery(self):
        now = 1_798_460_000
        titles = ["Coastal restoration", "Telescope imaging", "Processor supply", "Museum collection", "Regional elections"]
        stories = [dict(id=str(i), title=titles[i - 1], topics=[topic], source="bbc", summary="",
                        at=now-i, url=f"https://example.com/{i}")
                   for i, topic in enumerate(["climate", "science", "technology", "culture", "world"], 1)]
        prefs = dict(DEFAULTS, topics=["climate"], explore=2)
        context = {"recent":{"technology":"Atlas"}, "recurring": ["science"]}
        edition = select_issue(stories, prefs, set(), now, context=context)
        reasons = [story["reason"] for story in edition]
        self.assertEqual(reasons.count("explore"), 2)
        self.assertEqual(reasons.count("follow"), 1)
        self.assertEqual(reasons.count("project"), 1)
        self.assertEqual(reasons.count("recurring"), 1)
        off = select_issue(stories, dict(prefs, explore=0, muted=["technology"]), set(), now, context=context)
        self.assertEqual({story["topic"] for story in off}, {"climate", "science"})

    def test_failed_host_keeps_previous_signals_and_cannot_block_other_host(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fail = False

            def codex(directory, now):
                if fail:
                    raise OSError("offline")
                return [("I read about public transit.", now)]

            def opencode(directory, now):
                return [("I follow health and culture.", now)]

            room = Newsroom(root / "test.sqlite3", adapters={"codex":codex, "opencode":opencode})
            room.change_connections({"operation":"add", "host":"codex", "directory":str(root)})
            codex_id = room.snapshot()["connections"][0]["id"]
            room.sync_activity()
            fail = True
            room.change_connections({"operation":"add", "host":"opencode", "directory":str(root)})
            room.sync_activity()
            state = room.snapshot()
            self.assertEqual(state["connectionHealth"][codex_id]["status"], "unavailable")
            self.assertEqual(set(state["activity"]["recent"]), {"society", "science", "culture"})
            self.assertNotIn("I read about public transit", json.dumps(room.read()))
            room.change_connections({"operation":"remove", "id":codex_id})
            self.assertNotIn("society", room.snapshot()["activity"]["recent"])

    def test_empty_sync_is_distinct_from_failure_and_preserves_prior_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            turns = [("I read about public transit.", int(time.time()))]
            room = Newsroom(Path(tmp) / "news.sqlite3", adapters={"codex": lambda *_: turns})
            room.change_connections({"operation": "add", "host": "codex", "directory": tmp})
            room.sync_activity()
            key = room.snapshot()["connections"][0]["id"]
            self.assertEqual(room.snapshot()["connectionHealth"][key]["status"], "ready")
            turns.clear()
            room.sync_activity()
            view = room.snapshot()
            self.assertEqual(view["connectionHealth"][key]["status"], "empty")
            self.assertIn("society", view["activity"]["recent"])

    def test_claude_reads_only_human_turns_in_approved_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = str((base / "working").resolve())
            home = base / "projects"
            folder = home / re.sub(r"[^a-zA-Z0-9-]", "-", root)
            folder.mkdir(parents=True)
            now = int(time.time())
            at = datetime.fromtimestamp(now, UTC).isoformat()
            row = {"type":"user", "cwd":root, "timestamp":at,
                   "message":{"role":"user", "content":[{"type":"text", "text":"urban policy"}]}}
            rows = [row, dict(row, isSidechain=True), dict(row, cwd=str(base)),
                    dict(row, message={"role":"user", "content":[{"type":"tool_result", "content":"noise"}]}),
                    dict(row, type="assistant"), dict(row, isMeta=True)]
            (folder / "session.jsonl").write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
            with patch.object(connectors, "_claude_homes", return_value=[home]):
                self.assertEqual(list(connectors.claude_messages(root, now)), [("urban policy", now)])

    def test_service_rechecks_connected_folders_without_new_browser_requests(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            database = root / "test.sqlite3"
            room = Newsroom(database)
            room.change_connections({"operation":"add", "host":"opencode", "directory":str(root)})
            polled = threading.Event()
            new_activity = threading.Event()

            def local_messages(directory, now):
                polled.set()
                if new_activity.is_set():
                    yield "I want more astronomy news.", now

            with patch("patchcue.sidebar.ACTIVITY_INTERVAL", 0.05):
                with create_server(database, 0, adapters={"opencode":local_messages}):
                    self.assertTrue(polled.wait(2))
                    self.assertEqual(room.snapshot()["activity"]["recent"], {})
                    new_activity.set()
                    deadline = time.monotonic() + 2
                    while not room.snapshot()["activity"]["recent"] and time.monotonic() < deadline:
                        threading.Event().wait(0.04)
                    self.assertIn("science", room.snapshot()["activity"]["recent"])
