"""
ProjectStore：每个项目唯一的 SQLite 存储（位于 <项目>/.superagent/state.sqlite）。

所有项目级状态（工单 Ticket/Assignment、投递账本、用户提示词落盘、汇报 Spill 库、
链式召回对象图、发件箱 Outbox 表）全部放在同一个 SQLite 文件中，通过 atomic()
可嵌套事务上下文提交或回滚（对齐官方 store.atomic 语义）。
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

OUTBOX_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedupe_key TEXT UNIQUE,
    ticket_id TEXT NOT NULL DEFAULT 'router',
    channel TEXT NOT NULL,
    conv_id TEXT NOT NULL DEFAULT 'default',
    purpose TEXT NOT NULL,
    body TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    failed_count INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL,
    created_at REAL NOT NULL,
    sent_at REAL,
    receipt_note TEXT NOT NULL DEFAULT '',
    is_problem INTEGER NOT NULL DEFAULT 0
);
"""


class ProjectStore:
    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self._local = threading.local()
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=FULL")
            self.conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            self.conn.execute(OUTBOX_SCHEMA_SQL)
            cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(outbox)").fetchall()}
            if "is_problem" not in cols:
                self.conn.execute("ALTER TABLE outbox ADD COLUMN is_problem INTEGER NOT NULL DEFAULT 0")

    @property
    def depth(self) -> int:
        return getattr(self._local, "depth", 0)

    @contextmanager
    def atomic(self):
        """可嵌套事务：最外层 BEGIN IMMEDIATE ... COMMIT/ROLLBACK；内层加入外层事务不提前提交。"""
        with self.lock:
            d = self.depth
            if d == 0:
                self.conn.execute("BEGIN IMMEDIATE")
            self._local.depth = d + 1
            try:
                yield self.conn
            except Exception:
                self._local.depth = d
                if d == 0:
                    self.conn.execute("ROLLBACK")
                else:
                    # 内层失败即让整笔事务失败（官方语义一致）
                    self._local.depth = 0
                    self.conn.execute("ROLLBACK")
                raise
            else:
                self._local.depth = d
                if d == 0:
                    self.conn.execute("COMMIT")

    def kv_get(self, key: str, default=None):
        with self.lock:
            row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value"])
        except Exception:
            return default

    def kv_set(self, key: str, value) -> None:
        val = json.dumps(value, ensure_ascii=False)
        with self.atomic():
            self.conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, val))

    def close(self) -> None:
        with self.lock:
            try:
                self.conn.close()
            except Exception:
                pass

    def has_legacy_kv(self) -> bool:
        with self.lock:
            return self.conn.execute("SELECT 1 FROM meta LIMIT 1").fetchone() is not None
