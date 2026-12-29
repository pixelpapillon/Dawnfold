import json
import os
import tempfile
import threading
import unittest
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from patchcue import connectors
from patchcue.core import Invalid


NOW = 1_798_460_000


def make_row(root, text, at, uid=None, **extra):
    row = {
        "type": "user",
        "cwd": str(root),
        "timestamp": datetime.fromtimestamp(at, UTC).isoformat(),
        "message": {"role": "user", "content": [{"type": "text", "text": text}]},
    }
    if uid is not None:
        row["uuid"] = uid
    row.update(extra)
    return row


def write_jsonl(path, rows=(), mtime=None, tail=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(json.dumps(row, ensure_ascii=False) for row in rows)
    if rows:
        text += "\n"
    path.write_text(text + tail, encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def read_messages(root, homes, lines=None, stopping=None):
    with ExitStack() as stack:
        stack.enter_context(patch.object(connectors, "_claude_homes",
                                         return_value=[Path(home) for home in homes]))
        if lines is not None:
            stack.enter_context(patch.object(connectors, "_claude_lines", side_effect=lines))
        if stopping is None:
            return list(connectors.claude_messages(str(root), NOW))
        return list(connectors.claude_messages(str(root), NOW, stopping))


def counting_lines(calls):
    original = connectors._claude_lines

    def counted(path):
        calls.append(path)
        return original(path)

    return counted


class ClaudeContinuity(unittest.TestCase):
    def test_name_encoding_and_hashed_folders_use_validated_cwd(self):
        self.assertEqual(connectors._claude_name("/tmp/📁proj"), "-tmp---proj")
        with (
            patch.object(connectors, "CLAUDE_PROJECT_LIMIT", 12),
            tempfile.TemporaryDirectory() as tmp,
        ):
            base = Path(tmp).resolve()
            shared = base / "shared-prefix-folder-name"
            root = shared / "long-segment-name"
            other = shared / "other-segment-name"
            root.mkdir(parents=True)
            other.mkdir()
            home = base / "home" / "projects"
            prefix = connectors._claude_name(str(root))[:12]
            self.assertEqual(prefix, connectors._claude_name(str(other))[:12])
            write_jsonl(home / f"{prefix}-hash-root" / "session.jsonl", [
                make_row(other, "other project noise", NOW - 20, "u-other-1"),
                make_row(root, "approved long prompt", NOW - 10, "u-root"),
                make_row(str(root) + "-sibling", "prefix sibling noise", NOW - 6, "u-sibling"),
            ], mtime=NOW - 10)
            write_jsonl(home / f"{prefix}-hash-other" / "session.jsonl", [
                make_row(other, "other project prompt", NOW - 4, "u-other-2"),
            ], mtime=NOW - 5)
            self.assertEqual(read_messages(root, [home]),
                             [("approved long prompt", NOW - 10)])
            self.assertCountEqual(read_messages(other, [home]), [
                ("other project noise", NOW - 20),
                ("other project prompt", NOW - 4),
            ])

    def test_explicit_home_override_ignores_default_and_isolated_helper_is_scanned_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base / "project"
            root.mkdir()
            config = base / "config"
            config.mkdir()
            local = base / "local"
            isolated = local / "PatchCue" / "claude-deepseek"
            name = connectors._claude_name(str(root))
            write_jsonl(isolated / "projects" / name / "isolated.jsonl", [
                make_row(root, "credential-free isolated prompt", NOW - 3, "iso-1"),
            ])
            (isolated / ".credentials.json").write_text('{"token": "synthetic"}', encoding="utf-8")
            (isolated / "history.jsonl").write_text(
                json.dumps(make_row(root, "history noise", NOW - 2, "hist-1")) + "\n",
                encoding="utf-8",
            )
            fake_home = base / "fake-home"
            write_jsonl(fake_home / ".claude" / "projects" / name / "session.jsonl", [
                make_row(root, "explicit override noise", NOW - 1, "home-noise"),
            ])
            calls = []
            expected = [("credential-free isolated prompt", NOW - 3)]
            env = {"CLAUDE_CONFIG_DIR": str(config), "LOCALAPPDATA": str(local)}
            with (
                patch.dict(os.environ, env),
                patch.object(Path, "home", return_value=fake_home),
                patch.object(connectors, "_claude_lines", side_effect=counting_lines(calls)),
            ):
                self.assertEqual(list(connectors.claude_messages(str(root), NOW)), expected)
            self.assertEqual(len(calls), 1)

            calls.clear()
            env["CLAUDE_CONFIG_DIR"] = str(isolated)
            with (
                patch.dict(os.environ, env),
                patch.object(connectors, "_claude_lines", side_effect=counting_lines(calls)),
            ):
                self.assertEqual(list(connectors.claude_messages(str(root), NOW)), expected)
            self.assertEqual(len(calls), 1)

            calls.clear()
            env = {"CLAUDE_CONFIG_DIR": "", "LOCALAPPDATA": str(local)}
            with (
                patch.dict(os.environ, env),
                patch.object(Path, "home", side_effect=RuntimeError("no home")),
                patch.object(connectors, "_claude_lines", side_effect=counting_lines(calls)),
            ):
                self.assertEqual(list(connectors.claude_messages(str(root), NOW)), expected)
            self.assertEqual(len(calls), 1)

    def test_homes_preserve_override_expand_user_and_isolated_path(self):
        config = Path(tempfile.gettempdir()) / "synthetic-config"
        local = Path(tempfile.gettempdir()) / "synthetic-local"
        with (
            patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(config), "LOCALAPPDATA": str(local)}),
            patch.object(Path, "home", side_effect=RuntimeError("unused")),
        ):
            self.assertEqual(list(connectors._claude_homes()), [
                config / "projects",
                local / "PatchCue" / "claude-deepseek" / "projects",
            ])
        with patch.dict(os.environ, {
            "CLAUDE_CONFIG_DIR": "~/synthetic-claude",
            "LOCALAPPDATA": str(local),
            "HOME": str(config),
            "USERPROFILE": str(config),
        }):
            self.assertEqual(list(connectors._claude_homes()), [
                config / "synthetic-claude" / "projects",
                local / "PatchCue" / "claude-deepseek" / "projects",
            ])

    def test_rotated_transcripts_and_duplicate_uuid_are_read_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base / "project"
            root.mkdir()
            home = base / "home" / "projects"
            folder = home / connectors._claude_name(str(root))
            first = make_row(root, "first prompt", NOW - 30, "u-1")
            second = make_row(root, "rotated prompt", NOW - 20, "u-2")
            third = make_row(root, "current prompt", NOW - 10, "u-3")
            fourth = make_row(root, "appended prompt", NOW - 5, "u-4")
            write_jsonl(folder / "session.jsonl", [first, third], mtime=NOW - 100)
            write_jsonl(folder / "session.orphaned-1000-old.jsonl", [first, second],
                        mtime=NOW - 200)
            write_jsonl(folder / "session.jsonl.superseded-1000", [first], mtime=NOW - 300)
            before = sorted(path.name for path in folder.iterdir())
            result = read_messages(root, [home])
            self.assertCountEqual(result, [
                ("first prompt", NOW - 30),
                ("rotated prompt", NOW - 20),
                ("current prompt", NOW - 10),
            ])
            self.assertEqual(len(result), 3)
            self.assertEqual(sorted(path.name for path in folder.iterdir()), before)
            write_jsonl(folder / "session.jsonl", [first, third, fourth], mtime=NOW - 50)
            result = read_messages(root, [home])
            self.assertCountEqual(result, [
                ("first prompt", NOW - 30),
                ("rotated prompt", NOW - 20),
                ("current prompt", NOW - 10),
                ("appended prompt", NOW - 5),
            ])
            self.assertEqual(len(result), 4)

    def test_continuation_copy_without_uuid_is_deduped_by_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base / "project"
            root.mkdir()
            home = base / "home" / "projects"
            folder = home / connectors._claude_name(str(root))
            copied = make_row(root, "copied prefix", NOW - 20, sessionId="parent")
            own = make_row(root, "new suffix", NOW - 10, sessionId="child")
            fresh = make_row(root, "unrelated session", NOW - 10, sessionId="other")
            write_jsonl(folder / "parent.jsonl", [copied], mtime=NOW - 30)
            write_jsonl(folder / "child.jsonl", [copied, own], mtime=NOW - 20)
            write_jsonl(folder / "other.jsonl", [fresh], mtime=NOW - 10)
            result = read_messages(root, [home])
            self.assertCountEqual(result, [
                ("copied prefix", NOW - 20),
                ("new suffix", NOW - 10),
                ("unrelated session", NOW - 10),
            ])
            self.assertEqual(len(result), 3)

    def test_uuid_is_source_identity_for_same_text_and_cross_home_copies(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base / "project"
            root.mkdir()
            name = connectors._claude_name(str(root))
            home_a = base / "a" / "projects"
            home_b = base / "b" / "projects"
            first = make_row(root, "same words", NOW - 10, "u-1")
            second = make_row(root, "same words", NOW - 10, "u-2")
            third = make_row(root, "same words", NOW - 10, "u-3")
            write_jsonl(home_a / name / "one.jsonl", [first, second], mtime=NOW - 20)
            write_jsonl(home_b / name / "copy.jsonl", [first], mtime=NOW - 20)
            self.assertEqual(read_messages(root, [home_a, home_b]),
                             [("same words", NOW - 10)] * 2)
            write_jsonl(home_b / name / "copy.jsonl", [first, third], mtime=NOW - 20)
            self.assertEqual(read_messages(root, [home_a, home_b]),
                             [("same words", NOW - 10)] * 3)

    def test_distinct_session_ids_are_not_collapsed_by_text_and_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base / "project"
            root.mkdir()
            name = connectors._claude_name(str(root))
            home_a = base / "a" / "projects"
            home_b = base / "b" / "projects"
            write_jsonl(home_a / name / "one.jsonl", [
                make_row(root, "same words", NOW - 10, sessionId="s1"),
            ], mtime=NOW - 20)
            write_jsonl(home_b / name / "copy.jsonl", [
                make_row(root, "same words", NOW - 10, sessionId="s2"),
            ], mtime=NOW - 20)
            self.assertEqual(read_messages(root, [home_a, home_b]),
                             [("same words", NOW - 10), ("same words", NOW - 10)])

    def test_synthetic_and_tool_context_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base / "project"
            root.mkdir()
            home = base / "home" / "projects"
            folder = home / connectors._claude_name(str(root))
            rows = [
                make_row(root, "human prompt", NOW - 5, "u-ok"),
                make_row(root, "allowed human", NOW - 6, "u-allowed",
                         origin={"kind": "human"}, promptSource="queued", turnOrigin="user"),
            ]
            skipped = [
                {"isMeta": True}, {"isSidechain": True}, {"toolUseResult": {"stdout": "x"}},
                {"isCompactSummary": True}, {"isVisibleInTranscriptOnly": True},
                {"origin": {"kind": "system"}}, {"origin": "invalid"},
                {"promptSource": "tool"}, {"turnOrigin": "peer"},
            ]
            for index, extra in enumerate(skipped):
                rows.append(make_row(root, f"synthetic {index}", NOW - 5, f"u-syn-{index}", **extra))
            rows.extend([
                make_row(root, "nontext", NOW - 5, "u-nontext",
                         message={"role": "user", "content": [{"type": "text", "text": 123}]}),
                make_row(root, "tool result", NOW - 5, "u-tool",
                         message={"role": "user", "content": [{"type": "tool_result"}]}),
                make_row(base / "elsewhere", "wrong folder", NOW - 5, "u-other"),
            ])
            write_jsonl(folder / "session.jsonl", rows, mtime=NOW - 5)
            self.assertEqual(read_messages(root, [home]), [
                ("human prompt", NOW - 5),
                ("allowed human", NOW - 6),
            ])

    def test_missing_and_empty_folders_are_empty_but_denied_folder_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base / "project"
            root.mkdir()
            home = base / "home" / "projects"
            name = connectors._claude_name(str(root))
            self.assertEqual(read_messages(root, [home]), [])
            folder = home / name
            folder.mkdir(parents=True)
            self.assertEqual(read_messages(root, [home]), [])
            write_jsonl(folder / "session.jsonl", [
                make_row(root, "reachable", NOW - 5, "u-1"),
            ], mtime=NOW - 10)
            self.assertEqual(read_messages(root, [home]), [("reachable", NOW - 5)])

            def deny(path):
                raise PermissionError("denied")

            with self.assertRaises(OSError):
                read_messages(root, [home], lines=deny)

            original = Path.iterdir

            def deny_folder(path):
                if path == folder:
                    raise PermissionError("denied")
                return original(path)

            with (
                patch.object(Path, "iterdir", new=deny_folder),
                self.assertRaises(OSError),
            ):
                read_messages(root, [home])

    def test_hashed_scan_is_bounded_and_fails_closed_when_unverifiable(self):
        self.assertEqual(connectors.CLAUDE_PROJECT_LIMIT, 200)
        self.assertEqual(connectors.CLAUDE_PREFIX_CANDIDATES, 32)
        self.assertEqual(connectors.CLAUDE_PREFIX_FILES, 12)
        with (
            patch.object(connectors, "CLAUDE_PROJECT_LIMIT", 12),
            patch.object(connectors, "CLAUDE_PREFIX_CANDIDATES", 3),
            patch.object(connectors, "CLAUDE_PREFIX_FILES", 2),
            tempfile.TemporaryDirectory() as tmp,
        ):
            base = Path(tmp).resolve()
            shared = base / "shared-prefix-folder-name"
            root = shared / "long-segment-name"
            other = shared / "other-segment-name"
            root.mkdir(parents=True)
            other.mkdir()
            home = base / "home" / "projects"
            prefix = connectors._claude_name(str(root))[:12]
            for index in range(5):
                for number in range(2):
                    write_jsonl(home / f"{prefix}-{index:02d}" / f"{number}.jsonl", [
                        make_row(other, f"noise {index} {number}", NOW - 5,
                                 f"u-{index}-{number}"),
                    ], mtime=NOW - 10 - index)
            reads = []
            with (
                patch.object(connectors, "_claude_lines", side_effect=counting_lines(reads)),
                self.assertRaises(Invalid),
            ):
                read_messages(root, [home])
            self.assertEqual(len(reads), 2)

    def test_prefix_error_is_skipped_when_verified_and_raised_when_alone(self):
        with (
            patch.object(connectors, "CLAUDE_PROJECT_LIMIT", 12),
            tempfile.TemporaryDirectory() as tmp,
        ):
            base = Path(tmp).resolve()
            shared = base / "shared-prefix-folder-name"
            root = shared / "long-segment-name"
            root.mkdir(parents=True)
            home = base / "home" / "projects"
            prefix = connectors._claude_name(str(root))[:12]
            good = home / f"{prefix}-good"
            bad = home / f"{prefix}-bad"
            write_jsonl(good / "session.jsonl", [
                make_row(root, "verified", NOW - 5, "u-good"),
            ], mtime=NOW - 10)
            write_jsonl(bad / "session.jsonl", [
                make_row(root, "unreadable", NOW - 4, "u-bad"),
            ], mtime=NOW - 20)
            original = connectors._claude_lines

            def deny_bad(path):
                if Path(path).parent == bad:
                    raise PermissionError("denied")
                return original(path)

            with patch.object(connectors, "_claude_lines", side_effect=deny_bad):
                self.assertEqual(read_messages(root, [home]), [("verified", NOW - 5)])
                good.rename(base / "moved")
                with self.assertRaises(OSError):
                    read_messages(root, [home])

    def test_tail_window_partial_line_and_append_recovery(self):
        with (
            patch.object(connectors, "FILE_TAIL", 4096),
            tempfile.TemporaryDirectory() as tmp,
        ):
            base = Path(tmp).resolve()
            root = base / "project"
            root.mkdir()
            home = base / "home" / "projects"
            folder = home / connectors._claude_name(str(root))
            folder.mkdir(parents=True)
            first = make_row(root, "first complete", NOW - 20, "u-1")
            second = make_row(root, "second complete", NOW - 10, "u-2")
            first_line = json.dumps(first, ensure_ascii=False)
            second_line = json.dumps(second, ensure_ascii=False)
            path = folder / "session.jsonl"
            path.write_text("x" * 6000 + "\n" + first_line + "\n" + second_line[:15],
                            encoding="utf-8")
            os.utime(path, (NOW - 5, NOW - 5))
            self.assertEqual(read_messages(root, [home]), [("first complete", NOW - 20)])
            path.write_text("x" * 6000 + "\n" + first_line + "\n" + second_line + "\n",
                            encoding="utf-8")
            os.utime(path, (NOW - 5, NOW - 5))
            self.assertEqual(read_messages(root, [home]),
                             [("first complete", NOW - 20), ("second complete", NOW - 10)])

    def test_stopping_event_skips_work_before_any_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base / "project"
            root.mkdir()
            home = base / "home" / "projects"
            stopping = threading.Event()
            stopping.set()
            with patch.object(connectors, "_claude_lines", side_effect=AssertionError("read")):
                self.assertEqual(read_messages(root, [home], stopping=stopping), [])


if __name__ == "__main__":
    unittest.main()
