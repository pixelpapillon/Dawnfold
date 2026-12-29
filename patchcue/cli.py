"""Commands intentionally separate capture, inspection, discovery and feedback."""

import argparse
import json
import re
import sqlite3
import sys
import time
import unicodedata
from dataclasses import asdict
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import urlsplit

from . import __version__
from .core import SAMPLE, Catalog, Invalid, lock_versions, require, timestamp
from .inputs import hook, load_signals
from .rank import rank
from .render import make_report, terminal, write_html
from .sources import endpoints, live, snapshot
from .state import State

SAMPLE_TIME = "2026-06-12T08:00:00Z"
PUBLIC = ("releases", "issues", "advisories")


def parser():
    root = argparse.ArgumentParser(prog="dawnfold", description="A personal newspaper")
    root.add_argument("--version", action="version", version=f"Dawnfold {__version__}")
    commands = root.add_subparsers(dest="command", required=True)
    sidebar = commands.add_parser("sidebar", help="serve the local news receipt")
    sidebar.add_argument("--port", type=int, default=8765)
    sidebar.add_argument("--news-db", metavar="FILE", help="use a dedicated news database file")
    today_command = commands.add_parser("today", help="print the cached daily edition")
    today_command.add_argument(
        "--news-db", metavar="FILE", help="use a dedicated news database file"
    )
    today_command.add_argument(
        "--json", action="store_true", help="print the portable edition as JSON"
    )
    demo = commands.add_parser("demo", help="离线合成示例，无需配置")
    demo.add_argument("--scenario", choices=("all", "ssr", "hmr", "fixed", "quiet"), default="all")
    brief = commands.add_parser("brief", help="根据指定工作输入生成简报")
    profile = commands.add_parser("profile", help="离线预览提取后的信号和锁定版本")
    capture = commands.add_parser("capture", help="从标准输入接收一个 UserPromptSubmit")
    capture.add_argument("source", choices=("codex", "claude"))
    capture.add_argument("--root", help="只接收 cwd 位于指定绝对目录内的事件")
    hide = commands.add_parser("ack", help="标为已处理或暂缓")
    hide.add_argument("id")
    hide.add_argument("--days", type=int, default=30)
    plan = commands.add_parser("sources", help="离线列出可能访问的公开端点")
    for cmd in (brief, profile, capture, plan):
        cmd.add_argument("--config", metavar="TOML", help="使用自己的公开项目和术语清单")
    for cmd in (brief, profile, capture, hide):
        cmd.add_argument(
            "--state",
            required=cmd in (capture, hide),
            metavar="DB",
            help="显式指定该工作区的本地状态文件",
        )
    for cmd in (profile, brief):
        for flag in ("codex", "claude", "opencode", "work", "task"):
            cmd.add_argument(
                "--" + flag,
                action="append",
                default=[],
                metavar="TEXT" if flag == "task" else "FILE",
            )
        cmd.add_argument("--lock", metavar="PACKAGE-LOCK")
        cmd.add_argument("--at", help="离线回放用，必须带时区")
    src = brief.add_mutually_exclusive_group(required=True)
    src.add_argument("--feed", metavar="JSON", help="读取本地候选快照")
    src.add_argument("--live", choices=PUBLIC, nargs="+", help="显式允许访问选定的公开源")
    brief.add_argument("--watch", type=int, metavar="SECONDS", help="前台轮询，间隔至少 900 秒")
    for cmd in (demo, brief):
        cmd.add_argument("--json", action="store_true", help="结构化输出含逐项打分")
        cmd.add_argument("--html", metavar="NEW_FILE", help="生成独立网页，不覆盖已有文件")
    return root


def prepare_demo(args):
    scenario = args.scenario
    args.live = args.watch = args.state = args.config = None
    args.feed, args.at = SAMPLE / "events.json", SAMPLE_TIME
    args.task, args.codex, args.claude, args.opencode, args.work = [], [], [], [], []
    args.lock = SAMPLE / ("updated-lock.json" if scenario == "fixed" else "package-lock.json")
    if scenario == "quiet":
        args.lock = None
    if scenario in ("all", "ssr", "fixed"):
        args.codex = [SAMPLE / "codex.jsonl"]
    if scenario == "hmr":
        args.work = [SAMPLE / "work.jsonl"]
    if scenario == "all":
        args.claude, args.opencode = [SAMPLE / "claude.jsonl"], [SAMPLE / "opencode.json"]


STORY_FIELDS = ("id", "title", "summary", "url", "source", "at", "kind")
ANSI = re.compile(
    r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]"
    r"|(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c|$)"
    r"|\x1b[@-_]"
)


def _clean_text(value):
    """Drop terminal escapes, controls and bidi formatting from untrusted text."""
    value = ANSI.sub("", value)
    return "".join(
        " " if char.isspace() else char
        for char in value
        if char.isspace() or unicodedata.category(char)[0] != "C"
    )


def _display(value, limit):
    text = " ".join(_clean_text(value).split())
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def _public_link(value):
    text = _clean_text(value).strip()
    if not text or len(text) > 2048 or any(char.isspace() for char in text):
        return ""
    try:
        parts = urlsplit(text)
        host = parts.hostname
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https"):
        return ""
    if parts.username is not None or parts.password is not None:
        return ""
    if parts.scheme and not host:
        return ""
    return text


def _published(at):
    try:
        return datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%d %H:%M UTC")
    except (OverflowError, OSError, ValueError):
        return ""


def _edition_view(edition):
    """Check the portable edition v1 contract and keep only public fields."""
    if (
        not isinstance(edition, dict)
        or type(edition.get("schema")) is not int
        or edition["schema"] != 1
    ):
        raise Invalid("Unsupported cached edition format.")
    day, stories = edition.get("day"), edition.get("stories")
    if not isinstance(day, str) or not isinstance(stories, list):
        raise Invalid("Unsupported cached edition format.")
    day = _clean_text(day).strip()
    try:
        valid_day = len(day) == 10 and date.fromisoformat(day).isoformat() == day
    except ValueError:
        valid_day = False
    if not valid_day:
        raise Invalid("Unsupported cached edition format.")
    public = []
    for story in stories:
        if not isinstance(story, dict):
            raise Invalid("Unsupported cached edition format.")
        clean = {}
        for key in ("id", "title", "summary", "source", "kind"):
            value = story.get(key)
            if not isinstance(value, str):
                raise Invalid("Unsupported cached edition format.")
            clean[key] = _clean_text(value)
        url, at = story.get("url"), story.get("at")
        if not isinstance(url, str) or type(at) is not int:
            raise Invalid("Unsupported cached edition format.")
        clean["url"], clean["at"] = _public_link(url), at
        public.append({key: clean[key] for key in STORY_FIELDS})
    return {"schema": 1, "day": day, "stories": public}


def _today_text(edition, custom=False):
    stories = edition["stories"]
    count = len(stories)
    label = "1 story" if count == 1 else f"{count} stories"
    lines = ["Dawnfold - A personal newspaper", f"Edition for {edition['day']} | {label}"]
    if not stories:
        lines += [
            "",
            "No stories are cached for this edition yet.",
            "Open the reader and refresh your sources to build it:",
            "  dawnfold sidebar",
            "  python -m patchcue sidebar",
        ]
        if custom:
            lines.append("Pass the same --news-db path to the reader.")
        lines.append("Then run `dawnfold today` again.")
        return "\n".join(lines)
    for number, story in enumerate(stories, 1):
        lines += ["", f"{number}. {_display(story['title'], 240) or '(untitled)'}"]
        meta = [_display(story["source"], 120) or "Unknown source"]
        kind = _display(story["kind"], 40).lower()
        if kind == "video":
            meta.append("Video")
        elif kind == "article":
            meta.append("Article")
        elif kind:
            meta.append(kind)
        when = _published(story["at"])
        if when:
            meta.append(when)
        lines.append("   " + " | ".join(meta))
        summary = _display(story["summary"], 600)
        if summary:
            lines.append("   " + summary)
        lines.append("   " + story["url"] if story["url"] else "   Link unavailable")
    return "\n".join(lines)


def _today_error(message, custom=False):
    lines = [
        "Dawnfold - A personal newspaper",
        message,
        "  dawnfold sidebar",
        "  python -m patchcue sidebar",
    ]
    if custom:
        lines.append("Pass the same --news-db path to the reader.")
    lines.append("Then run `dawnfold today` again.")
    print("\n".join(lines), file=sys.stderr)
    return 2


def today(args):
    """Print the cached portable edition without network access or writes."""
    if args.news_db is not None:
        if not args.news_db.strip():
            return _today_error("Choose a non-empty --news-db path.", custom=True)
        path = Path(args.news_db)
    else:
        from .sidebar import default_state_path

        path = default_state_path()
    custom = bool(args.news_db)
    try:
        from .edition import cached
    except ModuleNotFoundError as error:
        if error.name != "patchcue.edition":
            raise
        print("Dawnfold - A personal newspaper", file=sys.stderr)
        print(
            "The cached edition reader is not available in this build. Update Dawnfold and try again.",
            file=sys.stderr,
        )
        return 2
    try:
        edition = _edition_view(cached(path))
    except FileNotFoundError:
        return _today_error(
            "No cached edition was found. Start the reader and refresh your sources:",
            custom=custom,
        )
    except Invalid:
        return _today_error(
            "The cached edition could not be read. Refresh it in the reader, or check --news-db:",
            custom=custom,
        )
    except (ValueError, OSError, TypeError, KeyError, OverflowError, RecursionError, sqlite3.Error):
        return _today_error(
            "The cached edition could not be read. Check the news database path and permissions:",
            custom=custom,
        )
    if args.json:
        print(json.dumps(edition))
    else:
        content = _today_text(edition, custom=custom)
        try:
            print(content)
        except UnicodeEncodeError:
            encoding = getattr(sys.stdout, "encoding", None) or "ascii"
            print(content.encode(encoding, errors="replace").decode(encoding))
    return 0


def execute(args, db):
    if args.command == "today":
        return today(args)
    if args.command == "sidebar":
        from .sidebar import serve

        serve(args.port, args.news_db)
        return 0
    if args.command == "ack":
        db.hide(args.id, args.days, int(time.time()))
        print(f"{args.id} 已隐藏 {args.days} 天")
        return 0
    catalog = Catalog(args.config)
    if args.command == "capture":
        now = int(time.time())
        db.record(hook(sys.stdin.buffer.read(131073), args.source, catalog, now, args.root), now)
        return 0  # Never inject a message into the host.
    if args.command == "sources":
        for key, source, url in endpoints(catalog, PUBLIC):
            print(key, source, url)
        return 0
    if args.command == "brief":
        require(not (args.at and args.live), "--at 仅用于离线回放")
        require(
            args.watch is None or (900 <= args.watch <= 86400 and not args.at and not args.html),
            "轮询间隔需为 900–86400 秒，不能同时指定 --at 或 --html",
        )
    last = None
    started = int(time.time())
    while True:
        now = timestamp(args.at) if args.at else int(time.time())
        signals, warnings = load_signals(
            args, catalog, now, db, manual_at=started if not args.at else now
        )
        versions, skipped = lock_versions(args.lock, catalog) if args.lock else ({}, 0)
        if skipped:
            warnings.append(f"{skipped} 条锁文件记录不受支持，已跳过")
        if args.command == "profile":
            print(
                json.dumps(
                    {
                        "signals": [asdict(s) for s in signals],
                        "versions": versions,
                        "warnings": warnings,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        synthetic = False
        if args.live:
            events, health = live(catalog, args.live)
            warnings.append("只检查近期窗口，范围有限，不代表完整发布历史或安全审计。")
        else:
            events, bad, synthetic = snapshot(args.feed, catalog)
            health = [{"name": "snapshot", "status": "ok", "accepted": len(events), "skipped": bad}]
        hidden = db.hidden(now) if db else set()
        cards = rank(events, signals, versions, catalog, now, hidden)
        report = make_report(
            now, cards, health, warnings, signals, versions, synthetic, bool(args.live)
        )
        signature = (
            [(c["id"], c["updated"], c["reason"], c["action"]) for c in cards],
            report["warnings"],
            [(h["name"], h["status"]) for h in health],
        )
        if last != signature:
            if args.html:
                write_html(args.html, report, events, catalog)
            print(
                json.dumps(report, ensure_ascii=False) if args.json else terminal(report),
                flush=True,
            )
            last = signature
        if not args.watch:
            return 3 if not any(h["status"] == "ok" for h in health) else 0
        time.sleep(args.watch)


def main(argv=None):
    vector = sys.argv[1:] if argv is None else argv
    try:
        args = parser().parse_args(vector)
    except SystemExit as err:
        if err.code == 2 and vector[:1] == ["capture"]:
            return 0
        raise
    if args.command == "demo":
        prepare_demo(args)
    db = None
    try:
        if getattr(args, "state", None):
            require(not getattr(args, "at", None), "离线回放不能读写实际状态库")
            db = State(args.state)
        return execute(args, db)
    except KeyboardInterrupt:
        return 130
    except Invalid as exc:
        print("Dawnfold ·", str(exc), file=sys.stderr)
    except FileExistsError:
        print("Dawnfold · 输出文件已存在，请选择新文件名", file=sys.stderr)
    except (ValueError, OSError, TypeError, KeyError, OverflowError, RecursionError, sqlite3.Error):
        print("Dawnfold · 检查文件、权限、时间和数据结构。已隐藏原始内容。", file=sys.stderr)
    finally:
        if db:
            db.close()
    # Exit 2 on UserPromptSubmit can reject the user's prompt. A broken
    # collector must never issue a blocking verdict to a host.
    return 0 if args.command == "capture" else 2
