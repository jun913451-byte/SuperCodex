"""
C 模块：官方对齐的 Outbox（统一回复出口与回执队列，含 withdraw 撤回）。

对齐官方 src/app/outbox.ts 与 src/app/effects.ts：
- receipts 持久化与唯一幂等 ID（dedupe_key）；FIFO 队首阻塞（<3 次失败阻塞后续，满 3 次标 is_problem 放行后续但继续后台慢重试）；
- 退避 5s 倍增至 300s 封顶永不放弃；重启续发 pending；
- withdraw(id_or_dedupe)：原子取消 pending 消息（状态置 withdrawn，不再重试）；已 sent 不可撤回；发送前复查防撤回竞态。
"""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

PURPOSES = ("acknowledgement", "answer", "result", "attention")
BACKOFF_BASE_S = 5.0
BACKOFF_MAX_S = 300.0
FAILURES_BEFORE_ERROR = 3


class LocalTerminalChannel:
    def __init__(self, project_hash: str, transcript_dir: Path | None = None):
        self.project_hash = project_hash
        self.transcript_dir = transcript_dir or (Path.home() / ".superagent" / "transcripts")
        self._lock = threading.Lock()

    def send(self, item: dict) -> str:
        purpose = item["purpose"]
        body = item["body"]
        prefix = {
            "acknowledgement": "【收到确认】",
            "answer": "【Astra】",
            "result": "【交付结果】",
            "attention": "【需要你的注意】",
        }.get(purpose, "【消息】")
        ticket_tag = f" (工单#{item['ticket_id']})" if item.get("ticket_id") and item["ticket_id"] != "router" else ""
        line = f"\n{prefix}{ticket_tag} {body}"
        with self._lock:
            print(line, flush=True)
            self.transcript_dir.mkdir(parents=True, exist_ok=True)
            tpath = self.transcript_dir / f"{self.project_hash}.log"
            ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
            with open(tpath, "a", encoding="utf-8") as f:
                f.write(f"[{ts}] [{purpose}] {ticket_tag} {body}\n")
        if purpose == "attention":
            try:
                import winsound
                winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
            except Exception:
                pass
        return f"已写入终端与交付记录 {self.project_hash}.log"


from contextlib import contextmanager
from store import ProjectStore


class Outbox:
    def __init__(self, db_path: Path | str | None = None, channel=None, channel_name: str = "local",
                 store: ProjectStore | None = None):
        self.store = store
        self._owns_conn = store is None
        if store is not None:
            self.db_path = store.db_path
            self.conn = store.conn
            self.lock = store.lock
        else:
            assert db_path is not None, "未提供 store 时必须提供 db_path"
            self.db_path = Path(db_path)
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False, isolation_level=None)
            self.conn.row_factory = sqlite3.Row
            self.lock = threading.RLock()
        self.channel = channel
        self.channel_name = channel_name
        self.stop_event = threading.Event()
        self.wake = threading.Event()
        self.thread = None
        self._tick_lock = threading.Lock()
        self._init_db()

    @contextmanager
    def _txn(self):
        """写入事务：挂接 ProjectStore 时直接加入其 atomic()（可跨表同事务），独立运行时自建事务。"""
        if self.store is not None:
            with self.store.atomic():
                yield self.conn
        else:
            with self.lock:
                self.conn.execute("BEGIN IMMEDIATE")
                try:
                    yield self.conn
                    self.conn.execute("COMMIT")
                except Exception:
                    self.conn.execute("ROLLBACK")
                    raise

    def _init_db(self) -> None:
        with self.lock:
            if self.store is None:
                self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS outbox ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, dedupe_key TEXT UNIQUE, ticket_id TEXT NOT NULL DEFAULT 'router', "
                "channel TEXT NOT NULL, conv_id TEXT NOT NULL DEFAULT 'default', purpose TEXT NOT NULL, body TEXT NOT NULL, "
                "status TEXT NOT NULL DEFAULT 'pending', failed_count INTEGER NOT NULL DEFAULT 0, "
                "next_attempt_at REAL NOT NULL, created_at REAL NOT NULL, sent_at REAL, "
                "receipt_note TEXT NOT NULL DEFAULT '', is_problem INTEGER NOT NULL DEFAULT 0)"
            )
            cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(outbox)").fetchall()}
            if "is_problem" not in cols:
                self.conn.execute("ALTER TABLE outbox ADD COLUMN is_problem INTEGER NOT NULL DEFAULT 0")

    def start(self) -> None:
        if self.thread is None or not self.thread.is_alive():
            self.stop_event.clear()
            self.thread = threading.Thread(target=self._loop, daemon=True, name="outbox-dispatcher")
            self.thread.start()

    def enqueue(self, purpose: str, body: str, ticket_id: str = "router",
                conv_id: str = "default", dedupe_key: str | None = None) -> int | None:
        if purpose not in PURPOSES:
            raise ValueError(f"非法回执类型 {purpose}，必须是 {PURPOSES}")
        now = time.time()
        with self._txn():
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO outbox(dedupe_key, ticket_id, channel, conv_id, purpose, body, status, next_attempt_at, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
                (dedupe_key, str(ticket_id), self.channel_name, conv_id, purpose, body, now, now),
            )
            row_id = cur.lastrowid if cur.rowcount > 0 else None
            if row_id is None and dedupe_key:
                r = self.conn.execute("SELECT id FROM outbox WHERE dedupe_key=?", (dedupe_key,)).fetchone()
                row_id = r["id"] if r else None
        self.wake.set()
        return row_id

    def withdraw(self, target) -> bool:
        """撤回一条尚未发出的消息（传行 id 或 dedupe_key）：状态原子置为 withdrawn 并取消后续重试。
        官方对应 receipts.withdraw(id) + effects.cancel('reply', id)。已 sent/withdrawn 的不可撤回。"""
        with self._txn():
            if isinstance(target, int) or (isinstance(target, str) and target.isdigit()):
                cur = self.conn.execute(
                    "UPDATE outbox SET status='withdrawn', is_problem=0, receipt_note='已被用户/系统撤回（取消发送与重试）' WHERE id=? AND status='pending'",
                    (int(target),),
                )
            else:
                cur = self.conn.execute(
                    "UPDATE outbox SET status='withdrawn', is_problem=0, receipt_note='已被用户/系统撤回（取消发送与重试）' WHERE dedupe_key=? AND status='pending'",
                    (str(target),),
                )
            self.wake.set()
            return cur.rowcount > 0

    def _due_candidates(self, now: float) -> list[sqlite3.Row]:
        with self.lock:
            rows = self.conn.execute(
                "SELECT * FROM outbox WHERE status='pending' AND next_attempt_at <= ? ORDER BY id ASC", (now,)
            ).fetchall()
            blockers = {}
            for r in self.conn.execute(
                "SELECT ticket_id, channel, conv_id, MIN(id) AS min_id FROM outbox "
                "WHERE status='pending' AND failed_count < ? GROUP BY ticket_id, channel, conv_id",
                (FAILURES_BEFORE_ERROR,),
            ).fetchall():
                blockers[(r["ticket_id"], r["channel"], r["conv_id"])] = r["min_id"]
        out = []
        for r in rows:
            b_id = blockers.get((r["ticket_id"], r["channel"], r["conv_id"]))
            if b_id is None or r["id"] <= b_id:
                out.append(r)
        return out

    def tick_once(self, now: float | None = None) -> int:
        # 防重入锁：后台线程与手动 tick 不得并发处理同一批待发条目（对齐官方 scheduled 互斥）
        with self._tick_lock:
            return self._tick_once_locked(now)

    def _tick_once_locked(self, now: float | None = None) -> int:
        now = time.time() if now is None else now
        total = 0
        for _ in range(200):
            candidates = self._due_candidates(now)
            if not candidates:
                break
            for item in candidates:
                # 发送前原子复查：若已被撤回则跳过不发送，防撤回竞态
                with self.lock:
                    cur = self.conn.execute("SELECT status FROM outbox WHERE id=?", (item["id"],)).fetchone()
                    if not cur or cur["status"] != "pending":
                        continue
                total += 1
                self._deliver_one(item)
        return total

    def _deliver_one(self, item: sqlite3.Row) -> None:
        try:
            receipt = self.channel.send(dict(item))
        except Exception as exc:
            receipt = f"发送失败：{type(exc).__name__}: {exc}"
            ok = False
        else:
            ok = True

        now = time.time()
        with self._txn():
            if ok:
                # 仅当仍是 pending 时才标记 sent（若期间被撤回则不覆盖 withdrawn）
                self.conn.execute(
                    "UPDATE outbox SET status='sent', failed_count=0, is_problem=0, sent_at=?, receipt_note=? WHERE id=? AND status='pending'",
                    (now, receipt or "ok", item["id"]),
                )
            else:
                fc = int(item["failed_count"]) + 1
                delay = min(BACKOFF_MAX_S, BACKOFF_BASE_S * (2 ** min(fc - 1, 16)))
                is_prob = 1 if fc >= FAILURES_BEFORE_ERROR else 0
                note = f"[异常-后台慢重试中] 已连续失败 {fc} 次，下次约 {int(delay)} 秒后重试；最后错误：{receipt}" if is_prob else receipt
                self.conn.execute(
                    "UPDATE outbox SET failed_count=?, is_problem=?, next_attempt_at=?, receipt_note=? WHERE id=? AND status='pending'",
                    (fc, is_prob, now + delay, note, item["id"]),
                )

    def _loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                self.tick_once()
            except Exception:
                pass
            self.wake.wait(0.3)
            self.wake.clear()

    def list_status(self, limit: int = 15) -> dict:
        with self.lock:
            counts = {r["status"]: r["n"] for r in self.conn.execute("SELECT status, COUNT(*) AS n FROM outbox GROUP BY status").fetchall()}
            problem_n = self.conn.execute(
                "SELECT COUNT(*) AS n FROM outbox WHERE status='pending' AND is_problem=1"
            ).fetchone()["n"]
            counts["problem"] = problem_n
            recent = [dict(r) for r in self.conn.execute("SELECT * FROM outbox ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]
            problems = [dict(r) for r in self.conn.execute(
                "SELECT * FROM outbox WHERE status='pending' AND is_problem=1 ORDER BY id ASC"
            ).fetchall()]
            return {"counts": counts, "recent": recent, "problems": problems}

    def retry_problem(self, row_id: int | None = None) -> int:
        now = time.time()
        with self._txn():
            if row_id is None:
                cur = self.conn.execute(
                    "UPDATE outbox SET failed_count=0, is_problem=0, next_attempt_at=? WHERE status='pending' AND is_problem=1", (now,)
                )
            else:
                cur = self.conn.execute(
                    "UPDATE outbox SET failed_count=0, is_problem=0, next_attempt_at=? WHERE id=? AND status='pending' AND is_problem=1", (now, row_id)
                )
            self.wake.set()
            return cur.rowcount

    def close(self) -> None:
        self.stop_event.set()
        self.wake.set()
        if self.thread and self.thread.is_alive() and threading.current_thread() != self.thread:
            self.thread.join(timeout=2)
        if self._owns_conn:
            with self.lock:
                self.conn.close()
