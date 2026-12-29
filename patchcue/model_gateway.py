"""Small, explicit gateway for the supported model providers."""

import json
import time
import unicodedata
import urllib.error
import urllib.request
from http.client import HTTPException

from .core import Invalid
from .sources import NoRedirect

_OLLAMA_URL = "http://127.0.0.1:11434/api/chat"
_OPENAI_URL = "https://api.openai.com/v1/chat/completions"
_ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
_LOCAL_TIMEOUT = 45
_CLOUD_TIMEOUT = 24
_MAX_RESPONSE = 256 * 1024
_MAX_OUTPUT = 1600
_ANTHROPIC_VERSION = "2023-06-01"


def _post(url, payload, headers, *, local=False):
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


def _text(value):
    if not isinstance(value, str):
        raise Invalid("The model returned no text.")
    value = "".join(char for char in value if char.isspace() or
                    not unicodedata.category(char).startswith("C")).strip()
    if not value:
        raise Invalid("The model returned no text.")
    if len(value) > _MAX_OUTPUT:
        raise Invalid("The model response exceeded the text limit.")
    return value


def _result(provider, result):
    try:
        if provider == "ollama":
            if result.get("done_reason") == "length":
                raise Invalid("The model reached its output limit. Try another model.")
            message = result["message"]
            if "refusal" in message:
                raise Invalid("The model refused this request.")
            return _text(message["content"])
        if provider == "openai":
            choice = result["choices"][0]
            if choice.get("finish_reason") == "length":
                raise Invalid("The model reached its output limit. Try another model.")
            message = choice["message"]
            if message.get("refusal"):
                raise Invalid("The model refused this request.")
            return _text(message["content"])
        if result.get("stop_reason") == "max_tokens":
            raise Invalid("The model reached its output limit. Try another model.")
        if result.get("stop_reason") == "refusal":
            raise Invalid("The model refused this request.")
        return _text("\n".join(block["text"] for block in result["content"]
                               if block.get("type") == "text"))
    except Invalid:
        raise
    except (KeyError, IndexError, TypeError, AttributeError):
        raise Invalid("The model returned no text.") from None


def complete(config, secret, messages, *, max_tokens=400) -> str:
    """Complete a conversation without retries, failover, or streaming."""
    provider = config["provider"]
    model = config["model"]
    if provider not in {"ollama", "openai", "anthropic"}:
        raise Invalid("Choose a supported model provider.")
    if not isinstance(model, str) or not model:
        raise Invalid("Enter a valid model ID.")
    ollama_tag = model.rsplit(":", 1)[-1].lower()
    if provider == "ollama" and (ollama_tag == "cloud" or ollama_tag.endswith("-cloud")):
        raise Invalid("Choose a downloaded Ollama model.")
    if not isinstance(max_tokens, int) or isinstance(max_tokens, bool) or not 1 <= max_tokens <= 4096:
        raise Invalid("The model request has an invalid output limit.")

    headers = {"Content-Type": "application/json"}
    if provider == "ollama":
        url = _OLLAMA_URL
        payload = {"model": model, "messages": messages, "stream": False,
                   "options": {"num_predict": max_tokens}}
    elif provider == "openai":
        if not isinstance(secret, str) or not secret:
            raise Invalid("Enter an OpenAI API key.")
        url = _OPENAI_URL
        headers["Authorization"] = f"Bearer {secret}"
        payload = {"model": model, "messages": messages, "max_completion_tokens": max_tokens,
                   "stream": False, "store": False}
    else:
        if not isinstance(secret, str) or not secret:
            raise Invalid("Enter an Anthropic API key.")
        url = _ANTHROPIC_URL
        headers["x-api-key"] = secret
        headers["anthropic-version"] = _ANTHROPIC_VERSION
        payload = {"model": model, "max_tokens": max_tokens,
                   "messages": [message for message in messages if message["role"] != "system"]}
        system = "\n".join(message["content"] for message in messages if message["role"] == "system")
        if system:
            payload["system"] = system

    return _result(provider, _post(url, payload, headers, local=provider == "ollama"))
