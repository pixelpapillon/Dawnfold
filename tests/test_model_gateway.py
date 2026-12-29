import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from patchcue.core import Invalid
from patchcue.model_gateway import complete

MESSAGES = [{"role": "system", "content": "Write a brief."}, {"role": "user", "content": "hello"}]


class ModelGateway(unittest.TestCase):
    def test_provider_shapes_and_credential_separation(self):
        cases = [
            ("ollama", None, {"message": {"content": " local "}},
             "http://127.0.0.1:11434/api/chat", "local"),
            ("openai", "open-key", {"choices": [{"message": {"content": "cloud"}}]},
             "https://api.openai.com/v1/chat/completions", "cloud"),
            ("anthropic", "anth-key", {"content": [{"type": "text", "text": "claude"}]},
             "https://api.anthropic.com/v1/messages", "claude"),
        ]
        for provider, secret, response, url, expected in cases:
            with self.subTest(provider=provider), patch(
                "patchcue.model_gateway._post", return_value=response
            ) as post:
                self.assertEqual(complete({"provider": provider, "model": "m"}, secret, MESSAGES),
                                 expected)
                address, body, headers = post.call_args.args
                self.assertEqual(address, url)
                self.assertNotIn(secret or "unused", json.dumps(body))
                if provider == "ollama":
                    self.assertNotIn("Authorization", headers)
                    self.assertEqual(body["options"]["num_predict"], 400)
                elif provider == "openai":
                    self.assertEqual(headers["Authorization"], "Bearer open-key")
                    self.assertFalse(body["store"])
                    self.assertEqual(body["max_completion_tokens"], 400)
                elif provider == "anthropic":
                    self.assertEqual(headers["x-api-key"], "anth-key")
                    self.assertEqual(body["system"], MESSAGES[0]["content"])
                    self.assertEqual(body["messages"], MESSAGES[1:])

    def test_refusal_and_empty_are_invalid(self):
        for provider, response in (
            ("openai", {"choices": [{"message": {"refusal": "no"}}]}),
            ("anthropic", {"stop_reason": "refusal"}),
            ("ollama", {"message": {"content": ""}}),
        ):
            with (self.subTest(provider=provider),
                  patch("patchcue.model_gateway._post", return_value=response),
                  self.assertRaises(Invalid)):
                complete({"provider": provider, "model": "m"}, "k", MESSAGES)

    def test_missing_cloud_secret_and_bounded_output(self):
        with self.assertRaises(Invalid):
            complete({"provider": "openai", "model": "m"}, None, MESSAGES)
        response = {"message": {"content": "x" * 70000}}
        with (patch("patchcue.model_gateway._post", return_value=response),
              self.assertRaises(Invalid)):
            complete({"provider": "ollama", "model": "m"}, None, MESSAGES)

    def test_transport_uses_no_redirect_and_no_proxy_for_ollama(self):
        class Response:
            status = 200
            sent = False

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read1(self, limit):
                if self.sent:
                    return b""
                self.sent = True
                return b'{"message":{"content":"ok"}}'

        class Opener:
            def open(self, request, timeout):
                self.request, self.timeout = request, timeout
                return Response()

        opener = Opener()
        with patch("patchcue.model_gateway.urllib.request.build_opener", return_value=opener) as build:
            self.assertEqual(complete({"provider": "ollama", "model": "m"}, "not-used", MESSAGES), "ok")
        self.assertEqual(opener.request.full_url, "http://127.0.0.1:11434/api/chat")
        self.assertNotIn("not-used", opener.request.data.decode())
        self.assertEqual(opener.timeout, 45)
        self.assertEqual(len(build.call_args.args), 2)
        self.assertTrue(any(type(handler).__name__ == "ProxyHandler" for handler in build.call_args.args))

    def test_http_error_cannot_expose_provider_body(self):
        with patch("patchcue.model_gateway.urllib.request.build_opener") as build:
            build.return_value.open.side_effect = HTTPError(
                "https://api.openai.com", 429, "secret provider detail", {}, None,
            )
            with self.assertRaisesRegex(Invalid, "^The provider reported a rate limit or usage limit\\.$"):
                complete({"provider": "openai", "model": "m"}, "secret", MESSAGES)

    def test_truncated_result_is_not_shown_as_a_brief(self):
        response = {"choices": [{"finish_reason": "length", "message": {"content": "partial"}}]}
        with (patch("patchcue.model_gateway._post", return_value=response),
              self.assertRaisesRegex(Invalid, "output limit")):
            complete({"provider": "openai", "model": "m"}, "key", MESSAGES)


if __name__ == "__main__":
    unittest.main()
