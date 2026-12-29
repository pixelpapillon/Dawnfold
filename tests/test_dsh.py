import json
import unittest

from patchcue.core import Invalid
from patchcue.dsh import MAX_LOG_BYTES, user_events, user_messages

HEADER = {"type": "session", "version": 4, "id": "local-session", "createdAt": 1000}


def log(*events, header=HEADER):
    return "\n".join(json.dumps(record) for record in (header, *events)) + "\n"


def event(seq, kind, data, **metadata):
    return {"seq": seq, "time": 1000 + seq, "type": kind, "data": data, **metadata}


def user(seq, source, *content, operation="append"):
    return event(
        seq, "user/message",
        {"id": f"user-{seq}", "role": "user", "source": source, "content": list(content)},
        surfaceOp=operation,
    )


def text(value):
    return {"type": "text", "text": value}


class DeepSeekHarnessImport(unittest.TestCase):
    def test_only_human_appended_text(self):
        human = {"kind": "user"}
        raw = log(
            event(0, "turn/start", {"turn": 1}),
            user(1, human, text("轨道交通"), {"type": "image"}, text("metro"),
                 {"type": "plugin:vendor", "data": {"text": "hidden nested block"}}),
            user(2, {"kind": "plugin", "plugin": "time-context"}, text("plugin context")),
            user(3, {"kind": "model", "provider": "fixture", "model": "fixture"}, text("model input")),
            event(4, "tool/result", {"content": [text("tool result")]}),
            event(5, "assistant/message", {"content": [text("assistant text")]}),
            user(6, human, text("replacement"), operation="replace"),
            user(7, human, text("  ")),
            user(8, human, text("Different message")),
        )
        self.assertEqual(
            list(user_messages("\ufeff" + raw.replace("\n", "\r\n"))),
            ["轨道交通\nmetro", "Different message"],
        )

    def test_human_event_times_are_unix_milliseconds(self):
        human = user(1, {"kind": "user"}, text("测试与验收"))
        human["time"] = 1798506000123
        plugin = user(2, {"kind": "plugin"}, text("新闻"))
        self.assertEqual(list(user_events(log(human, plugin))), [("测试与验收", 1798506000)])

    def test_requires_export_header_and_known_version(self):
        with self.assertRaises(Invalid):
            list(user_messages(json.dumps(user(1, {"kind": "user"}, text("message")))))
        for version in (3, 4.0, 5):
            with self.subTest(version=version), self.assertRaisesRegex(Invalid, "version"):
                list(user_messages(log(header={**HEADER, "version": version})))
        self.assertEqual(list(user_messages(log())), [])

    def test_rejects_bad_records_without_leaking_content(self):
        malformed = (
            log() + '{"secret-input":',
            log(user(1, {"kind": "user"}, text(12))),
            log(user(1, "user", text("secret-input"))),
            log(event(1, "turn/start", {}), event(1, "turn/end", {})),
        )
        for raw in malformed:
            with self.subTest(raw_length=len(raw)):
                with self.assertRaises(Invalid) as error:
                    list(user_messages(raw))
                self.assertNotIn("secret-input", str(error.exception))

    def test_enforces_utf8_size_limit(self):
        with self.assertRaisesRegex(Invalid, "2 MiB"):
            list(user_messages("🚇" * (MAX_LOG_BYTES // 4 + 1)))
