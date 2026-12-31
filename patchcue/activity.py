"""Derive reading context from local human activity without storing messages."""

import hashlib
import hmac
import os
import re
from copy import deepcopy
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
    r"(?:这个|该|此)项目(?:现已|已经|已)(?:完成|结项|交付))[.!。！]?", re.IGNORECASE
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

# Narrow technical terms and aliases.  Immediate aliases are distinctive enough
# to record on their own.  Ambiguous aliases only count when a clue appears in
# the same sentence, which keeps ordinary prose out of project matching.
KNOWN_TERMS = {
    "FTS5": {
        "immediate": (
            "fts5", "fts 5", "sqlite fts5", "sqlite fts", "full-text search",
            "full text search", "全文检索", "全文搜索",
        ),
        "ambiguous": {
            "search": ("sqlite", "fts", "index", "indexed", "indexing", "query",
                       "retrieval", "rank", "ranking", "全文", "索引", "检索"),
            "检索": ("sqlite", "fts", "index", "索引", "全文", "查询", "匹配"),
            "搜索": ("sqlite", "fts", "index", "索引", "全文", "查询", "匹配"),
            "full text": ("sqlite", "fts", "index", "索引", "全文", "查询"),
        },
    },
    "WebView2": {
        "immediate": (
            "webview2", "webview 2", "web view 2", "webview2 runtime",
            "webview2 控件",
        ),
        "ambiguous": {
            "webview": ("windows", "edge", "chromium", "runtime", "desktop",
                        "embedded", "控件", "窗口", "嵌入", "桌面"),
            "web view": ("windows", "edge", "chromium", "runtime", "desktop",
                         "embedded", "控件", "窗口", "嵌入", "桌面"),
        },
    },
    "WKWebView": {
        "immediate": ("wkwebview", "wk webview", "wk-webview"),
        "ambiguous": {},
    },
    "SQLite": {
        "immediate": ("sqlite", "sqlite3", "sqlite3.exe", "sqlite 数据库"),
        "ambiguous": {},
    },
    "AppKit": {
        "immediate": ("appkit", "nsapplication", "nswindow", "nspanel", "nsview"),
        "ambiguous": {},
    },
    "SwiftUI": {
        "immediate": ("swiftui", "swift ui"),
        "ambiguous": {},
    },
    "Python": {
        "immediate": ("python", "python3", "cpython"),
        "ambiguous": {},
    },
    "Codex": {
        "immediate": ("codex", "openai codex", "codex cli", "codex app-server"),
        "ambiguous": {},
    },
    "OpenCode": {
        "immediate": ("opencode",),
        "ambiguous": {},
    },
    "Claude Code": {
        "immediate": ("claude code", "claude-code", "claudecode"),
        "ambiguous": {},
    },
    "DeepSeek": {
        "immediate": ("deepseek", "deepseek harness"),
        "ambiguous": {},
    },
    "Dawnfold": {
        "immediate": ("dawnfold",),
        "ambiguous": {},
    },
    "PatchCue": {
        "immediate": ("patchcue",),
        "ambiguous": {},
    },
    "JavaScript": {
        "immediate": ("javascript", "ecmascript", "node.js", "nodejs"),
        "ambiguous": {},
    },
    "TypeScript": {
        "immediate": ("typescript",),
        "ambiguous": {},
    },
    "Rust": {
        "immediate": ("rustlang", "rustc", "cargo.toml"),
        "ambiguous": {
            "rust": ("cargo", "rustc", "compiler", "crate", "borrow checker",
                     "manual", "programming", "编译", "编程", "代码"),
        },
    },
    "Swift": {
        "immediate": ("swift 6", "swift language", "xcode"),
        "ambiguous": {
            "swift": ("ios", "macos", "appkit", "swiftui", "wkwebview",
                      "compiler", "programming", "编译", "编程"),
        },
    },
    "RSS": {
        "immediate": ("rss", "rss feed", "rss 订阅", "atom feed", "atom 订阅"),
        "ambiguous": {},
    },
    "Sidebar": {
        "immediate": ("侧边栏", "侧栏"),
        "ambiguous": {
            "sidebar": ("ui", "layout", "panel", "reader", "desktop", "interface",
                        "界面", "布局", "面板", "阅读器", "应用"),
            "边栏": ("ui", "layout", "panel", "界面", "布局", "面板", "阅读器"),
        },
    },
    "Regression tests": {
        "immediate": ("pytest", "unittest", "unit test", "unit tests",
                      "regression test", "regression tests", "测试用例"),
        "ambiguous": {
            "test": ("unit", "regression", "pytest", "unittest", "coverage",
                     "suite", "fixture", "ci", "单元", "回归", "用例", "覆盖"),
            "tests": ("unit", "regression", "pytest", "unittest", "coverage",
                      "suite", "fixture", "ci", "单元", "回归", "用例", "覆盖"),
            "testing": ("unit", "regression", "pytest", "unittest", "coverage",
                        "suite", "fixture", "ci", "单元", "回归", "用例", "覆盖"),
            "测试": ("单元", "回归", "用例", "覆盖", "自动化", "pytest", "unittest"),
        },
    },
    "Backup and restore": {
        "immediate": ("fsync", "sqlite backup", "before-install"),
        "ambiguous": {
            "backup": ("sqlite", "database", "snapshot", "restore", "rollback",
                       "fsync", "备份", "数据库", "快照", "恢复"),
            "restore": ("sqlite", "database", "backup", "snapshot", "rollback",
                        "备份", "数据库", "快照", "恢复"),
            "备份": ("sqlite", "数据库", "快照", "恢复", "还原", "rollback"),
            "恢复": ("sqlite", "数据库", "快照", "备份", "还原", "backup"),
        },
    },
    "Loopback service": {
        "immediate": ("loopback", "127.0.0.1", "回环地址", "回环"),
        "ambiguous": {},
    },
}

_KNOWN_LOWER = {name.casefold(): name for name in KNOWN_TERMS}
_ALIAS_TO_CANONICAL = {}
_DIRECT_ALIASES = {}
_CLUE_ALIASES = {}
for _canonical, _spec in KNOWN_TERMS.items():
    _KNOWN_LOWER[_canonical.casefold()] = _canonical
    for _alias in _spec["immediate"]:
        _ALIAS_TO_CANONICAL[_alias.casefold()] = _canonical
        _DIRECT_ALIASES.setdefault(_canonical, []).append(_alias)
    for _alias, _clues in _spec["ambiguous"].items():
        _ALIAS_TO_CANONICAL[_alias.casefold()] = _canonical
        _CLUE_ALIASES.setdefault(_canonical, []).append((_alias, _clues))


def _alias_regex(alias):
    escaped = re.escape(alias)
    left = r"(?<![A-Za-z0-9_])" if alias[:1].isascii() and alias[:1].isalnum() else ""
    right = r"(?![A-Za-z0-9_])" if alias[-1:].isascii() and alias[-1:].isalnum() else ""
    return re.compile(left + escaped + right, re.IGNORECASE)


_DIRECT_PATTERNS = {
    canonical: [(alias, _alias_regex(alias)) for alias in aliases]
    for canonical, aliases in _DIRECT_ALIASES.items()
}
_CLUE_PATTERNS = {
    canonical: [
        (alias, _alias_regex(alias), tuple(_alias_regex(clue) for clue in clues))
        for alias, clues in entries
    ]
    for canonical, entries in _CLUE_ALIASES.items()
}
_ALL_ALIAS_PATTERN = re.compile(
    "|".join(
        _alias_regex(alias).pattern
        for alias in sorted(_ALIAS_TO_CANONICAL, key=len, reverse=True)
    ),
    re.IGNORECASE,
)

_SEGMENT_SPLIT = re.compile(r"(?<=[.!?])\s+|[。！？；;]\s*|\n+")
_URL_PATTERN = re.compile(r"\b(?:https?|ftp|file)://\S+", re.IGNORECASE)
_PATH_PATTERN = re.compile(
    r"""(?<![\w])(?:(?:[A-Za-z]:[\\/])|(?:~|\.{1,2})?[\\/])[^\s"'`<>|]+"""
    r"""|(?<![\w])[\w.@%+\-]+(?:[\\/][\w.@%+\-]+)+[/\\]?""",
    re.ASCII,
)
_FILE_PATTERN = re.compile(
    r"""(?<![\w-])[\w-]{1,80}\.(?:py|js|mjs|cjs|ts|tsx|jsx|json|jsonl|toml|md|"""
    r"""txt|sql|html|htm|css|scss|swift|rs|ps1|sh|bat|cmd|lock|cfg|ini|yaml|"""
    r"""yml|xml|log|csv|xhtml|webp|png|jpg|jpeg|svg)\b""",
    re.IGNORECASE,
)
_TAG_PATTERN = re.compile(r"<[^>\n]{1,200}>")
_UNKNOWN_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_-]{2,39}")
_HEX_LONG = re.compile(r"[0-9a-f]{16,}", re.IGNORECASE)

_COMMON_WORDS = frozenset("""
a about above after again against all am an and any are as at be because been before being
below between both but by can could did do does doing down during each few for from further
had has have having he her here hers herself him himself his how i if in into is it its
itself just me more most my myself no nor not now of off on once only or other our ours
ourselves out over own same she should so some such than that the their theirs them
themselves then there these they this those through to too under until up very was we were
what when where which while who whom why will with would you your yours yourself yourselves
able across actually add added adding after again allow allows already also always another
answer app application around ask asked available back based basic because become becomes
before begin being best better big build builds built call called can cannot case cases
change changed changes check checked checking clean clear client close code codebase comes
coming common complete completed config configuration connect connected connection
connections consider contains content continue could create created creates current data
database date day days default delete deleted describe design detail details did different
display does done down each edit edited else end enough error errors even every example
explain feature features feel few file files filter final find first fix fixed fixing folder
folders follow following form found from full get gets give given goes going good great
group guide handle handles has have help here high history how however idea ideas if
implement implemented important include includes including index indexed indexing info
information input inside instead install installed interface into issue issues item items
just keep key kind know known last later layout learn least less let level like likely line
lines link links list little local long look looks made main make makes making many may
maybe mean means mention mentioned message messages might model models more most move much
must name named need needed needs never new news next nice night no none not note notes
nothing now number of off old on once one only open opened opening option options or order
other our out output over own page pages panel panels part path paths people per permission
permissions place please point possible prefer pretty private probably problem process
produce program project projects prompt prompts proper provide public put question quick
quite read reader readers reading real really reason recommend recommendation record
records reference release released remove removed render rendered replace report require
required reset resolve resolved rest restore restored result results return review
reviewed right run running same save saved say says search see seem seen send set setting
settings several should show side sidebar simple since single site small so some something
sometimes soon sort source sources start state stay step still stop story stories strong
style suggest support supported sure switch sync system table take talk tell test tests
testing text than that the their them then there these they thing things think this those
though thought three through time title today together too took tool tools topic topics
total try turn two type under understand update updated updates use used useful user users
using value values version very view want wanted watch way week well were what when where
which while who why will window windows with without work worked working works world would
write writing written year yes yet you your
""".split())
NON_UNKNOWN = frozenset(
    {
        *_COMMON_WORDS,
        *(_alias.casefold() for _alias in _ALIAS_TO_CANONICAL),
        *(_canonical.casefold() for _canonical in KNOWN_TERMS),
        *(
            clue.casefold()
            for entries in KNOWN_TERMS.values()
            for alias, clues in entries["ambiguous"].items()
            for clue in (alias, *clues)
        ),
    }
)


def _term_key_from(term_key):
    if term_key is None:
        return None
    if isinstance(term_key, bytes):
        return term_key
    if isinstance(term_key, str):
        return term_key.encode("utf-8")
    return str(term_key).encode("utf-8")


def term_hash(token, term_key=None):
    """Return a pseudonymous key for an otherwise unknown token."""
    normalized = " ".join(str(token).casefold().split())
    payload = ("patchcue-activity-term-v1\x00" + normalized).encode("utf-8")
    key = _term_key_from(term_key)
    if key is None:
        digest = hashlib.sha256(payload).hexdigest()
    else:
        digest = hmac.new(key, payload, hashlib.sha256).hexdigest()
    return "h:" + digest[:16]


def _clean_for_terms(text):
    if not isinstance(text, str):
        return ""
    text = re.sub(r"(?s)```.*?(?:```|$)", " ", text[:12000])
    text = _URL_PATTERN.sub(" ", text)
    text = _PATH_PATTERN.sub(" ", text)
    text = _FILE_PATTERN.sub(" ", text)
    text = _TAG_PATTERN.sub(" ", text)
    return text[:12000]


def _segments(text):
    return [part for part in _SEGMENT_SPLIT.split(text) if part]


def _extract_terms(text, term_key=None, *, extra_hash_keys=False, cap_unknown=8):
    cleaned = _clean_for_terms(text)
    found = {}
    for canonical, patterns in _DIRECT_PATTERNS.items():
        matches = 0
        for _, pattern in patterns:
            matches += len(pattern.findall(cleaned))
        if matches:
            found[canonical] = {"label": canonical, "known": True,
                                "count": min(matches, 9)}
    for canonical, entries in _CLUE_PATTERNS.items():
        total = 0
        for segment in _segments(cleaned):
            for alias, alias_pattern, clue_patterns in entries:
                if not alias_pattern.search(segment):
                    continue
                if any(clue.search(segment) for clue in clue_patterns):
                    total += len(alias_pattern.findall(segment))
        if total and canonical not in found:
            found[canonical] = {"label": canonical, "known": True,
                                "count": min(total, 9)}
    leftovers = _ALL_ALIAS_PATTERN.sub(" ", cleaned)
    counts = {}
    for match in _UNKNOWN_TOKEN.finditer(leftovers):
        raw = match.group(0)
        token = raw.strip("-_")
        if not token or token.casefold() in NON_UNKNOWN:
            continue
        lower = token.casefold()
        if len(lower) < 4 or _HEX_LONG.fullmatch(lower):
            continue
        # Unknown prose is dropped.  Keep identifier-shaped tokens only:
        # versions/IDs with digits, separators, real camelCase, or acronyms.
        shaped = (
            any(char.isdigit() for char in token)
            or "_" in token
            or "-" in token
            or bool(re.search(r"[a-z][A-Z]", token))
            or (token.isupper() and len(token) >= 4)
        )
        if not shaped:
            continue
        if token.startswith(("-", "_")) or token.endswith(("-", "_")):
            continue
        if any(part in NON_UNKNOWN for part in re.split(r"[-_]", lower) if part):
            continue
        record = counts.setdefault(lower, {"count": 0, "display": token})
        record["count"] = min(9, record["count"] + 1)
    for token in sorted(counts, key=lambda item: (-counts[item]["count"], item))[:cap_unknown]:
        record = counts[token]
        keys = [term_hash(token, term_key)]
        if extra_hash_keys and term_key is not None:
            default = term_hash(token, None)
            if default not in keys:
                keys.append(default)
        for key in keys:
            found[key] = {"label": record["display"], "known": False,
                          "count": record["count"]}
    return found


def _clean_terms(value):
    if not isinstance(value, dict):
        return {}
    cleaned = {}
    for key, count in value.items():
        if not isinstance(key, str) or not key or len(key) > 120:
            continue
        if isinstance(count, bool) or not isinstance(count, (int, float)):
            continue
        count = int(count)
        if 0 < count:
            cleaned[key] = min(9, count)
    return cleaned


def _row_field(row, name):
    value = row.get(name, ()) if isinstance(row, dict) else ()
    if not isinstance(value, (list, tuple, set)):
        return set()
    return {item for item in value if isinstance(item, str)}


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
            "root": str(root), "label": label.strip() or root.name or str(root),
            "nonce": uuid4().hex}


def same_folder(directory, root):
    if not isinstance(directory, str):
        return False
    path = Path(directory)
    try:
        return path.is_absolute() and os.path.normcase(str(path.resolve())) == os.path.normcase(root)
    except (OSError, RuntimeError, ValueError):
        return False


def observe(messages, now, *, term_key=None):
    days, completion = {}, 0
    for raw, at in messages:
        if (not isinstance(raw, str) or isinstance(at, bool)
                or not isinstance(at, (int, float))
                or not now - KEEP_DAYS * DAY <= at <= now + 300):
            continue
        message = clean_prompt(raw)
        if not message or message.startswith(("<", "Assistant:", "助手：", "助手:")):
            continue
        at = int(at)
        day = str(at // DAY)
        row = days.setdefault(day, {"at": 0, "topics": set(), "directions": set(), "terms": {}})
        row["at"] = max(row["at"], at)
        row["topics"].update(identify(message))
        row["directions"].update(name for name, pattern in DIRECTIONS.items()
                                 if re.search(pattern, message, re.IGNORECASE))
        for key, term in _extract_terms(message, term_key).items():
            row["terms"][key] = min(9, row["terms"].get(key, 0) + term["count"])
        if COMPLETION.fullmatch(message):
            completion = max(completion, at)
    return {
        "days": {day: {"at": row["at"], "topics": sorted(row["topics"]),
                       "directions": sorted(row["directions"]),
                       "terms": dict(sorted(row["terms"].items()))}
                 for day, row in days.items()},
        "completion": completion,
    }


def merge(old, new, now):
    old = old if isinstance(old, dict) else {}
    new = new if isinstance(new, dict) else {}
    days = {}

    def absorb(source, *, sum_terms):
        source_days = source.get("days", {})
        if not isinstance(source_days, dict):
            return
        for day, row in source_days.items():
            if not isinstance(day, str) or not isinstance(row, dict):
                continue
            at = row.get("at", 0)
            if isinstance(at, bool) or not isinstance(at, (int, float)):
                continue
            if now - at > KEEP_DAYS * DAY:
                continue
            at = int(at)
            previous = days.setdefault(day, {"at": 0, "topics": set(),
                                             "directions": set(), "terms": {}})
            previous["at"] = max(previous["at"], at)
            previous["topics"].update(_row_field(row, "topics"))
            previous["directions"].update(_row_field(row, "directions"))
            for key, count in _clean_terms(row.get("terms")).items():
                if sum_terms:
                    previous["terms"][key] = min(9, previous["terms"].get(key, 0) + count)
                else:
                    previous["terms"][key] = max(previous["terms"].get(key, 0), count)

    absorb(old, sum_terms=False)
    absorb(new, sum_terms=True)
    old_completion = old.get("completion", 0)
    new_completion = new.get("completion", 0)
    if not isinstance(old_completion, (int, float)) or isinstance(old_completion, bool):
        old_completion = 0
    if not isinstance(new_completion, (int, float)) or isinstance(new_completion, bool):
        new_completion = 0
    latest = max(int(old_completion), int(new_completion))
    return {
        "days": {day: {"at": row["at"], "topics": sorted(row["topics"]),
                       "directions": sorted(row["directions"]),
                       "terms": dict(sorted(row["terms"].items()))}
                 for day, row in days.items()},
        "completion": latest if now - latest <= KEEP_DAYS * DAY else 0,
    }


def profile(connections, summaries, decisions, now):
    projects, seen = {}, {}
    for connection in connections:
        if not isinstance(connection, dict):
            continue
        ident = connection.get("project")
        if not isinstance(ident, str) or not ident:
            continue
        project = projects.setdefault(ident, {
            "id": ident, "label": connection.get("label", ident), "hosts": [],
            "days": {}, "completion": 0,
        })
        host = connection.get("host")
        if isinstance(host, str):
            project["hosts"].append(host)
        summary = summaries.get(connection.get("id"), {"days": {}, "completion": 0})
        if not isinstance(summary, dict):
            summary = {"days": {}, "completion": 0}
        project.update(merge(project, summary, now))
    published, recent = [], {}
    for project in projects.values():
        days = project.pop("days")
        latest = max((row.get("at", 0) for row in days.values()), default=0)
        completion = project.pop("completion")
        decision = decisions.get(project["id"], {}) if isinstance(decisions, dict) else {}
        if not isinstance(decision, dict):
            decision = {}
        decision_at = decision.get("at", 0)
        if isinstance(decision_at, bool) or not isinstance(decision_at, (int, float)):
            decision_at = 0
        decision_at = int(decision_at)
        completed = decision_at if decision.get("status") == "completed" else 0
        reported = completion > decision_at
        status = ("completed" if completed else "review" if reported else
                  "recent" if latest and now - latest <= RECENT_DAYS * DAY else
                  "inactive" if latest else "waiting")
        focus, counts = set(), {}
        for day, row in days.items():
            for topic in _row_field(row, "topics"):
                try:
                    seen.setdefault(topic, set()).add(int(day))
                except (TypeError, ValueError):
                    continue
            if now - row.get("at", 0) <= RECENT_DAYS * DAY:
                focus.update(_row_field(row, "topics"))
                for name in _row_field(row, "directions"):
                    counts[name] = counts.get(name, 0) + 1
        project.update(status=status, lastActivity=latest,
                       completionAt=completed or (completion if reported else 0),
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


def _project_evidence(connections, summaries, now):
    projects = {}
    summaries = summaries if isinstance(summaries, dict) else {}
    for connection in connections:
        if not isinstance(connection, dict):
            continue
        ident = connection.get("project")
        if not isinstance(ident, str) or not ident:
            continue
        entry = projects.setdefault(ident, {"label": connection.get("label", ident),
                                            "hosts": [], "days": {}})
        host = connection.get("host")
        if isinstance(host, str) and host not in entry["hosts"]:
            entry["hosts"].append(host)
        summary = summaries.get(connection.get("id"))
        if isinstance(summary, dict):
            entry["days"] = merge(
                {"days": entry["days"], "completion": 0}, summary, now,
            )["days"]
    evidence = {}
    for ident, entry in projects.items():
        terms = {}
        for row in entry["days"].values():
            at = row.get("at", 0)
            if isinstance(at, bool) or not isinstance(at, (int, float)):
                continue
            at = int(at)
            if now - at > KEEP_DAYS * DAY:
                continue
            for key, count in _clean_terms(row.get("terms")).items():
                record = terms.setdefault(key, {"count": 0, "days": 0,
                                                "recentDays": 0, "lastActivity": 0})
                record["count"] = min(99, record["count"] + count)
                record["days"] += 1
                record["lastActivity"] = max(record["lastActivity"], at)
                if at >= now - RECENT_DAYS * DAY:
                    record["recentDays"] += 1
        evidence[ident] = {"label": entry["label"], "hosts": entry["hosts"],
                           "terms": terms}
    return evidence


def _term_weight(record, now):
    last = record.get("lastActivity", 0)
    age = max(0, now - last)
    recency = max(0.0, min(1.0, 1.0 - age / (KEEP_DAYS * DAY)))
    weight = (0.30 + 0.12 * min(record.get("days", 0), 3)
              + 0.12 * min(record.get("recentDays", 0), 2) + 0.14 * recency)
    return round(max(0.05, min(0.98, weight)), 3)


def _edit_identity(term):
    cleaned = " ".join(term.split()) if isinstance(term, str) else ""
    canonical = _ALIAS_TO_CANONICAL.get(cleaned.casefold()) or _KNOWN_LOWER.get(
        cleaned.casefold()
    )
    if canonical:
        return canonical, canonical, True
    if re.fullmatch(r"h:[0-9a-f]{16}", cleaned):
        return cleaned, cleaned, False
    return term_hash(cleaned, None), cleaned, False


def _normalized_operations(raw):
    operations = []

    def put(term, value, explicit_label=None):
        if not isinstance(term, str) or not term.strip():
            return
        operation = value
        label = explicit_label
        if isinstance(value, dict):
            operation = (value.get("operation") or value.get("state")
                         or value.get("action"))
            label = value.get("label") or value.get("term") or label
        if not isinstance(operation, str) or operation not in ("pin", "ignore"):
            return
        cleaned = " ".join(term.split())
        if not cleaned or len(cleaned) > 100 or not cleaned.isprintable():
            return
        key, display, known = _edit_identity(cleaned)
        if isinstance(label, str) and 0 < len(label.strip()) <= 100:
            display = " ".join(label.split())
        operations.append((key, operation, display, known))

    if not isinstance(raw, dict):
        return operations
    if "terms" in raw and isinstance(raw["terms"], dict):
        raw = raw["terms"]
    for name in ("pins", "pin"):
        listing = raw.get(name)
        if isinstance(listing, (list, tuple)):
            for term in listing:
                put(term, "pin")
    for name in ("ignores", "ignore", "ignored"):
        listing = raw.get(name)
        if isinstance(listing, (list, tuple)):
            for term in listing:
                put(term, "ignore")
    for term, value in raw.items():
        if term in {"pins", "pin", "ignores", "ignore", "ignored", "terms"}:
            continue
        if isinstance(value, str) and value not in ("pin", "ignore", "reset"):
            continue
        if isinstance(value, str) and value == "reset":
            continue
        put(term, value)
    return operations


def edit_interest(edits, project_id, term, operation):
    if edits is None:
        edits = {}
    if not isinstance(edits, dict):
        raise Invalid("The interest settings are invalid.")
    if not isinstance(project_id, str) or not project_id or len(project_id) > 128:
        raise Invalid("Choose a connected project.")
    if not isinstance(term, str):
        raise Invalid("Enter an interest term.")
    cleaned = " ".join(term.split())
    if not 0 < len(cleaned) <= 100 or not cleaned.isprintable():
        raise Invalid("Enter an interest term up to 100 characters.")
    if operation not in ("pin", "ignore", "reset"):
        raise Invalid("Choose how to adjust this interest.")
    result = deepcopy(edits)
    raw_project = result.get(project_id)
    if raw_project is None:
        project = {}
    elif isinstance(raw_project, dict):
        if "terms" in raw_project and isinstance(raw_project["terms"], dict):
            project = deepcopy(raw_project["terms"])
        else:
            project = deepcopy(raw_project)
    else:
        raise Invalid("The interest settings are invalid.")
    key, display, known = _edit_identity(cleaned)
    identity = key
    for existing in list(project):
        existing_key, _, _ = _edit_identity(existing)
        if existing_key == identity:
            project.pop(existing, None)
    if operation != "reset":
        project[display if known else cleaned] = operation
    if project:
        result[project_id] = project
    else:
        result.pop(project_id, None)
    return result


def _editable_rows(project_id, evidence, edits, now):
    rows = {}
    for key, record in evidence.items():
        known = key in KNOWN_TERMS
        rows[key] = {
            "term": key if known else key,
            "key": key,
            "label": key if known else key,
            "known": known,
            "state": "inferred",
            "weight": _term_weight(record, now),
            "editable": True,
            "evidence": {
                "count": record["count"],
                "days": record["days"],
                "recentDays": record["recentDays"],
                "lastActivity": record["lastActivity"],
            },
        }
    raw_edits = None
    if isinstance(edits, dict):
        raw_edits = edits.get(project_id)
    for key, operation, display, known in _normalized_operations(raw_edits):
        if operation == "ignore":
            row = rows.setdefault(key, {
                "term": display if known else key,
                "key": key,
                "label": display if known else key,
                "known": known,
                "state": "ignored",
                "weight": 0.0,
                "editable": True,
                "evidence": {"count": 0, "days": 0,
                             "recentDays": 0, "lastActivity": 0},
            })
            row["state"] = "ignored"
            row["weight"] = 0.0
            row["ignored"] = True
        else:
            row = rows.get(key)
            if row is None:
                row = {
                    "term": display if known else display,
                    "key": key,
                    "label": display,
                    "known": known,
                    "state": "pinned",
                    "weight": 1.0,
                    "editable": True,
                    "evidence": {"count": 0, "days": 0,
                                 "recentDays": 0, "lastActivity": 0},
                }
                rows[key] = row
            row["state"] = "pinned"
            row["weight"] = 1.0
            row["pinned"] = True
            row["ignored"] = False
            row["term"] = key if known else display
            row["label"] = key if known else display
    for row in rows.values():
        if row["state"] != "ignored" and "pinned" not in row:
            row["pinned"] = False
            row["ignored"] = False
    return sorted(
        rows.values(),
        key=lambda row: (row["state"] == "ignored", -row["weight"], row["term"], row["key"]),
    )


def project_interests(connections, summaries, decisions, now, *, edits=None, term_key=None):
    profiled = profile(connections, summaries, decisions, now)
    status = {project["id"]: project for project in profiled["projects"]}
    evidence = _project_evidence(connections, summaries, now)
    projects = {}
    for ident, project in status.items():
        rows = _editable_rows(ident, evidence.get(ident, {}).get("terms", {}),
                              edits, now)
        projects[ident] = rows
    return projects


def project_matches(connections, summaries, decisions, stories, now, *, edits=None,
                    term_key=None):
    profiled = profile(connections, summaries, decisions, now)
    statuses = {project["id"]: project for project in profiled["projects"]}
    evidence = _project_evidence(connections, summaries, now)
    projects = {}
    for ident, project in statuses.items():
        terms = {}
        if project["status"] not in ("completed", "review"):
            for key, record in evidence.get(ident, {}).get("terms", {}).items():
                if key not in KNOWN_TERMS and record["days"] < 2:
                    continue
                terms[key] = {
                    "weight": _term_weight(record, now),
                    "known": key in KNOWN_TERMS,
                    "pinned": False,
                    "display": key if key in KNOWN_TERMS else None,
                    "phrase": None,
                }
        raw_edits = edits.get(ident) if isinstance(edits, dict) else None
        for key, operation, display, known in _normalized_operations(raw_edits):
            if operation == "ignore":
                terms.pop(key, None)
            else:
                terms[key] = {
                    "weight": 1.0,
                    "known": known,
                    "pinned": True,
                    "display": key if known else display,
                    "phrase": None if known else display,
                }
        projects[ident] = terms
    if not any(projects.values()):
        return {}
    matches = {}
    for story in stories:
        if not isinstance(story, dict):
            continue
        story_id = story.get("id")
        if not isinstance(story_id, str) or not story_id:
            continue
        title = story.get("title") if isinstance(story.get("title"), str) else ""
        summary = story.get("summary") if isinstance(story.get("summary"), str) else ""
        text = title + "\n" + summary
        story_terms = _extract_terms(text, term_key, extra_hash_keys=True)
        normalized_text = " ".join(_clean_for_terms(text).casefold().split())
        best = None
        for ident, terms in projects.items():
            label = statuses[ident]["label"]
            for key, term in terms.items():
                matched_public = story_terms.get(key)
                phrase_match = False
                if matched_public is None and term.get("phrase"):
                    phrase = " ".join(str(term["phrase"]).casefold().split())
                    if phrase and re.search(
                            r"(?<![a-z0-9_])" + re.escape(phrase) + r"(?![a-z0-9_])",
                            normalized_text):
                        phrase_match = True
                if matched_public is None and not phrase_match:
                    continue
                if term["known"]:
                    display = key
                elif term.get("display") and term["pinned"]:
                    display = term["display"]
                elif matched_public is not None:
                    display = matched_public["label"]
                else:
                    display = term.get("phrase") or term.get("display") or key
                candidate = {
                    "label": label,
                    "projectId": ident,
                    "term": display,
                    "weight": round(max(0.0, min(1.0, float(term["weight"]))), 3),
                    "_pinned": 1 if term["pinned"] else 0,
                }
                rank = (-candidate["weight"], -candidate["_pinned"],
                        candidate["projectId"], candidate["term"])
                if best is None or rank < best[0]:
                    best = (rank, candidate)
        if best is not None:
            candidate = dict(best[1])
            candidate.pop("_pinned", None)
            matches[story_id] = candidate
    return matches
