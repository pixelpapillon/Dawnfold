import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from patchcue.cli import main
from patchcue.core import ROOT, SAMPLE, iso


def cli(*params, stdin=None, code=0):
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "patchcue", *map(str, params)],
        check=False,
        cwd=ROOT.parent,
        input=stdin,
        text=True,
        capture_output=True,
        encoding="utf-8",
        timeout=15,
        env={**os.environ, "PYTHONUTF8": "1"},
    )
    if proc.returncode != code:
        raise AssertionError(proc.stderr)
    return proc.stdout + proc.stderr


class Commands(unittest.TestCase):
    def test_all_demo_scenarios(self):
        for name, n in [("all", 3), ("ssr", 3), ("hmr", 2), ("fixed", 1), ("quiet", 0)]:
            r = json.loads(cli("demo", "--scenario", name, "--json"))
            self.assertEqual(len(r["cards"]), n)
            self.assertIn("合成演示", r["mode"])

    def test_profile_and_replay(self):
        common = [
            "--codex",
            SAMPLE / "codex.jsonl",
            "--lock",
            SAMPLE / "package-lock.json",
            "--at",
            "2026-06-12T08:00:00Z",
        ]
        data = json.loads(cli("profile", *common))
        self.assertEqual(data["signals"][0]["features"], ["SSR"])
        report = json.loads(cli("brief", *common, "--feed", SAMPLE / "events.json", "--json"))
        self.assertEqual(report, json.loads(cli("demo", "--scenario", "ssr", "--json")))

    def test_html_delivery(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "demo.html"
            cli("demo", "--html", path)
            content = path.read_text(encoding="utf-8")
            self.assertEqual(content.count("<article>"), 3)
            self.assertNotIn("href=", content)
            self.assertIn("已存在", cli("demo", "--html", path, code=2))
            self.assertEqual(path.read_text(encoding="utf-8"), content)

    def test_capture_then_ack(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "active.db"
            snapshot = Path(td) / "feed.json"
            snapshot.write_text(
                json.dumps(
                    {
                        "synthetic": True,
                        "events": [
                            {
                                "kind": "release",
                                "project": "vite",
                                "version": "4.2.0",
                                "updated": iso(int(time.time()) - 90),
                                "text": "HMR",
                            }
                        ],
                    }
                )
            )
            data = json.dumps(
                {"hook_event_name": "UserPromptSubmit", "prompt": "Vite HMR private-customer-17"}
            )
            for tool in ("claude", "codex"):
                self.assertEqual(cli("capture", tool, "--state", db, stdin=data), "")
            brief = ("brief", "--state", db, "--feed", snapshot, "--json")
            result = cli(*brief)
            self.assertNotIn("private-customer-17", result)
            self.assertNotIn(b"private-customer-17", db.read_bytes())
            code = json.loads(result)["cards"][0]["id"]
            cli("ack", code, "--days", "2", "--state", db)
            self.assertEqual(json.loads(cli(*brief))["cards"], [])

    def test_capture_never_returns_blocking_verdict(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "hooks.db"
            result = cli("capture", "codex", "--state", db, stdin="SECRET-BROKEN")
            self.assertNotIn("SECRET-BROKEN", result)
            self.assertIn("Dawnfold", result)
            self.assertIn("usage", cli("capture", "claude"))

    def test_invalid_input_safe(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "SECRET-CUSTOMER"
            path.write_text('{"text": "SECRET-CUSTOMER"')
            self.assertNotIn("SECRET-CUSTOMER", cli("profile", "--work", path, code=2))
            path.write_text(
                '[projects.x]\nrepo="owner/repo?private=SECRET-CUSTOMER"\n[features]\nSSR=[]'
            )
            self.assertNotIn("SECRET-CUSTOMER", cli("sources", "--config", path, code=2))

    @patch("patchcue.sources.fetch", side_effect=TimeoutError)
    def test_all_sources_failed(self, fetch):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["brief", "--live", "releases", "--json"]), 3)
        self.assertIn("不可用", json.loads(buf.getvalue())["empty"])

    @patch("patchcue.cli.time.sleep", side_effect=[None, KeyboardInterrupt])
    @patch("patchcue.sources.fetch", return_value="[]")
    def test_watch_suppresses_unchanged(self, fetch, sleep):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["brief", "--live", "advisories", "--watch", "900", "--json"]), 130
            )
        self.assertEqual(len(buf.getvalue().splitlines()), 1)
        self.assertEqual(fetch.call_count, 2)

    def test_watch_rejects_short_interval(self):
        self.assertIn("900", cli("brief", "--live", "releases", "--watch", "5", code=2))

    def test_offline_has_no_network(self):
        with (
            patch("socket.socket.connect", side_effect=AssertionError),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(main(["demo"]), 0)
            self.assertEqual(main(["sources"]), 0)
