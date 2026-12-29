"""Derive reading context from local human activity without storing messages."""

import hashlib
import os
import re
from pathlib import Path
from uuid import uuid4

from .core import DAY, Invalid
from .news import clean_prompt, identify


HOSTS = {"opencode": "OpenCode", "codex": "Codex", "claude": "Claude Code"}
KEEP_DAYS = 42
RECENT_DAYS = 7
MAX_CONNECTIONS = 12
COMPLETION = re.compile(
    r"(?:this project is (?:complete|finished)|we (?:have )?(?:completed|finished) this project|"
    r"(?:这个|该|此)项目(?:现已|已经|已)(?:完成|结项|交付))[.!。！]?", re.I
)
DIRECTIONS = {
    "Assistant integrations": r"opencode|claude code|deepseek harness|codex|会话接入|助手接入",
    "News and recommendation": r"recommend(?:er|ations?)|news brief|新闻|推荐|资讯",
    "Search and retrieval": r"fts5|retrieval|\bsearch\b|检索|搜索",
    "Interface design": r"sidebar|typography|ui design|侧边栏|小票|界面|排版",
    "Testing and delivery": r"unit tests?|release|regression|测试|发布|验收",
    "Research and writing": r"literature|research papers?|文献|调研|论文|写作",
    "Education and learning": r"teaching|curriculum|教案|教育|学习",
    "Media and culture": r"video editing|photography|电影|摄影|播客|历史",
}


def new_connection(host, directory, label=""):
    if not isinstance(host, str) or host not in HOSTS:
        raise Invalid("Choose a supported assistant.")
    if not isinstance(directory, str) or not 0 < len(directory) <= 1000:
        raise Invalid("Enter the absolute path to a project folder.")
    if not isinstance(label, str) or len(label) > 80:
        raise Invalid("The project name can contain up to 80 characters.")
    try:
        root = Path(directory.strip()).expanduser()
        if not root.is_absolute() or not root.is_dir():
            raise Invalid("Enter the absolute path to an existing project folder.")
        root = root.resolve()
    except (OSError, RuntimeError) as exc:
        raise Invalid("Dawnfold couldn't open that project folder.") from exc
    identity = hashlib.sha256(os.path.normcase(str(root)).encode()).hexdigest()[:24]
    return {"id": uuid4().hex, "project": identity, "host": host,
            "root": str(root), "label": label.strip() or root.name or str(root)}


def same_folder(directory, root):
    if not isinstance(directory, str):
        return False
    path = Path(directory)
    try:
        return path.is_absolute() and os.path.normcase(str(path.resolve())) == os.path.normcase(root)
    except (OSError, RuntimeError, ValueError):
        return False


def observe(messages, now):
    days, completion = {}, 0
    for raw, at in messages:
        if not isinstance(raw, str) or not now - KEEP_DAYS * DAY <= at <= now + 300:
            continue
        message = clean_prompt(raw)
        if not message or message.startswith(("<", "Assistant:", "助手：", "助手:")):
            continue
        day = str(at // DAY)
        row = days.setdefault(day, {"at": 0, "topics": set(), "directions": set()})
        row["at"] = max(row["at"], at)
        row["topics"].update(identify(message))
        row["directions"].update(name for name, pattern in DIRECTIONS.items()
                                 if re.search(pattern, message, re.I))
        if COMPLETION.fullmatch(message):
            completion = max(completion, at)
    return {
        "days": {day: {"at": row["at"], "topics": sorted(row["topics"]),
                       "directions": sorted(row["directions"])} for day, row in days.items()},
        "completion": completion,
    }


def merge(old, new, now):
    days = {day: row for day, row in old.get("days", {}).items()
            if now - row["at"] <= KEEP_DAYS * DAY}
    for day, row in new["days"].items():
        previous = days.get(day, {"at": 0, "topics": [], "directions": []})
        days[day] = {"at": max(previous["at"], row["at"]),
                     "topics": sorted(set(previous["topics"]) | set(row["topics"])),
                     "directions": sorted(set(previous["directions"]) | set(row["directions"]))}
    latest = max(old.get("completion", 0), new["completion"])
    return {"days": days, "completion": latest if now - latest <= KEEP_DAYS * DAY else 0}


def profile(connections, summaries, decisions, now):
    projects, seen = {}, {}
    for connection in connections:
        ident = connection["project"]
        project = projects.setdefault(ident, {
            "id": ident, "label": connection["label"], "hosts": [], "days": {}, "completion": 0,
        })
        project["hosts"].append(connection["host"])
        summary = summaries.get(connection["id"], {"days": {}, "completion": 0})
        project.update(merge(project, summary, now))
    published, recent = [], {}
    for project in projects.values():
        days = project.pop("days")
        latest = max((row["at"] for row in days.values()), default=0)
        completion = project.pop("completion")
        decision = decisions.get(project["id"], {})
        completed = decision.get("at", 0) if decision.get("status") == "completed" else 0
        reported = completion > decision.get("at", 0)
        status = ("completed" if completed else "review" if reported else
                  "recent" if latest and now - latest <= RECENT_DAYS * DAY else
                  "inactive" if latest else "waiting")
        focus, counts = set(), {}
        for day, row in days.items():
            for topic in row["topics"]:
                seen.setdefault(topic, set()).add(int(day))
            if now - row["at"] <= RECENT_DAYS * DAY:
                focus.update(row["topics"])
                for name in row["directions"]:
                    counts[name] = counts.get(name, 0) + 1
        project.update(status=status, lastActivity=latest, completionAt=completed or (completion if reported else 0),
                       directions=sorted(counts, key=lambda name: (-counts[name], name))[:3],
                       topics=sorted(focus), newActivity=bool(completed and latest > completed))
        published.append(project)
    for project in sorted(published, key=lambda p: -p["lastActivity"]):
        if project["status"] == "recent":
            for topic in project["topics"]:
                recent.setdefault(topic, project["label"])
    recurring = sorted(topic for topic, days in seen.items()
                       if len(days) >= 3 and max(days) - min(days) >= 7 and max(days) >= now // DAY - 21)
    return {"projects": published, "recent": recent, "recurring": recurring}
