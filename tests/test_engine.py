import json
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from patchcue.core import DAY, SAMPLE, Catalog, Invalid, affected, lock_versions, read, timestamp
from patchcue.inputs import hook, turns, unique
from patchcue.rank import rank
from patchcue.sources import normalize, snapshot
from patchcue.state import State

NOW = timestamp("2026-06-12T08:00:00Z")
CAT = Catalog()
EVENTS = snapshot(SAMPLE / "events.json", CAT)[0]
VERSIONS = lock_versions(SAMPLE / "package-lock.json", CAT)[0]


def signals(text):
    return list(CAT.extract(text, NOW, "manual"))


def cards(text, versions=VERSIONS, events=EVENTS, hidden=()):
    return rank(events, signals(text), versions, CAT, NOW, hidden)


class Ranking(unittest.TestCase):
    def test_same_stack_different_work(self):
        ssr, hmr = cards("Vite 服务端渲染"), cards("Vite 热更新")
        self.assertEqual([x["kind"] for x in ssr], ["advisory", "release", "guide"])
        self.assertEqual([x["kind"] for x in hmr], ["advisory", "release"])
        self.assertIn("SSR", ssr[1]["title"])
        self.assertIn("HMR", hmr[1]["title"])
        self.assertNotEqual(ssr[1]["action"], hmr[1]["action"])

    def test_cold_start(self):
        self.assertEqual(cards("Vite", {}), [])
        self.assertEqual(cards("SSR", {}), [])
        self.assertEqual(cards("SSR. Vite cache", {}), [])
        self.assertEqual([c["kind"] for c in cards("")], ["advisory"])

    def test_work_and_news_ttls(self):
        work = signals("vite SSR")[0]
        for at in [NOW + 1, NOW - 7 * DAY - 1]:
            self.assertFalse(rank(EVENTS, [replace(work, at=at)], {}, CAT, NOW))
        for at in [NOW + 1, NOW - 14 * DAY - 1]:
            self.assertFalse(cards("vite SSR", {}, [replace(EVENTS[0], at=at)]))

    def test_updated_and_nested_versions(self):
        self.assertEqual(
            cards("Vite SSR", {"vite": ["4.1.0"], "vitest": ["1.1.2"]})[0]["kind"], "guide"
        )
        versions = {"vite": ["3.0.0", "5.0.0"], "vitest": ["1.0.0", "1.1.1", "1.1.2"]}
        result = cards("Vite SSR", versions)
        self.assertEqual(result[0]["evidence"]["local"], ["1.0.0", "1.1.1"])
        self.assertIn("3.0.0", result[1]["reason"])

    def test_no_spam_and_score_explanation(self):
        result = cards("Vite HMR。Playwright WebKit timeout。Codex MCP")
        self.assertEqual(len(result), 3)
        self.assertEqual(result[1]["kind"], "issue")
        self.assertTrue(all(sum(c["points"].values()) == c["score"] for c in result))
        self.assertEqual(
            result,
            cards("Vite HMR。Playwright WebKit timeout。Codex MCP", events=list(reversed(EVENTS))),
        )

    def test_consecutive_releases(self):
        first = EVENTS[0]
        second = replace(EVENTS[1], features=first.features, at=NOW)
        batch = [first, second, first]
        chosen = cards("Vite SSR", {}, batch)
        self.assertEqual(len(chosen), 1)
        self.assertEqual(chosen[0]["url"], second.url)
        self.assertFalse(cards("Vite SSR", {}, batch, {chosen[0]["id"]}))

    def test_future_release_does_not_hide_valid_result(self):
        newer = replace(EVENTS[0], at=NOW + 1)
        self.assertEqual(
            cards("Vite SSR", {}, [EVENTS[0], newer])[0]["updated"], "2026-06-11T18:30:00Z"
        )

    def test_numeric_comparisons(self):
        self.assertTrue(affected("1.2.0", ">= 1.2.0, < 1.10.0"))
        self.assertFalse(affected("1.10.0", ">= 1.2.0, < 1.10.0"))
        self.assertTrue(affected("1.0.0", "=1.0.0"))
        for expr in ["< 1.0", ">=1.0.0 || <0.1.1", "^2.0.0", "01.0.0", "<1.0.0-rc", "*"]:
            with self.assertRaises(Invalid):
                affected("1.0.0", expr)

    def test_unsupported_cannot_be_promoted(self):
        for tag in ("4.1.0-rc.1", "4.1.0+dev", "../foo", "4.1"):
            with self.assertRaises(Invalid):
                normalize(
                    {
                        "kind": "release",
                        "version": tag,
                        "project": "vite",
                        "updated": "2026-06-11T00:00:00Z",
                    },
                    CAT,
                )

    def test_lock_nested_package_and_alias(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test"
            path.write_text(
                json.dumps(
                    {
                        "lockfileVersion": 2,
                        "packages": {
                            "node_modules/vite": {"version": "8.0.0"},
                            "node_modules/a/node_modules/vite": {"version": "4.0.0"},
                            "node_modules/playwright": {"name": "other", "version": "5.0.0"},
                            "node_modules/vitest": {"version": "^1.0.0"},
                        },
                    }
                )
            )
            self.assertEqual(lock_versions(path, CAT), ({"vite": ["4.0.0", "8.0.0"]}, 2))


class Inputs(unittest.TestCase):
    def test_synthetic_adapters(self):
        for tool, term in [("codex", "SSR"), ("claude", "WebKit"), ("opencode", "MCP")]:
            suffix = ".json" if tool == "opencode" else ".jsonl"
            data = list(turns(read(SAMPLE / (tool + suffix)), tool))
            self.assertEqual(len(data), 1)
            self.assertIn(term, data[0][0])
            self.assertTrue(NOW - 7 * DAY < data[0][1] <= NOW)

    def test_hooks(self):
        for source in ("codex", "claude"):
            data = {
                "hook_event_name": "UserPromptSubmit",
                "prompt": "Codex MCP",
                "cwd": "/tmp/Playwright WebKit",
            }
            self.assertEqual(hook(json.dumps(data), source, CAT, NOW)[0].features, ("MCP",))
            data["hook_event_name"] = "PreToolUse"
            with self.assertRaises(Invalid):
                hook(json.dumps(data), source, CAT, NOW)

    def test_claude_excludes_system_and_sidechains(self):
        message = {
            "type": "user",
            "timestamp": "2026-06-11T05:26:00Z",
            "message": {"role": "user", "content": "Vite HMR"},
        }
        for flag in ("isMeta", "isSidechain", "toolUseResult", "isCompactSummary"):
            self.assertEqual(list(turns(json.dumps({**message, flag: True}), "claude")), [])

    def test_opencode_legacy(self):
        raw = json.dumps(
            {
                "messages": [
                    {
                        "info": {"role": "user", "time": {"created": NOW * 1000}},
                        "parts": [
                            {"type": "text", "text": "Vite HMR"},
                            {"type": "text", "text": "Codex MCP", "synthetic": True},
                        ],
                    }
                ]
            }
        )
        self.assertEqual(list(turns(raw, "opencode")), [("Vite HMR", NOW)])

    def test_no_task_contamination(self):
        for line in (
            "invite SSR",
            "token=Vite HMR",
            "https://site/Vite HMR",
            "\x60\x60\x60Vite SSR\x60\x60\x60",
        ):
            self.assertFalse(signals(line))
        self.assertEqual(signals("排查Vite热更新")[0].features, ("HMR",))
        self.assertEqual(len(unique(signals("Vite SSR。Vite SSR"))), 1)

    def test_explicit_exclusion(self):
        for line in ("Vite 不看 HMR，只查 SSR", "Vite ignore hot reload, check SSR"):
            self.assertEqual(signals(line)[0].features, ("SSR",))
        self.assertEqual(signals("Vite HMR 没起作用")[0].features, ("HMR",))

    def test_workspace_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            data = {"hook_event_name": "UserPromptSubmit", "prompt": "Vite HMR"}
            for cwd, expected in [(directory, 1), (directory + "-other", 0), ("", 0)]:
                data["cwd"] = cwd
                self.assertEqual(
                    len(hook(json.dumps(data), "codex", CAT, NOW, directory)), expected
                )

    def test_refuse_unrelated_db(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "other.db"
            client = sqlite3.connect(path)
            client.execute("CREATE TABLE existing(x)")
            client.close()
            before = path.read_bytes()
            with self.assertRaises(Invalid):
                State(path)
            self.assertEqual(before, path.read_bytes())

    def test_stored_data_is_minimal_and_expires(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "private.db"
            state = State(path)
            try:
                state.record(signals("Vite SSR token=verySecret /private/foo"), NOW)
                state.hide("123456789abc", 1, NOW)
                self.assertEqual(len(list(state.signals(CAT, NOW))), 1)
                self.assertNotIn(b"verySecret", path.read_bytes())
                self.assertNotIn(b"/private/foo", path.read_bytes())
                self.assertTrue(state.hidden(NOW))
                self.assertFalse(state.hidden(NOW + DAY))
                self.assertFalse(list(state.signals(CAT, NOW + 8 * DAY)))
            finally:
                state.close()
