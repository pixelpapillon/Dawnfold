"""Synthetic stdio tests for the Dawnfold MCP server; no real cache or user data."""

import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import contextmanager, redirect_stdout
from pathlib import Path
from unittest import mock

from patchcue import mcp
from patchcue.core import ROOT

REPO = ROOT.parent
_ABSENT = object()

FAKE_EDITION = (
    "import json, os, sys, types\n"
    "module = types.ModuleType('patchcue.edition')\n"
    "def cached(path):\n"
    "    with open(os.environ['MCP_TEST_LOG'], 'a', encoding='utf-8') as handle:\n"
    "        handle.write(str(path) + '\\n')\n"
    "    mode = os.environ.get('MCP_TEST_MODE', 'return')\n"
    "    if mode == 'raise':\n"
    "        raise RuntimeError('SECRET-EDITION-FAILURE')\n"
    "    if mode == 'none':\n"
    "        return None\n"
    "    return json.loads(os.environ['MCP_TEST_RESULT'])\n"
    "module.cached = cached\n"
    "sys.modules['patchcue.edition'] = module\n"
    "from patchcue.mcp import main\n"
    "raise SystemExit(main(sys.argv[1:]))\n"
)


def handshake(version="2025-11-25", capabilities=None, client_info=True):
    params = {
        "protocolVersion": version, "capabilities": {} if capabilities is None else capabilities,
    }
    if client_info:
        params["clientInfo"] = {"name": "synthetic-client", "version": "1.0"}
    return [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": params},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
    ]


def wire(*messages):
    return b"".join(
        json.dumps(item, ensure_ascii=False).encode("utf-8") + b"\n" for item in messages
    )


def run_mcp(payload, *args, code=None, env=None):
    command = [sys.executable, "-B"]
    command += ["-c", code] if code is not None else ["-m", "patchcue.mcp"]
    command += [str(arg) for arg in args]
    environment = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    if env:
        environment.update(env)
    return subprocess.run(
        command, input=payload, capture_output=True, cwd=REPO, check=False, timeout=30,
        env=environment,
    )


def exchange(payload, *args, code=None, env=None):
    process = run_mcp(payload, *args, code=code, env=env)
    stderr = process.stderr.decode("utf-8", "replace")
    if process.returncode != 0 or stderr:
        raise AssertionError(f"exit={process.returncode} stderr={stderr!r}")
    text = process.stdout.decode("utf-8")
    return [json.loads(line) for line in text.splitlines()], process.stdout


def synthetic_edition():
    stories = [
        {
            "id": f"{number:024x}",
            "title": f"Synthetic story {number} — café",
            "summary": "Public summary\nsecond line",
            "url": f"https://example.com/story/{number}",
            "source": "Example News",
            "at": 1_798_500_000 + number,
            "kind": "article" if number % 2 else "video",
        }
        for number in range(1, 4)
    ]
    return {"schema": 1, "day": "2026-12-28", "stories": stories}


def rpc(server, ident, method, params=_ABSENT):
    message = {"jsonrpc": "2.0", "id": ident, "method": method}
    if params is not _ABSENT:
        message["params"] = params
    return server.handle(json.dumps(message).encode("utf-8"))


def initialized_server(path="synthetic.sqlite3"):
    server = mcp.Server(Path(path))
    reply = rpc(server, 1, "initialize", {
        "protocolVersion": "2025-11-25", "capabilities": {},
        "clientInfo": {"name": "synthetic", "version": "1"},
    })
    if "result" not in reply:
        raise AssertionError(reply)
    return server


@contextmanager
def edition_module(cached):
    module = types.ModuleType("patchcue.edition")
    module.cached = cached
    package = sys.modules["patchcue"]
    previous = package.__dict__.get("edition", _ABSENT)
    with mock.patch.dict(sys.modules, {"patchcue.edition": module}):
        package.edition = module
        try:
            yield
        finally:
            if previous is _ABSENT:
                package.__dict__.pop("edition", None)
            else:
                package.edition = previous


class StdioServer(unittest.TestCase):
    def test_handshake_lists_fixed_tool_and_answers_ping(self):
        payload = wire(
            *handshake(),
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": "ping-3", "method": "ping"},
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}},
        )
        replies, raw = exchange(payload)
        self.assertEqual([reply["id"] for reply in replies], [1, 2, "ping-3"])
        init, tools, pong = replies
        self.assertEqual(init["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual(init["result"]["capabilities"]["tools"], {"listChanged": False})
        self.assertEqual(init["result"]["serverInfo"]["name"], "dawnfold")
        self.assertEqual(init["result"]["serverInfo"]["title"], "Dawnfold")
        self.assertEqual(tools["result"]["tools"], [mcp.TOOL])
        schema = tools["result"]["tools"][0]["inputSchema"]
        self.assertEqual(
            schema, {"type": "object", "properties": {}, "additionalProperties": False})
        self.assertEqual(pong["result"], {})
        self.assertEqual(raw.count(b"\n"), 3)

    def test_fresh_cache_call_is_safe_and_arguments_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "missing-private.sqlite3"
            payload = wire(
                *handshake(),
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                 "params": {"name": "dawnfold_today"}},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                 "params": {"name": "dawnfold_today", "arguments": {"path": "SECRET-PATH"}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                 "params": {"name": "other_tool", "arguments": {}}},
                {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"arguments": {}}},
                {"jsonrpc": "2.0", "id": 6, "method": "unknown/method"},
                {"jsonrpc": "2.0", "id": 7, "method": "ping"},
            )
            replies, raw = exchange(payload, "--news-db", db)
        self.assertEqual([reply["id"] for reply in replies], [1, 2, 3, 4, 5, 6, 7])
        fresh = replies[1]["result"]
        self.assertTrue(fresh["isError"])
        self.assertIsInstance(fresh["content"][0]["text"], str)
        self.assertEqual(replies[2]["error"]["code"], -32602)
        self.assertEqual(replies[3]["error"]["code"], -32602)
        self.assertIn("Unknown tool", replies[3]["error"]["message"])
        self.assertEqual(replies[4]["error"]["code"], -32602)
        self.assertEqual(replies[5]["error"]["code"], -32601)
        self.assertEqual(replies[6]["result"], {})
        self.assertNotIn(b"SECRET-PATH", raw)
        self.assertNotIn(b"missing-private.sqlite3", raw)

    def test_cached_edition_is_whitelisted_and_database_path_forwarded(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            db = folder / "news archive.sqlite3"
            log = folder / "calls.log"
            fixture = synthetic_edition()
            dirty = {
                **fixture, "note": "SECRET-NOTE", "keywords": ["SECRET-KEYWORD"],
                "history": [{"title": "SECRET-HISTORY"}], "connections": ["SECRET-PATH"],
            }
            dirty["stories"] = [
                {**story, "reason": "SECRET-REASON", "topic": "SECRET-TOPIC",
                 "project": "SECRET-PROJECT", "keyword": "SECRET-KEYWORD",
                 "coverage": [{"url": "https://secret.example/SECRET-COVERAGE"}]}
                for story in fixture["stories"]
            ]
            payload = wire(
                *handshake(),
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                 "params": {"name": "dawnfold_today"}},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                 "params": {"name": "dawnfold_today", "arguments": {}}},
            )
            env = {"MCP_TEST_LOG": str(log), "MCP_TEST_RESULT": json.dumps(dirty)}
            replies, raw = exchange(payload, "--news-db", db, code=FAKE_EDITION, env=env)
            calls = log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(calls, [str(db), str(db)])
        self.assertEqual([reply["id"] for reply in replies], [1, 2, 3])
        for reply in replies[1:]:
            result = reply["result"]
            self.assertFalse(result["isError"])
            block, = result["content"]
            self.assertEqual(block["type"], "text")
            self.assertNotIn("\n", block["text"])
            self.assertEqual(json.loads(block["text"]), fixture)
        for secret in (b"SECRET-NOTE", b"SECRET-KEYWORD", b"SECRET-HISTORY", b"SECRET-REASON",
                       b"SECRET-TOPIC", b"SECRET-PROJECT", b"SECRET-COVERAGE", b"secret.example"):
            self.assertNotIn(secret, raw)

    def test_default_database_path_matches_sidebar_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "calls.log"
            env = {"MCP_TEST_LOG": str(log),
                   "MCP_TEST_RESULT": json.dumps(synthetic_edition())}
            payload = wire(
                *handshake(),
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                 "params": {"name": "dawnfold_today"}},
            )
            replies, _ = exchange(payload, code=FAKE_EDITION, env=env)
            calls = log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(calls, [str(mcp.default_news_db())])
        self.assertFalse(replies[1]["result"]["isError"])

    def test_edition_failures_are_sanitized_tool_errors(self):
        fixture = synthetic_edition()

        def raises(path):
            raise RuntimeError("SECRET-EDITION-FAILURE")

        def broken_schema(path):
            return {**fixture, "schema": 2}

        def broken_day(path):
            return {**fixture, "day": "28/12/2026"}

        def missing_key(path):
            return {key: value for key, value in fixture.items() if key != "stories"}

        def missing_story_field(path):
            story = {key: value for key, value in fixture["stories"][0].items() if key != "url"}
            return {**fixture, "stories": [story]}

        def bad_at(path):
            return {**fixture, "stories": [{**fixture["stories"][0], "at": "yesterday"}]}

        def not_dict(path):
            return ["not", "an", "edition"]

        cases = (
            (lambda path: None, "No cached edition is available yet."),
            (raises, "The cached edition is unavailable."),
            (broken_schema, "The cached edition is unavailable."),
            (broken_day, "The cached edition is unavailable."),
            (missing_key, "The cached edition is unavailable."),
            (missing_story_field, "The cached edition is unavailable."),
            (bad_at, "The cached edition is unavailable."),
            (not_dict, "The cached edition is unavailable."),
        )
        for cached, expected in cases:
            server = initialized_server()
            with edition_module(cached):
                reply = rpc(server, 2, "tools/call", {"name": "dawnfold_today"})
            result = reply["result"]
            self.assertTrue(result["isError"])
            self.assertEqual(result["content"][0]["text"], expected)
            self.assertNotIn("SECRET", json.dumps(reply))
            self.assertNotIn("unused", json.dumps(reply))
            self.assertEqual(rpc(server, 3, "ping")["result"], {})

    def test_cached_reader_prints_never_reach_protocol_stdout(self):
        seen = []
        fixture = synthetic_edition()

        def cached(path):
            seen.append(path)
            print("SECRET-STDOUT-NOISE")
            return fixture

        server = mcp.Server(Path("synthetic.sqlite3"))
        outer = io.StringIO()
        with edition_module(cached), redirect_stdout(outer):
            init = rpc(server, 1, "initialize", {
                "protocolVersion": "2025-11-25", "capabilities": {}})
            reply = rpc(server, 2, "tools/call", {"name": "dawnfold_today"})
        self.assertIn("result", init)
        self.assertFalse(reply["result"]["isError"])
        self.assertEqual(json.loads(reply["result"]["content"][0]["text"]), fixture)
        self.assertEqual(seen, [Path("synthetic.sqlite3")])
        self.assertEqual(outer.getvalue(), "")

    def test_initialize_validates_protocol_capabilities_and_lifecycle(self):
        invalid = [
            {},
            {"protocolVersion": 5, "capabilities": {}},
            {"protocolVersion": "2025-11-25"},
            {"protocolVersion": "2025-11-25", "capabilities": []},
            {"protocolVersion": "2025-11-25", "capabilities": {"sampling": []}},
            {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": []},
            {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": 1}},
        ]
        for params in invalid:
            server = mcp.Server(Path("unused.sqlite3"))
            reply = rpc(server, 1, "initialize", params)
            self.assertEqual(reply["error"]["code"], -32602, params)
            self.assertFalse(server.initialized)
        server = mcp.Server(Path("unused.sqlite3"))
        reply = rpc(server, 1, "initialize", {"protocolVersion": "1.0.0", "capabilities": {}})
        self.assertEqual(reply["error"]["code"], -32602)
        self.assertEqual(reply["error"]["data"], {
            "supported": list(mcp.SUPPORTED_VERSIONS), "requested": "1.0.0"})
        self.assertFalse(server.initialized)
        self.assertEqual(rpc(server, 2, "ping")["result"], {})
        self.assertEqual(rpc(server, 3, "tools/list")["error"]["code"], -32600)
        self.assertEqual(
            rpc(server, 4, "tools/call", {"name": "dawnfold_today"})["error"]["code"], -32600)
        accepted = rpc(server, 5, "initialize", {
            "protocolVersion": "2024-11-05", "capabilities": {"roots": {"listChanged": True}}})
        self.assertEqual(accepted["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(accepted["result"]["serverInfo"]["name"], "dawnfold")
        self.assertFalse(accepted["result"]["capabilities"]["tools"]["listChanged"])
        self.assertEqual(len(rpc(server, 6, "tools/list")["result"]["tools"]), 1)
        again = rpc(server, 7, "initialize", {"protocolVersion": "2025-11-25", "capabilities": {}})
        self.assertEqual(again["error"]["code"], -32600)

    def test_protocol_version_negotiation(self):
        server = mcp.Server(Path("unused.sqlite3"))
        future = rpc(server, 1, "initialize", {
            "protocolVersion": "2030-01-01", "capabilities": {}})
        self.assertEqual(future["result"]["protocolVersion"], mcp.LATEST_VERSION)
        self.assertEqual(mcp.LATEST_VERSION, "2025-11-25")
        for version in mcp.SUPPORTED_VERSIONS:
            fresh = mcp.Server(Path("unused.sqlite3"))
            reply = rpc(fresh, 1, "initialize", {
                "protocolVersion": version, "capabilities": {}})
            self.assertEqual(reply["result"]["protocolVersion"], version)

    def test_notifications_are_silent_and_envelope_errors_use_jsonrpc_codes(self):
        server = mcp.Server(Path("unused.sqlite3"))
        for raw in (
            b'{"jsonrpc":"2.0","method":"notifications/initialized"}',
            b'{"jsonrpc":"2.0","method":"unknown/notification"}',
            b'{"jsonrpc":"2.0","method":"ping"}',
            b'{"jsonrpc":"2.0","method":"tools/call","params":{"name":"missing"}}',
            b'{"jsonrpc":"2.0","method":"notifications/initialized","params":[1]}',
        ):
            self.assertIsNone(server.handle(raw), raw)
        self.assertEqual(rpc(server, 1, "ping")["result"], {})
        cases = [
            (b'{"jsonrpc":', -32700, None),
            (b"\xff\xfe", -32700, None),
            (b"[]", -32600, None),
            (b"null", -32600, None),
            (b'[{"jsonrpc":"2.0","id":1,"method":"ping"}]', -32600, None),
            (b'{"jsonrpc":"1.0","id":1,"method":"ping"}', -32600, 1),
            (b'{"jsonrpc":"2.0","id":"no-method"}', -32600, "no-method"),
            (b'{"jsonrpc":"2.0","id":{},"method":"ping"}', -32600, None),
            (b'{"jsonrpc":"2.0","id":1,"method":1}', -32600, 1),
            (b'{"jsonrpc":"2.0","id":1,"method":"ping","params":[]}', -32602, 1),
            (b'{"jsonrpc":"2.0","id":1,"method":"ping","params":NaN}', -32700, None),
            (b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"x":NaN}}', -32700, None),
        ]
        for raw, code, ident in cases:
            reply = server.handle(raw)
            self.assertEqual(reply["jsonrpc"], "2.0", raw)
            self.assertEqual(reply["error"]["code"], code, raw)
            self.assertEqual(reply["id"], ident, raw)
        self.assertEqual(
            server.handle(b'{"jsonrpc":"2.0","id":0,"method":"ping"}'),
            {"jsonrpc": "2.0", "id": 0, "result": {}})

    def test_stdio_notification_only_stream_stays_silent(self):
        payload = wire(
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}},
            {"jsonrpc": "2.0", "method": "made/up"},
            {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "missing"}},
        )
        replies, raw = exchange(payload)
        self.assertEqual(replies, [])
        self.assertEqual(raw, b"")
        self.assertEqual(mcp.Server(Path("x")).handle(
            b'{"jsonrpc":"2.0","method":"ping"}'), None)

    def test_oversized_line_is_drained_and_server_continues(self):
        huge = b'{"jsonrpc":"2.0","id":9,"method":"ping","params":{"x":"'
        huge += b"a" * (mcp.MAX_MESSAGE + 10) + b'"}}'
        second = b"b" * (mcp.MAX_MESSAGE + 100)
        payload = (
            b"\n   \n" + huge + b"\n" + second + b"\n"
            + wire({"jsonrpc": "2.0", "id": 7, "method": "ping"})
        )
        replies, _ = exchange(payload)
        self.assertEqual(len(replies), 3)
        self.assertEqual((replies[0]["id"], replies[0]["error"]["code"]), (None, -32700))
        self.assertEqual((replies[1]["id"], replies[1]["error"]["code"]), (None, -32700))
        self.assertEqual(replies[2], {"jsonrpc": "2.0", "id": 7, "result": {}})

    def test_crlf_and_eof_framing_accepted_and_empty_input_exits_cleanly(self):
        process = run_mcp(
            b'{"jsonrpc":"2.0","id":1,"method":"ping"}\r\n'
            b'{"jsonrpc":"2.0","id":2,"method":"ping"}'
        )
        self.assertEqual(process.returncode, 0)
        self.assertEqual(process.stderr, b"")
        replies = [json.loads(line) for line in process.stdout.decode("utf-8").splitlines()]
        self.assertEqual([reply["id"] for reply in replies], [1, 2])
        self.assertEqual(exchange(b""), ([], b""))

    def test_cli_rejects_bad_arguments_without_stdout(self):
        for args in (("--unknown-flag",), ("--news-db", "   "), ("--news-db",)):
            process = run_mcp(b"", *args)
            self.assertEqual(process.returncode, 2, args)
            self.assertEqual(process.stdout, b"", args)
            self.assertIn(b"usage", process.stderr.lower(), args)

    def test_edition_module_is_not_imported_at_startup(self):
        code = (
            "import json, sys\n"
            "from patchcue.mcp import Server\n"
            "s = Server('unused.sqlite3')\n"
            "def send(obj): return s.handle(json.dumps(obj).encode())\n"
            "send({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', "
            "'params': {'protocolVersion': '2025-11-25', 'capabilities': {}}})\n"
            "send({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})\n"
            "send({'jsonrpc': '2.0', 'id': 3, 'method': 'ping'})\n"
            "print('patchcue.edition' in sys.modules)\n"
        )
        process = run_mcp(b"", code=code)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stderr, b"")
        # Child print() uses CRLF on Windows text stdout; accept either line ending.
        self.assertEqual(process.stdout.splitlines(), [b"False"])


if __name__ == "__main__":
    unittest.main()
