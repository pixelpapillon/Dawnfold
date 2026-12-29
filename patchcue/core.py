"""Small explicit contracts for untrusted data. No network or durable state."""

import json
import re
import tomllib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SAMPLE = ROOT / "sample"
DAY = 86400
WORK_TTL = 7 * DAY
NEWS_TTL = 14 * DAY
MAX_FILE = 8 * 1024 * 1024
VERSION = r"(?:0|[1-9]\d{0,8})\.(?:0|[1-9]\d{0,8})\.(?:0|[1-9]\d{0,8})"


class Invalid(ValueError):
    """Safe, static diagnostic only."""


def require(ok, message="数据格式无效"):
    if not ok:
        raise Invalid(message)


def read(path, limit=MAX_FILE):
    p = Path(path)
    require(not p.is_symlink() and p.is_file(), "请选择常规文件，不能使用符号链接")
    with p.open("rb") as f:
        data = f.read(limit + 1)
    require(len(data) <= limit, "文件超过大小上限")
    return data.decode("utf-8-sig")


def obj(x):
    require(isinstance(x, dict))
    return x


def items(x):
    require(isinstance(x, list))
    return x


def string(x):
    require(isinstance(x, str))
    return x


def timestamp(value):
    dt = datetime.fromisoformat(string(value))
    require(dt.tzinfo is not None, "时间需包含时区")
    return int(dt.timestamp())


def iso(ts):
    return datetime.fromtimestamp(ts, UTC).isoformat().replace("+00:00", "Z")


def version(value):
    require(re.fullmatch(VERSION, string(value), re.ASCII), "仅支持稳定版 x.y.z")
    return tuple(map(int, value.split(".")))


def affected(local, expression):
    """Conjunction of strict numeric comparisons. Unsupported input fails closed."""
    ops = {
        "<": tuple.__lt__,
        "<=": tuple.__le__,
        ">": tuple.__gt__,
        ">=": tuple.__ge__,
        "=": tuple.__eq__,
    }
    checks = []
    require(0 < len(string(expression)) <= 120)
    for part in expression.split(","):
        match = re.fullmatch(r"(<=|>=|<|>|=)?\s*(" + VERSION + ")", part.strip(), re.ASCII)
        require(match, "不支持的公告版本范围")
        checks.append(ops[match[1] or "="](version(local), version(match[2])))
    return all(checks)


@dataclass(frozen=True)
class Project:
    repo: str
    npm: str
    tag: str
    related: tuple


@dataclass(frozen=True)
class Signal:
    project: str
    features: tuple[str, ...]
    at: int
    source: str


@dataclass(frozen=True)
class Event:
    kind: str
    project: str
    at: int
    features: tuple[str, ...]
    url: str
    ref: str
    release: str = ""
    ranges: tuple = ()
    severity: str = ""
    synthetic: bool = False
    excerpt: str = ""


def pattern(name, aliases):
    require(isinstance(aliases, list) and len(aliases) <= 20)
    names = [name, *aliases]
    require(all(0 < len(string(n).strip()) <= 60 for n in names))

    # ASCII identifiers must not match substrings. Chinese may touch "Vite".
    def guarded(label):
        left = r"(?<![a-z0-9])" if label[0].isascii() and label[0].isalnum() else ""
        right = r"(?![a-z0-9])" if label[-1].isascii() and label[-1].isalnum() else ""
        return left + re.escape(label) + right

    return re.compile("|".join(map(guarded, names)), re.IGNORECASE | re.ASCII)


EXCLUDE = re.compile(r"(?:忽略|排除|不看|跳过|不用管|\bignore|\bskip|\bexclude)\s*$", re.IGNORECASE)


def mentioned(rx, sentence):
    return any(not EXCLUDE.search(sentence[: m.start()]) for m in rx.finditer(sentence))


class Catalog:
    def __init__(self, path=None):
        raw = tomllib.loads(read(path or ROOT / "catalog.toml", 65536))
        require(set(raw) == {"projects", "features"})
        require(1 <= len(obj(raw["projects"])) <= 20)
        require(1 <= len(obj(raw["features"])) <= 100)
        self.projects, self.names, self.features, self.packages = {}, {}, {}, {}
        for name, spec in raw["projects"].items():
            require(re.fullmatch("[a-z][a-z0-9-]{0,35}", name))
            require(set(obj(spec)) <= {"repo", "npm", "tag", "related", "aliases"})
            repo = string(spec["repo"])
            require(
                re.fullmatch(
                    r"[A-Za-z0-9][-A-Za-z0-9]{0,38}/[A-Za-z0-9_][-A-Za-z0-9_.]{0,99}", repo
                )
            )
            package, tag = string(spec.get("npm", "")), string(spec.get("tag", "v"))
            require(re.fullmatch(r"[a-zA-Z0-9_.-]{0,40}", tag))
            if package:
                require(re.fullmatch(r"(?:@[\w.-]+/)?[\w.-]+", package, re.ASCII))
                require(package not in self.packages)
                self.packages[package] = name
            neighbors = items(spec.get("related", []))
            require(all(n in raw["projects"] and n != name for n in neighbors))
            self.projects[name] = Project(repo, package, tag, tuple(neighbors))
            self.names[name] = pattern(name, spec.get("aliases", []))
        for name, aliases in raw["features"].items():
            require(re.fullmatch(r"[a-zA-Z0-9_.-]{1,32}", name))
            self.features[name] = pattern(name, aliases)

    def topics(self, text):
        return tuple(sorted(k for k, rx in self.features.items() if rx.search(text)))

    def extract(self, text, at, source):
        # Discard paths, URLs, likely credentials and code fences before matching.
        text = string(text)[:12000]
        text = re.sub(r"(?s)\x60{3}.*?(?:\x60{3}|$)", " ", text)
        text = re.sub(
            r"(?i)(?:https?://|[/~]|[\w.-]{1,100}@|(?:token|password|secret|key)\s*[:=]\s*)\S+",
            " ",
            text,
        )
        # Do not carry features across unrelated sentences or lines.
        for sentence in re.split(r"[。！？；;\n]|\.\s+", text):
            topics = tuple(sorted(k for k, rx in self.features.items() if mentioned(rx, sentence)))
            if topics:
                for key, rx in self.names.items():
                    if mentioned(rx, sentence):
                        yield Signal(key, topics, at, source)


def lock_versions(path, catalog):
    data = obj(json.loads(read(path)))
    require(data.get("lockfileVersion") in (2, 3), "仅支持 npm package-lock v2/v3")
    versions, skipped = {}, 0
    for key, item in obj(data["packages"]).items():
        if not (key.startswith("node_modules/") or "/node_modules/" in key):
            continue
        name = key.rsplit("node_modules/", 1)[1]
        if name not in catalog.packages:
            continue
        if obj(item).get("name", name) != name or item.get("link"):
            skipped += 1
            continue
        try:
            version(item.get("version"))
        except Invalid:
            skipped += 1
            continue
        versions.setdefault(catalog.packages[name], set()).add(item["version"])
    return {k: sorted(v, key=version) for k, v in versions.items()}, skipped
