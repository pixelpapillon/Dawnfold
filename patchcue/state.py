"""Per-workspace state, only created if an explicit path was provided."""

import json
import os
import re
import sqlite3
from pathlib import Path

from .core import DAY, WORK_TTL, Invalid, Signal, items, require
from .inputs import SOURCES


class State:
    def __init__(self, location):
        path = Path(location)
        require(not path.is_symlink(), "拒绝将符号链接用作状态库")
        if not path.exists():
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
            os.close(fd)
        require(path.is_file(), "状态库需要普通文件")
        self.conn = sqlite3.connect(path, timeout=1)
        if (
            path.stat().st_size
            and self.conn.execute("PRAGMA application_id").fetchone()[0] != 1346585925
        ):
            self.conn.close()
            raise Invalid("请使用专属的 Dawnfold 状态库")
        self.conn.executescript("""
            PRAGMA application_id=1346585925;
            PRAGMA trusted_schema=OFF;
            PRAGMA secure_delete=ON;
            CREATE TABLE IF NOT EXISTS signals (
                project TEXT, features TEXT, source TEXT, at INTEGER,
                PRIMARY KEY(project, features, source)
            );
            CREATE TABLE IF NOT EXISTS hidden (id TEXT PRIMARY KEY, until INTEGER);
        """)

    def prune(self, now):
        with self.conn:
            self.conn.execute("DELETE FROM signals WHERE at < ?", (now - WORK_TTL,))
            self.conn.execute("DELETE FROM hidden WHERE until <= ?", (now,))

    def record(self, signals, now):
        self.prune(now)
        with self.conn:
            self.conn.executemany(
                """
                INSERT INTO signals VALUES(?,?,?,?)
                ON CONFLICT(project,features,source) DO UPDATE SET at=max(at,excluded.at)
            """,
                [(s.project, json.dumps(s.features), s.source, s.at) for s in signals],
            )

    def signals(self, catalog, now):
        self.prune(now)
        for key, features, source, at in self.conn.execute("SELECT * FROM signals"):
            terms = tuple(items(json.loads(features)))
            if (
                key in catalog.projects
                and source in SOURCES
                and 0 <= now - at <= WORK_TTL
                and all(k in catalog.features for k in terms)
            ):
                yield Signal(key, terms, at, source)

    def hide(self, code, days, now):
        require(re.fullmatch("[0-9a-f]{12}", code), "ID 需为简报上的 12 位小写十六进制")
        require(1 <= days <= 30, "暂缓天数必须在 1–30 之间")
        self.prune(now)
        with self.conn:
            self.conn.execute("REPLACE INTO hidden VALUES (?,?)", (code, now + days * DAY))

    def hidden(self, now):
        return {row[0] for row in self.conn.execute("SELECT id FROM hidden WHERE until>?", (now,))}

    def close(self):
        self.conn.close()
