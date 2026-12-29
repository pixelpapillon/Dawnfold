"""Explicit file and single-turn input. Never discover session directories."""

import json
from pathlib import Path

from .core import WORK_TTL, items, obj, read, require, string, timestamp

SOURCES = {"codex", "claude", "opencode", "work", "manual"}


def hook(data, source, catalog, now, root=None):
    require(len(data) <= 131072, "事件过大")
    event = obj(json.loads(data))
    require(
        source in ("codex", "claude") and event.get("hook_event_name") == "UserPromptSubmit",
        "仅接受 UserPromptSubmit",
    )
    if root:
        allowed = Path(root)
        cwd = Path(string(event.get("cwd", "")))
        require(allowed.is_absolute() and allowed.is_dir(), "工作区根目录应为绝对路径")
        if not cwd.is_absolute() or not cwd.resolve().is_relative_to(allowed.resolve()):
            return []
    return list(catalog.extract(event["prompt"], now, source))


def turns(raw, source):
    if source == "opencode":
        for m in items(obj(json.loads(raw))["messages"]):
            if obj(m).get("type") == "user":
                created = obj(m["time"])["created"]
                require(type(created) is int)
                yield string(m["text"]), created // 1000
            elif obj(m.get("info", {})).get("role") == "user":
                info = m["info"]
                created = obj(info["time"])["created"]
                require(type(created) is int)
                for part in items(m["parts"]):
                    if obj(part).get("type") == "text" and not (
                        part.get("synthetic") or part.get("ignored")
                    ):
                        yield string(part["text"]), created // 1000
        return
    for line in raw.splitlines():
        if not line.strip():
            continue
        r = obj(json.loads(line))
        if source == "work":
            yield string(r["text"]), timestamp(r["at"])
        elif source == "codex" and r.get("type") == "event_msg":
            p = obj(r["payload"])
            if p.get("type") == "user_message":
                yield string(p["message"]), timestamp(r["timestamp"])
        elif source == "claude" and r.get("type") == "user":
            if any(
                r.get(k) for k in ("isMeta", "isSidechain", "toolUseResult", "isCompactSummary")
            ):
                continue
            m = obj(r["message"])
            if m.get("role") != "user":
                continue
            content = m["content"]
            if isinstance(content, list):
                if not all(obj(b).get("type") == "text" for b in content):
                    continue
                content = " ".join(string(b["text"]) for b in content)
            if not string(content).lstrip().startswith("<"):
                yield content, timestamp(r["timestamp"])


def load_signals(args, catalog, now, db, manual_at=None):
    result, warnings = [], []
    for source in ("codex", "claude", "opencode", "work"):
        for path in getattr(args, source):
            count = 0
            for prompt, at in turns(read(path), source):
                count += 1
                if 0 <= now - at <= WORK_TTL:
                    result.extend(catalog.extract(prompt, at, source))
            if not count:
                warnings.append(f"{source} 未识别到支持的用户消息，检查导出格式")
    for prompt in args.task:
        if manual_at is None or 0 <= now - manual_at <= WORK_TTL:
            result.extend(
                catalog.extract(prompt, manual_at if manual_at is not None else now, "manual")
            )
    if db is not None:
        result.extend(db.signals(catalog, now))
    return unique(result), warnings


def unique(signals):
    # Repeated messages must never increase a score.
    latest = {}
    for s in signals:
        key = (s.project, s.features, s.source)
        if key not in latest or latest[key].at < s.at:
            latest[key] = s
    return sorted(latest.values(), key=lambda s: (-s.at, s.project, s.features, s.source))
