"""Small, explicit gateway for the supported model providers."""

import json
import time
import unicodedata
import urllib.error
import urllib.request
from dataclasses import dataclass
from http.client import HTTPException

from .core import Invalid
from .model_settings import request_profile
from .sources import NoRedirect

_OLLAMA_URL = "http://127.0.0.1:11434/api/chat"
_OPENAI_URL = "https://api.openai.com/v1/chat/completions"
_DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
_ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
_DESTINATIONS = {
    "ollama": _OLLAMA_URL,
    "openai": _OPENAI_URL,
    "deepseek": _DEEPSEEK_URL,
    "anthropic": _ANTHROPIC_URL,
}
_LOCAL_TIMEOUT = 45
_CLOUD_TIMEOUT = 24
_MAX_RESPONSE = 256 * 1024
_MAX_OUTPUT = 1600
_ANTHROPIC_VERSION = "2023-06-01"


@dataclass(frozen=True)
class PreparedRequest:
    """Immutable, credential-free provider request with frozen body bytes."""

    provider: str
    destination: str
    method: str
    data: bytes
    _headers_json: str
    local: bool
    timeout: int
    limit: int
    max_tokens: int
    json_output: bool

    @property
    def body(self):
        return json.loads(self.data.decode("utf-8"))

    @property
    def payload(self):
        return self.body

    @property
    def headers(self):
        return json.loads(self._headers_json)

    @property
    def url(self):
        return self.destination

    @property
    def max_output(self):
        return self.limit


def _post(url, payload, headers, *, local=False, data=None):
    if data is None:
        data = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    handlers = [NoRedirect()]
    if local:
        handlers.insert(0, urllib.request.ProxyHandler({}))
    timeout = _LOCAL_TIMEOUT if local else _CLOUD_TIMEOUT
    deadline = time.monotonic() + timeout
    try:
        with urllib.request.build_opener(*handlers).open(request, timeout=timeout) as response:
            if response.status != 200:
                raise Invalid("The model service could not complete the request.")
            raw = bytearray()
            while len(raw) <= _MAX_RESPONSE:
                if time.monotonic() >= deadline:
                    raise Invalid("The model request timed out.")
                chunk = response.read1(min(8192, _MAX_RESPONSE + 1 - len(raw)))
                if not chunk:
                    break
                raw.extend(chunk)
            if len(raw) > _MAX_RESPONSE:
                raise Invalid("The model response exceeded the size limit.")
            if time.monotonic() >= deadline:
                raise Invalid("The model request timed out.")
            return json.loads(raw)
    except urllib.error.HTTPError as error:
        status = error.code
        error.close()
        message = {
            400: "The provider rejected the request. Check that this model supports text chat.",
            401: "The provider rejected the API key.",
            402: "The provider account has insufficient credit.",
            403: "The API key cannot use this provider or model.",
            404: "The provider could not find this model. Check the model ID.",
            429: "The provider reported a rate limit or usage limit.",
        }.get(status, "The model service could not complete the request.")
        raise Invalid(message) from None
    except urllib.error.URLError as error:
        if isinstance(error.reason, TimeoutError):
            raise Invalid("The model request timed out.") from None
        raise Invalid("Dawnfold could not reach the model service.") from None
    except TimeoutError:
        raise Invalid("The model request timed out.") from None
    except Invalid:
        raise
    except (OSError, ValueError, HTTPException, RecursionError):
        raise Invalid("The model service returned an unreadable response.") from None


def _text(value, limit):
    if not isinstance(value, str):
        raise Invalid("The model returned no text.")
    value = "".join(char for char in value if char.isspace() or
                    not unicodedata.category(char).startswith("C")).strip()
    if not value:
        raise Invalid("The model returned no text.")
    if len(value) > limit:
        raise Invalid("The model response exceeded the text limit.")
    return value


def _messages(messages):
    if not isinstance(messages, (list, tuple)) or not messages:
        raise Invalid("The model request has no messages.")
    result = []
    for message in messages:
        if not isinstance(message, dict):
            raise Invalid("The model request contains an invalid message.")
        role, content = message.get("role"), message.get("content")
        if role not in {"system", "user", "assistant"} or not isinstance(content, str):
            raise Invalid("The model request contains an invalid message.")
        result.append({"role": role, "content": content})
    return result


def _refusal(value):
    return value not in (None, False, "")


def _result(provider, result, limit=_MAX_OUTPUT):
    if not isinstance(result, dict):
        raise Invalid("The model returned no text.")
    try:
        if provider == "ollama":
            if "done" in result and result["done"] is not True:
                raise Invalid("The model returned an invalid completion.")
            if "done_reason" in result:
                done_reason = result["done_reason"]
                if done_reason == "length":
                    raise Invalid("The model reached its output limit. Try another model.")
                if done_reason != "stop":
                    raise Invalid("The model returned an invalid completion.")
            message = result["message"]
            if not isinstance(message, dict):
                raise Invalid("The model returned no text.")
            if "refusal" in message and _refusal(message["refusal"]):
                raise Invalid("The model refused this request.")
            return _text(message["content"], limit)
        if provider in {"openai", "deepseek"}:
            choices = result["choices"]
            if not isinstance(choices, list) or not choices:
                raise Invalid("The model returned no text.")
            choice = choices[0]
            if not isinstance(choice, dict):
                raise Invalid("The model returned no text.")
            if "finish_reason" in choice:
                finish_reason = choice["finish_reason"]
                if finish_reason == "length":
                    raise Invalid("The model reached its output limit. Try another model.")
                if finish_reason == "refusal":
                    raise Invalid("The model refused this request.")
                if finish_reason != "stop":
                    raise Invalid("The model returned an invalid completion.")
            message = choice["message"]
            if not isinstance(message, dict):
                raise Invalid("The model returned no text.")
            if "refusal" in message and _refusal(message["refusal"]):
                raise Invalid("The model refused this request.")
            return _text(message["content"], limit)
        if "stop_reason" in result:
            stop_reason = result["stop_reason"]
            if stop_reason in {"max_tokens", "length"}:
                raise Invalid("The model reached its output limit. Try another model.")
            if stop_reason == "refusal":
                raise Invalid("The model refused this request.")
            if stop_reason not in {"end_turn", "stop_sequence"}:
                raise Invalid("The model returned an invalid completion.")
        content = result["content"]
        if not isinstance(content, list):
            raise Invalid("The model returned no text.")
        texts = []
        for block in content:
            if not isinstance(block, dict):
                raise Invalid("The model returned an invalid completion.")
            if block.get("type") == "refusal" or block.get("refusal"):
                raise Invalid("The model refused this request.")
            if block.get("type") != "text":
                raise Invalid("The model returned an invalid completion.")
            text = block["text"]
            if not isinstance(text, str):
                raise Invalid("The model returned no text.")
            texts.append(text)
        return _text("\n".join(texts), limit)
    except Invalid:
        raise
    except (KeyError, IndexError, TypeError, AttributeError):
        raise Invalid("The model returned no text.") from None


def prepare(config, messages, *, max_tokens=384, json_output=True):
    """Validate and freeze a provider request without credentials."""
    profile = request_profile(config)
    provider, model = profile["provider"], profile["model"]
    if not isinstance(max_tokens, int) or isinstance(max_tokens, bool) or not 1 <= max_tokens <= 4096:
        raise Invalid("The model request has an invalid output limit.")
    cleaned = _messages(messages)

    headers = {"Content-Type": "application/json"}
    if provider == "ollama":
        url = _OLLAMA_URL
        payload = {"model": model, "messages": cleaned, "stream": False,
                   "options": {"num_predict": max_tokens}}
        if json_output:
            payload["format"] = "json"
    elif provider in {"openai", "deepseek"}:
        url = _OPENAI_URL if provider == "openai" else _DEEPSEEK_URL
        payload = {"model": model, "messages": cleaned, "max_completion_tokens": max_tokens,
                   "stream": False, "store": False}
        if provider == "deepseek":
            payload.pop("store")
            payload["max_tokens"] = payload.pop("max_completion_tokens")
            payload["thinking"] = {"type": "disabled"}
        if json_output:
            payload["response_format"] = {"type": "json_object"}
    else:
        url = _ANTHROPIC_URL
        headers["anthropic-version"] = _ANTHROPIC_VERSION
        payload = {"model": model, "max_tokens": max_tokens,
                   "messages": [message for message in cleaned if message["role"] != "system"]}
        system = "\n".join(message["content"] for message in cleaned if message["role"] == "system")
        if system:
            payload["system"] = system
        if json_output:
            payload["system"] = (system + "\n" if system else "") + (
                "Return a single valid JSON object and no surrounding prose."
            )

    data = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    local = provider == "ollama"
    return PreparedRequest(
        provider=provider,
        destination=url,
        method="POST",
        data=data,
        _headers_json=json.dumps(headers, sort_keys=True, separators=(",", ":")),
        local=local,
        timeout=_LOCAL_TIMEOUT if local else _CLOUD_TIMEOUT,
        limit=8192 if json_output else _MAX_OUTPUT,
        max_tokens=max_tokens,
        json_output=bool(json_output),
    )


def send(prepared, secret):
    """Send one frozen request, attaching credentials only to the wire headers."""
    if not isinstance(prepared, PreparedRequest):
        raise Invalid("Invalid model request.")
    provider = prepared.provider
    if provider not in _DESTINATIONS or prepared.destination != _DESTINATIONS[provider]:
        raise Invalid("Choose a supported model provider.")
    if not isinstance(prepared.data, (bytes, bytearray)) or prepared.method != "POST":
        raise Invalid("Invalid model request.")
    if provider == "ollama" and not prepared.local:
        raise Invalid("Choose a downloaded Ollama model.")
    if provider != "ollama" and prepared.local:
        raise Invalid("Choose a supported model provider.")

    headers = {"Content-Type": "application/json"}
    if provider == "anthropic":
        headers["anthropic-version"] = _ANTHROPIC_VERSION
    if provider in {"openai", "deepseek"}:
        if not isinstance(secret, str) or not secret:
            raise Invalid(f"Enter a {provider.capitalize()} API key.")
        headers["Authorization"] = f"Bearer {secret}"
    elif provider == "anthropic":
        if not isinstance(secret, str) or not secret:
            raise Invalid("Enter an Anthropic API key.")
        headers["x-api-key"] = secret
    data = bytes(prepared.data)
    try:
        body = prepared.body
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise Invalid("Invalid model request.") from None
    if not isinstance(body, dict):
        raise Invalid("Invalid model request.")
    result = _post(prepared.destination, body, headers,
                   local=prepared.local, data=data)
    return _result(provider, result, prepared.limit)


def complete(config, secret, messages, *, max_tokens=400, json_output=False) -> str:
    """Complete a conversation without retries, failover, or streaming."""
    prepared = prepare(config, messages, max_tokens=max_tokens, json_output=json_output)
    return send(prepared, secret)
