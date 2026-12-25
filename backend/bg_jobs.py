"""
bg_jobs：命令级异步后台任务管理器（由外层 Python 执行 dynamicTools 的 bg_run / bg_manage）。

- 命令在前台最多等 max_wait_s（默认 5 秒）：5 秒内完成直接返回结果；超时立即返回 status="started" + job_id。
- 后台进程归属对应工人的持久 Windows Job Object（独立于单轮 app-server 进程，单轮结束清场不会误杀转后台任务）；
  在工单 /stop、关闭或监督器退出时统一清理（支持 keep_pids 豁免网页服务）。
- 后台任务自然结束后触发 on_done 回调（由 SuperAgent 投递事件唤醒 Worker 会话）。
"""

from __future__ import annotations

import collections
import ctypes
import json
import os
import subprocess
import threading
import time
import uuid
from ctypes import wintypes

IS_WIN = os.name == "nt"
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JobObjectExtendedLimitInformation = 9
PROCESS_SET_QUOTA = 0x0100
PROCESS_TERMINATE = 0x0001


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64), ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64), ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64), ("OtherTransferCount", ctypes.c_uint64),
    ]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS), ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


BG_TOOL_SPECS = [
    {
        "type": "function",
        "name": "bg_run",
        "description": (
            "执行 shell/终端命令的首选工具（替代内置 bash 执行命令）。5 秒内完成则同步返回完整输出与退出码；"
            "超过 5 秒未完成会自动转入后台继续运行，并立即返回 job_id（不会阻塞你继续处理其他指令或 steer）。"
            "后台任务结束时系统会自动给你发送完成事件消息，无需反复轮询。"
        ),
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "command": {"type": "string", "description": "要执行的 shell 命令"},
                "max_wait_seconds": {"type": "number", "description": "前台最多等待秒数，默认 5"},
            },
            "required": ["command"],
        },
    },
    {
        "type": "function",
        "name": "bg_manage",
        "description": "查看本工人的后台命令列表（list）、查看某个后台命令的最新输出（tail）或终止它（stop）。",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "action": {"type": "string", "enum": ["list", "tail", "stop"]},
                "job_id": {"type": "string", "description": "bg_run 返回的后台任务 ID（list 时可留空字符串）"},
            },
            "required": ["action", "job_id"],
        },
    },
]


def to_tool_response(payload: dict, ok: bool = True) -> dict:
    return {"contentItems": [{"type": "inputText", "text": json.dumps(payload, ensure_ascii=False)}], "success": bool(ok)}


class BgJobManager:
    def __init__(self, on_done=None, default_wait_s: float = 5.0):
        self.on_done = on_done
        self.default_wait_s = float(default_wait_s)
        self.lock = threading.RLock()
        self.jobs: dict[str, dict] = {}
        self.worker_jobs: dict[str, int] = {}  # worker_id -> Job handle (int)

    # ---------- Windows Job 生命周期 ----------
    def _set_job_kill_flag(self, hjob: int, enabled: bool) -> None:
        if not IS_WIN or not hjob:
            return
        k32 = ctypes.windll.kernel32
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE if enabled else 0
        k32.SetInformationJobObject(wintypes.HANDLE(hjob), JobObjectExtendedLimitInformation,
                                    ctypes.byref(info), ctypes.sizeof(info))

    def _get_worker_job(self, worker_id: str) -> int:
        with self.lock:
            hjob = self.worker_jobs.get(worker_id)
            if hjob:
                return hjob
            if not IS_WIN:
                return 0
            k32 = ctypes.windll.kernel32
            hjob = k32.CreateJobObjectW(None, None)
            self._set_job_kill_flag(hjob, True)
            self.worker_jobs[worker_id] = hjob
            return hjob

    def _assign_to_job(self, worker_id: str, pid: int) -> None:
        if not IS_WIN:
            return
        hjob = self._get_worker_job(worker_id)
        if not hjob:
            return
        k32 = ctypes.windll.kernel32
        hp = k32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, int(pid))
        if hp:
            k32.AssignProcessToJobObject(wintypes.HANDLE(hjob), wintypes.HANDLE(hp))
            k32.CloseHandle(wintypes.HANDLE(hp))

    def _close_job_handle(self, hjob: int, clear_kill: bool = False) -> None:
        if not IS_WIN or not hjob:
            return
        if clear_kill:
            self._set_job_kill_flag(hjob, False)
        try:
            ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(hjob))
        except Exception:
            pass

    # ---------- 命令执行与后台监控 ----------
    def execute(self, command: str, cwd: str, worker_id: str, max_wait_s: float | None = None) -> dict:
        command = (command or "").strip()
        if not command:
            return {"status": "error", "error": "命令不能为空"}
        wait_s = self.default_wait_s if max_wait_s is None else max(0.2, float(max_wait_s))
        job_id = "bg-" + uuid.uuid4().hex[:6]
        t0 = time.time()
        try:
            proc = subprocess.Popen(
                command, shell=True, cwd=str(cwd),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
            )
        except Exception as exc:
            return {"status": "error", "error": f"命令启动失败：{exc}"}

        self._assign_to_job(worker_id, proc.pid)
        job = {
            "job_id": job_id, "worker_id": str(worker_id), "command": command, "cwd": str(cwd),
            "proc": proc, "lines": collections.deque(maxlen=400), "done": threading.Event(),
            "exit_code": None, "started_at": t0, "ended_at": None, "backgrounded": False,
            "finished_notified": False,
        }
        with self.lock:
            self.jobs[job_id] = job

        def reader():
            try:
                if proc.stdout:
                    for ln in proc.stdout:
                        with self.lock:
                            job["lines"].append(ln.rstrip("\n"))
            except Exception:
                pass
            try:
                rc = proc.wait(timeout=5)
            except Exception:
                rc = proc.poll()
            with self.lock:
                job["exit_code"] = rc if rc is not None else -1
                job["ended_at"] = time.time()
                was_bg = job["backgrounded"]
                already = job["finished_notified"]
                job["finished_notified"] = True
            job["done"].set()
            if was_bg and not already:
                self._fire_done(job)

        threading.Thread(target=reader, daemon=True, name=f"bg-read-{job_id}").start()

        finished = job["done"].wait(timeout=wait_s)
        with self.lock:
            if finished:
                job["backgrounded"] = False
        if finished:
            return {
                "status": "completed",
                "exit_code": job["exit_code"],
                "output": self._tail_text(job, 14000),
                "duration_seconds": round(time.time() - t0, 2),
            }
        with self.lock:
            job["backgrounded"] = True
            already_done = job["done"].is_set()
        if already_done:
            return {"status": "completed", "exit_code": job["exit_code"], "output": self._tail_text(job, 14000)}
        return {
            "status": "started",
            "job_id": job_id,
            "message": f"命令已在后台运行超过 {wait_s:g} 秒，已转为后台任务继续执行。完成时系统会自动给你发送完成事件消息（含结果摘要），你现在无需干等，可继续做其他工作或处理新指令；需要看进度用 bg_manage(action='tail', job_id='{job_id}')。",
        }

    def _tail_text(self, job: dict, max_chars: int = 8000, lines_limit: int = 40) -> str:
        with self.lock:
            txt = "\n".join(list(job["lines"])[-lines_limit:])
        return txt[-max_chars:]

    def _fire_done(self, job: dict) -> None:
        if self.on_done:
            try:
                self.on_done(str(job["worker_id"]), str(job["job_id"]), job.get("exit_code"), self._tail_text(job, 6000))
            except Exception:
                pass

    def manage(self, worker_id: str, action: str, job_id: str = "") -> dict:
        with self.lock:
            own_jobs = [j for j in self.jobs.values() if j["worker_id"] == str(worker_id)]
        action = (action or "").strip().lower()
        if action == "list":
            out = []
            for j in sorted(own_jobs, key=lambda x: x["started_at"]):
                out.append({
                    "job_id": j["job_id"], "command": j["command"][:100],
                    "status": "completed" if j["done"].is_set() else "running",
                    "exit_code": j["exit_code"] if j["done"].is_set() else None,
                    "elapsed_seconds": round((j["ended_at"] or time.time()) - j["started_at"], 1),
                })
            return {"status": "ok", "jobs": out}

        target = None
        with self.lock:
            target = self.jobs.get(job_id)
        if not target or target["worker_id"] != str(worker_id):
            return {"status": "error", "error": f"未找到本工人的后台任务 {job_id}"}

        if action == "tail":
            return {
                "status": "completed" if target["done"].is_set() else "running",
                "exit_code": target["exit_code"] if target["done"].is_set() else None,
                "output": self._tail_text(target, 9000, 60),
            }
        if action == "stop":
            if not target["done"].is_set():
                try:
                    subprocess.run(["taskkill", "/PID", str(target["proc"].pid), "/T", "/F"],
                                   capture_output=True, timeout=10)
                except Exception as exc:
                    return {"status": "error", "error": f"停止失败：{exc}"}
            return {"status": "ok", "message": f"后台任务 {job_id} 已停止"}
        return {"status": "error", "error": f"不支持的 action={action}（可选 list / tail / stop）"}

    def stop_worker(self, worker_id: str, keep_pids: set[int] | None = None) -> None:
        """停止某工人所有仍在运行的后台任务；keep_pids 中的进程豁免保留。"""
        keep = {int(p) for p in (keep_pids or set()) if p}
        with self.lock:
            running = [j for j in self.jobs.values() if j["worker_id"] == str(worker_id) and not j["done"].is_set()]
            hjob = self.worker_jobs.pop(str(worker_id), 0)
        for j in running:
            pid = int(j["proc"].pid)
            # 若该根进程及其监听子进程属于豁免端口，则跳过（通过检查子进程链简单匹配端口 PID 不在本进程树即杀）
            if pid in keep or any(self._pid_in_descendants(pid, kp) for kp in keep):
                continue
            try:
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=10)
            except Exception:
                pass
        # 有关闭清理时不误杀豁免：若存在豁免进程则清除 Job 的 kill-on-close 标志再关句柄（上面已按树清理非豁免）
        self._close_job_handle(hjob, clear_kill=bool(keep))

    def _pid_in_descendants(self, root_pid: int, target_pid: int) -> bool:
        """检查 target_pid 是否属于 root_pid 子进程链（用 wmic/powershell CIM 一次性查简单父链）。"""
        if not IS_WIN:
            return False
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 f"$p=Get-CimInstance Win32_Process -Filter 'ProcessId={int(target_pid)}'; while($p){{ if($p.ProcessId -eq {int(root_pid)}){{'1';break}}; $pp=$p.ParentProcessId; $p=Get-CimInstance Win32_Process -Filter \"ProcessId=$pp\" -ErrorAction SilentlyContinue }}"],
                capture_output=True, text=True, timeout=5,
            )
            return "1" in (out.stdout or "")
        except Exception:
            return False

    def shutdown_all(self) -> None:
        with self.lock:
            wids = list(self.worker_jobs.keys())
        for wid in wids:
            self.stop_worker(wid, set())
