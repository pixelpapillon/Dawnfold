"""Focused offline regression tests for the vNext evidence slice."""

import dataclasses
import json
import unittest
from unittest.mock import patch

from patchcue import editor_tasks, editorial, evidence, model_gateway, model_settings
from patchcue.core import Invalid


def version(ident, day, title, summary, **extra):
    story = {
        "id": ident,
        "title": title,
        "summary": summary,
        "url": f"https://example.invalid/{ident}",
        "source": "wire",
        "topics": ["world"],
        "at": 1000,
        "day": day,
        "kind": "article",
        "truncated": False,
    }
    story.update(extra)
    return story


class EvidenceCompare(unittest.TestCase):
    def test_updated_keeps_whole_blocks_context_and_public_projection(self):
        before = version(
            "old", "2026-12-29", "Rail line update",
            "The rail line closed after flooding. Buses replaced trains.",
            project="private-project", note="private-note", prompt="private-prompt",
        )
        after = version(
            "new", "2026-12-30", "Rail line update",
            "The rail line did not reopen after flooding. Buses replaced trains.",
            project="private-project", note="private-note", prompt="private-prompt",
        )
        result = evidence.compare(before, after)
        self.assertEqual(result["status"], "updated")
        self.assertEqual(result["changes"], [{
            "before": "The rail line closed after flooding.",
            "after": "The rail line did not reopen after flooding.",
        }])
        self.assertIn("not", result["changes"][0]["after"])
        self.assertEqual(result["before"]["day"], "2026-12-29")
        self.assertEqual(result["after"]["day"], "2026-12-30")
        public = json.dumps([result["before"], result["after"]])
        for marker in ("private-project", "private-note", "private-prompt"):
            self.assertNotIn(marker, public)
        # The caller's dictionaries are not mutated.
        self.assertIn("project", before)
        self.assertIn("project", after)

    def test_duplicate_and_insufficient_states_have_no_invented_changes(self):
        before = version("old", "2026-12-29", "Canal update", "The canal opened on Monday.")
        after = version("new", "2026-12-30", "Canal update", "  The canal opened on Monday.  ")
        duplicate = evidence.compare(before, after)
        self.assertEqual(duplicate["status"], "duplicate")
        self.assertEqual(duplicate["changes"], [])

        missing = evidence.compare(None, after)
        self.assertEqual(missing["status"], "insufficient")
        self.assertIsNone(missing["before"])
        self.assertEqual(missing["changes"], [])
        self.assertIn("No earlier", missing["reason"])

        truncated = evidence.compare(dict(before, truncated=True), after)
        self.assertEqual(truncated["status"], "insufficient")
        self.assertIn("truncated", truncated["reason"])
        self.assertEqual(truncated["changes"], [])

        legacy_before = {key: value for key, value in before.items() if key != "truncated"}
        legacy = evidence.compare(legacy_before, after)
        self.assertEqual(legacy["status"], "insufficient")
        self.assertIn("unknown", legacy["reason"])
        self.assertEqual(legacy["changes"], [])

        empty = evidence.compare(dict(before, summary=""), after)
        self.assertEqual(empty["status"], "insufficient")
        self.assertEqual(empty["changes"], [])

    def test_case_sensitive_units_and_abbreviations_stay_in_complete_citations(self):
        old_text = "Dr. Lin told the U.S. District Court the measurement was 6 mM."
        new_text = "Dr. Lin told the U.S. District Court the measurement was 6 mm."
        unchanged = "The report appears online at 2 p.m. Read it on the website."
        before = version("old", "2026-12-29", "Court update", f"{old_text} {unchanged}")
        after = version("new", "2026-12-30", "Court update", f"{new_text} {unchanged}")
        comparison = evidence.compare(before, after)
        self.assertEqual(comparison["status"], "updated")
        self.assertEqual(comparison["changes"], [{"before": old_text, "after": new_text}])
        _, spans, _ = evidence.prepare(comparison)
        self.assertEqual(spans["b1"], old_text)
        self.assertEqual(spans["a1"], new_text)
        self.assertEqual(spans["a2"], "The report appears online at 2 p.m.")
        unrelated = evidence.validate('{"before":["b2"],"after":["a3"],"hint":"updated"}', spans)
        self.assertFalse(evidence.includes_change(unrelated, comparison))
        directly_supported = evidence.validate('{"before":["b1"],"after":["a1"],"hint":"updated"}', spans)
        self.assertTrue(evidence.includes_change(directly_supported, comparison))

    def test_reordered_or_repeated_blocks_have_no_new_source_wording(self):
        before = version("old", "2026-12-29", "Update", "The bridge reopened. Buses resumed service.")
        after = version("new", "2026-12-30", "Update",
                        "Buses resumed service. The bridge reopened. The bridge reopened.")
        self.assertEqual(evidence.compare(before, after)["status"], "duplicate")

    def test_multiple_comparative_cases_keep_added_and_changed_blocks(self):
        addition = evidence.compare(
            version("a", "2026-12-29", "Ferry", "The ferry resumed service."),
            version("b", "2026-12-30", "Ferry", "The ferry resumed service. More boats were added."),
        )
        self.assertEqual(addition["status"], "updated")
        self.assertEqual(addition["changes"], [{
            "before": "",
            "after": "More boats were added.",
        }])

        chinese = evidence.compare(
            version("c", "2026-12-29", "大桥", "海湾大桥今天暂停通行。车辆绕行。"),
            version("d", "2026-12-30", "大桥", "海湾大桥今天恢复通行。车辆绕行。"),
        )
        self.assertEqual(chinese["status"], "updated")
        self.assertEqual(chinese["changes"], [{
            "before": "海湾大桥今天暂停通行。",
            "after": "海湾大桥今天恢复通行。",
        }])

    def test_prepare_and_validate_use_only_local_whitelist_blocks(self):
        comparison = evidence.compare(
            version(
                "old", "2026-12-29", "Station update",
                "The station closed. Trains stopped.",
                project="private-project",
            ),
            version(
                "new", "2026-12-30", "Station update",
                "The station reopened. Trains stopped.",
                note="private-note",
            ),
        )
        messages, whitelist, preview = evidence.prepare(comparison)
        self.assertEqual([message["role"] for message in messages], ["system", "user"])
        self.assertEqual(whitelist, {
            "b1": "The station closed.", "b2": "Trains stopped.",
            "a1": "The station reopened.", "a2": "Trains stopped.",
        })
        self.assertEqual({item["id"] for item in preview}, set(whitelist))
        for item in preview:
            self.assertEqual(set(item), {"id", "title", "excerpt"})
            self.assertEqual(item["excerpt"], whitelist[item["id"]])
            self.assertEqual(item["title"], "Station update")
        sent = json.dumps(messages, ensure_ascii=False)
        self.assertNotIn("private-project", sent)
        self.assertNotIn("private-note", sent)
        self.assertNotIn("example.invalid", sent)

        raw = json.dumps({"before": ["b1"], "after": ["a1"], "hint": "updated"})
        valid = evidence.validate(raw, whitelist)
        self.assertEqual(valid, {
            "before": [{"id": "b1", "text": "The station closed."}],
            "after": [{"id": "a1", "text": "The station reopened."}],
            "hint": "updated",
        })
        self.assertEqual(valid["after"][0]["text"], whitelist["a1"])

    def test_validate_rejects_duplicates_free_text_and_unlisted_values(self):
        comparison = evidence.compare(
            version("old", "2026-12-29", "Bridge", "The bridge closed. Cars waited."),
            version("new", "2026-12-30", "Bridge", "The bridge reopened. Cars waited."),
        )
        _, whitelist, _ = evidence.prepare(comparison)
        rejected = [
            "",
            "not JSON",
            "Here is the answer " + json.dumps({"before": ["b1"], "after": ["a1"], "hint": "updated"}),
            json.dumps({"before": ["b1"], "after": ["a1"], "hint": "updated", "comment": "free text"}),
            json.dumps({"before": ["b1"], "after": ["a1"], "hint": "free text"}),
            json.dumps({"before": ["b1"], "after": ["a1"]}),
            json.dumps({"before": ["b1", "b1"], "after": ["a1"], "hint": "updated"}),
            json.dumps({"before": ["a1"], "after": ["b1"], "hint": "updated"}),
            json.dumps({"before": ["b9"], "after": ["a1"], "hint": "updated"}),
            json.dumps({"before": [], "after": [], "hint": "updated"}),
            json.dumps({"before": "b1", "after": "a1", "hint": "updated"}),
            '{"before":["b1"],"before":["b1"],"after":["a1"],"hint":"updated"}',
            json.dumps([{"before": ["b1"], "after": ["a1"], "hint": "updated"}]),
            json.dumps({"before": ["b1", "b2"], "after": ["a1"], "hint": "updated"}),
        ]
        for raw in rejected[:13]:
            with self.subTest(raw=raw):
                self.assertIsNone(evidence.validate(raw, whitelist))
        # b2 is a real whitelist span, so the last sample is actually valid.
        self.assertEqual(
            len(evidence.validate(rejected[13], whitelist)["before"]), 2,
        )

    def test_no_evidence_fallback(self):
        duplicate = evidence.compare(
            version("old", "2026-12-29", "Bridge", "The bridge is open."),
            version("new", "2026-12-30", "Bridge", "The bridge is open."),
        )
        missing = evidence.compare(None, version(
            "new", "2026-12-30", "Bridge", "The bridge is open.",
        ))
        for comparison in (duplicate, missing):
            with self.subTest(status=comparison["status"]), self.assertRaises(Invalid):
                evidence.prepare(comparison)
        updated = evidence.compare(
            version("old", "2026-12-29", "Bridge", "The bridge closed."),
            version("new", "2026-12-30", "Bridge", "The bridge reopened."),
        )
        _, whitelist, _ = evidence.prepare(updated)
        for raw in (
            json.dumps({"before": [], "after": [], "hint": "updated"}),
            json.dumps({"before": ["b1"], "after": ["a1"], "hint": "unverified"}),
            json.dumps({"before": ["b1"], "after": ["a1"], "hint": "updated"}, ensure_ascii=False)
            + " extra",
        ):
            with self.subTest(raw=raw):
                self.assertIsNone(evidence.validate(raw, whitelist))


class LegacyEditorialBoundary(unittest.TestCase):
    def test_sources_strip_private_fields_and_briefs_need_literal_scope(self):
        story = version(
            "story-1", "2026-12-30", "Orchid radio restores service",
            "All 12 Orchid radio stations resumed broadcasts.",
            project="private-project", note="private-note", prompt="private-prompt",
        )
        messages, sources = editorial.prepare(
            [story], {}, "2026-12-30", "en",
        )
        self.assertNotIn("project", sources["a1"])
        self.assertNotIn("note", sources["a1"])
        self.assertNotIn("private-", json.dumps([messages, sources]))

        good = {
            "id": "a1", "score": 7,
            "brief": "12 stations resumed broadcasts.",
            "quote": "12 Orchid radio stations resumed broadcasts",
        }
        self.assertEqual(len(editorial.validate(json.dumps({"stories": [good]}), sources)), 1)
        unrelated = dict(good, brief="Completely invented claims happened.")
        self.assertEqual(editorial.validate(json.dumps({"stories": [unrelated]}), sources), [])
        invented_place = dict(good, brief="12 stations resumed broadcasts in Orionville.")
        self.assertEqual(editorial.validate(json.dumps({"stories": [invented_place]}), sources), [])

        # Existing legacy fixture shape with one shared content word still loads.
        legacy_story = version(
            "story-2", "2026-12-30", "Reading item",
            "The reading item has public facts.",
        )
        _, legacy_sources = editorial.prepare([legacy_story], {}, "2026-12-30", "en")
        legacy = {
            "id": "a1", "score": 6,
            "brief": "Reading brief generated privately.",
            "quote": "The reading item has public facts.",
        }
        self.assertEqual(len(editorial.validate(json.dumps({"stories": [legacy]}), legacy_sources)), 1)


class ModelGatewayRequests(unittest.TestCase):
    def test_prepare_is_immutable_credential_free_and_freezes_bytes_once(self):
        messages = [
            {"role": "system", "content": "system"},
            {"role": "user", "content": "hello", "private": "drop-me"},
        ]
        prepared = model_gateway.prepare(
            {"provider": "anthropic", "model": "m"}, messages, max_tokens=99,
        )
        self.assertEqual(prepared.destination, "https://api.anthropic.com/v1/messages")
        self.assertEqual(prepared.timeout, 24)
        self.assertEqual(prepared.body["max_tokens"], 99)
        self.assertEqual(prepared.headers, {
            "Content-Type": "application/json",
            "anthropic-version": "2023-06-01",
        })
        self.assertNotIn("x-api-key", prepared.headers)
        self.assertNotIn("Authorization", prepared.headers)
        self.assertNotIn("drop-me", prepared.data.decode())
        self.assertIn("json", prepared.body["system"].lower())
        self.assertIsInstance(prepared.data, bytes)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            prepared.destination = "https://example.invalid"
        prepared.body["model"] = "mutated-copy"
        self.assertEqual(prepared.body["model"], "m")
        prepared.headers["x-api-key"] = "not-stored"
        self.assertNotIn("x-api-key", prepared.headers)

        local = model_gateway.prepare(
            {"provider": "ollama", "model": "local"}, messages, max_tokens=10,
        )
        self.assertEqual(local.destination, "http://127.0.0.1:11434/api/chat")
        self.assertEqual(local.timeout, 45)

    def test_send_adds_credentials_to_wire_and_uses_frozen_bytes(self):
        prepared = model_gateway.prepare(
            {"provider": "openai", "model": "m"}, [{"role": "user", "content": "hi"}],
        )
        with patch(
            "patchcue.model_gateway._post",
            return_value={"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]},
        ) as post:
            self.assertEqual(model_gateway.send(prepared, "secret-key"), "ok")
        address, body, headers = post.call_args.args
        self.assertEqual(address, "https://api.openai.com/v1/chat/completions")
        self.assertEqual(headers["Authorization"], "Bearer secret-key")
        self.assertNotIn("secret-key", json.dumps(body))
        self.assertNotIn("Authorization", prepared.headers)
        self.assertIs(post.call_args.kwargs["data"], prepared.data)

    def test_send_rejects_untrusted_or_local_spoofed_requests(self):
        prepared = model_gateway.prepare(
            {"provider": "openai", "model": "m"}, [{"role": "user", "content": "hi"}],
        )
        with patch("patchcue.model_gateway._post") as post:
            for bad in (
                dataclasses.replace(prepared, destination="https://evil.invalid/v1"),
                dataclasses.replace(prepared, local=True),
            ):
                with self.subTest(prepared=bad.destination), self.assertRaises(Invalid):
                    model_gateway.send(bad, "key")
            with self.assertRaises(Invalid):
                model_gateway.send(prepared, None)
            self.assertFalse(post.called)

    def test_strict_completion_rejects_done_false_and_invalid_stops(self):
        ollama = model_gateway.prepare(
            {"provider": "ollama", "model": "local"}, [{"role": "user", "content": "hi"}],
        )
        openai = model_gateway.prepare(
            {"provider": "openai", "model": "m"}, [{"role": "user", "content": "hi"}],
        )
        anthropic = model_gateway.prepare(
            {"provider": "anthropic", "model": "m"}, [{"role": "user", "content": "hi"}],
        )
        cases = [
            (ollama, None, {"done": False, "message": {"content": "x"}}),
            (ollama, None, {"done_reason": "error", "message": {"content": "x"}}),
            (ollama, None, {"done_reason": "length", "message": {"content": "x"}}),
            (ollama, None, {"message": {"content": "x", "refusal": "no"}}),
            (openai, "key", {"choices": [{"finish_reason": None, "message": {"content": "x"}}]}),
            (openai, "key", {"choices": [{"finish_reason": "error", "message": {"content": "x"}}]}),
            (openai, "key", {"choices": [{"finish_reason": "refusal", "message": {"content": "x"}}]}),
            (anthropic, "key", {"stop_reason": "max_tokens", "content": [{"type": "text", "text": "x"}]}),
            (anthropic, "key", {"stop_reason": "refusal", "content": [{"type": "text", "text": "x"}]}),
            (anthropic, "key", {"stop_reason": "tool_use", "content": [{"type": "text", "text": "x"}]}),
            (anthropic, "key", {"content": [{"type": "image", "text": "x"}]}),
        ]
        for prepared, secret, response in cases:
            with (self.subTest(response=response),
                  patch("patchcue.model_gateway._post", return_value=response),
                  self.assertRaises(Invalid)):
                model_gateway.send(prepared, secret)

        allowed = [
            (ollama, None, {"done": True, "done_reason": "stop", "message": {"content": "ok"}},
             {"message": {"content": "legacy"}}),
            (openai, "key", {"choices": [{"finish_reason": "stop",
                                         "message": {"content": "ok", "refusal": None}}]},
             {"choices": [{"message": {"content": "legacy"}}]}),
            (anthropic, "key", {"stop_reason": "end_turn",
                                "content": [{"type": "text", "text": "ok"}]},
             {"content": [{"type": "text", "text": "legacy"}]}),
        ]
        for prepared, secret, strict, legacy in allowed:
            with self.subTest(prepared=prepared.provider):
                with patch("patchcue.model_gateway._post", return_value=strict):
                    self.assertEqual(model_gateway.send(prepared, secret), "ok")
                with patch("patchcue.model_gateway._post", return_value=legacy):
                    self.assertEqual(model_gateway.send(prepared, secret), "legacy")

    def test_model_settings_profile_and_briefing_are_public_only(self):
        self.assertEqual(
            model_settings.request_profile({"provider": "openai", "model": " m "}),
            {"provider": "openai", "model": "m"},
        )
        for bad in (
            None,
            {"provider": "off", "model": ""},
            {"provider": "deepseek", "model": "other"},
            {"provider": "ollama", "model": "qwen-cloud"},
            {"provider": "openai", "model": "bad model"},
        ):
            with self.subTest(config=bad), self.assertRaises(Invalid):
                model_settings.request_profile(bad)
        messages = model_settings.briefing_messages({
            "title": "Title", "summary": "Public summary.", "project": "private-project",
            "note": "private-note",
        }, "en")
        sent = json.dumps(messages)
        self.assertNotIn("private-", sent)
        self.assertIn("Public summary.", sent)


class EditorTasksRegistry(unittest.TestCase):
    def setUp(self):
        self.now = [100.0]
        self.registry = editor_tasks.Registry(clock=lambda: self.now[0], ttl=10)
        self.request = object()
        self.whitelist = {"b1": "Old block.", "a1": "New block."}
        self.preview = [{"id": "b1", "title": "Old", "excerpt": "Old block."}]
        self.context = {"day": "2026-12-30", "generation": 4}

    def reserve(self, context=None, preview=None):
        return self.registry.reserve(
            self.context if context is None else context,
            self.request, self.whitelist,
            self.preview if preview is None else preview,
        )

    def test_token_claims_once_and_accept_is_final(self):
        token = self.reserve()
        with self.assertRaises(Invalid):
            self.registry.claim(token, {"day": "other", "generation": 4})
        self.registry.invalidate()
        token = self.reserve()
        reservation = self.registry.claim(token, dict(self.context))
        self.assertIs(reservation.prepared_request, self.request)
        self.assertEqual(reservation.whitelist, self.whitelist)
        self.assertEqual(reservation.preview, self.preview)
        self.assertEqual(reservation["whitelist"], self.whitelist)
        with self.assertRaises(Invalid):
            self.registry.claim(token, dict(self.context))
        self.assertFalse(self.registry.accept(reservation, {"day": "other"}))
        self.assertFalse(self.registry.accept(reservation, dict(self.context)))

        token = self.reserve()
        reservation = self.registry.claim(token, dict(self.context))
        self.assertTrue(self.registry.accept(reservation, dict(self.context)))
        self.assertFalse(self.registry.accept(reservation, dict(self.context)))

    def test_expiry_one_active_run_cancel_and_invalidate(self):
        token = self.reserve()
        self.now[0] += 11
        with self.assertRaises(Invalid):
            self.registry.claim(token, dict(self.context))

        token = self.reserve()
        reservation = self.registry.claim(token, dict(self.context))
        with self.assertRaises(Invalid):
            self.reserve()
        self.assertTrue(self.registry.cancel(token))
        self.assertFalse(self.registry.accept(reservation, dict(self.context)))
        self.assertFalse(self.registry.cancel(token))

        token = self.reserve()
        self.assertTrue(self.registry.cancel(token))
        with self.assertRaises(Invalid):
            self.registry.claim(token, dict(self.context))

        token = self.reserve()
        self.registry.invalidate()
        with self.assertRaises(Invalid):
            self.registry.claim(token, dict(self.context))

        token = self.reserve()
        reservation = self.registry.claim(token, dict(self.context))
        self.now[0] += 11
        self.assertFalse(self.registry.accept(reservation, dict(self.context)))

    def test_new_preview_replaces_pending_and_sanitizes_preview(self):
        private_preview = [{
            "id": "b1", "title": "Old", "excerpt": "Old block.",
            "private": "private-project",
        }]
        first = self.reserve(preview=private_preview)
        second = self.reserve()
        with self.assertRaises(Invalid):
            self.registry.claim(first, dict(self.context))
        reservation = self.registry.claim(second, dict(self.context))
        self.assertEqual(set(reservation.preview[0]), {"id", "title", "excerpt"})
        self.assertNotIn("private", reservation.preview[0])

        for preview in ([], [{"id": "b1", "title": "Old"}], "not-a-list"):
            with self.subTest(preview=preview), self.assertRaises(Invalid):
                self.reserve(preview=preview)

        with self.assertRaises(Invalid):
            self.registry.reserve(
                self.context, self.request, {}, self.preview,
            )


if __name__ == "__main__":
    unittest.main()
