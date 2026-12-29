"""Offline budget and hostile-process fixtures for the OpenCode connector.

Every check uses a temporary directory, a synthetic CLI script and synthetic
JSON rows. No real OpenCode install, account, service, transcript, credential
or network endpoint is touched.
"""

import inspect
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from patchcue import connectors
from patchcue.core import DAY, Invalid


NOW = 1_800_000_000

FAKE_OPENCODE = """
import json
import os
import subprocess
import sys
import tempfile
import time
from urllib.parse import parse_qs

NOW = 1800000000
route = sys.argv[-1]
path, _, query = route.partition("?")
params = parse_qs(query)
if route == "/slow":
    subprocess.Popen([sys.executable, "-c", "import time; time.sleep(8)"],
                     cwd=tempfile.gettempdir())
    sys.stdout.write("partial")
    sys.stdout.flush()
    sys.stderr.write("partial error\\n")
    sys.stderr.flush()
    time.sleep(8)
elif route == "/orphan":
    root = os.getcwd()
    helper = os.path.join(root, "orphan.py")
    subprocess.Popen([sys.executable, helper, os.path.join(root, "release")],
                     cwd=tempfile.gettempdir())
    print(json.dumps({"data": [{"ok": True}]}))
elif route == "/fail":
    sys.stderr.write("HTTP 503 Unavailable\\n")
    sys.exit(3)
elif route == "/malformed":
    sys.stdout.write('{"data": [')
elif route == "/binary":
    sys.stdout.buffer.write(b"\\xff\\xfe")
elif route == "/badshape":
    print(json.dumps({"data": {"id": "not-a-list"}}))
elif route == "/notobject":
    print(json.dumps([{"data": []}]))
elif route == "/empty":
    pass
elif route == "/huge":
    os.write(sys.stdout.fileno(), b'{"data":["')
    for _ in range(8):
        os.write(sys.stdout.fileno(), b"x" * 65536)
    os.write(sys.stdout.fileno(), b'"]}')
elif route == "/flood":
    while True:
        os.write(sys.stdout.fileno(), b"x" * 65536)
elif path == "/api/session":
    root = params.get("directory", [""])[0]
    session = {"id": "ses_fixture", "location": {"directory": root},
               "time": {"updated": (NOW - 30) * 1000}}
    print(json.dumps({"data": [session]}))
elif path.startswith("/api/session/") and path.endswith("/message"):
    message = {"id": "msg_fixture", "type": "user",
               "text": "I read about public transit.",
               "time": {"created": (NOW - 20) * 1000}}
    print(json.dumps({"data": [message]}))
else:
    print(json.dumps({"data": [{"ok": True}]}))
"""

ORPHAN_HELPER = """
import pathlib
import sys
import time

stop = pathlib.Path(sys.argv[1])
end = time.monotonic() + 10
while not stop.exists() and time.monotonic() < end:
    time.sleep(0.02)
"""


def install_fake_cli(root):
    """Write synthetic scripts and return the Python executable.

    ``_opencode_api`` runs ``[executable, "api", "GET", route]`` with
    ``cwd=root``. Using this interpreter as the executable runs the
    extensionless ``api`` script directly on every platform, without a
    ``.cmd`` or shell shim that would mangle query ampersands.
    """
    (root / "api").write_text(FAKE_OPENCODE.lstrip(), encoding="utf-8")
    (root / "orphan.py").write_text(ORPHAN_HELPER.lstrip(), encoding="utf-8")
    return sys.executable


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now


class OpenCodeFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "project"
        self.root.mkdir()
        self.executable = install_fake_cli(self.root)


class OpenCodeProcessBounds(OpenCodeFixture):
    def test_success_error_and_payload_validation_with_synthetic_cli(self):
        self.assertEqual(
            connectors._opencode_api(self.executable, str(self.root), "/ok", timeout=10),
            {"data": [{"ok": True}]})
        # Existing three-argument callers keep working with the default timeout.
        self.assertEqual(
            connectors._opencode_api(self.executable, str(self.root), "/ok"),
            {"data": [{"ok": True}]})

        with self.assertRaises(subprocess.CalledProcessError) as caught:
            connectors._opencode_api(self.executable, str(self.root), "/fail", timeout=10)
        self.assertEqual(caught.exception.returncode, 3)
        self.assertIn(b"HTTP 503", caught.exception.stderr)
        with self.assertRaises(connectors.UNAVAILABLE):
            connectors._opencode_api(self.executable, str(self.root), "/fail", timeout=10)

        for route in ("/malformed", "/binary", "/badshape", "/notobject", "/empty"):
            with self.subTest(route=route), self.assertRaises(Invalid) as caught:
                connectors._opencode_api(self.executable, str(self.root), route, timeout=10)
            self.assertEqual(str(caught.exception), "OpenCode returned an unexpected response.")

    def test_oversized_response_is_rejected_and_flooding_child_is_stopped(self):
        with patch.object(connectors, "OPENCODE_RESPONSE_LIMIT", 64 * 1024):
            started = time.monotonic()
            with self.assertRaises(Invalid):
                connectors._opencode_api(self.executable, str(self.root), "/huge", timeout=5)
            self.assertLess(time.monotonic() - started, 4.0)

            started = time.monotonic()
            with self.assertRaises(Invalid):
                connectors._opencode_api(self.executable, str(self.root), "/flood", timeout=5)
            self.assertLess(time.monotonic() - started, 4.0)

    def test_timeout_with_descendant_holding_pipes_is_bounded(self):
        started = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            connectors._opencode_api(self.executable, str(self.root), "/slow", timeout=0.5)
        elapsed = time.monotonic() - started
        self.assertGreaterEqual(elapsed, 0.4, f"returned after {elapsed:.2f}s")
        self.assertLess(elapsed, 0.5 + connectors.OPENCODE_CLEANUP + 1.0,
                        f"timeout cleanup took {elapsed:.2f}s")

    def test_orphan_descendant_cannot_hold_pipes_open(self):
        # The CLI prints a complete response and exits, but its helper keeps the
        # stdout/stderr write ends open. The connector must return on its own
        # bounded grace instead of waiting for EOF or the five-second timeout.
        started = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            connectors._opencode_api(self.executable, str(self.root), "/orphan", timeout=5)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 2.0, f"pipe holder blocked for {elapsed:.2f}s")
        # The POSIX process-group kill already removed the helper. On Windows a
        # dead parent cannot tree-kill it, so release it explicitly.
        (self.root / "release").write_text("1", encoding="utf-8")
        if os.name == "nt":
            time.sleep(0.3)

    def test_cli_is_spawned_without_shell_and_with_in_memory_pipes(self):
        with patch.object(connectors.subprocess, "Popen", wraps=subprocess.Popen) as popen:
            result = connectors._opencode_api(self.executable, str(self.root), "/ok", timeout=10)
        self.assertEqual(result, {"data": [{"ok": True}]})
        args, kwargs = popen.call_args
        self.assertEqual(args[0], [self.executable, "api", "GET", "/ok"])
        self.assertNotIn("shell", kwargs)
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertIs(kwargs["stdout"], subprocess.PIPE)
        self.assertIs(kwargs["stderr"], subprocess.PIPE)
        self.assertEqual(kwargs["bufsize"], 0)
        self.assertEqual(kwargs["cwd"], str(self.root))

    def test_windows_taskkill_cleanup_is_bounded_and_never_uses_shell(self):
        result = Mock(returncode=0)
        with (
            patch.object(connectors.os, "name", "nt"),
            patch.object(connectors.subprocess, "run", return_value=result) as run,
        ):
            process = Mock(pid=4242)
            connectors._stop_opencode(process)
            process.kill.assert_called_once_with()
            process.wait.assert_called_once_with(timeout=1)
            run.assert_called_once()
            args, kwargs = run.call_args
            self.assertEqual(args[0], ["taskkill", "/F", "/T", "/PID", "4242"])
            self.assertEqual(kwargs["timeout"], connectors.TASKKILL_TIMEOUT)
            self.assertIs(kwargs["check"], False)
            self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
            self.assertEqual(kwargs.get("shell", False), False)
            run.reset_mock()
            for pid in (0, -1, True, "4242", None):
                connectors._stop_opencode(Mock(pid=pid))
            run.assert_not_called()

    def test_posix_cleanup_kills_process_group(self):
        kill_signal = getattr(signal, "SIGKILL", 9)
        with (
            patch.object(connectors.os, "name", "posix"),
            patch.object(connectors.os, "killpg", create=True) as killpg,
            patch.object(connectors.signal, "SIGKILL", kill_signal, create=True),
        ):
            process = Mock(pid=4242)
            connectors._stop_opencode(process)
        killpg.assert_called_once_with(4242, kill_signal)
        process.kill.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=1)


class OpenCodeBudget(OpenCodeFixture):
    def test_cleanup_and_budget_constants_match_evidence(self):
        self.assertEqual(connectors.OPENCODE_SYNC_BUDGET, 47)
        self.assertEqual(connectors.OPENCODE_CLEANUP, 4)
        self.assertEqual(connectors.TASKKILL_TIMEOUT, 3)
        self.assertEqual(connectors.OPENCODE_MESSAGE_LIMIT, 200)
        self.assertEqual(connectors.OPENCODE_RESPONSE_LIMIT, 8 * 1024 * 1024)
        self.assertGreaterEqual(connectors.OPENCODE_CLEANUP, connectors.TASKKILL_TIMEOUT + 1)

    def test_shared_deadline_caps_calls_and_timeout_values(self):
        clock = FakeClock()
        calls = []
        session = {"id": "ses_one", "location": {"directory": str(self.root)},
                   "time": {"updated": (NOW - 60) * 1000}}

        def api(executable, root, route, timeout):
            calls.append((route, timeout))
            clock.now += timeout
            if route.startswith("/api/session?"):
                return {"data": [{**session, "id": f"ses_{index}"} for index in range(12)]}
            return {"data": []}

        with (
            patch.object(connectors, "time", clock),
            patch.object(connectors, "_opencode_executable", return_value="opencode"),
            patch.object(connectors, "_opencode_api", api),
            patch.object(connectors, "OPENCODE_SYNC_BUDGET", 20),
            patch.object(connectors, "OPENCODE_CLEANUP", 4),
            patch.object(connectors, "TIMEOUT", 7),
            self.assertRaises(subprocess.TimeoutExpired),
        ):
            list(connectors.opencode_messages(str(self.root), NOW))
        self.assertEqual([timeout for _, timeout in calls], [7, 7, 2])
        self.assertTrue(all(0 < timeout <= 7 for _, timeout in calls))
        self.assertEqual(clock.now, 16)
        self.assertLessEqual(clock.now + connectors.OPENCODE_CLEANUP, 20)
        self.assertEqual(len({route for route, _ in calls}), 3)

    def test_opencode_entry_point_signatures_are_preserved(self):
        signature = inspect.signature(connectors.opencode_messages)
        self.assertEqual(list(signature.parameters), ["root", "now"])
        self.assertIs(connectors.ADAPTERS["opencode"], connectors.opencode_messages)
        parameters = inspect.signature(connectors._opencode_api).parameters
        self.assertEqual(list(parameters), ["executable", "root", "route", "timeout"])
        self.assertIsNone(parameters["timeout"].default)

    def test_missing_cli_is_reported_before_launch(self):
        with (
            patch.object(connectors, "_opencode_executable", return_value=None),
            self.assertRaises(Invalid),
        ):
            list(connectors.opencode_messages(str(self.root), NOW))


class OpenCodePayloadContracts(OpenCodeFixture):
    def setUp(self):
        super().setUp()
        self.now = NOW

    def session(self, ident, directory=None, updated=None, archived=None, parent=None):
        times = {"created": (self.now - 3600) * 1000,
                 "updated": (self.now - 60) * 1000 if updated is None else updated}
        if archived is not None:
            times["archived"] = archived
        row = {"id": ident, "projectID": "prj_fixture", "title": ident,
               "location": {"directory": str(self.root) if directory is None else directory},
               "time": times}
        if parent is not None:
            row["parentID"] = parent
        return row

    def message(self, text, created):
        return {"id": "msg_fixture", "type": "user", "text": text, "time": {"created": created}}

    def listing_route(self, root, limit):
        params = urlencode({"directory": root, "archived": "false", "parentID": "null",
                            "limit": limit, "order": "desc"})
        return "/api/session?" + params

    def message_route(self, ident, limit):
        return (f"/api/session/{quote(ident, safe='')}/message?"
                f"type=user&order=desc&limit={limit}")

    def test_queries_filter_rows_and_keep_millisecond_units(self):
        now, root = self.now, str(self.root)
        listing = self.listing_route(root, connectors.SESSION_LIMIT)
        good_route = self.message_route("ses_good", connectors.TURN_LIMIT)
        boundary_route = self.message_route("ses_boundary", connectors.TURN_LIMIT)
        cutoff = now - connectors.KEEP_DAYS * DAY
        docs = {
            listing: {
                "data": [
                    self.session("ses_good"),
                    self.session("ses_subdir", directory=str(self.root / "sub")),
                    self.session("ses_sibling", directory=root + "-other"),
                    self.session("ses_archived", archived=(now - 10) * 1000),
                    self.session("ses_child", parent="ses_good"),
                    self.session("ses_stale", updated=(cutoff - 1) * 1000),
                    self.session("ses_seconds", updated=now - 50),
                    self.session("ses_text_time", updated=str(now * 1000)),
                    self.session("ses_bool_time", updated=True),
                    self.session("\ud800"),
                    self.session(""),
                    "not-an-object",
                    {"id": "ses_no_time", "location": {"directory": root}},
                    self.session("ses_boundary", updated=cutoff * 1000),
                ],
                "cursor": {"next": "ignored"},
            },
            good_route: {
                "data": [
                    self.message("I read about public transit.", (now - 90) * 1000),
                    {"id": "msg_assistant", "type": "assistant",
                     "time": {"created": (now - 80) * 1000}},
                    {"id": "msg_bad_time", "type": "user", "text": "skip",
                     "time": {"created": "x"}},
                    {"id": "msg_bool_time", "type": "user", "text": "skip",
                     "time": {"created": True}},
                    {"id": "msg_bad_text", "type": "user", "text": 42,
                     "time": {"created": (now - 70) * 1000}},
                    "not-an-object",
                    {"id": "msg_no_time", "type": "user", "text": "skip"},
                ],
                "cursor": {"previous": "ignored"},
            },
            boundary_route: {
                "data": [self.message("Astronomy notes.", (now - 70) * 1000)],
            },
        }
        calls = []

        def api(executable, directory, route, timeout=None):
            calls.append(route)
            return docs[route]

        with (
            patch.object(connectors, "_opencode_executable", return_value="opencode"),
            patch.object(connectors, "_opencode_api", api),
        ):
            turns = list(connectors.opencode_messages(root, now))
        self.assertEqual(turns, [
            ("I read about public transit.", now - 90),
            ("Astronomy notes.", now - 70),
        ])
        self.assertEqual(calls, [listing, good_route, boundary_route])
        self.assertEqual(parse_qs(urlsplit(calls[0]).query), {
            "directory": [root], "archived": ["false"], "parentID": ["null"],
            "limit": [str(connectors.SESSION_LIMIT)], "order": ["desc"]})
        for route in calls[1:]:
            self.assertEqual(parse_qs(urlsplit(route).query), {
                "type": ["user"], "order": ["desc"], "limit": [str(connectors.TURN_LIMIT)]})
            self.assertNotIn("cursor", route)

    def test_limits_are_clamped_to_evidence_bound_ranges(self):
        root = str(self.root)
        listing = self.listing_route(root, 1)
        messages = self.message_route("ses_limit", connectors.OPENCODE_MESSAGE_LIMIT)
        calls = []

        def api(executable, directory, route, timeout=None):
            calls.append(route)
            if route == listing:
                return {"data": [self.session("ses_limit")], "cursor": {}}
            return {"data": [self.message("Clamped limits.", self.now * 1000)]}

        with (
            patch.object(connectors, "SESSION_LIMIT", 0),
            patch.object(connectors, "TURN_LIMIT", 500),
            patch.object(connectors, "_opencode_executable", return_value="opencode"),
            patch.object(connectors, "_opencode_api", api),
        ):
            turns = list(connectors.opencode_messages(root, self.now))
        self.assertEqual(turns, [("Clamped limits.", self.now)])
        self.assertEqual(calls, [listing, messages])
        self.assertEqual(connectors.OPENCODE_MESSAGE_LIMIT, 200)

    def test_synthetic_cli_end_to_end_reads_a_session(self):
        with patch.object(connectors, "_opencode_executable", return_value=self.executable):
            turns = list(connectors.opencode_messages(str(self.root), self.now))
        self.assertEqual(turns, [("I read about public transit.", self.now - 20)])


if __name__ == "__main__":
    unittest.main()
