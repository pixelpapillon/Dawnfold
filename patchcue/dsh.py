"""Read human prompts from an explicitly selected DeepSeek Harness v4 JSONL log."""

import json

from .core import Invalid

FORMAT_VERSION = 4
MAX_LOG_BYTES = 2 * 1024 * 1024
MAX_SAFE_INTEGER = 2**53 - 1
INVALID_LOG = "Choose a valid DeepSeek Harness session.v4.jsonl export."


def _safe_integer(value):
    return type(value) is int and 0 <= value <= MAX_SAFE_INTEGER


def _rows(text):
    for line in text.removeprefix("\ufeff").split("\n"):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except (ValueError, RecursionError) as exc:
            raise Invalid(INVALID_LOG) from exc
        if not isinstance(record, dict):
            raise Invalid(INVALID_LOG)
        yield record


def _human_text(event):
    data = event.get("data")
    if not isinstance(data, dict) or data.get("role") != "user":
        raise Invalid(INVALID_LOG)
    source = data.get("source")
    if not isinstance(source, dict) or not isinstance(source.get("kind"), str):
        raise Invalid(INVALID_LOG)
    if event.get("surfaceOp") != "append" or source["kind"] != "user":
        return ""
    content = data.get("content")
    if not isinstance(content, list):
        raise Invalid(INVALID_LOG)
    text = []
    for block in content:
        if not isinstance(block, dict) or not isinstance(block.get("type"), str):
            raise Invalid(INVALID_LOG)
        if block["type"] == "text":
            if not isinstance(block.get("text"), str):
                raise Invalid(INVALID_LOG)
            text.append(block["text"])
    return "\n".join(text).strip()


def user_events(text):
    """Yield only appended human messages from the v4 log in a DSH export."""
    if not isinstance(text, str):
        raise Invalid(INVALID_LOG)
    try:
        if len(text) > MAX_LOG_BYTES or len(text.encode("utf-8")) > MAX_LOG_BYTES:
            raise Invalid("DeepSeek Harness logs must be at most 2 MiB.")
    except UnicodeEncodeError as exc:
        raise Invalid(INVALID_LOG) from exc

    rows = _rows(text)
    header = next(rows, None)
    if not header or header.get("type") != "session":
        raise Invalid(INVALID_LOG)
    version = header.get("version")
    if type(version) is not int or version != FORMAT_VERSION:
        raise Invalid("Unsupported DeepSeek Harness log version. Select a session.v4.jsonl export.")
    if (
        not isinstance(header.get("id"), str)
        or not header["id"].strip()
        or not _safe_integer(header.get("createdAt"))
    ):
        raise Invalid(INVALID_LOG)

    previous = -1
    messages = []
    for event in rows:
        kind, seq = event.get("type"), event.get("seq")
        if (
            not isinstance(kind, str)
            or not kind
            or kind == "session"
            or not _safe_integer(seq)
            or seq <= previous
            or not _safe_integer(event.get("time"))
        ):
            raise Invalid(INVALID_LOG)
        previous = seq
        if kind == "user/message" and (message := _human_text(event)):
            messages.append((message, event["time"] // 1000))
    yield from messages


def user_messages(text):
    for message, _ in user_events(text):
        yield message
