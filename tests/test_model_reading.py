"""Acceptance for model settings and single-story data boundaries."""

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from patchcue.core import Invalid
from patchcue.edition import portable
from patchcue.model_settings import DEFAULT
from patchcue.sidebar import DEFAULTS, Newsroom, create_server
from tests.test_reading_integration import story

PROFILE = {"provider": "openai", "model": "preview-model", "language": "zh"}
KEY = "sk-synthetic-test-only"


class ReadingModel(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "news.sqlite3"
        self.item = dict(story(7, title="A synthetic coastal railway"), source="bbc",
                         summary="A test publisher reports that three railway stations reopened.")
        self.room = Newsroom(self.path, collector=lambda keys: {key: [self.item] for key in keys})
        self.room.write(prefs=dict(DEFAULTS, sources=["bbc"]), note="private-note-marker")
        self.room.refresh()

    def save_cloud(self):
        return self.room.change_model({
            "operation": "save", "profile": PROFILE, "previous": DEFAULT, "key": KEY,
        })

    def test_settings_are_key_free_and_model_requests_are_explicit(self):
        with patch.dict("os.environ", {}, clear=True):
            config = self.save_cloud()
            self.assertIsInstance(config.pop("keychainAvailable"), bool)
            self.assertEqual(config, {**PROFILE, "credential": "session"})
            self.assertEqual(self.room.read()["model_preferences"], PROFILE)
            self.assertNotIn(KEY.encode(), self.path.read_bytes())
            self.assertEqual(Newsroom(self.path).model_configuration()["credential"], "missing")
            with patch.dict("os.environ", {"DAWNFOLD_OPENAI_API_KEY": "env-only"}):
                self.assertEqual(Newsroom(self.path).model_configuration()["credential"], "environment")
            out = self.room.change_model({
                "operation": "save", "profile": PROFILE, "previous": PROFILE, "forgetKey": True,
            })
            self.assertEqual(out["credential"], "missing")

    def test_probe_is_synthetic_and_unsaved(self):
        with patch("patchcue.model_gateway.complete", return_value="Ready") as model:
            self.assertEqual(self.room.change_model({
                "operation": "test", "profile": PROFILE, "key": KEY,
            }), {"connected": True})
        profile, key, messages = model.call_args.args
        self.assertEqual((profile, key), (PROFILE, KEY))
        self.assertNotIn(self.item["title"], json.dumps(messages))
        self.assertEqual(self.room.model_configuration()["provider"], "off")

    def test_brief_sends_only_public_selected_fields_after_confirmation(self):
        self.save_cloud()
        with patch("patchcue.model_gateway.complete", return_value="三个车站重新开放。") as model:
            self.room.refresh(force=True)
            edition = self.room.snapshot()
            self.assertFalse(model.called)
            args = {"id": self.item["id"], "profile": PROFILE}
            with self.assertRaisesRegex(Invalid, "Confirm"):
                self.room.story_brief(args)
            self.assertFalse(model.called)
            result = self.room.story_brief({**args, "allowCloud": True})
            self.assertEqual(result, {"brief": "三个车站重新开放。", "provider": "openai",
                                      "model": "preview-model"})
        messages = model.call_args.args[2]
        self.assertEqual(json.loads(messages[-1]["content"]), {
            "headline": self.item["title"], "publisher_summary": self.item["summary"],
        })
        self.assertNotIn("private-note-marker", str(messages))
        self.assertEqual(self.room.snapshot()["issue"], edition["issue"])
        self.assertNotIn("preview-model", json.dumps(portable(edition)))
        self.assertNotIn("三个车站".encode(), self.path.read_bytes())

    def test_provider_change_is_guarded_and_failed_brief_keeps_the_edition(self):
        self.save_cloud()
        with self.assertRaisesRegex(Invalid, "changed in another window"):
            self.room.change_model({"operation": "save", "profile": DEFAULT, "previous": DEFAULT})
        before = self.room.snapshot()["issue"]
        with (patch("patchcue.model_gateway.complete", side_effect=Invalid("The provider timed out.")),
              self.assertRaisesRegex(Invalid, "timed out")):
            self.room.story_brief({"id": self.item["id"], "profile": PROFILE, "allowCloud": True})
        self.assertEqual(self.room.snapshot()["issue"], before)

    def test_model_writes_keep_existing_same_origin_requirement(self):
        with create_server(self.path, 0) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                origin = f"http://127.0.0.1:{server.server_port}"
                content = json.dumps({"operation": "save", "profile": PROFILE,
                                      "previous": DEFAULT, "key": KEY}).encode()
                for route in ("/api/model", "/api/story-brief"):
                    request = Request(origin + route, content, headers={
                        "Origin": "https://example.invalid", "Content-Type": "application/json",
                    })
                    with self.assertRaises(HTTPError) as error:
                        urlopen(request, timeout=4)
                    self.assertEqual(error.exception.code, 403)
                    error.exception.close()
            finally:
                server.shutdown()
                worker.join(3)
