"""Cross-reader contract checks for the portable Dawnfold edition; synthetic data only."""
import hashlib, json, os, socket, subprocess, sys
import tempfile, threading, time, unicodedata, unittest
from datetime import date
from pathlib import Path
from unittest import mock
from urllib.request import ProxyHandler, build_opener

from patchcue import edition
from patchcue.sidebar import DEFAULTS, Newsroom, create_server

REPO = Path(__file__).resolve().parents[1]
FIELDS = ["id", "title", "summary", "url", "source", "at", "kind"]
CANARIES = ("STATE_NOTE_CANARY", "PREF_KEYWORD_CANARY", "SAVED_CANARY", "HIDDEN_CANARY",
            "STORY_PRIVATE_CANARY", "STORY_NOTE_CANARY", "MUTED_ROW_CANARY",
            "HOSTILE_ROW_CANARY", "KIND_ROW_CANARY")
BLOCKER = """import sys
def hook(event, args):
    if event in ('socket.__new__', 'socket.bind', 'socket.listen', 'socket.connect'):
        raise RuntimeError(event)
sys.addaudithook(hook)"""


def story(n, source, topics, at, **extra):
    token = hashlib.sha256(f"{n}:{source}".encode()).hexdigest()[:16]
    base = {"id": f"{n:024x}", "title": f"Brief {token}", "summary": f"Summary {n}.",
            "url": f"https://example.org/{n}", "source": source, "topics": list(topics),
            "at": at, "kind": "article"}
    return base | extra


def seed(db, items, sources, *, topics, keywords, explore=0, muted=(), **state):
    now, day = int(time.time()), date.today().isoformat()
    cache = {k: {"status": "ok", "at": now, "stories": [s for s in items if s["source"] == k]} for k in sources}
    prefs = dict(DEFAULTS, topics=topics, muted=list(muted), explore=explore, sources=list(sources), keywords=keywords)
    Newsroom(db).write(prefs=prefs, cache=cache, checked=day, checked_sources=list(sources), updated=now, **state)


def spawn(args, data, guard):
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1",
           "PYTHONPATH": f"{guard}{os.pathsep}{REPO}{os.pathsep}{os.environ.get('PYTHONPATH', '')}"}
    p = subprocess.run([sys.executable, "-B", "-m", *args], input=data, cwd=REPO, env=env,
                       capture_output=True, timeout=30, check=False)
    if p.returncode or p.stderr: raise AssertionError((p.returncode, p.stderr))
    return p.stdout.decode("utf-8")


def cli_edition(db, guard):
    raw = spawn(["patchcue", "today", "--news-db", str(db), "--json"], b"", guard)
    return json.loads(raw), raw


def mcp_edition(db, guard):
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {}}}
    call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "dawnfold_today"}}
    data = b"".join(json.dumps(f).encode() + b"\n" for f in (init, call))
    raw = spawn(["patchcue.mcp", "--news-db", str(db)], data, guard)
    replies = [json.loads(line) for line in raw.splitlines()]
    if [r.get("id") for r in replies] != [1, 2] or replies[1]["result"].get("isError"): raise AssertionError(replies)
    return json.loads(replies[1]["result"]["content"][0]["text"]), raw


def api_edition(db):
    with create_server(db, 0, None, {}) as server:
        if server.server_address[0] != "127.0.0.1" or server.server_port == 8765:
            raise AssertionError(server.server_address)
        port = server.server_port
        worker = threading.Thread(target=server.serve_forever, daemon=True); worker.start()
        try:
            with build_opener(ProxyHandler({})).open(f"http://127.0.0.1:{port}/api/edition", timeout=5) as response:
                raw = response.read().decode("utf-8")
            return json.loads(raw), raw, port
        finally:
            server.shutdown(); worker.join(5)


def check_readers(case, db):
    guard = db.parent / "guard"; guard.mkdir()
    (guard / "sitecustomize.py").write_text(BLOCKER, encoding="utf-8")
    before, listing = db.read_bytes(), sorted(p.name for p in db.parent.iterdir())
    with mock.patch("socket.socket", side_effect=AssertionError("socket opened")):
        shared = edition.cached(db)
    cli, cli_raw = cli_edition(db, guard)
    mcp, mcp_raw = mcp_edition(db, guard)
    case.assertEqual((db.read_bytes(), sorted(p.name for p in db.parent.iterdir())), (before, listing))
    api, api_raw, port = api_edition(db)
    with case.assertRaises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
    return shared, (api, api_raw), (cli, cli_raw), (mcp, mcp_raw)


class EditionInterop(unittest.TestCase):
    def test_ordinary_utf8_parity_allowlist_and_reasons(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, now = Path(tmp) / "data" / "news.sqlite3", int(time.time())
            items = [
                story(1, "bbc-business", ["science"], now - 60,
                      title="Harbor telescope finds a new comet — 天文台发现新彗星", summary="Astronomers confirmed it: café, naïve, 東京, and a bright tail. 🔭",
                      url="https://example.org/story/1?lang=zh&x=1#top", private="STORY_PRIVATE_CANARY", note="STORY_NOTE_CANARY"),
                story(2, "bbc", ["world"], now - 120, title="World leaders meet on climate"),
                story(3, "dw", ["world"], now - 180, title="Border talks resume — 边境会谈恢复"),
                story(4, "quanta", ["science"], now - 240),
                story(5, "ars", ["technology"], now - 300),
                story(6, "guardian-culture", ["culture"], now - 360, title="Museum reopens — 博物馆重新开放"),
                story(7, "guardian-society", ["society"], now - 30, summary="MUTED_ROW_CANARY"),
            ]
            seed(db, items, [item["source"] for item in items], topics=["science"], muted=["society"], explore=2,
                 keywords=["Harbor", "PREF_KEYWORD_CANARY"], note="STATE_NOTE_CANARY",
                 saved={"c": {"id": "c", "title": "SAVED_CANARY", "savedAt": now}}, hidden={"HIDDEN_CANARY": now})
            issue = Newsroom(db).snapshot()["issue"]; reasons = [entry["reason"] for entry in issue]
            self.assertEqual([reasons.count(name) for name in ("keyword", "world", "explore", "follow")], [1, 2, 2, 1])
            self.assertEqual([entry.get("discovery") for entry in issue if entry["reason"] == "explore"], ["adjacent", "outside"])
            self.assertEqual([entry["id"] for entry in issue], [f"{n:024x}" for n in (1, 2, 5, 3, 6, 4)])
            shared, (api, api_raw), (cli, cli_raw), (mcp, mcp_raw) = check_readers(self, db)
            self.assertEqual((api, mcp, cli), (shared, shared, shared))
            self.assertEqual((list(shared), shared["schema"], shared["day"]), (["schema", "day", "stories"], 1, date.today().isoformat()))
            self.assertTrue(all(list(s) == FIELDS and type(s["at"]) is int for s in shared["stories"]))
            self.assertEqual([s["source"] for s in shared["stories"]],
                             ["BBC News · Business", "BBC News", "Ars Technica", "DW", "The Guardian · Culture", "Quanta Magazine"])
            self.assertEqual(shared["stories"][0]["title"], items[0]["title"])
            blob = "\n".join((json.dumps(shared, ensure_ascii=False), api_raw, cli_raw, mcp_raw))
            for canary in CANARIES:
                self.assertNotIn(canary, blob)

    def test_hostile_strings_allowlist_and_offline_invariants(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, now = Path(tmp) / "data" / "news.sqlite3", int(time.time())
            raw_title = "Harbor\x1b[31m red\x1b[0m\x07\r\nNext\u202eWord"
            raw_summary = "Read\x1b]8;;https://evil.example\x07 this\x9b2J\u200b now\u3000café"
            items = [
                story(1, "bbc", ["science"], now - 30, title=raw_title, summary=raw_summary, url="https://example.org/h1"),
                story(2, "bbc", ["world"], now - 60, title="World\x9b2J update\u202e", summary="Plain\x0btext"),
                story(3, "guardian-culture", ["culture"], now - 90, title="Outside <script>alert(1)</script> — 文化",
                      summary='"quoted" & done', url="https://example.org/h3?q=中文&x=1"),
                story(4, "dw", ["science"], now - 20, title="Unsafe link", summary="HOSTILE_ROW_CANARY", url="javascript:alert(1)"),
                story(5, "dw", ["science"], now - 40, title="Wrong kind", summary="KIND_ROW_CANARY", kind="podcast"),
            ]
            seed(db, items, ["bbc", "dw", "guardian-culture"], topics=["science"], explore=1, keywords=["Harbor"])
            shared, (api, api_raw), (cli, cli_raw), (mcp, mcp_raw) = check_readers(self, db)
            self.assertEqual((api, mcp), (shared, shared))
            self.assertEqual(cli, shared)
            self.assertEqual([s["id"] for s in shared["stories"]], [f"{n:024x}" for n in (1, 2, 3)])
            self.assertEqual([(s["title"], s["summary"]) for s in cli["stories"][:2]],
                             [("Harbor red  NextWord", "Read this now café"), ("World update", "Plain text")])
            self.assertEqual(cli["stories"][2], shared["stories"][2])
            self.assertTrue(all(list(s) == FIELDS for s in shared["stories"] + cli["stories"]))
            values = [v for s in cli["stories"] for v in s.values() if isinstance(v, str)]
            self.assertFalse(any(unicodedata.category(c)[0] == "C" for v in values for c in v))
            blob = "\n".join((json.dumps(shared, ensure_ascii=False), api_raw, cli_raw, mcp_raw))
            for canary in CANARIES:
                self.assertNotIn(canary, blob)


if __name__ == "__main__":
    unittest.main()
