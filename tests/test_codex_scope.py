"""Offline end-to-end regression tests for Dawnfold's Codex app-server adapter."""

import json
import os
import signal
import sys
import tempfile
import textwrap
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from patchcue import connectors
from patchcue.activity import KEEP_DAYS
from patchcue.core import DAY, Invalid


FAKE_SERVER = textwrap.dedent(r"""
    import json
    import os
    import sys
    import time
    from pathlib import Path

    base = Path(__file__).resolve().parent
    scenario = json.loads((base / "scenario.json").read_text(encoding="utf-8"))
    out = sys.stdout.buffer

    def emit(value):
        text = value if isinstance(value, str) else json.dumps(value)
        out.write(text.encode("utf-8") + b"\n")
        out.flush()

    log_path = Path(scenario["log"])
    if scenario.get("pid"):
        Path(scenario["pid"]).write_text(str(os.getpid()), encoding="utf-8")
    for line in scenario.get("raw", []):
        emit(line)
    queues = {name: list(specs) for name, specs in scenario.get("handlers", {}).items()}
    for raw_line in sys.stdin.buffer:
        text = raw_line.decode("utf-8", "replace").strip()
        if not text:
            continue
        message = json.loads(text)
        with log_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(message) + "\n")
        if "id" not in message:
            continue
        method = message.get("method")
        specs = queues.get(method, [])
        if not specs:
            spec = {"error": {"code": -32601, "message": "method not found"}}
        elif len(specs) > 1:
            spec = specs.pop(0)
        else:
            spec = specs[0]
        if spec.get("delay"):
            time.sleep(float(spec["delay"]))
        if spec.get("hang"):
            time.sleep(60)
            continue
        if spec.get("no_response"):
            continue
        for raw in spec.get("raw_before", []):
            emit(raw)
        if spec.get("stale"):
            emit({"id": 987654, "result": {"data": "stale"}})
        if "raw" in spec:
            emit(spec["raw"])
        elif "error" in spec:
            emit({"id": message["id"], "error": spec["error"]})
        else:
            emit({"id": message["id"], "result": spec.get("result")})
    if scenario.get("ignore_eof"):
        time.sleep(60)
""").lstrip()


def _touch(path, text=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if os.name != "nt":
        path.chmod(path.stat().st_mode | 0o111)
    return path


def _pid_alive(pid):
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(0x00100000 | 0x1000, False, int(pid))
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(handle, 0) != 0
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        return Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").split()[2] != "Z"
    except OSError:
        return True


def _wait_dead(pid, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.05)
    return not _pid_alive(pid)


def _user_turn(ident, at, *texts):
    return {"id": ident, "startedAt": at, "items": [
        {"type": "userMessage", "id": f"u-{ident}",
         "content": [{"type": "text", "text": text} for text in texts]}]}


class CodexScopeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.root = str(self.base / "project")
        (self.base / "project").mkdir()
        self.scenario_path = self.base / "scenario.json"
        self.script = self.base / "fake_codex.py"
        self.script.write_text(FAKE_SERVER, encoding="utf-8")
        self.now = 1_800_000_000
        self.pid_files = []
        self.runs = 0
        self.addCleanup(self._cleanup_servers)

    def _cleanup_servers(self):
        for path in self.pid_files:
            try:
                pid = int(path.read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                continue
            if _pid_alive(pid):
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
                _wait_dead(pid, 1.0)

    def prepare(self, handlers, raw=()):
        self.runs += 1
        log = self.base / f"requests-{self.runs}.jsonl"
        pid = self.base / f"server-{self.runs}.pid"
        self.pid_files.append(pid)
        scenario = {"log": str(log), "pid": str(pid), "handlers": handlers, "raw": list(raw)}
        self.scenario_path.write_text(json.dumps(scenario), encoding="utf-8")
        return log, pid

    def launch(self, deadline=None):
        stack = ExitStack()
        stack.enter_context(patch.object(
            connectors, "_codex_launch", return_value=[sys.executable, str(self.script)]))
        if deadline is not None:
            stack.enter_context(patch.object(connectors, "CODEX_DEADLINE", deadline))
        return stack

    def requests(self, log):
        if not log.exists():
            return []
        lines = log.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    def read_pid(self, path, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                return int(path.read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                time.sleep(0.02)
        self.fail("fake app-server did not write its pid")

    def thread(self, ident="t-good", **changes):
        row = {"id": ident, "cwd": self.root, "updatedAt": self.now - 60, "source": "cli"}
        row.update(changes)
        return row

    def test_request_sequence_human_turns_and_exact_directory_confinement(self):
        rows = [
            "not-a-thread",
            self.thread("t-sibling", cwd=str(self.base / "project-other")),
            self.thread("t-nested", cwd=str(Path(self.root) / "nested")),
            self.thread("t-old", updatedAt=self.now - (KEEP_DAYS + 1) * DAY),
            self.thread("t-archived", archived=True),
            self.thread("t-parent", parentThreadId="parent"),
            self.thread("t-attached", attachedToThreadId="parent"),
            self.thread("t-ephemeral", ephemeral=True),
            self.thread("t-agent-role", agentRole="explorer"),
            self.thread("t-agent-name", agentNickname="Atlas"),
            self.thread("t-source-object", source={"subAgent": {"threadSpawn": {}}}),
            self.thread("t-source-custom", source={"custom": "third-party-agent"}),
            self.thread("t-exec", source="exec"),
            self.thread("t-appserver", source="appServer"),
            self.thread("t-origin", threadSource="subagent"),
            self.thread("t-origin-guardian", threadSource="guardian_review"),
            self.thread("t-origin-memory", thread_source="memory_consolidation"),
            self.thread("t-no-updated", updatedAt="yesterday"),
            self.thread("", source="cli"),
            self.thread("t-cli", updatedAt=self.now - 60),
            self.thread("t-vscode", source="vscode", updatedAt=self.now - 40),
            self.thread("t-atlas", source={"custom": "atlas"}, updatedAt=self.now - 30),
            self.thread("t-chatgpt", source={"custom": "chatgpt"}, updatedAt=self.now - 20),
            self.thread("t-old-shape", source=None, threadSource="user", updatedAt=self.now - 10),
            self.thread("t-cli", updatedAt=self.now - 5),
        ]
        rich_turns = [
            {"id": "t-mixed", "startedAt": self.now - 30, "items": [
                {"type": "userMessage", "content": [
                    {"type": "text", "text": "Human prompt about telescopes."},
                    {"type": "image", "url": "data:image/png;base64,AAAA"},
                    {"type": "skill", "name": "private-skill"},
                    {"type": "text", "text": "Second human line."},
                    {"type": "text", "text": 123},
                ]},
                {"type": "functionCallOutput", "id": "auto", "name": "automation_run",
                 "namespace": "agent", "kind": "automation",
                 "output": "Automation: check the project."},
                {"type": "agentMessage", "text": "Assistant reply is not human input."},
                {"type": "userMessage", "content": [{"type": "skill", "name": "no-text"}]},
            ]},
            {"id": "t-completed", "completedAt": self.now - 20, "items": [
                {"type": "userMessage",
                 "content": [{"type": "text", "text": "Completed-only turn."}]}]},
            {"id": "t-agent", "startedAt": self.now - 15, "items": [
                {"type": "agentMessage", "text": "not human"}]},
            {"id": "t-tool", "startedAt": self.now - 14, "items": [
                {"type": "functionCallOutput", "kind": "delegation", "name": "handoff_thread",
                 "namespace": "codex_app",
                 "output": "<codex_delegation>delegated prompt</codex_delegation>"}]},
            {"id": "t-old", "startedAt": self.now - 50 * DAY, "items": [
                {"type": "userMessage", "content": [{"type": "text", "text": "too old"}]}]},
            {"id": "t-future", "startedAt": self.now + 400, "items": [
                {"type": "userMessage", "content": [{"type": "text", "text": "too far future"}]}]},
            {"id": "t-broken", "startedAt": self.now - 4, "items": "not-a-list"},
            "not-a-turn",
        ]
        empty = {"result": {"data": [], "nextCursor": None}}
        handlers = {
            "initialize": [{"result": {"userAgent": "fixture/0.1.0"}}],
            "thread/list": [{"result": {"data": rows, "nextCursor": None}}],
            "thread/turns/list": [
                {"result": {"data": rich_turns, "nextCursor": None}},
                {"result": {"data": [_user_turn("vscode", self.now - 10, "Visual Studio prompt.")],
                            "nextCursor": None}},
                empty,
                empty,
                empty,
            ],
        }
        log, pid_path = self.prepare(handlers)
        with self.launch():
            result = list(connectors.codex_messages(self.root, self.now))
        self.assertEqual(result, [
            ("Human prompt about telescopes.", self.now - 30),
            ("Second human line.", self.now - 30),
            ("Completed-only turn.", self.now - 20),
            ("Visual Studio prompt.", self.now - 10),
        ])
        requests = self.requests(log)
        self.assertEqual([request.get("method") for request in requests], [
            "initialize", "initialized", "thread/list", "thread/turns/list", "thread/turns/list",
            "thread/turns/list", "thread/turns/list", "thread/turns/list"])
        self.assertEqual(requests[0]["params"]["clientInfo"], {
            "name": "patchcue", "title": "Dawnfold", "version": connectors.__version__})
        self.assertIs(requests[0]["params"]["capabilities"]["experimentalApi"], True)
        self.assertEqual(requests[1], {"method": "initialized"})
        self.assertEqual(requests[2]["params"], {
            "cwd": self.root, "limit": connectors.SESSION_LIMIT, "sortKey": "updated_at",
            "sortDirection": "desc", "currentAccountOnly": True, "archived": False,
            "modelProviders": [], "sourceKinds": []})
        self.assertEqual([request["params"]["threadId"] for request in requests[3:]], [
            "t-cli", "t-vscode", "t-atlas", "t-chatgpt", "t-old-shape"])
        for request in requests[3:]:
            self.assertEqual({key: value for key, value in request["params"].items()
                              if key != "threadId"}, {
                "limit": connectors.TURN_LIMIT, "sortDirection": "desc", "itemsView": "summary"})
        self.assertNotIn("thread/read", [request.get("method") for request in requests])
        self.assertTrue(_wait_dead(self.read_pid(pid_path)), "fake Codex process stayed alive")

    def test_source_and_agent_thread_filters(self):
        ignored = [
            None, "not-a-thread",
            {"archived": True}, {"isArchived": 1}, {"ephemeral": True},
            {"parentThreadId": "parent"}, {"attachedToThreadId": "parent"},
            {"agentRole": "explorer"}, {"agentNickname": "Atlas"},
            {"source": "exec"}, {"source": "appServer"}, {"source": {"subAgent": "review"}},
            {"source": {"custom": "other"}}, {"source": {"custom": 7}}, {"source": ["cli"]},
            {"threadSource": "subagent"}, {"threadSource": "guardian_review"},
            {"thread_source": "memory_consolidation"}, {"threadSource": 3},
            {"source": "cli", "threadSource": None, "thread_source": "subagent"},
        ]
        for row in ignored:
            with self.subTest(row=row):
                self.assertTrue(connectors._ignored_thread(row))
        allowed = [
            {}, {"source": "cli"}, {"source": "VSCode"}, {"source": "cli", "threadSource": "user"},
            {"source": {"custom": "atlas"}}, {"source": {"custom": "chatgpt"}},
            {"source": None, "threadSource": None},
        ]
        for row in allowed:
            with self.subTest(row=row):
                self.assertFalse(connectors._ignored_thread(row))

    def test_capability_fallback_repeats_initialize_without_experimental_api(self):
        log, pid_path = self.prepare({
            "initialize": [
                {"error": {"code": -32602, "message": "unknown field `capabilities`"}},
                {"result": {"userAgent": "old-server/0.1.0"}},
            ],
            "thread/list": [{"result": {"data": [], "nextCursor": None}}],
        })
        with self.launch():
            result = list(connectors.codex_messages(self.root, self.now))
        self.assertEqual(result, [])
        requests = self.requests(log)
        self.assertEqual([request.get("method") for request in requests], [
            "initialize", "initialize", "initialized", "thread/list"])
        self.assertIs(requests[0]["params"]["capabilities"]["experimentalApi"], True)
        self.assertEqual(requests[1]["params"], {"clientInfo": {
            "name": "patchcue", "title": "Dawnfold", "version": connectors.__version__}})
        self.assertTrue(_wait_dead(self.read_pid(pid_path)))

    def test_malformed_frames_notifications_and_stale_responses_are_ignored(self):
        log, pid_path = self.prepare({
            "initialize": [{
                "stale": True,
                "raw_before": ["not json after init",
                               {"method": "turn/started", "params": {"threadId": "t-good"}}],
                "result": {"userAgent": "fixture/0.1.0"},
            }],
            "thread/list": [{
                "stale": True,
                "result": {"data": [self.thread("t-good")], "nextCursor": None},
            }],
            "thread/turns/list": [{
                "raw_before": [
                    "{broken json",
                    {"id": 2, "method": "item/agentMessage/delta", "params": {}},
                ],
                "result": {"data": [_user_turn("t1", self.now - 5, "after noise")],
                           "nextCursor": None},
            }],
        }, raw=["{broken startup", "[1, 2]", "null", ""])
        with self.launch():
            result = list(connectors.codex_messages(self.root, self.now))
        self.assertEqual(result, [("after noise", self.now - 5)])
        requests = self.requests(log)
        self.assertEqual([request.get("method") for request in requests], [
            "initialize", "initialized", "thread/list", "thread/turns/list"])
        self.assertTrue(_wait_dead(self.read_pid(pid_path)))

    def test_unmaterialized_thread_is_skipped_but_unrelated_error_fails(self):
        log, pid_path = self.prepare({
            "initialize": [{"result": {"userAgent": "fixture/0.1.0"}}],
            "thread/list": [{"result": {"data": [
                self.thread("t-empty"), self.thread("t-good", updatedAt=self.now - 30)],
                "nextCursor": None}}],
            "thread/turns/list": [
                {"error": {"code": -32600, "message": "no rollout found for thread id t-empty"}},
                {"result": {"data": [_user_turn("g1", self.now - 5, "kept")],
                            "nextCursor": None}},
            ],
        })
        with self.launch():
            result = list(connectors.codex_messages(self.root, self.now))
        self.assertEqual(result, [("kept", self.now - 5)])
        requests = self.requests(log)
        self.assertEqual([request.get("method") for request in requests], [
            "initialize", "initialized", "thread/list", "thread/turns/list", "thread/turns/list"])
        self.assertEqual([request["params"]["threadId"] for request in requests[3:]],
                         ["t-empty", "t-good"])
        self.assertTrue(_wait_dead(self.read_pid(pid_path)))

        log, pid_path = self.prepare({
            "initialize": [{"result": {"userAgent": "fixture/0.1.0"}}],
            "thread/list": [{"result": {"data": [self.thread("t-good")], "nextCursor": None}}],
            "thread/turns/list": [
                {"error": {"code": -32600, "message": "unrelated protocol failure"}}],
        })
        with self.launch(deadline=2.0), self.assertRaises(Invalid):
            list(connectors.codex_messages(self.root, self.now))
        self.assertTrue(_wait_dead(self.read_pid(pid_path)))

    def test_failures_are_invalid_and_shut_the_child_down(self):
        cases = [
            {"result": {"data": "not-a-list"}},
            {"raw": "not-json-at-all"},
        ]
        for spec in cases:
            with self.subTest(spec=spec):
                log, pid_path = self.prepare({
                    "initialize": [{"result": {"userAgent": "fixture/0.1.0"}}],
                    "thread/list": [spec],
                })
                started = time.monotonic()
                with self.launch(deadline=1.0), self.assertRaises(Invalid):
                    list(connectors.codex_messages(self.root, self.now))
                self.assertLess(time.monotonic() - started, 6.0)
                self.assertTrue(_wait_dead(self.read_pid(pid_path)),
                                "child process survived failed sync")
                self.assertEqual([request.get("method") for request in self.requests(log)],
                                 ["initialize", "initialized", "thread/list"])

        log, pid_path = self.prepare({
            "initialize": [{"result": {"userAgent": "fixture/0.1.0"}}],
            "thread/list": [{"error": {"code": -32600, "message": "unrelated protocol failure"}}],
        })
        with self.launch(), self.assertRaises(Invalid):
            list(connectors.codex_messages(self.root, self.now))
        self.assertTrue(_wait_dead(self.read_pid(pid_path)))

    def test_bounded_deadline_interrupts_hung_handshake_or_turns_and_stops_child(self):
        for stage in ("initialize", "thread/turns/list"):
            with self.subTest(stage=stage):
                handlers = {
                    "initialize": [{"result": {"userAgent": "fixture/0.1.0"}}],
                    "thread/list": [{"result": {"data": [self.thread("t-hung")],
                                                "nextCursor": None}}],
                    "thread/turns/list": [{"hang": True}],
                }
                if stage == "initialize":
                    handlers["initialize"] = [{"hang": True}]
                log, pid_path = self.prepare(handlers)
                started = time.monotonic()
                with self.launch(deadline=1.0), self.assertRaises(Invalid) as raised:
                    list(connectors.codex_messages(self.root, self.now))
                self.assertIn("timed out", str(raised.exception))
                self.assertLess(time.monotonic() - started, 6.0)
                self.assertTrue(_wait_dead(self.read_pid(pid_path)),
                                "hung child process survived timeout")
                expected = (["initialize"] if stage == "initialize" else
                            ["initialize", "initialized", "thread/list", "thread/turns/list"])
                self.assertEqual([request.get("method") for request in self.requests(log)], expected)

    def test_windows_launch_prefers_native_and_resolves_npm_shims(self):
        shim_dir, native_dir = self.base / "win-shim", self.base / "win-native"
        _touch(shim_dir / "codex.cmd", "@echo off\n")
        native_exe = _touch(native_dir / "codex.exe", "")
        with patch.dict(os.environ, {
                "PATH": f"{shim_dir}{os.pathsep}{native_dir}", "PATCHCUE_CODEX": ""}):
            self.assertEqual(connectors._codex_launch(windows=True), [str(native_exe)])

        prefix = self.base / "win-npm"
        shim = _touch(prefix / "codex.cmd", "@echo off\n")
        package = prefix / "node_modules" / "@openai" / "codex"
        _touch(package / "bin" / "codex.js", "// fixture\n")
        _touch(package / "package.json", '{"name": "@openai/codex"}')
        vendored = _touch(package / "node_modules" / "@openai" / "codex-win32-x64" / "vendor" /
                          "x86_64-pc-windows-msvc" / "bin" / "codex.exe", "")
        with (
            patch.dict(os.environ, {"PATH": str(prefix), "PATCHCUE_CODEX": ""}),
            patch.object(connectors.platform, "machine", return_value="AMD64"),
        ):
            self.assertEqual(connectors._codex_launch(windows=True), [str(vendored)])
        with (
            patch.dict(os.environ, {"PATH": str(prefix), "PATCHCUE_CODEX": str(shim)}),
            patch.object(connectors.platform, "machine", return_value="AMD64"),
        ):
            self.assertEqual(connectors._codex_launch(windows=True), [str(vendored)])

        arm_prefix = self.base / "win-npm-arm"
        _touch(arm_prefix / "codex.cmd", "@echo off\n")
        arm_package = arm_prefix / "node_modules" / "@openai" / "codex"
        _touch(arm_package / "bin" / "codex.js", "// fixture\n")
        arm_vendored = _touch(arm_prefix / "node_modules" / "@openai" / "codex-win32-arm64" /
                              "vendor" / "aarch64-pc-windows-msvc" / "codex" / "codex.exe", "")
        with (
            patch.dict(os.environ, {"PATH": str(arm_prefix), "PATCHCUE_CODEX": ""}),
            patch.object(connectors.platform, "machine", return_value="ARM64"),
        ):
            self.assertEqual(connectors._codex_launch(windows=True), [str(arm_vendored)])

        ps_dir = self.base / "win-ps1"
        ps1 = _touch(ps_dir / "codex.ps1", "# fixture\n")
        with patch.dict(os.environ, {"PATH": str(ps_dir), "PATCHCUE_CODEX": ""}):
            self.assertIsNone(connectors._codex_launch(windows=True))
        with patch.dict(os.environ, {"PATH": str(ps_dir), "PATCHCUE_CODEX": str(ps1)}):
            self.assertIsNone(connectors._codex_launch(windows=True))
        with patch.dict(os.environ, {"PATH": str(ps_dir), "PATCHCUE_CODEX": str(native_exe)}):
            self.assertEqual(connectors._codex_launch(windows=True), [str(native_exe)])

    @unittest.skipIf(os.name == "nt", "POSIX executable lookup is platform specific")
    def test_posix_launch_uses_override_or_path_lookup(self):
        posix_dir = self.base / "posix"
        posix_codex = _touch(posix_dir / "codex", "#!/bin/sh\n")
        with patch.dict(os.environ, {"PATH": str(posix_dir), "PATCHCUE_CODEX": ""}):
            self.assertEqual(connectors._codex_launch(windows=False), [str(posix_codex)])
        with patch.dict(os.environ, {"PATH": "", "PATCHCUE_CODEX": "/opt/codex/bin/codex"}):
            self.assertEqual(connectors._codex_launch(windows=False), ["/opt/codex/bin/codex"])


if __name__ == "__main__":
    unittest.main()
