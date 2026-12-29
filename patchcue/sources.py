"""Boundary for local snapshots and public upstreams. Never accepts a task."""

import json
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from http.client import HTTPException

from .core import Event, Invalid, affected, items, obj, read, require, string, timestamp, version

MAX_RESPONSE = 4 * 1024 * 1024
GH = "https://github.com"
API = "https://api.github.com"
DATA_ERRORS = (ValueError, TypeError, KeyError, OverflowError, RecursionError, AssertionError)
LEVELS = {"low": 0, "moderate": 1, "high": 2, "critical": 3}


class Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in {"p", "li", "br", "h2", "h3"}:
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def clean_text(raw):
    p = Text()
    p.feed(string(raw)[:64000])
    p.close()
    return " ".join(p.parts)


def normalize(data, catalog, synthetic=False):
    """Only allow listed projects and canonical resource IDs. Ignore embedded URLs."""
    d = obj(data)
    kind, key = string(d["kind"]), string(d["project"])
    project = catalog.projects[key]
    repo = f"{GH}/{project.repo}"
    at = timestamp(d["updated"])
    ref, release, severity, ranges = "", "", "", ()
    if kind == "release":
        release = string(d["version"])
        version(release)
        ref = project.tag + release
        url = f"{repo}/releases/tag/{ref}"
    elif kind in ("issue", "guide"):
        ref = str(d["number"])
        require(re.fullmatch("[1-9][0-9]{0,9}", ref))
        path = "issues" if kind == "issue" else "discussions"
        url = f"{repo}/{path}/{ref}"
    elif kind == "advisory":
        require(project.npm and d.get("reviewed") is True and not d.get("withdrawn"))
        ref, severity = string(d["id"]), string(d["severity"])
        require(re.fullmatch(r"GHSA-[a-z0-9]{4}-[a-z0-9]{4}-[a-z0-9]{4}", ref))
        require(severity in LEVELS)
        url = f"{GH}/advisories/{ref}"
        pairs = []
        for row in items(d["ranges"]):
            expr, fixed = obj(row)["affected"], row.get("fixed") or ""
            affected("0.0.0", expr)
            if fixed:
                version(fixed)
                require(not affected(fixed, expr))
            pairs.append((" ".join(expr.split()), fixed))
        require(0 < len(pairs) <= 50)
        ranges = tuple(pairs)
    else:
        raise Invalid("未知信息类型")
    if synthetic:
        url = url.replace(GH, "https://example.invalid")
    excerpt = clean_text(d.get("text", ""))
    topics = catalog.topics(excerpt)
    return Event(kind, key, at, topics, url, ref, release, ranges, severity, synthetic, excerpt)


def snapshot(path, catalog):
    payload = obj(json.loads(read(path)))
    synthetic = payload.get("synthetic", False)
    require(type(synthetic) is bool)
    rows = items(payload["events"])
    require(len(rows) <= 2000)
    events, bad = [], 0
    for row in rows:
        try:
            events.append(normalize(row, catalog, synthetic))
        except DATA_ERRORS:
            bad += 1
    return events, bad, synthetic


def releases(xml, key, catalog):
    require(not re.search(r"<!DOCTYPE|<!ENTITY", xml, re.IGNORECASE))
    root = ET.fromstring(xml)
    require(root.tag == "{http://www.w3.org/2005/Atom}feed")
    spec = catalog.projects[key]
    prefix = f"{GH}/{spec.repo}/releases/tag/{spec.tag}"
    entries = root.findall("{*}entry")
    events, bad = [], 0
    for entry in entries[:50]:
        try:
            href = entry.find("{*}link")
            require(href is not None)
            url = href.attrib["href"]
            require(url.startswith(f"{GH}/{spec.repo}/releases/tag/"))
            if not url.startswith(prefix):
                continue
            release = url[len(prefix) :]
            if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", release):
                continue
            body = " ".join(
                entry.findtext("{*}" + k) or "" for k in ("title", "content", "summary")
            )
            event = normalize(
                {
                    "kind": "release",
                    "project": key,
                    "version": release,
                    "updated": entry.findtext("{*}updated"),
                    "text": body,
                },
                catalog,
            )
            events.append(event)
        except DATA_ERRORS:
            bad += 1
    return events, bad


def issues(raw, key, catalog):
    events, bad = [], 0
    for d in items(json.loads(raw))[:30]:
        try:
            if "pull_request" in obj(d) or d.get("state") != "closed":
                continue
            events.append(
                normalize(
                    {
                        "kind": "issue",
                        "project": key,
                        "number": d["number"],
                        "updated": d["closed_at"],
                        "text": d["title"],
                    },
                    catalog,
                )
            )
        except DATA_ERRORS:
            bad += 1
    return events, bad


def advisories(raw, catalog):
    events, bad = [], 0
    for d in items(json.loads(raw))[:100]:
        try:
            if obj(d).get("withdrawn_at") or d["type"] != "reviewed":
                continue
            grouped = {}
            for v in items(d["vulnerabilities"]):
                package = obj(obj(v)["package"])
                if package["ecosystem"] != "npm" or package["name"] not in catalog.packages:
                    continue
                key = catalog.packages[package["name"]]
                grouped.setdefault(key, []).append(
                    {
                        "affected": v["vulnerable_version_range"],
                        "fixed": v.get("first_patched_version"),
                    }
                )
            for key, ranges in grouped.items():
                events.append(
                    normalize(
                        {
                            "kind": "advisory",
                            "project": key,
                            "id": d["ghsa_id"],
                            "severity": d["severity"],
                            "reviewed": True,
                            "ranges": ranges,
                            "updated": d["updated_at"],
                        },
                        catalog,
                    )
                )
        except DATA_ERRORS:
            bad += 1
    return events, bad


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "Dawnfold/0.3"})
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=8) as response:
        require(response.status == 200)
        data = response.read(MAX_RESPONSE + 1)
        require(len(data) <= MAX_RESPONSE)
        return data.decode("utf-8-sig")


def endpoints(catalog, sources):
    for key, spec in catalog.projects.items():
        if "releases" in sources:
            yield key, "releases", f"{GH}/{spec.repo}/releases.atom"
        if "issues" in sources:
            yield (
                key,
                "issues",
                (
                    f"{API}/repos/{spec.repo}/issues"
                    "?state=closed&sort=updated&direction=desc&per_page=30"
                ),
            )
    if "advisories" in sources:
        yield (
            "npm",
            "advisories",
            (
                API + "/advisories?type=reviewed&ecosystem=npm"
                "&sort=updated&direction=desc&per_page=100"
            ),
        )


def live(catalog, sources):
    def one(job):
        key, source, url = job
        status = {"name": f"{key}/{source}", "status": "ok", "accepted": 0, "skipped": 0}
        try:
            data = fetch(url)
            if source == "advisories":
                events, bad = advisories(data, catalog)
            elif source == "issues":
                events, bad = issues(data, key, catalog)
            else:
                events, bad = releases(data, key, catalog)
            status.update(accepted=len(events), skipped=bad)
            return events, status
        except urllib.error.HTTPError as exc:
            status["status"] = f"HTTP {exc.code}"
        except (OSError, HTTPException, ET.ParseError, *DATA_ERRORS):
            status["status"] = "请求或解析失败"
        return [], status

    events, health = [], []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for batch, status in pool.map(one, endpoints(catalog, sources)):
            events.extend(batch)
            health.append(status)
    return events, health
