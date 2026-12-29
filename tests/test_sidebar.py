import json
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from contextlib import closing
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from patchcue.core import Invalid
from patchcue.news import ARCHIVED_SOURCES, DEFAULT_FEEDS, group_stories, import_text, parse_feed, select_issue
from patchcue.sidebar import DEFAULTS, NEWS_DB_ID, Newsroom, create_server, preferences


def story(n, topic, source="bbc", at=None):
    return {
        "id": f"{n:024x}", "title": f"新闻条目 {n}", "url": f"https://example.com/{n}",
        "summary": "来源摘要", "at": at or int(time.time()) - n, "topics": [topic],
        "kind": "article", "source": source,
    }


class Editions(unittest.TestCase):
    def test_parses_and_normalizes_rss_and_atom(self):
        rss = """<rss><channel><item><title>新科学研究</title>
        <link>https://example.com/news?utm_source=feed&amp;issue=8#page</link>
        <pubDate>Mon, 28 Dec 2026 08:38:09 GMT</pubDate>
        <description>&lt;p&gt;来源摘要&lt;/p&gt;</description></item>
        <item><title>链接无效</title><link>javascript:alert(1)</link></item>
        </channel></rss>"""
        atom = """<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>A video</title>
        <link rel="alternate" href="https://www.youtube.com/watch?v=1"/>
        <published>2026-12-28T08:38:09Z</published></entry></feed>"""
        first, = parse_feed("bbc", rss)
        self.assertEqual(first["url"], "https://example.com/news?issue=8")
        self.assertEqual(first["summary"], "来源摘要")
        self.assertEqual(first["topics"], ["science"])
        video, = parse_feed("ted", atom)
        self.assertEqual(video["kind"], "video")
        self.assertEqual(video["at"], first["at"])
        with self.assertRaises(Invalid):
            parse_feed("bbc", "<!DOCTYPE rss><rss/>")

    def test_exploration_respects_slots_and_mutes(self):
        now = int(time.time())
        stories = [story(n, "science") for n in range(1, 8)]
        stories += [story(10, "world"), story(11, "culture"), story(12, "economy")]
        prefs = dict(DEFAULTS, topics=["science"], muted=["world"], explore=0)
        strict = select_issue(stories, prefs, set(), now)
        self.assertEqual(len(strict), 6)
        self.assertTrue(all(x["reason"] == "follow" for x in strict))
        broad = select_issue(stories, dict(prefs, explore=3), set(), now)
        self.assertEqual(len(broad), 6)
        self.assertEqual(sum(x["reason"] == "explore" for x in broad), 2)
        self.assertNotIn("world", {x["topic"] for x in broad})

    def test_same_story_keeps_other_publisher(self):
        first = dict(story(1, "science"), title="罕见天文现象今晚出现于北半球")
        second = dict(story(2, "science", source="quanta"), title=first["title"] + "！")
        result, = group_stories([first, second])
        self.assertEqual(result["coverage"][0]["source"], "quanta")
        trad = dict(story(3, "world"), title="特朗普：美國對古巴發動攻擊")
        simp = dict(story(4, "world", source="dw"),
                    title="特朗普称美对古巴发动打击后，鲁比奥正与古巴对话")
        combined, = group_stories([trad, simp])
        self.assertEqual(combined["coverage"][0]["source"], "dw")

    def test_exploration_distinguishes_nearby_and_unfamiliar_topics(self):
        now = int(time.time())
        candidates = [story(n, "science") for n in range(1, 6)]
        candidates += [story(11, "technology"), story(12, "culture")]
        prefs = dict(DEFAULTS, topics=["science"])
        light = select_issue(candidates, prefs, set(), now)
        self.assertEqual(light[2]["discovery"], "adjacent")
        self.assertEqual(light[2]["via"], "science")
        medium = select_issue(candidates, dict(prefs, explore=2), set(), now)
        self.assertEqual(
            [item["discovery"] for item in medium if item["reason"] == "explore"],
            ["adjacent", "outside"],
        )

    def test_exploration_underfills_when_other_candidates_are_ineligible(self):
        now = int(time.time())
        candidates = [story(1, "science"), story(2, "culture"), story(3, "technology"),
                      story(4, "climate", at=now - 8 * 86400)]
        prefs = dict(DEFAULTS, topics=["science"], muted=["technology"], explore=3)
        edition = select_issue(candidates, prefs, set(), now)
        self.assertEqual([item["topic"] for item in edition], ["science", "culture"])

    def test_read_stories_and_topic_feedback_change_the_next_selection(self):
        now = int(time.time())
        lead = dict(story(1, "climate"), title="Coastal research")
        other = dict(story(2, "culture"), title="Museum exhibition")
        candidates = [lead, other]
        normal = select_issue(candidates, DEFAULTS, set(), now)
        reduced = select_issue(candidates, DEFAULTS, set(), now, less={"climate"})
        self.assertEqual(normal[0]["id"], lead["id"])
        self.assertEqual(reduced[0]["id"], other["id"])
        next_day = select_issue(candidates, DEFAULTS, set(), now + 86400, previously_read={lead["id"]})
        self.assertEqual([item["id"] for item in next_day], [other["id"]])

    def test_specific_interests_respect_mutes_and_exploration(self):
        now = int(time.time())
        prefs = preferences(dict(DEFAULTS, keywords=["  New York ", "new york"],
                                 topics=["science"], muted=["world"], explore=1))
        self.assertEqual(prefs["keywords"], ["New York"])
        articles = [dict(story(1, "world"), title="New York election"),
                    dict(story(2, "culture"), title="Museum in NEW YORK"),
                    dict(story(3, "science"), title="Telescope observatory"),
                    dict(story(4, "society"), title="Housing report")]
        edition = select_issue(articles, prefs, set(), now)
        self.assertEqual(edition[0]["keyword"], "New York")
        self.assertEqual([entry["reason"] for entry in edition], ["keyword", "follow", "explore"])
        with self.assertRaises(Invalid):
            preferences(dict(DEFAULTS, keywords=["X"]))

    def test_import_uses_user_messages(self):
        rows = [
            {"type": "event_msg", "timestamp": "2026-01-01T00:00:00Z",
             "payload": {"type": "user_message", "message":
                         "想看看城市公共交通\n> 引用：金融\n```\nscience climate\n```"}},
            {"type": "response_item", "payload": {"message": "金融和股市"}},
        ]
        text = "\n".join(json.dumps(row) for row in rows)
        self.assertEqual(import_text({"source": "codex", "text": text}), ["society"])
        self.assertEqual(import_text({"text": "想读更多气候报道"}), ["climate"])
        self.assertEqual(import_text({"text": "I follow climate and public transit."}),
                         ["climate", "society"])
        self.assertEqual(import_text({"text": "I follow climate.\n > quoted finance."}), ["climate"])


class LocalService(unittest.TestCase):
    def test_english_edition_migrates_sources_and_keeps_saved_stories(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "news.db"
            old = dict(DEFAULTS, topics=["climate"], explore=2, sources=["bbc", "dw", *ARCHIVED_SOURCES])
            archived = story(9, "culture", source="gcores")
            archived["savedAt"] = time.time()
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
                conn.execute("CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT)")
                conn.executemany("INSERT INTO news_state VALUES (?,?)", [
                    ("prefs", json.dumps(old)),
                    ("cache", json.dumps({"bbc": {"stories": [story(8, "world")]}})),
                    ("saved", json.dumps({archived["id"]: archived})),
                ])

            state = Newsroom(path).snapshot()
            self.assertEqual(state["prefs"]["sources"], DEFAULT_FEEDS)
            self.assertEqual(state["prefs"]["topics"], ["climate"])
            self.assertEqual(state["prefs"]["explore"], 2)
            self.assertEqual(state["saved"], [archived])
            self.assertEqual(state["issue"], [])
            self.assertTrue(state["refreshing"])

    def test_daily_refresh_cache_and_bookmark(self):
        calls = []
        item = story(1, "culture")

        def feed(keys):
            calls.append(keys)
            return {key: [item] if key == "bbc" and len(calls) == 1 else None for key in keys}

        with tempfile.TemporaryDirectory() as tmp:
            with create_server(Path(tmp) / "news.db", 0, feed) as server:
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()
                root = f"http://127.0.0.1:{server.server_port}"

                def call(path, data=None, origin=root, method=None):
                    payload = None if data is None else json.dumps(data).encode()
                    request = Request(root + path, data=payload, method=method, headers={
                        "Origin": origin, "Content-Type": "application/json",
                    })
                    with urlopen(request, timeout=4) as response:
                        return json.load(response)

                try:
                    self.assertEqual(call("/api/health"), {"service": "patchcue-news"})
                    self.assertTrue(call("/api/issue")["refreshing"])
                    self.assertEqual(call("/api/issue")["note"], "")
                    note = "Remember to follow up next week.\nSecond line."
                    self.assertEqual(call("/api/note", {"text": note}), {"note": note})
                    with self.assertRaises(HTTPError) as conflict:
                        call("/api/note", {"text": "Stale draft", "previous": ""})
                    self.assertEqual(conflict.exception.code, 400)
                    conflict.exception.close()
                    with self.assertRaises(HTTPError) as invalid_note:
                        call("/api/note", {"text": "x" * 4001})
                    self.assertEqual(invalid_note.exception.code, 400)
                    self.assertEqual(Newsroom(Path(tmp) / "news.db").snapshot()["note"], note)
                    settings = dict(DEFAULTS, sources=["bbc"])
                    with self.assertRaises(HTTPError) as denied:
                        call("/api/preferences", origin="https://example.com", method="POST")
                    self.assertEqual(denied.exception.code, 403)
                    denied.exception.close()
                    call("/api/preferences", settings)
                    ready = call("/api/refresh", {})
                    self.assertEqual(len(ready["issue"]), 1)
                    read = call("/api/action", {"action": "read", "id": item["id"]})
                    self.assertEqual(read["opened"], [item["id"]])
                    unread = call("/api/action", {"action": "unread", "id": item["id"]})
                    self.assertEqual(unread["opened"], [])
                    reduced = call("/api/feedback", {"topic": "culture", "action": "less"})
                    self.assertIn("culture", reduced["less"])
                    followed = call("/api/feedback", {"topic": "culture", "action": "follow"})
                    self.assertIn("culture", followed["prefs"]["topics"])
                    self.assertEqual(followed["less"], {})
                    self.assertFalse(ready["refreshing"])
                    archived = call("/api/search", {"query": "新闻", "source": "bbc"})
                    self.assertEqual([result["id"] for result in archived["results"]], [item["id"]])
                    log = "\n".join(map(json.dumps, [
                        {"type": "session", "version": 4, "id": "dsh-test", "createdAt": 1},
                        {"type": "user/message", "seq": 1, "time": 2, "surfaceOp": "append",
                         "data": {"role": "user", "source": {"kind": "user"},
                                  "content": [{"type": "text", "text": "I follow public transit."}]}},
                    ]))
                    self.assertEqual(call("/api/interest", {"text": log, "source": "dsh"}),
                                     {"suggestions": ["society"]})
                    active = json.loads(log.splitlines()[1])
                    active["time"] = int(time.time() * 1000)
                    active["data"]["content"][0]["text"] = "检索与测试"
                    recent = log.splitlines()[0] + "\n" + json.dumps(active)
                    preview = call("/api/interest", {"text": recent, "source": "dsh"})
                    self.assertEqual(preview["days"], 1)
                    self.assertEqual(preview["directions"], ["Search and retrieval", "Testing and delivery"])
                    self.assertEqual(call("/api/issue")["prefs"]["topics"], ["culture"])
                    call("/api/refresh", {})
                    self.assertEqual(calls, [["bbc"]])
                    bookmarked = call("/api/action", {"action": "save", "id": item["id"]})
                    self.assertEqual(bookmarked["saved"][0]["id"], item["id"])
                    skipped = call("/api/action", {"action": "hide", "id": item["id"]})
                    self.assertEqual(skipped["issue"], [])
                    self.assertEqual(skipped["skipped"], [{"id": item["id"], "title": item["title"]}])
                    call("/api/action", {"action": "undo", "id": item["id"]})
                    offline = call("/api/refresh", {"force": True})
                    self.assertEqual(offline["health"]["bbc"]["status"], "error")
                    self.assertEqual(offline["issue"][0]["id"], item["id"])
                finally:
                    server.shutdown()
                    worker.join()

    def test_disabled_source_is_discarded_before_archive_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            def collector(keys):
                room.write(prefs=dict(DEFAULTS, sources=["dw"]))
                return {"bbc": [story(1, "culture")], "dw": [story(2, "world", "dw")]}

            room = Newsroom(Path(tmp) / "news.db", collector)
            room.write(prefs=dict(DEFAULTS, sources=["bbc", "dw"]))
            room.refresh()
            self.assertEqual(list(room.read()["cache"]), ["dw"])
            self.assertEqual(room.search({"source": "bbc"})["results"], [])
            self.assertEqual(len(room.search({"source": "dw"})["results"]), 1)

    def test_archive_migrates_cache_and_saves_stories_outside_today(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "news.db"
            now = int(time.time())
            item = dict(story(1, "science", at=now - 15 * 86400), title="Lunar observatory")
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute(f"PRAGMA application_id = {NEWS_DB_ID}")
                conn.execute("PRAGMA user_version = 1")
                conn.execute("CREATE TABLE news_state (key TEXT PRIMARY KEY, value TEXT)")
                conn.executemany("INSERT INTO news_state VALUES (?, ?)", [
                    ("cache", json.dumps({"bbc": {"stories": [item], "at": now}})),
                    ("note", json.dumps("Private observatory note")),
                ])
            room = Newsroom(path)
            self.assertEqual(room.snapshot()["issue"], [])
            self.assertEqual(room.search({"query": "observatory", "days": 7})["results"], [])
            result, = room.search({"query": "observatory", "days": 30})["results"]
            self.assertEqual(result["id"], item["id"])
            self.assertEqual(result["reason"], "search")
            room.write(cache={})
            room = Newsroom(path)
            saved, = room.action({"action": "save", "id": item["id"]})["saved"]
            self.assertEqual(saved["title"], item["title"])
            self.assertEqual(room.snapshot()["note"], "Private observatory note")
            self.assertEqual(room.search({"query": "Private"})["results"], [])
