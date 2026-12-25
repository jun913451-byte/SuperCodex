"""
SuperAgent（每工人独立进程级隔离版）：主会话只读，原生 turn/steer 实时纠偏。

隔离与安全机制：
1. 独立 Session：每个工人在 Codex 磁盘上有一条独立的持久会话（thread_id），空闲时不占进程，续跑用 thread/resume 恢复记忆。
2. 独立工作目录（worktree / 副本）与 prepare。
3. 每工人独立进程容器：每个正在干活的工人配一个专属的 `codex app-server` 进程 + 独立 Windows Job Object（KILL_ON_JOB_CLOSE）。
   本轮结束、超时或 /stop 时关闭它自己的 Job 句柄，内核只杀这一个工人的所有后台子进程，绝不误伤其他工人。
4. 槽位限制：总并发 max_workers，普通任务最多占 max_workers-1，预留 1 槽给人直接派的消息。
5. 消息安全投递（去重与落盘已投递记录）：每条输入带唯一 delivery_id；发送前查重并落盘已投递；
   steer 成功或 turn/start 被接受后立即落盘记录已投递，重启后不会重发。投递策略本身（steer / 排队）保持不变。
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import json
import os
import queue
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import policy_gate as pg
from outbox import Outbox, LocalTerminalChannel
from memory_store import MemoryStore
from store import ProjectStore
from bg_jobs import BgJobManager, BG_TOOL_SPECS, to_tool_response
from skill_manager import SkillManager

HOME_DIR = Path.home() / ".superagent"
CONFIG_PATH = HOME_DIR / "config.json"
SCHEMA_PATH = HOME_DIR / "router_schema.json"
STATE_DIR = HOME_DIR / "projects"

DEFAULTS = {
    "max_workers": 4,
    "turn_timeout": 1800,
    "work_root": "",
    "prepare_command": "",
    "unattended": True,                 # 无人值守：自动应答服务端审批/提问请求，绝不干等用户点击
    "worker_sandbox": "danger_full_access",
    "router_effort": "",               # router 主会话思考强度（留空=Default 模型默认强度）
    "worker_effort": "",               # worker 工人思考强度（留空=Default 模型默认强度）  # 官方默认 danger_full_access（全放开免审批）| workspace_write_net（可选目录写沙箱）
    "auto_keep_report_ports": True,       # 汇报里出现的本地网页端口自动保留不被清理
    "merge_gate_enabled": True,           # 本地合并前检查闸总开关
    "merge_test_command": "",             # 合并前测试命令（留空跳过测试门，如 npm test）
    "merge_max_lines": 500,               # 单次合并最大增删行数（0 表示不限）
    "merge_deny_paths": [".git"],         # 禁改路径/文件黑名单（支持前缀与通配符，.git 永不跳过）
    "watchdog_enabled": True,             # D：主动巡检看门狗总开关
    "watchdog_interval_s": 5,             # 看门狗巡检间隔秒数
    "stall_timeout_s": 480,               # 工人 8 分钟无心跳判疑似停滞（先 steer 提醒）
    "stall_kill_grace_s": 180,            # 提醒后 3 分钟仍无起色则原生 turn/interrupt 打断
    "router_stall_timeout_s": 600,        # 主会话 Astra 10 分钟无心跳判卡死并打断重连
    "api_fail_threshold": 5,              # 连续模型/接口失败 5 次触发熔断暂停自动派发
    "dedup_task_sim": 0.82,               # 防模型重复派活：新建任务与未结束工单指令相似度阈值
    "wd_model_enabled": True,             # WatchDog Slow Path：独立只读模型巡检会话开关
    "wd_model_interval_s": 120,           # 模型巡检间隔秒数（默认 2 分钟对在跑工人批量体检一次）
    "watchdog_model": "",                 # 模型看门狗使用的模型名（留空则用 worker_model）
    "memory_enabled": False,              # E：跨工单长期记忆（用户决定先搁置，默认暂停；可改回 true 开启）
    "review_required": False,              # 纯对话交付（默认直接对话汇报结果，不用人工确认命令）
    "eval_max_attempts": 3,                # 单次输入最多评估尝试次数（含首次共 3 次 = 官方最多重排 2 次；达上限标 unavailable 终态）
    "eval_turn_timeout_s": 180,            # 主会话单次路由/研判最长秒数（3 分钟，超时打断计一次失败尝试；不影响工人 turn_timeout）
    "eval_retry_delay_s": 15,              # 两次评估重排之间的等待秒数
    "bg_async_enabled": True,              # 命令级异步后台：通过 dynamicTools 给工人提供 bg_run（5秒转后台）与 bg_manage
    "bg_async_wait_s": 5.0,                # bg_run 前台最多等待秒数（超时转后台）
    "bg_strict_approval_guide": False,     # 是否强制拦截内置 shell 长命令引导使用 bg_run（默认关；开启后所有 shell 走审批过滤）
    "memory_max_facts": 30,               # 每项目最多保留的记忆条数（超出淘汰最久未更新）
    "memory_max_chars_each": 140,         # 每条经验最大字数
}

ROUTER_RULES = """你是这个项目的总负责人（主会话），你的权限是只读，绝不自己动手修改项目文件。
你手下有一群独立的子会话（工人），每个工人都在自己独立的工作目录和分支里干活。

规则：
1. 需要写代码、改文件、修 bug 或跑测试的任务：放进 tasks 派给工人。
   - action="new"：新开一个工人会话（worker_id 留空，title 填简短标题）。
   - action="continue"：给已有工人发指令（worker_id 填编号，title 留空）。
     如果这个工人【正在运行中】，系统会直接执行原生 turn/steer 把指令插进它当前这一轮立即纠偏；
     如果它已经空闲，就恢复它原来的会话记忆接着干新一轮。
2. 只有互不依赖的活才并行开多个新工人；instruction 写清要求和验收标准。用户只和你（主会话）沟通，不会直接找工人说话。
3. 工人改好的代码在它自己的分支里。验收满意后在 reply 里提示用户可以输入 `/merge 工人编号` 合并回主目录。
4. 每个 new 任务都要填 scope：一句话写清本单授权范围（如“只改登录页按钮样式，不动登录逻辑与接口”）。inferred 推断工单仅限规则内小改动，超范围工人会停下上报。
5. continue 是追加到已有工人：它的授权范围不可通过指令扩大。若收到系统门禁拦截/观察模式通知，请据此向用户如实说明，不要谎称已派工。
6. 闲聊或简单问答直接在 reply 回复，tasks 为空数组；收到工人反馈后审阅并简洁汇报，不要编造结果。
8. 链式召回：历史输入、工单、你的历史决策、工人汇报分别以 ID 存储（in-开头=用户输入、t-编号=工单对象、d-开头=历史决策、r-开头=汇报全文）。当现有摘要不够时，把要看的对象 ID 放进 read_requests（也支持 "search:关键词" 检索历史对象），系统会自动取回完整内容以及它们的下一跳关联对象供你继续追溯。
7. 顶层 memory 数组用于跨工单长期记忆：当本轮工人汇报揭示了可跨任务复用的项目事实（如安装命令、启动端口、目录结构约定、踩坑教训）时，提炼至多 3 条简短事实放进去（不要写“本次改了哪行代码”等一次性进度）；没有值得沉淀的返回空数组 []。下方提供的【本项目长期记忆】是已有经验，避免重复。
"""

JSON_HINT = (
    '\n\n只输出一个 JSON 对象：'
    '{"reply":"对用户说的话","tasks":[{"action":"new或continue","worker_id":"编号或空字符串","title":"标题","instruction":"任务指令","scope":"授权范围文字描述"}],"memory":[],"read_requests":[]}'
)

IGNORE_COPY = shutil.ignore_patterns(".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".superagent")


# ---------------- 通用工具 ----------------

def read_json(path: Path, default):
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pass
    return default


def write_json(path: Path, data) -> None:
    """原子写 JSON：每个线程独立临时文件名，避免并发写互相覆盖临时文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def resolve_codex_bin() -> str:
    """解析真正的原生 codex.exe（避免 codex.cmd / node 壳进程退出导致 Job 挂空或子进程成孤儿）。"""
    if os.environ.get("SUPERAGENT_CODEX_EXE"):
        return os.environ["SUPERAGENT_CODEX_EXE"]
    found = shutil.which("codex") or ""
    bases = []
    if found:
        d = Path(found).resolve().parent
        bases.extend([d / "node_modules" / "@openai" / "codex", d.parent / "@openai" / "codex"])
    for b in bases:
        if b.exists():
            exes = sorted(b.rglob("codex.exe"), key=lambda x: (0 if "\\bin\\codex.exe" in str(x) else 1, len(str(x))))
            if exes:
                return str(exes[0])
    return found or "codex"


def short_hash(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:10]


# ---------------- Windows Job Object ----------------

_JOB_API = None


def _get_job_api():
    global _JOB_API
    if _JOB_API is not None:
        return _JOB_API
    if os.name != "nt":
        _JOB_API = False
        return None
    import ctypes
    from ctypes import wintypes

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD),
        ]

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64), ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64), ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64), ("OtherTransferCount", ctypes.c_uint64),
        ]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION), ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.SetInformationJobObject.restype = wintypes.BOOL
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.AssignProcessToJobObject.restype = wintypes.BOOL
    k32.SetHandleInformation.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD]
    k32.SetHandleInformation.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    _JOB_API = (ctypes, k32, JOBOBJECT_EXTENDED_LIMIT_INFORMATION)
    return _JOB_API


def wintypes_handle(ctypes_mod, h):
    from ctypes import wintypes
    return wintypes.HANDLE(int(h))


def create_job_for_process(proc: subprocess.Popen) -> int:
    api = _get_job_api()
    if not api or proc.poll() is not None:
        return 0
    ctypes_mod, k32, InfoCls = api
    hjob = k32.CreateJobObjectW(None, None)
    if not hjob:
        return 0
    try:
        k32.SetHandleInformation(hjob, 0x1, 0)
        info = InfoCls()
        info.BasicLimitInformation.LimitFlags = 0x00002000  # KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(hjob, 9, ctypes.byref(info), ctypes.sizeof(info)):
            k32.CloseHandle(hjob)
            return 0
        if not k32.AssignProcessToJobObject(hjob, wintypes_handle(ctypes_mod, proc._handle)):
            k32.CloseHandle(hjob)
            return 0
        return int(hjob)
    except Exception:
        try:
            k32.CloseHandle(hjob)
        except Exception:
            pass
        return 0


def close_job_handle(hjob: int) -> None:
    if not hjob or os.name != "nt":
        return
    api = _get_job_api()
    if api:
        try:
            api[1].CloseHandle(wintypes_handle(api[0], hjob))
        except Exception:
            pass


def list_job_pids(hjob: int) -> list[int]:
    """读取 Windows Job Object 内所有进程 PID。"""
    if not hjob or os.name != "nt":
        return []
    api = _get_job_api()
    if not api:
        return []
    import ctypes
    from ctypes import wintypes
    k32 = api[1]
    k32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    k32.QueryInformationJobObject.restype = wintypes.BOOL
    size = 65536
    buf = ctypes.create_string_buffer(size)
    if not k32.QueryInformationJobObject(hjob, 3, buf, size, None):  # 3 = JobObjectBasicProcessIdList
        return []
    assigned, count = struct.unpack_from("II", buf, 0)
    ptr_size = ctypes.sizeof(ctypes.c_size_t)
    if assigned > count:
        size = assigned * ptr_size + 64
        buf = ctypes.create_string_buffer(size)
        if not k32.QueryInformationJobObject(hjob, 3, buf, size, None):
            return []
        assigned, count = struct.unpack_from("II", buf, 0)
    fmt = "Q" if ptr_size == 8 else "I"
    pids = struct.unpack_from(str(count) + fmt, buf, 8)
    return [int(x) for x in pids]


def clear_job_kill_on_close(hjob: int) -> None:
    """去掉 KILL_ON_JOB_CLOSE 标志：之后关闭句柄或父进程死掉都不会连带杀里面豁免的服务。"""
    if not hjob or os.name != "nt":
        return
    api = _get_job_api()
    if api:
        ctypes_mod, k32, InfoCls = api
        info = InfoCls()
        info.BasicLimitInformation.LimitFlags = 0
        k32.SetInformationJobObject(hjob, 9, ctypes.byref(info), ctypes.sizeof(info))


def process_parent_map() -> dict[int, int]:
    """读取全系统 pid -> ppid 映射（Toolhelp32 快照）。"""
    result: dict[int, int] = {}
    if os.name != "nt":
        return result
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]

    snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or int(snap) == 0xFFFFFFFFFFFFFFFF:
        return result
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if k32.Process32FirstW(snap, ctypes.byref(entry)):
            while True:
                result[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
                if not k32.Process32NextW(snap, ctypes.byref(entry)):
                    break
    finally:
        k32.CloseHandle(snap)
    return result


def protected_process_set(exempt_root_pids) -> set[int]:
    """受保护集合 = 豁免根进程 + 它们的所有子孙进程。"""
    ppid_map = process_parent_map()
    protected = {int(p) for p in exempt_root_pids if p}
    for _ in range(32):
        added = False
        for pid, ppid in ppid_map.items():
            if ppid in protected and pid not in protected:
                protected.add(pid)
                added = True
        if not added:
            break
    return protected


def prune_job_except(hjob: int, exempt_root_pids, extra_victims: list[int] | None = None) -> list[int]:
    """先关 KILL_ON_JOB_CLOSE，再按“子先父后、逐个 PID 不带 /T”杀掉非保护进程，豁免进程及其子树完整存活。"""
    clear_job_kill_on_close(hjob)
    job_pids = list_job_pids(hjob) if hjob else []
    ppid_map = process_parent_map()
    protected = protected_process_set(exempt_root_pids)

    victims = set(job_pids) | set(extra_victims or [])
    victims = {pid for pid in victims if pid not in protected and pid != os.getpid()}

    def depth(pid: int) -> int:
        d, cur, seen = 0, pid, {pid}
        while cur in ppid_map:
            nxt = ppid_map[cur]
            if not nxt or nxt in seen or nxt == cur:
                break
            seen.add(nxt)
            cur = nxt
            d += 1
            if d > 32:
                break
        return d

    ordered = sorted(victims, key=lambda x: depth(x), reverse=True)
    for pid in ordered:
        try:
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, timeout=5)
        except Exception:
            pass
    alive_kept = [pid for pid in protected_process_set(exempt_root_pids) if pid in ppid_map]
    return sorted(set(alive_kept) & set(exempt_root_pids)) if not exempt_root_pids else sorted(p for p in exempt_root_pids if pid_running(p))


def pid_running(pid: int) -> bool:
    if not pid or os.name != "nt":
        return False
    r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return str(pid) in (r.stdout or "")


def find_listening_pid(port: int) -> int | None:
    """根据本地监听端口找到监听进程 PID（用 netstat -ano）。"""
    try:
        r = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8)
    except Exception:
        return None
    suffix = f":{int(port)}"
    for line in (r.stdout or "").splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[-2].upper() == "LISTENING":
            local_addr = parts[1]
            if local_addr.endswith(suffix) or local_addr.endswith(f"].{int(port)}"):
                try:
                    pid = int(parts[-1])
                    if pid > 0:
                        return pid
                except ValueError:
                    pass
    return None


def extract_local_ports(text: str) -> set[int]:
    if not text:
        return set()
    ports = set()
    for m in re.finditer(r"https?://(?:localhost|127\.0\.0\.1):([0-9]{2,5})", text, re.I):
        try:
            p = int(m.group(1))
            if 1024 <= p <= 65535:
                ports.add(p)
        except ValueError:
            pass
    return ports


def kill_proc_tree(proc: subprocess.Popen) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=10)
        if proc.poll() is None:
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def parse_json_loose(text: str) -> dict | None:
    if not text:
        return None
    text = text.strip()
    try:
        v = json.loads(text)
        if isinstance(v, dict):
            return v
    except Exception:
        pass
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if m:
        try:
            v = json.loads(m.group(1))
            if isinstance(v, dict):
                return v
        except Exception:
            pass
    a, b = text.find("{"), text.rfind("}")
    if 0 <= a < b:
        try:
            v = json.loads(text[a : b + 1])
            return v if isinstance(v, dict) else None
        except Exception:
            pass
    return None


# ---------------- 极简 WebSocket 客户端 ----------------

class WSClient:
    def __init__(self, host: str, port: int, on_message, on_close=None, timeout: float = 10.0):
        self.host = host
        self.port = port
        self._on_message = on_message
        self._on_close = on_close
        self.closed = False
        self._send_lock = threading.Lock()
        self._leftover = b""
        self.sock = socket.create_connection((host, port), timeout=timeout)
        try:
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except Exception:
            pass
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET / HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode("ascii"))
        buf = b""
        deadline = time.time() + timeout
        while b"\r\n\r\n" not in buf and time.time() < deadline:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise OSError("WebSocket 握手失败：连接提前关闭")
            buf += chunk
        head, _, rest = buf.partition(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n", 1)[0] and not head.startswith(b"HTTP/1.1 101"):
            self.sock.close()
            raise OSError("WebSocket 握手被拒绝：" + head.decode("latin1", "ignore")[:120])
        self._leftover = rest
        self.sock.settimeout(None)
        threading.Thread(target=self._read_loop, daemon=True, name="ws-reader").start()

    def _read_exact(self, n: int) -> bytes:
        out = self._leftover[:n]
        self._leftover = self._leftover[n:]
        while len(out) < n:
            chunk = self.sock.recv(min(65536, n - len(out)))
            if not chunk:
                raise OSError("WebSocket 连接已断开")
            out += chunk
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        n = len(payload)
        if n < 126:
            hdr = bytes([0x80 | opcode, 0x80 | n])
        elif n < 65536:
            hdr = bytes([0x80 | opcode, 0x80 | 126]) + struct.pack("!H", n)
        else:
            hdr = bytes([0x80 | opcode, 0x80 | 127]) + struct.pack("!Q", n)
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        with self._send_lock:
            self.sock.sendall(hdr + mask + masked)

    def send_text(self, s: str) -> None:
        self._send_frame(1, s.encode("utf-8"))

    def _read_loop(self) -> None:
        frags = bytearray()
        try:
            while True:
                b1, b2 = self._read_exact(2)
                fin = (b1 & 0x80) != 0
                opcode = b1 & 0x0F
                masked = (b2 & 0x80) != 0
                length = b2 & 0x7F
                if length == 126:
                    length = struct.unpack("!H", self._read_exact(2))[0]
                elif length == 127:
                    length = struct.unpack("!Q", self._read_exact(8))[0]
                mask = self._read_exact(4) if masked else b""
                data = self._read_exact(length)
                if masked:
                    data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
                if opcode == 8:
                    break
                if opcode == 9:
                    self._send_frame(0xA, data)
                    continue
                if opcode in (0, 1, 2):
                    frags.extend(data)
                    if fin:
                        raw = bytes(frags)
                        frags.clear()
                        if opcode == 1 or raw[:1] in (b"{", b"["):
                            try:
                                obj = json.loads(raw.decode("utf-8"))
                                self._on_message(obj)
                            except Exception:
                                pass
        except Exception:
            pass
        finally:
            self.closed = True
            if self._on_close:
                try:
                    self._on_close()
                except Exception:
                    pass

    def close(self) -> None:
        self.closed = True
        try:
            self.sock.close()
        except Exception:
            pass


# ---------------- 单个 app-server 实例客户端（每个工人独立一个） ----------------

def make_server_request_handler(unattended: bool = True):
    """生成自动应答函数：处理 Codex app-server 发来的审批、表单、提问请求，永不挂起等待。"""
    review_deny = 'abort'

    def handler(method: str, params: dict):
        if method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
            return {"decision": "accept" if unattended else "decline"}
        if method in ("execCommandApproval", "applyPatchApproval"):
            return {"decision": "approved" if unattended else review_deny}
        if method == "item/tool/requestUserInput":
            # 用户在离开电脑：不代答具体问题，回空 answers 让模型按默认判断继续，不卡住
            return {"answers": {}}
        if method == "mcpServer/elicitation/request":
            return {"action": "decline"}
        if method == "item/permissions/requestApproval":
            # 不额外授予沙箱外权限（空权限配置）
            return {"permissions": {}, "scope": "turn"}
        # 未知服务端请求统一空对象应答，避免干等
        return {}
    return handler


def default_server_request_handler(method: str, params: dict):
    return make_server_request_handler(True)(method, params)


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class AppServerClient:
    def __init__(self, codex_bin: str, on_server_request=None):
        self.codex_bin = codex_bin
        self.on_server_request = on_server_request or default_server_request_handler
        self.proc = None
        self.ws = None
        self.job = 0
        self._id = 0
        self._id_lock = threading.Lock()
        self._pending: dict[int, queue.Queue] = {}
        self._p_lock = threading.Lock()
        self.loaded_threads: set[str] = set()
        self.active_turns: dict[str, dict] = {}
        self.last_activity: dict[str, float] = {}
        self.recent_items: dict[str, list[str]] = {}
        self.dynamic_tools: list[dict] | None = None
        self.extra_config: dict | None = None
        self._a_lock = threading.Lock()
        self._closed = False
        self._start_server()

    def _start_server(self) -> None:
        port = free_port()
        log = open(HOME_DIR / "appserver.log", "ab")
        self.proc = subprocess.Popen(
            [self.codex_bin, "app-server", "--listen", f"ws://127.0.0.1:{port}"],
            stdout=log, stderr=log, cwd=str(Path.cwd()),
        )
        self.job = create_job_for_process(self.proc)
        if not self.job:
            print("[警告] 未能为 app-server 建立 Job Object，本次将退化为普通进程树终止", flush=True)
        deadline = time.time() + 20
        ws = None
        while time.time() < deadline:
            if self.proc.poll() is not None:
                close_job_handle(self.job)
                raise RuntimeError("codex app-server 启动失败，详见 ~/.superagent/appserver.log")
            try:
                ws = WSClient("127.0.0.1", port, self._on_message, on_close=self._on_ws_closed, timeout=3.0)
                break
            except Exception:
                time.sleep(0.05)
        if ws is None:
            self.close()
            raise RuntimeError("连接 app-server WebSocket 超时")
        self.ws = ws
        self.call("initialize", {"clientInfo": {"name": "superagent", "version": "2.0"}, "capabilities": {"experimentalApi": True}}, timeout=20)
        self._send_raw({"jsonrpc": "2.0", "method": "initialized"})

    def is_alive(self) -> bool:
        return (
            not self._closed
            and self.proc is not None
            and self.proc.poll() is None
            and self.ws is not None
            and not self.ws.closed
        )

    def _on_ws_closed(self) -> None:
        # 服务端断开：唤醒所有等待中的 RPC 和轮次，防止调用方卡死
        err_msg = {"id": -1, "error": {"code": -32000, "message": "app-server 连接断开"}}
        with self._p_lock:
            pendings = list(self._pending.values())
            self._pending.clear()
        for q in pendings:
            try:
                q.put_nowait(err_msg)
            except Exception:
                pass
        with self._a_lock:
            actives = list(self.active_turns.values())
            self.active_turns.clear()
        for a in actives:
            try:
                a["q"].put_nowait(("disconnected", {}, {}))
            except Exception:
                pass

    def _send_raw(self, obj: dict) -> None:
        if not self.ws or self.ws.closed:
            raise RuntimeError("app-server WebSocket 连接已断开")
        self.ws.send_text(json.dumps(obj, ensure_ascii=False))

    def _on_message(self, msg: dict) -> None:
        # 服务端主动发来的请求（审批/提问等）：必须立即回包，否则无人值守时会永久挂起
        if "id" in msg and "method" in msg:
            rid = msg["id"]
            method = msg.get("method")
            # 独立守护线程回包：bg_run 等 dynamicTool 执行期间不会阻塞 WebSocket 消息循环
            threading.Thread(target=self._handle_server_req_async, args=(rid, method, msg.get("params") or {}), daemon=True).start()
            return
        if "id" in msg and ("result" in msg or "error" in msg):
            with self._p_lock:
                q = self._pending.pop(msg["id"], None)
            if q is not None:
                q.put(msg)
            return
        method = msg.get("method")
        params = msg.get("params") or {}
        tid_act = params.get("threadId")
        if tid_act:
            with self._a_lock:
                self.last_activity[tid_act] = time.time()
        if method == "turn/completed":
            tid = params.get("threadId")
            turn = params.get("turn") or {}
            turn_id = turn.get("id")
            status = turn.get("status") or "unknown"
            texts = {}
            for it in turn.get("items") or []:
                if isinstance(it, dict) and it.get("type") == "agentMessage":
                    texts[it.get("id") or str(len(texts))] = it.get("text") or ""
            with self._a_lock:
                active_obj = self.active_turns.get(tid)
                if active_obj and (not turn_id or active_obj["turn_id"] == turn_id):
                    merged = {**active_obj["texts"], **texts}
                    active_obj["q"].put((status, turn, merged))
                    self.active_turns.pop(tid, None)
        elif method == "item/completed":
            tid = params.get("threadId")
            item = params.get("item") or {}
            if item.get("type") == "agentMessage":
                with self._a_lock:
                    if tid in self.active_turns:
                        self.active_turns[tid]["texts"][item.get("id") or uuid.uuid4().hex] = item.get("text") or ""
            if tid and isinstance(item, dict):
                it_type = item.get("type", "")
                if it_type == "agentMessage":
                    desc = "回复: " + str(item.get("text") or "")[:180]
                elif "command" in item:
                    desc = "执行命令: " + str(item.get("command") or "")[:180] + " (" + str(item.get("status", "")) + ")"
                else:
                    desc = str(it_type) + ": " + str(item)[:140]
                with self._a_lock:
                    self.recent_items[tid] = (self.recent_items.get(tid, []) + [desc])[-10:]

    def _handle_server_req_async(self, rid, method: str, params: dict) -> None:
        try:
            result = self.on_server_request(method, params)
            self._send_raw({"jsonrpc": "2.0", "id": rid, "result": result})
        except Exception as exc:
            try:
                self._send_raw({"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": str(exc)}})
            except Exception:
                pass

    def call(self, method: str, params: dict, timeout: float = 60.0) -> dict:
        if self._closed:
            raise RuntimeError("app-server 客户端已关闭")
        with self._id_lock:
            self._id += 1
            rid = self._id
            q: queue.Queue = queue.Queue()
            with self._p_lock:
                self._pending[rid] = q
        try:
            self._send_raw({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        except Exception as exc:
            with self._p_lock:
                self._pending.pop(rid, None)
            raise RuntimeError(f"发送 RPC 失败：{exc}")
        try:
            msg = q.get(timeout=timeout)
        except queue.Empty:
            with self._p_lock:
                self._pending.pop(rid, None)
            raise RuntimeError(f"RPC 超时：{method}")
        if "error" in msg and msg["error"]:
            raise RuntimeError(f"{method} 错误：{msg['error'].get('message')}")
        return msg.get("result") or {}

    def ensure_thread(self, thread_id: str | None, cwd: str, model: str, sandbox: str) -> str:
        if thread_id and thread_id in self.loaded_threads:
            return thread_id
        if thread_id:
            try:
                rp = {
                    "threadId": thread_id, "model": model, "cwd": cwd,
                    "sandbox": sandbox, "approvalPolicy": "never", "excludeTurns": True,
                }
                if self.extra_config:
                    rp["config"] = self.extra_config
                res = self.call("thread/resume", rp)
                real_id = res.get("thread", {}).get("id") or thread_id
                self.loaded_threads.add(real_id)
                return real_id
            except Exception as exc:
                print(f"\n[提示] 会话恢复失败（{str(exc)[:100]}），将开启新会话记录。", flush=True)
        sp = {
            "model": model, "cwd": cwd, "sandbox": sandbox, "approvalPolicy": "never",
        }
        if self.dynamic_tools:
            sp["dynamicTools"] = self.dynamic_tools
        if self.extra_config:
            sp["config"] = self.extra_config
        res = self.call("thread/start", sp)
        real_id = res["thread"]["id"]
        self.loaded_threads.add(real_id)
        return real_id

    def steer(self, thread_id: str, turn_id: str, text: str) -> None:
        self.call("turn/steer", {
            "threadId": thread_id, "expectedTurnId": turn_id,
            "input": [{"type": "text", "text": text}],
        }, timeout=20)

    def interrupt(self, thread_id: str, turn_id: str) -> None:
        try:
            self.call("turn/interrupt", {"threadId": thread_id, "turnId": turn_id}, timeout=15)
        except Exception:
            pass

    def run_turn(self, thread_id: str, text: str, model: str | None = None, cwd: str | None = None,
                 output_schema: dict | None = None, timeout_s: int = 1800, on_turn_id=None,
                 sandbox_policy: dict | None = None, approval_policy: str | None = None, effort: str | None = None) -> tuple[str, str]:
        q: queue.Queue = queue.Queue()
        params = {"threadId": thread_id, "input": [{"type": "text", "text": text}]}
        if sandbox_policy:
            params["sandboxPolicy"] = sandbox_policy
        if approval_policy:
            params["approvalPolicy"] = approval_policy
        if model:
            params["model"] = model
        if effort:
            params["effort"] = effort
        if cwd:
            params["cwd"] = cwd
        if output_schema:
            params["outputSchema"] = output_schema
        res = self.call("turn/start", params, timeout=60)
        turn = res.get("turn") or {}
        turn_id = turn.get("id")
        with self._a_lock:
            self.active_turns[thread_id] = {"turn_id": turn_id, "q": q, "texts": {}}
            self.last_activity[thread_id] = time.time()
        if on_turn_id:
            on_turn_id(turn_id)
        try:
            status, turn_obj, texts = q.get(timeout=timeout_s)
            items = turn_obj.get("items") or []
            final_items = [it.get("text") for it in items if isinstance(it, dict) and it.get("type") == "agentMessage"]
            final_text = final_items[-1] if final_items else (list(texts.values())[-1] if texts else "")
            err = turn_obj.get("error")
            if status != "completed":
                msg = err.get("message") if isinstance(err, dict) else str(err or status)
                return status or "failed", final_text or f"[本轮状态={status}] {msg}"
            return status, final_text
        except queue.Empty:
            self.interrupt(thread_id, turn_id)
            with self._a_lock:
                self.active_turns.pop(thread_id, None)
            return "timeout", f"[本轮超过 {timeout_s} 秒，已执行 turn/interrupt 打断]"
        finally:
            with self._a_lock:
                self.active_turns.pop(thread_id, None)

    def last_activity_of(self, thread_id: str) -> float | None:
        with self._a_lock:
            return self.last_activity.get(thread_id)

    def recent_items_of(self, thread_id: str) -> list[str]:
        with self._a_lock:
            return list(self.recent_items.get(thread_id, []))

    def active_turn_id_of(self, thread_id: str) -> str | None:
        with self._a_lock:
            a = self.active_turns.get(thread_id)
            return a["turn_id"] if a else None

    def close_except(self, exempt_pids) -> list[int]:
        """关闭本工人服务时保留豁免进程：只杀非保护进程，豁免的服务不受 Job 关闭影响而继续存活。"""
        exempt = {int(p) for p in (exempt_pids or set()) if p}
        if not exempt:
            self.close()
            return []
        if self._closed:
            return [p for p in exempt if pid_running(p)]
        self._closed = True
        if self.ws:
            self.ws.close()
        self._on_ws_closed()
        kept = prune_job_except(self.job, exempt)
        close_job_handle(self.job)
        self.job = 0
        return kept

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.ws:
            self.ws.close()
        self._on_ws_closed()
        if self.proc and self.proc.poll() is None:
            # 优先关闭 Job 句柄触发内核级全杀（连同所有残留后台孙进程），再 taskkill 兜底
            pass
        close_job_handle(self.job)
        self.job = 0
        kill_proc_tree(self.proc)


# ---------------- 模型选择 ----------------

def list_codex_models(codex_bin: str) -> list[str]:
    proc = None
    try:
        proc = subprocess.Popen(
            [codex_bin, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace",
        )
        q: queue.Queue = queue.Queue()
        threading.Thread(target=lambda: [q.put(line) for line in proc.stdout], daemon=True).start()

        def send(obj):
            proc.stdin.write(json.dumps(obj) + "\n")
            proc.stdin.flush()

        send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"clientInfo": {"name": "superagent-cli", "version": "0.1"}}})
        deadline = time.time() + 10
        while time.time() < deadline:
            msg = json.loads(q.get(timeout=max(0.1, deadline - time.time())))
            if msg.get("id") == 1:
                send({"jsonrpc": "2.0", "method": "initialized"})
                send({"jsonrpc": "2.0", "id": 2, "method": "model/list", "params": {"limit": 100}})
                break
        deadline = time.time() + 12
        while time.time() < deadline:
            msg = json.loads(q.get(timeout=max(0.1, deadline - time.time())))
            if msg.get("id") == 2:
                out = []
                for x in (msg.get("result") or {}).get("data") or []:
                    mid = x.get("model") or x.get("id")
                    if mid and mid not in out:
                        out.append(mid)
                return out
    except Exception:
        return []
    finally:
        if proc is not None and proc.poll() is None:
            close_job_handle(getattr(proc, "_sa_job", 0))
            proc.kill()
    return []


def pick_model(title: str, candidates: list[str], default: str) -> str:
    print(f"\n请选择【{title}】的模型（输入序号，或直接输入模型名）：")
    for i, m in enumerate(candidates, 1):
        tag = "  (默认)" if m == default else ""
        print(f"  {i}. {m}{tag}")
    while True:
        raw = input(f"输入 [{default}]: ").strip().strip('"').strip("'")
        if not raw:
            return default
        if raw.isdigit() and 1 <= int(raw) <= len(candidates):
            return candidates[int(raw) - 1]
        return raw


def load_config(codex_bin: str) -> dict:
    cfg = read_json(CONFIG_PATH, {})
    if not cfg.get("router_model") or not cfg.get("worker_model"):
        print("=== 首次使用 SuperAgent：选择角色模型 ===")
        print("（自动沿用你 Codex 已配好的中转地址和密钥）")
        models = list_codex_models(codex_bin) or ["gpt-6.3-astra", "gpt-6.2-sol"]
        r_def = "gpt-6.3-astra" if "gpt-6.3-astra" in models else models[0]
        w_def = "gpt-6.2-sol" if "gpt-6.2-sol" in models else models[-1]
        cfg["router_model"] = pick_model("主会话（只读总管）", models, r_def)
        cfg["worker_model"] = pick_model("工作会话（干活的工人）", models, w_def)
        print(f"\n已保存默认模型：主会话={cfg['router_model']}，工人={cfg['worker_model']}")
    changed = False
    for k, v in DEFAULTS.items():
        if k not in cfg:
            cfg[k] = v
            changed = True
    if changed or not CONFIG_PATH.exists():
        write_json(CONFIG_PATH, cfg)
    return cfg


def norm_text(s: str) -> str:
    return re.sub(r"[\W_]+", "", (s or "").lower())


def task_sim(a: str, b: str) -> float:
    """字符 bigram Dice 相似度（对中文句子效果好，标准库零依赖）。"""
    sa, sb = norm_text(a), norm_text(b)
    if not sa or not sb:
        return 0.0
    if sa == sb:
        return 1.0
    if len(sa) >= 8 and (sa in sb or sb in sa):
        shorter = min(len(sa), len(sb))
        longer = max(len(sa), len(sb))
        return max(0.8, shorter / max(1, longer))
    ba = {sa[i : i + 2] for i in range(len(sa) - 1)} or {sa}
    bb = {sb[i : i + 2] for i in range(len(sb) - 1)} or {sb}
    return 2.0 * len(ba & bb) / max(1, len(ba) + len(bb))


def inline_report_summary(text: str, limit: int = 2000) -> str:
    if not text or len(text) <= limit:
        return text or ""
    half = (limit - 120) // 2
    return text[:half] + f"\n……[中间省略 {len(text) - 2 * half} 字，可通过 read_requests 读取全文]……\n" + text[-half:]


# ---------------- SuperAgent 核心 ----------------

# 命令注册表：/help 的唯一数据源（usage, 描述）；路由器 handle_user_command 按前缀分派
COMMAND_GROUPS: list[tuple[str, list[tuple[str, str]]]] = [
    ("发消息给主会话（默认排队，插队引导用 steer）", [
        ("/queue", "查看当前排队等待处理的提示词队列（普通打字即自动排队）"),
        ("/steer <内容>", "立即插话引导主会话 Astra：忙时插入当前轮纠偏，闲时立即优先处理"),
        ("/help", "查看全部命令说明"),
    ]),
    ("工人与程序", [
        ("/workers", "查看工人状态：谁闲着、谁在忙、在干什么活、在哪个目录"),
        ("/stop [编号]", "不带编号：全停下来（打断Astra思考、停所有工人与后台任务、清空队列，不退出）；带编号：只停该工人"),
        ("/merge <编号>", "把该工人改好的代码合并回主项目"),
        ("/quit", "退出整个 SuperAgent 程序（同 /exit）"),
    ]),
    ("模型与技能", [
        ("/model [router|worker [<模型名>]]", "查看或切换主会话模型 / 工人模型"),
        ("/skill [名字或编号|off ...|clear]", "脚本驱动技能加载：无参列出可用技能与已选；按名/编号添加；off 取消；clear 清空"),
    ]),
]


class SuperAgent:
    def __init__(self, project: Path, cfg: dict, codex_bin: str, store: ProjectStore | None = None):
        self.project = project.resolve()
        self.cfg = dict(cfg)
        for k, v in DEFAULTS.items():
            self.cfg.setdefault(k, v)
        self.codex = codex_bin
        self.max_workers = max(1, int(self.cfg["max_workers"]))
        self.timeout = int(self.cfg["turn_timeout"])
        self.schema_ok = True

        self.proj_hash = short_hash(str(self.project))
        # Codex 风格目录归位：本项目所有运行状态/worktree/简报/审计统一放在 <项目>/.superagent/
        self.project_home = self.project / ".superagent"
        self.project_home.mkdir(parents=True, exist_ok=True)
        self._exclude_project_home_from_git()
        pg.AUDIT_PATH = self.project_home / "audit.jsonl"

        self.work_base = Path(self.cfg["work_root"]).resolve() if self.cfg["work_root"] else (self.project_home / "work")
        # 全局 MemoryStore（跨项目记忆文件位置，当前默认暂停使用）
        self.memory = MemoryStore(self.project, self.proj_hash,
                                  max_facts=int(self.cfg.get("memory_max_facts", 30)),
                                  max_chars_each=int(self.cfg.get("memory_max_chars_each", 140)))
        self.db_path = self.project_home / "state.sqlite"
        self.state_path = self.db_path
        self.store = store or ProjectStore(self.db_path)

        # 一次性迁移旧全局位置 projects/<hash>.json 与 outbox_<hash>.db
        legacy_json = STATE_DIR / f"{self.proj_hash}.json"
        legacy = read_json(legacy_json, {}) if legacy_json.exists() else {}
        if not self.store.kv_get("__migrated__", False):
            with self.store.atomic():
                old_ob_db = HOME_DIR / f"outbox_{self.proj_hash}.db"
                if old_ob_db.exists():
                    try:
                        import sqlite3 as _sq
                        oc = _sq.connect(str(old_ob_db))
                        oc.row_factory = _sq.Row
                        for row in oc.execute("SELECT * FROM outbox").fetchall():
                            d = dict(row)
                            self.store.conn.execute(
                                "INSERT OR IGNORE INTO outbox(dedupe_key, ticket_id, channel, conv_id, purpose, body, status, failed_count, next_attempt_at, created_at, sent_at, receipt_note, is_problem) "
                                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (d.get("dedupe_key"), d.get("ticket_id", "router"), d.get("channel", "local"), d.get("conv_id", "main"),
                                 d["purpose"], d["body"], d["status"], d.get("failed_count", 0), d.get("next_attempt_at", time.time()),
                                 d.get("created_at", time.time()), d.get("sent_at"), d.get("receipt_note", ""), d.get("is_problem", 0)),
                            )
                        oc.close()
                    except Exception:
                        pass
                self.store.kv_set("__migrated__", True)

        def kv(name, fallback_key, default):
            v = self.store.kv_get(name, None)
            if v is not None:
                return v
            if fallback_key and fallback_key in legacy:
                return legacy[fallback_key]
            return default

        self.deliveries: dict[str, dict] = kv("deliveries", "deliveries", {})
        self.keep_ports: set[int] = {int(p) for p in kv("keep_ports", "keep_ports", [])}
        self.shadow_items: list[dict] = kv("shadow_items", "shadow_items", [])
        self.user_inputs: dict[str, dict] = kv("user_inputs", "user_inputs", {})
        self.reports: dict[str, dict] = kv("reports", "reports", {})
        self.objects: dict[str, dict] = self.store.kv_get("objects", {}) or {}
        self.system_notes: list[str] = []
        self.outbox: Outbox | None = None
        self.policy = pg.load_policy()

        self.router_thread_id: str | None = kv("router_thread_id", "router_thread_id", None)
        self.assessor_thread_id: str | None = self.store.kv_get("assessor_thread_id", None)
        self.workers: dict[str, dict] = kv("workers", "workers", {})
        for w in self.workers.values():
            if w["status"] in ("running", "queued"):
                if w.get("inbox"):
                    w["status"] = "queued"
                    w.setdefault("queued_at", time.time())
                else:
                    w["status"] = "idle"
                    w["needs_recovery"] = True
                    w["report"] = (w.get("report") or "") + "\n[上次调度器退出中断，下次续跑前需先核对工作区现状]"
            w.setdefault("inbox", [])
            w.setdefault("run_seq", 0)
            w.setdefault("mandate", pg.legacy_mandate(w.get("title", "")))
            w.setdefault("ticket_state", "open")
            w.setdefault("ended_reason", None)
            w.setdefault("assignments", [])
            w.setdefault("active_assignment_id", None)
            w.setdefault("recent_report_ids", [])
            w.setdefault("review_status", "none")
            w.setdefault("pending_delivery", None)
            for a in w["assignments"]:
                if a.get("status") == "running":
                    a["status"] = "ended"
                    a["ended_at"] = time.time()
                    a["ended_reason"] = "host_restart"
            w["active_assignment_id"] = None

        self.events: queue.Queue = queue.Queue()
        self.executor = ThreadPoolExecutor(max_workers=self.max_workers, thread_name_prefix="worker")
        self.stop_event = threading.Event()
        self.cfg_lock = threading.Lock()
        self.run_lock = threading.RLock()
        self.state_lock = threading.Lock()
        self.cancelled_runs: set[tuple[str, int]] = set()
        self.router_server: AppServerClient | None = None
        self.router_exec = ThreadPoolExecutor(max_workers=1, thread_name_prefix="router")
        self.router_busy = False
        self.router_started_at = 0.0
        self.router_stall_alert_for = 0.0
        self.pending_router_notes: list[str] = []
        self.pending_router_human = False
        self.paused = bool(kv("paused", "paused", False))
        self.paused_notes: list[tuple] = []
        self.api_fail_streak = 0
        self._last_turn_ok = True
        self.last_wd_time = 0.0
        self.wd_server: AppServerClient | None = None
        self.wd_thread_id: str | None = kv("wd_thread_id", "wd_thread_id", None)
        self.wd_model_busy = False
        self.last_wd_model_run = 0.0
        self.wd_exec = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wdmodel")
        self.router_retry_after = 0.0
        self.pending_router_uiids: list[str] = []
        self.active_runs: dict[str, dict] = {}
        self.recent_done_wids: list[str] = []

        self.bg_jobs = BgJobManager(
            on_done=lambda wid, jid, rc, tail: self.events.put(("bg_done", wid, jid, rc, tail)),
            default_wait_s=float(self.cfg.get("bg_async_wait_s", 5.0)),
        )
        self.user_queue: list[str] = []
        self.skill_manager = SkillManager(self.project)
        self.active_skills: list[str] = self.store.kv_get('active_skills', []) or []
        self._router_stop_requested = False
        # 若完成了首次迁移，立即持久化一次到统一 SQLite 并保存 objects
        self.save_state()

    def _exclude_project_home_from_git(self) -> None:
        """把 .superagent/ 加入本地 .git/info/exclude（不修改用户 .gitignore），保证主仓库 git status 干净。"""
        git_dir = self.project / ".git"
        if git_dir.is_dir():
            try:
                info_dir = git_dir / "info"
                info_dir.mkdir(parents=True, exist_ok=True)
                excl = info_dir / "exclude"
                txt = excl.read_text(encoding="utf-8") if excl.exists() else ""
                if ".superagent" not in txt:
                    with open(excl, "a", encoding="utf-8") as f:
                        f.write("\n# SuperAgent 项目本地运行目录\n.superagent/\n")
            except Exception:
                pass

    def save_state(self) -> None:
        with self.state_lock:
            if len(self.deliveries) > 2000:
                newest = sorted(self.deliveries.items(), key=lambda kv: kv[1].get("at", 0))[-2000:]
                self.deliveries = dict(newest)
            with self.store.atomic():
                self.store.kv_set("router_thread_id", self.router_thread_id)
                self.store.kv_set("assessor_thread_id", self.assessor_thread_id)
                self.store.kv_set("workers", self.workers)
                self.store.kv_set("deliveries", self.deliveries)
                self.store.kv_set("keep_ports", sorted(self.keep_ports))
                self.store.kv_set("shadow_items", self.shadow_items[-100:])
                self.store.kv_set("user_inputs", self._pruned_user_inputs())
                self.store.kv_set("reports", self._pruned_reports())
                self.store.kv_set("wd_thread_id", self.wd_thread_id)
                self.store.kv_set("paused", self.paused)
                self.store.kv_set("objects", self.objects)
                self.store.kv_set("active_skills", self.active_skills)

    def _pruned_user_inputs(self) -> dict:
        items = list(self.user_inputs.items())
        if len(items) <= 300:
            return dict(items)
        # 保留全部 pending + 最新 200 条 done
        pend = {k: v for k, v in items if v.get("status") != "done"}
        done = [(k, v) for k, v in items if v.get("status") == "done"][-200:]
        return dict(pend + done)

    def _pruned_reports(self) -> dict:
        items = sorted(self.reports.items(), key=lambda kv: kv[1].get("at", 0))[-200:]
        return dict(items)

    def record_object(self, oid: str, kind: str, summary: str, body: str, links: list[str] | None = None) -> None:
        """写入对象引用图节点，并维护双向关联边（Chain of Recall 引用图）。"""
        clean_links = []
        for l in (links or []):
            if l and l != oid and l not in clean_links:
                clean_links.append(l)
        if oid in self.objects:
            o = self.objects[oid]
            o["summary"] = summary or o.get("summary", "")
            if body:
                o["body"] = body
            for l in clean_links:
                if l not in o["links"]:
                    o["links"].append(l)
            o["at"] = time.time()
        else:
            self.objects[oid] = {"id": oid, "kind": kind, "summary": summary, "body": body[:40000],
                                 "links": list(clean_links), "at": time.time()}
        # 双向回指：读 A 能看到 B，读 B 也能看到 A
        for l in clean_links:
            if l in self.objects:
                back = self.objects[l].setdefault("links", [])
                if oid not in back:
                    back.append(oid)
        # 容量上限 600 个节点，淘汰最旧并清理死链
        if len(self.objects) > 600:
            keep_ids = [k for k, _ in sorted(self.objects.items(), key=lambda kv: kv[1].get("at", 0))[-550:]]
            self.objects = {k: self.objects[k] for k in keep_ids}
            alive = set(self.objects.keys())
            for o in self.objects.values():
                o["links"] = [l for l in o.get("links", []) if l in alive]

    def recall_objects(self, reqs: list[str]) -> str:
        """按对象 ID 或 search:关键词 召回对象内容，并内联下一跳关联对象的 ID 与摘要。"""
        blocks = []
        for r in reqs[:5]:
            if r.startswith("search:"):
                kw = r.split(":", 1)[1].strip().lower()
                hits = [o for o in sorted(self.objects.values(), key=lambda x: x.get("at", 0), reverse=True)
                        if kw and (kw in (o.get("summary") or "").lower() or kw in (o.get("body") or "").lower())][:5]
                if not hits:
                    blocks.append("【检索 search:" + kw + "】未找到匹配的历史对象。")
                    continue
                lines = ["【检索 search:" + kw + "】命中 " + str(len(hits)) + " 个对象（把它们的 ID 放进 read_requests 可读取全文与下一跳关联）："]
                for h in hits:
                    lines.append("- " + h["id"] + " [" + h["kind"] + "] " + h.get("summary", "")[:90])
                blocks.append("\n".join(lines))
                continue

            rec = self.objects.get(r)
            if not rec and r in self.reports:
                # 兼容早期只有报告表的数据
                rr = self.reports[r]
                self.record_object(rid := r, "report", rr.get("title", ""), rr.get("text", ""), [f"t-{rr.get('worker_id')}"])
                rec = self.objects.get(rid)
            if not rec:
                blocks.append("【对象 " + r + "】未找到该对象 ID（可能已超出历史保留上限）。可用 search:关键词 检索其他对象。")
                continue
            lines = [
                "【对象 " + rec["id"] + " · 类型 " + rec["kind"] + "】摘要：" + (rec.get("summary") or "")[:120],
                "完整内容：\n" + (rec.get("body") or "")[:15000],
                "【下一跳关联对象（将其中 ID 放入 read_requests 即可继续追踪）】",
            ]
            lk = [l for l in rec.get("links", []) if l in self.objects][:12]
            if not lk:
                lines.append("  （无关联节点）")
            for lid in lk:
                lo = self.objects[lid]
                lines.append("  - " + lid + " [" + lo.get("kind", "") + "] " + (lo.get("summary") or "")[:80])
            blocks.append("\n".join(lines))
        return "\n\n----------------\n\n".join(blocks)

    def submit_user_text(self, text: str, mode: str = "queue") -> str:
        """提示词持久化入队（默认 queue 排队；steer 插队）：先落 SQLite，再交协调器按严格顺序处理。"""
        if self.paused:
            # 用户开口说话视为明确恢复信号：自动解除暂停/熔断，不再需要手动敲恢复命令
            self.paused = False
            self._manual_pause = False
            with self.run_lock:
                self.api_fail_streak = 0
            self.router_retry_after = 0.0
            print("\n[自动恢复] 收到你的新指令，已解除暂停状态。", flush=True)
        uiid = uuid.uuid4().hex[:12]
        self.user_inputs[uiid] = {"text": text, "mode": mode, "status": "queued", "at": time.time(), "attempts": 0}
        self.record_object("in-" + uiid, "input", text[:80], text, links=[])
        self.save_state()
        self.events.put(("user", uiid))
        return uiid

    def new_delivery_id(self) -> str:
        return f"{self.proj_hash[:6]}-{uuid.uuid4().hex}"

    def _is_already_delivered(self, delivery_id: str) -> bool:
        if not delivery_id:
            return False
        with self.run_lock:
            rec = self.deliveries.get(delivery_id)
            return bool(rec and rec.get("state") in ("steered", "turn_started", "completed"))

    def _record_delivery(self, delivery_id: str, wid: str, state: str, text: str = "") -> None:
        if not delivery_id:
            return
        with self.run_lock:
            prev = self.deliveries.get(delivery_id, {})
            # 状态只往终态升级，不回退已投递状态
            if prev.get("state") in ("steered", "turn_started", "completed") and state == "queued":
                return
            self.deliveries[delivery_id] = {
                "worker_id": wid, "state": state, "at": time.time(),
                "text": (text or prev.get("text", ""))[:120],
            }
        self.save_state()

    def _in_pending_inbox(self, w: dict, delivery_id: str) -> bool:
        return any(x.get("delivery_id") == delivery_id for x in w.get("inbox", []))

    # ---------- 主会话服务（常驻但崩溃自动重连恢复） ----------

    def api_list_models_safe(self) -> list[str]:
        """严格只取配置里有的模型（relay-models.json / Codex model/list），不自行去中转站拉取。"""
        ids = []
        cat_path = Path.home() / ".codex" / "relay-models.json"
        try:
            if cat_path.exists():
                cat = json.loads(cat_path.read_text(encoding="utf-8"))
                arr = cat.get("models", []) if isinstance(cat, dict) else []
                ids = [m.get("slug") or m.get("id") for m in arr if isinstance(m, dict) and (m.get("slug") or m.get("id"))]
        except Exception:
            ids = []
        if not ids:
            try:
                ids = list(list_codex_models(self.codex) or [])
            except Exception:
                ids = []
        for cur in (self.cfg.get("router_model"), self.cfg.get("worker_model")):
            if cur and cur not in ids:
                ids.append(cur)
        out = []
        for i in ids:
            if i and i not in out:
                out.append(i)
        return out

    def api_list_efforts_safe(self) -> list[str]:
        """从 relay-models.json 读取模型支持的思考强度等级列表，读不到给默认集。"""
        efforts = []
        cat_path = Path.home() / ".codex" / "relay-models.json"
        try:
            if cat_path.exists():
                cat = json.loads(cat_path.read_text(encoding="utf-8"))
                for m in (cat.get("models", []) if isinstance(cat, dict) else []):
                    for lv in m.get("supported_reasoning_levels", []):
                        ef = lv.get("effort") if isinstance(lv, dict) else None
                        if ef and ef not in efforts:
                            efforts.append(ef)
        except Exception:
            pass
        return efforts or ["low", "medium", "high", "xhigh"]

    def ensure_outbox(self) -> Outbox:
        # 防御：若此前 Outbox 已被关闭（stop_event 置位），自动重建绑定当前有效 ProjectStore 的实例
        if self.outbox is not None and self.outbox.stop_event.is_set():
            self.outbox = None
        if self.outbox is None:
            self.outbox = Outbox(store=self.store, channel=LocalTerminalChannel(self.proj_hash, transcript_dir=self.project_home / "transcripts"))
            self.outbox.start()
        return self.outbox

    def ensure_router_server(self) -> AppServerClient:
        with self.run_lock:
            if self.router_server is not None and self.router_server.is_alive():
                return self.router_server
            if self.router_server is not None:
                self.router_server.close()
            self.router_server = AppServerClient(self.codex)
            return self.router_server

    # ---------- 工作区隔离与合并 ----------

    @staticmethod
    def _git(cwd: Path, args: list[str], timeout: int = 60) -> tuple[int, str, str]:
        p = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()

    def prepare_workspace(self, wid: str, title: str) -> tuple[str, str]:
        w_dir = (self.work_base / self.proj_hash / f"w{wid}").resolve()
        branch = f"sa/worker-{wid}"
        is_custom = bool((self.cfg.get("prepare_command") or "").strip())
        if w_dir.exists():
            return str(w_dir), ("" if is_custom else branch)
        parent = w_dir.parent
        parent.mkdir(parents=True, exist_ok=True)

        if is_custom:
            env = dict(os.environ, SA_WORKSPACE_DIR=str(w_dir), SA_WORKER_ID=str(wid),
                       SA_WORKER_NAME=title, SA_PROJECT_DIR=str(self.project))
            p = subprocess.Popen(self.cfg["prepare_command"], shell=True, cwd=str(parent), env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            hjob = create_job_for_process(p)
            try:
                out, err = p.communicate(timeout=600)
                rc = p.returncode or 0
            except subprocess.TimeoutExpired:
                close_job_handle(hjob)
                kill_proc_tree(p)
                raise RuntimeError("prepare 超时")
            finally:
                close_job_handle(hjob)
            if rc != 0:
                try:
                    if w_dir.exists() and not any(w_dir.iterdir()):
                        w_dir.rmdir()
                except OSError:
                    pass
                raise RuntimeError(f"prepare 失败：{(err or out)[-300:]}")
            w_dir.mkdir(parents=True, exist_ok=True)
            return str(w_dir), ""

        rc, _, _ = self._git(self.project, ["rev-parse", "--verify", "HEAD"])
        if rc != 0:
            if not w_dir.exists():
                shutil.copytree(str(self.project), str(w_dir), ignore=IGNORE_COPY)
            return str(w_dir), ""
        rc, _, err = self._git(self.project, ["worktree", "add", "-b", branch, str(w_dir), "HEAD"])
        if rc != 0:
            rc, _, err = self._git(self.project, ["worktree", "add", str(w_dir), branch])
        if rc != 0:
            raise RuntimeError(f"git worktree 失败：{err[-200:]}")
        return str(w_dir), branch

    def merge_gate_check(self, wid: str, force: bool = False) -> tuple[bool, list[str]]:
        """本地合并前检查闸（纯代码检查，不是提示词）：测试门 / 禁改文件门 / 改动行数门。"""
        w = self.workers.get(wid) or {}
        cwd = Path(w.get("cwd") or str(self.project))
        branch = w.get("branch")
        reasons: list[str] = []
        if not branch:
            return True, reasons  # 无独立分支说明直接在主目录工作，无需跨分支闸
        # 先统计将要合入的文件与行数（HEAD 对 branch）
        _, name_out, _ = self._git(self.project, ["diff", "--name-only", "HEAD", branch])
        files = [ln.strip() for ln in name_out.splitlines() if ln.strip()]
        _, num_out, _ = self._git(self.project, ["diff", "--numstat", "HEAD", branch])
        changed_lines = 0
        for ln in num_out.splitlines():
            parts = ln.split("\t")
            if len(parts) >= 2:
                for n in parts[:2]:
                    if n.isdigit():
                        changed_lines += int(n)
        # .git 永远保护
        if ".git" in [d.strip("/") for d in self.cfg.get("merge_deny_paths", []) if str(d).strip()]:
            for f in files:
                if f == ".git" or f.startswith(".git/"):
                    reasons.append("触碰了绝对禁改的 .git 目录：" + f)
        deny_patterns = [str(d).strip() for d in self.cfg.get("merge_deny_paths", []) if str(d).strip() and str(d).strip() != ".git"]
        for f in files:
            norm = f.replace("\\", "/")
            for pat in deny_patterns:
                p = pat.replace("\\", "/").strip("/")
                if norm == p or norm.startswith(p + "/") or __import__("fnmatch").fnmatch.fnmatch(norm, p):
                    reasons.append("触碰禁改文件/目录（" + p + "）：" + f)
        if self.cfg.get("merge_gate_enabled", True) and not force:
            max_lines = int(self.cfg.get("merge_max_lines", 500) or 0)
            if max_lines > 0 and changed_lines > max_lines:
                reasons.append("改动行数 " + str(changed_lines) + " 超过上限 " + str(max_lines) + "（可用 /gate max 2000 调整，或本人用 /merge-force 确认）")
            test_cmd = str(self.cfg.get("merge_test_command") or "").strip()
            if test_cmd:
                try:
                    r = subprocess.run(test_cmd, shell=True, cwd=str(cwd), capture_output=True, text=True,
                                       encoding="utf-8", errors="replace", timeout=600)
                    if r.returncode != 0:
                        tail = ((r.stdout or "") + "\n" + (r.stderr or ""))[-300:]
                        reasons.append("合并前测试命令失败（" + test_cmd + "，退出码 " + str(r.returncode) + "）：" + tail)
                except subprocess.TimeoutExpired:
                    reasons.append("合并前测试命令超时 10 分钟未结束：" + test_cmd)
        if reasons and self.cfg.get("merge_gate_enabled", True):
            pass
        pg.append_audit({"kind": "merge_gate", "worker_id": wid, "force": force, "files_count": len(files), "lines": changed_lines, "passed": len(reasons) == 0, "reasons": reasons})
        return (len(reasons) == 0), reasons

    def merge_worker(self, wid: str, force: bool = False) -> str:
        w = self.workers.get(wid)
        if not w:
            return f"工人 #{wid} 不存在。"
        if w["status"] in ("running", "queued"):
            return f"工人 #{wid} 还在忙，请先等它完成或用 /stop {wid} 停止后再合并。"
        branch, cwd = w.get("branch"), w.get("cwd")
        if not branch or not cwd:
            return f"工人 #{wid} 没有独立 git 分支（在主目录直接工作的改动无需合并）。"
        wt = Path(cwd)
        if wt.exists():
            self._git(wt, ["add", "-A"])
            _, porcelain, _ = self._git(wt, ["status", "--porcelain"])
            if porcelain:
                self._git(wt, ["-c", "user.name=SuperAgent", "-c", "user.email=sa@local", "commit", "-m", f"worker #{wid}: {w['title']}"])
        # 合并前检查闸（把刚提交的分支改动纳入 diff 计算）
        ok, reasons = self.merge_gate_check(wid, force=force)
        if not ok and self.cfg.get("merge_gate_enabled", True):
            return "【合并闸拦截】工人 #" + str(wid) + " 的代码未合入，主项目保持不变：\n- " + "\n- ".join(reasons)
        rc, out, err = self._git(self.project, ["merge", "--no-edit", branch])
        if rc != 0:
            self._git(self.project, ["merge", "--abort"])
            return f"合并 #{wid}（{branch}）有冲突，已自动取消，主目录未变。\n{(err or out)[-400:]}"
        tag = "（本人 /merge-force 确认后合并）" if force else ""
        return f"工人 #{wid} 的分支 {branch} 已通过合并闸并合入主项目目录{tag}。"

    def handle_gate_command(self, cmd: str) -> None:
        parts = cmd.split()
        if cmd == "/gate" or cmd == "/gate status":
            print("\n=== 本地合并闸规则（/merge 时强制检查） ===")
            print("总开关：" + str(self.cfg.get("merge_gate_enabled", True)))
            print("测试命令：" + (self.cfg.get("merge_test_command") or "(未设置，跳过测试门)"))
            print("最大增删行数：" + str(self.cfg.get("merge_max_lines", 500)) + "（0 为不限）")
            print("禁改路径黑名单：" + str(self.cfg.get("merge_deny_paths", [])))
            print("设置方法：/gate test <命令> | /gate max <行数> | /gate deny <路径或通配符> | /gate on | /gate off")
            return
        if len(parts) >= 2 and parts[1] in ("on", "off"):
            self.cfg["merge_gate_enabled"] = (parts[1] == "on")
        elif len(parts) >= 3 and parts[1] == "test":
            val = " ".join(parts[2:]).strip()
            self.cfg["merge_test_command"] = "" if val.lower() in ("off", "none", "空") else val
        elif len(parts) >= 3 and parts[1] == "max":
            try:
                self.cfg["merge_max_lines"] = max(0, int(parts[2]))
            except ValueError:
                print("行数应为非负整数。")
                return
        elif len(parts) >= 3 and parts[1] == "deny":
            deny = list(self.cfg.get("merge_deny_paths") or [])
            item = " ".join(parts[2:]).strip()
            if item and item not in deny:
                deny.append(item)
            self.cfg["merge_deny_paths"] = deny
        elif cmd == "/gate clear-deny":
            self.cfg["merge_deny_paths"] = [".git"]
        else:
            print("用法：/gate | /gate test npm test | /gate max 1000 | /gate deny secret.env | /gate clear-deny | /gate on|off")
            return
        write_json(CONFIG_PATH, self.cfg)
        self.handle_gate_command("/gate status")

    def diff_worker(self, wid: str) -> str:
        w = self.workers.get(wid)
        if not w:
            return f"工人 #{wid} 不存在。"
        cwd = Path(w.get("cwd") or str(self.project))
        if not w.get("branch"):
            return f"工人 #{wid} 未使用 git 分支，工作目录：{cwd}"
        _, status, _ = self._git(cwd, ["status", "--short"])
        _, stat, _ = self._git(cwd, ["diff", "--stat", "HEAD"])
        return f"分支 {w['branch']}（{cwd}）\n{status or '(干净)'}\n{stat or '(无已跟踪文件改动)'}"


    # ---------- 主会话逻辑 ----------

    def router_turn(self, notes: list[str], has_human: bool = True, uiids: list[str] | None = None) -> bool:
        self._last_turn_ok = False
        self._reload_policy_if_changed()
        srv = self.ensure_router_server()
        with self.cfg_lock:
            model = self.cfg["router_model"]

        def build_snap():
            snap = []
            for wid, w in self.workers.items():
                snap.append({
                    "编号": wid, "标题": w["title"], "工单状态": w.get("ticket_state", "open"),
                    "结束原因": w.get("ended_reason") or "", "当前状态": w.get("status"),
                    "分支": w.get("branch") or "",
                    "最近汇报摘要": (w.get("report") or "")[-1200:],
                    "可读取完整报告ID": (w.get("recent_report_ids") or [])[-3:],
                })
            return json.dumps(snap, ensure_ascii=False, indent=2)

        snap_json = build_snap()
        catalog_lines = ["近期工单对象: " + ", ".join(f"t-{wid}({w['title'][:12]})" for wid, w in list(self.workers.items())[-6:]) if self.workers else ""]
        decs = sorted([o for o in self.objects.values() if o.get("kind") == "decision"], key=lambda x: x.get("at", 0))[-4:]
        ins = sorted([o for o in self.objects.values() if o.get("kind") == "input"], key=lambda x: x.get("at", 0))[-4:]
        if decs:
            catalog_lines.append("近期决策对象（可追溯当时为什么派单）: " + ", ".join(f"{o['id']}({(o.get('summary') or '')[:30]})" for o in decs))
        if ins:
            catalog_lines.append("近期用户原始输入对象: " + ", ".join(f"{o['id']}({(o.get('summary') or '')[:30]})" for o in ins))
        obj_catalog = "\n".join(l for l in catalog_lines if l)
        if self.system_notes:
            notes = list(notes) + self.system_notes
            self.system_notes = []
        if self.cfg.get("memory_enabled", False):
            mb = self.memory.format_for_prompt()
            if mb:
                notes = list(notes) + [mb.rstrip()]
        sk_block = self.skill_manager.build_injection_block(getattr(self, "active_skills", []))
        if sk_block:
            body_items = [sk_block.rstrip()] + list(notes)
            body = "\n\n".join(body_items)
        else:
            body = "\n\n".join(notes)
        schema = read_json(SCHEMA_PATH, None) if self.schema_ok else None
        extra_hint = "" if self.schema_ok else JSON_HINT

        def call_once(prompt_text: str) -> tuple[str, str, str]:
            if self.router_thread_id:
                tid_use = srv.ensure_thread(self.router_thread_id, str(self.project), model, "read-only")
            else:
                tid_use = srv.ensure_thread(None, str(self.project), model, "read-only")
            st, tx = srv.run_turn(tid_use, prompt_text, model=model, cwd=str(self.project), output_schema=schema, timeout_s=int(self.cfg.get('eval_turn_timeout_s', 180)), effort=(self.cfg.get('router_effort') or None))
            self.router_thread_id = tid_use
            self.save_state()
            return tid_use, st, tx

        if self.router_thread_id:
            prompt = f"{extra_hint}\n以下是新消息/工人反馈，以及当前工单列表。请继续管理工人并在 reply 回复用户。\n\n当前工单：\n{snap_json}\n\n对象图入口（可用 read_requests 追溯）：\n{obj_catalog}\n\n新进展：\n{body}"
        else:
            prompt = f"{ROUTER_RULES}{extra_hint}\n当前主项目目录：{self.project}\n当前工单列表：\n{snap_json}\n\n新消息：\n{body}"

        tid, status, text = call_once(prompt)
        if status != "completed" and self.schema_ok and schema is not None:
            low = text.lower()
            if any(k in low for k in ("response_format", "json_schema", "schema", "400")):
                self.schema_ok = False
                schema = None
                print("\n[提示] 接口不支持 outputSchema，主会话已切换普通 JSON 模式。", flush=True)
                status, text = srv.run_turn(tid, prompt + JSON_HINT, model=model, cwd=str(self.project), timeout_s=int(self.cfg.get('eval_turn_timeout_s', 180)))

        # Chain of Recall：多跳对象引用图按需召回（最多自动 4 跳；相同请求不重复读；末尾确保给出正式答复）
        decision = parse_json_loose(text) if status == "completed" else None
        seen_reqs: set[str] = set()
        need_final_nudge = False
        for _hop in range(4):
            if not isinstance(decision, dict):
                break
            reqs = [str(r).strip() for r in (decision.get("read_requests") or []) if isinstance(r, str) and str(r).strip()][:5]
            if not reqs:
                break
            fresh = [r for r in reqs if r not in seen_reqs]
            seen_reqs.update(reqs)
            if not fresh:
                need_final_nudge = True
                break
            recall_text = self.recall_objects(fresh)
            fetch_prompt = (
                "以下是系统按你的 read_requests 从对象引用图中取回的内容（每段末尾附下一跳关联对象 ID，可继续用 read_requests 追踪）。"
                "请基于资料继续思考并输出决策 JSON；若资料已足够请直接给出面向用户的最终 reply 并将 read_requests 设为空数组 []：\n\n"
                + recall_text
            )
            print("\n[链式召回] 第 " + str(_hop + 1) + " 跳：按 " + ", ".join(fresh[:3]) + " 取回 " + str(len(fresh)) + " 个关联节点。", flush=True)
            st_f, text_f = srv.run_turn(tid, fetch_prompt, model=model, cwd=str(self.project), output_schema=schema, timeout_s=int(self.cfg.get('eval_turn_timeout_s', 180)))
            if st_f != "completed":
                status = st_f
                break
            status = st_f
            decision = parse_json_loose(text_f)
        else:
            if isinstance(decision, dict) and (decision.get("read_requests") or []):
                need_final_nudge = True

        if need_final_nudge and status == "completed":
            nudge_p = "对象检索跳数已结束或资料已取齐。请立即基于现有信息输出面向用户的最终结论与派单决策（reply 必须写实际结论给用户，read_requests 填空数组 []）："
            st_n, text_n = srv.run_turn(tid, nudge_p, model=model, cwd=str(self.project), output_schema=schema, timeout_s=int(self.cfg.get('eval_turn_timeout_s', 180)))
            if st_n == "completed":
                status = st_n
                decision = parse_json_loose(text_n)

        if status != "completed" or not isinstance(decision, dict) or "reply" not in decision:
            if status == "completed":
                print(f"\n[Astra 返回无法解析的内容]\n{text[-600:]}", flush=True)
            else:
                # 重试期诊断只写终端日志（对齐官方 retry diagnostics 不直接外发给用户）；若达最大次数转 unavailable 由协调器统一发一次告警
                print(f"\n[主会话本轮未完成，待重试判定 status={status}] {text[:200]}", flush=True)
            self._last_turn_ok = False
            return False

        if self.cfg.get("memory_enabled", False):
            added_mem = self.memory.add_facts(decision.get("memory"), source_ticket="Astra 验收汇报")
            if added_mem:
                print("\n[记忆沉淀] 已记住 " + str(len(added_mem)) + " 条项目经验。", flush=True)

        gate_enabled = bool(self.policy.get("gate_enabled", False))
        gate_feedback: list[str] = []
        for task in decision.get("tasks") or []:
            instruction = str(task.get("instruction") or "").strip()
            if not instruction:
                continue
            wid = str(task.get("worker_id") or "").strip()
            if task.get("action") == "continue" and wid in self.workers:
                w = self.workers[wid]
                ok_m, why_m = pg.revalidate_mandate(w.get("mandate"), self.policy)
                if not ok_m:
                    msg = "[Mandate 暂停] 工单 #" + wid + " 的授权未通过重验：" + why_m + "。需本人 /authorize " + wid
                    self.ensure_outbox().enqueue(purpose="attention", body=msg, ticket_id=wid, conv_id="main",
                                                 dedupe_key="mandate-pause-" + wid + "-v" + str(self.policy.get("version")))
                    self.system_notes.append(msg)
                else:
                    self.dispatch_existing(wid, instruction, human=False)
            else:
                title = str(task.get("title") or instruction[:20]).strip()
                strength = ("explicit" if has_human else "inferred") if gate_enabled else "explicit"
                scope_text = str(task.get("scope") or title).strip()
                g = pg.evaluate_gate(self.policy, title, instruction, strength)
                if (g["outcome"] == "accept" and g["strength"] == "inferred" and gate_enabled
                        and self.policy.get("assess_enabled", False)):
                    a_out, a_why = self.assess_inferred_llm(title, instruction, scope_text, notes)
                    pg.append_audit({"kind": "assess_llm", "title": title, "outcome": a_out, "reason": a_why})
                    if a_out != "accept":
                        g = dict(g, outcome="ignore", reason="慢路径语义评估拦截：" + a_why)
                    else:
                        g = dict(g, reason=g["reason"] + " | 慢路径语义评估通过：" + a_why)
                pg.append_audit({
                    "kind": "gate", "strength": g["strength"], "title": title,
                    "outcome": g["outcome"], "rules": g["matched_rules"],
                    "policy_version": g["policy_version"], "reason": g["reason"],
                })
                if g["outcome"] == "ignore":
                    msg = "[门禁拦截] 未建工单「" + title + "」（" + g["strength"] + "）：" + g["reason"]
                    print("\n" + msg, flush=True)
                    gate_feedback.append(msg)
                elif g["outcome"] == "shadow":
                    self.shadow_items.append({"title": title, "instruction": instruction, "scope": scope_text, "matched_rules": g["matched_rules"], "at": time.time()})
                    self.shadow_items = self.shadow_items[-100:]
                    msg = "[观察模式·影子记录] 「" + title + "」命中规则 " + str(g["matched_rules"]) + "，已记为 would accept，未实际派工"
                    print("\n" + msg, flush=True)
                    gate_feedback.append(msg)
                else:
                    dup_wid = self.find_duplicate_ticket(title, instruction)
                    if dup_wid:
                        msg = "防重复派活系统拦截：已有相似未结束工单 #" + dup_wid + "，你的新建任务「" + title + "」未执行。若属同一任务补充请用 continue 发给 #" + dup_wid + "，若只是重复请忽略。"
                        print("\n[防重复派活] 已有相似工单 #" + dup_wid + "，未重复新建「" + title + "」", flush=True)
                        pg.append_audit({"kind": "dup_task_block", "title": title, "existing_ticket": dup_wid})
                        gate_feedback.append(msg)
                        continue
                    mandate = pg.make_mandate(g, self.policy, scope_text, title, instruction[:120])
                    pg.append_audit({"kind": "mandate_issue", "mandate_id": mandate["mandate_id"], "strength": mandate["strength"], "scope": mandate["scope"], "title": title})
                    self.dispatch_new(title, instruction, human=(mandate["strength"] == "explicit"), mandate=mandate, allow_dup=True)
        if gate_feedback:
            self.system_notes.extend(gate_feedback)
            self.save_state()
        reply = str(decision.get("reply") or "").strip()
        if reply:
            has_worker_report = any(n.startswith("工人 #") and "反馈" in n for n in notes)
            no_new_tasks = len([x for x in (decision.get("tasks") or []) if str(x.get("instruction") or "").strip()]) == 0
            purpose = "result" if (has_worker_report and no_new_tasks) else "answer"
            self.ensure_outbox().enqueue(purpose=purpose, body=reply, ticket_id="router", conv_id="main")
        # 登记本轮决策对象为 d-xxxx，并与输入对象/工单对象/汇报对象双向关联（闭环因果链）
        used_rids = re.findall(r"r-[a-f0-9]{8}", body)
        dec_links = [f"in-{u}" for u in (uiids or [])] + list(dict.fromkeys(used_rids[:8]))
        for tk in (decision.get("tasks") or []):
            tw = str(tk.get("worker_id") or "").strip()
            if tk.get("action") == "continue" and tw in self.workers:
                dec_links.append(f"t-{tw}")
                self.workers[tw]["last_decision_id"] = None  # 下方统一赋新 did
        did = "d-" + uuid.uuid4().hex[:8]
        tasks_brief = [{"action": tk.get("action"), "worker_id": tk.get("worker_id"), "title": tk.get("title"), "instruction": str(tk.get("instruction") or "")[:300]} for tk in (decision.get("tasks") or [])]
        self.record_object(did, "decision", reply[:80] or "主会话派单决策",
                           f"Astra 本轮回复：{reply}\n派单详情：{json.dumps(tasks_brief, ensure_ascii=False)}",
                           links=list(dict.fromkeys(dec_links)))
        # 更新本轮涉及的工单 last_decision_id 并补双向边
        for tk in (decision.get("tasks") or []):
            tw = str(tk.get("worker_id") or "").strip()
            if tk.get("action") == "continue" and tw in self.workers:
                self.workers[tw]["last_decision_id"] = did
        self.save_state()
        self._last_turn_ok = True
        self.pump_queue()
        return True

    def find_duplicate_ticket(self, title: str, instruction: str) -> str | None:
        """防 Astra 重复派活：在未结束（open）工单中查找高度相似的任务，返回其编号。"""
        threshold = float(self.cfg.get("dedup_task_sim", 0.82))
        for wid, w in self.workers.items():
            if w.get("ticket_state", "open") == "ended":
                continue
            existing_instr = w.get("orig_instruction") or w.get("title") or ""
            si = task_sim(instruction, existing_instr)
            st = task_sim(title, w.get("title", ""))
            if si >= threshold or (st >= 0.8 and si >= 0.6):
                return wid
        return None

    def dispatch_new(self, title: str, instruction: str, human: bool, delivery_id: str | None = None,
                     mandate: dict | None = None, allow_dup: bool = False) -> str | None:
        delivery_id = delivery_id or self.new_delivery_id()
        if self._is_already_delivered(delivery_id):
            print(f"\n[消息去重] 投递编号 {delivery_id[-8:]} 已投递过，跳过重复开单。", flush=True)
            return None
        if not allow_dup:
            dup_wid = self.find_duplicate_ticket(title, instruction)
            if dup_wid:
                print(f"\n[防重复派活] 已有相似未结束工单 #{dup_wid}，未重复新建「{title}」。", flush=True)
                pg.append_audit({"kind": "dup_task_block", "title": title, "existing_ticket": dup_wid})
                self.system_notes.append(
                    "防重复派活系统拦截：已存在相似未结束工单 #" + dup_wid + "，你的新建任务「" + title + "」未执行。若是同一任务的补充请用 continue 发给 #" + dup_wid + "，若只是重复汇报请直接忽略并继续向用户汇报。"
                )
                pg.append_audit({"kind": "delivery_skipped_dup", "delivery_id": delivery_id})
                return dup_wid

        nums = [int(k) for k in self.workers.keys() if str(k).isdigit()]
        wid = str(max(nums) + 1 if nums else 1)
        self.workers[wid] = {
            "title": title, "status": "queued", "thread_id": None,
            "cwd": "", "branch": "", "report": "", "orig_instruction": instruction,
            "inbox": [{"text": instruction, "human": human, "delivery_id": delivery_id}],
            "queued_at": time.time(), "run_seq": 0, "run_human": False,
            "mandate": mandate or pg.legacy_mandate(title),
            "ticket_state": "open", "ended_reason": None, "assignments": [], "active_assignment_id": None,
            "recent_report_ids": [],
        }
        self._record_delivery(delivery_id, wid, "queued", instruction)
        print(f"\n[新建工单 #{wid}] {title}" + ("（已排队）" if self.paused else ""), flush=True)
        # 写入链式召回工单对象：链接最近相关用户输入及同源兄弟工单
        recent_in_ids = ["in-" + u for u, rec in sorted(self.user_inputs.items(), key=lambda kv: kv[1].get("at", 0))[-3:] if rec.get("status") != "done"]
        if not recent_in_ids:
            recent_in_ids = ["in-" + u for u in list(self.user_inputs.keys())[-2:]]
        t_links = list(recent_in_ids)
        for rid_in in recent_in_ids:
            for peer in self.objects.get(rid_in, {}).get("links", []):
                if peer.startswith("t-") and peer not in t_links:
                    t_links.append(peer)
        self.record_object(f"t-{wid}", "ticket", title,
                           f"工单编号 #{wid}：{title}\n授权范围：{(self.workers[wid]['mandate'] or {}).get('scope', title)}\n原始指令：{instruction}",
                           links=t_links)
        self.pump_queue()
        return wid

    def dispatch_existing(self, wid: str, instruction: str, human: bool, delivery_id: str | None = None) -> None:
        """Astra 派给已有工人的指令：正在跑一律 turn/steer；空闲（或 steer 撞车）则开新一轮 turn/start（由槽位控制并发）。"""
        delivery_id = delivery_id or self.new_delivery_id()
        if self._is_already_delivered(delivery_id):
            print(f"\n[消息去重] 投递编号 {delivery_id[-8:]} 已投递过，跳过重复发送。", flush=True)
            return
        w = self.workers[wid]
        if self._in_pending_inbox(w, delivery_id):
            print(f"\n[消息去重] 投递编号 {delivery_id[-8:]} 已在待发缓冲中，跳过重复入队。", flush=True)
            return

        if w["status"] == "running":
            with self.run_lock:
                run = self.active_runs.get(wid)
            if run and run.get("turn_id") and run.get("tid") and run["srv"].is_alive():
                try:
                    run["srv"].steer(run["tid"], run["turn_id"], instruction)
                    if w.get("review_status") == "pending":
                        w["review_status"] = "rework"
                    self._record_delivery(delivery_id, wid, "steered", instruction)
                    print(f"\n[Steer 成功 → 工人 #{wid}] 已实时插入当前轮：{instruction[:70]}", flush=True)
                    return
                except Exception as exc:
                    # turn 恰好在这一刻结束：不排提示词队列，直接走下面开新一轮 turn/start 续发
                    print(f"\n[Steer 恰逢本轮结束（{str(exc)[:50]}），改为立即续发新一轮]", flush=True)
            # 状态显示在跑但本地轮次句柄不在（异常恢复场景）：标记回空闲走新一轮
            w["status"] = "idle"

        # 空闲或并发槽位满时：合并为同一个任务包等待槽位（不是多提示词 queue，只攒成一个任务说明）
        w["inbox"].append({"text": instruction, "human": human, "delivery_id": delivery_id})
        if w["status"] != "running":
            w["status"] = "queued"
            w["queued_at"] = time.time()
        self._record_delivery(delivery_id, wid, "queued", instruction)
        self.pump_queue()

    def pump_queue(self) -> None:
        if self.paused or self.stop_event.is_set():
            return
        normal_cap = max(1, self.max_workers - 1)
        while not self.stop_event.is_set():
            running = [w for w in self.workers.values() if w.get("status") == "running"]
            running_total = len(running)
            running_normal = sum(1 for w in running if not w.get("run_human"))
            candidates = [(wid, w) for wid, w in self.workers.items()
                          if w.get("status") != "running" and w.get("inbox")]
            if not candidates:
                return
            candidates.sort(key=lambda kv: (0 if kv[1]["inbox"][0].get("human") else 1, kv[1].get("queued_at", 0)))
            picked = None
            for wid, w in candidates:
                is_human = bool(w["inbox"][0].get("human"))
                if is_human and running_total < self.max_workers:
                    picked = (wid, True)
                    break
                if not is_human and running_total < self.max_workers and running_normal < normal_cap:
                    picked = (wid, False)
                    break
            if not picked:
                return
            wid, is_human = picked
            w = self.workers[wid]
            batch_items = list(w["inbox"])
            prompt_text = "\n\n".join(f"（指令）{x['text']}" for x in batch_items)
            dids = [x.get("delivery_id") for x in batch_items if x.get("delivery_id")]
            w["inbox"] = []
            w["status"] = "running"
            w["run_human"] = is_human
            w["run_seq"] = int(w.get("run_seq", 0)) + 1
            seq = w["run_seq"]
            # Assignment：一次具体执行绑定；Ticket 业务状态保持 open
            asg = {
                "assignment_id": f"{wid}-a{seq}", "seq": seq, "status": "running",
                "thread_id": w.get("thread_id"), "cwd": w.get("cwd", ""), "branch": w.get("branch", ""),
                "started_at": time.time(), "ended_at": None, "ended_reason": None,
                "prompt_summary": prompt_text[:180],
            }
            w.setdefault("assignments", []).append(asg)
            w["active_assignment_id"] = asg["assignment_id"]
            w["ticket_state"] = "open"
            self.save_state()
            self.executor.submit(self.worker_turn, wid, prompt_text, seq, dids)

    def _make_worker_bg_handler(self, wid: str, cwd_box: dict, unattended: bool):
        base_handler = make_server_request_handler(unattended)
        bg_enabled = bool(self.cfg.get("bg_async_enabled", True))
        strict_guide = bool(self.cfg.get("bg_strict_approval_guide", False))

        def handler(method: str, params: dict):
            if method == "item/tool/call":
                tool = str(params.get("tool") or "")
                args = params.get("arguments")
                if isinstance(args, str):
                    args = parse_json_loose(args) or {}
                if not isinstance(args, dict):
                    args = {}
                if not bg_enabled:
                    return to_tool_response({"error": "后台异步工具未启用"}, ok=False)
                if tool == "bg_run":
                    cmd = str(args.get("command") or "")
                    mw = args.get("max_wait_seconds")
                    mw_f = float(mw) if isinstance(mw, (int, float)) and mw > 0 else float(self.cfg.get("bg_async_wait_s", 5.0))
                    res = self.bg_jobs.execute(cmd, cwd=cwd_box["path"], worker_id=wid, max_wait_s=mw_f)
                    return to_tool_response(res, ok=(res.get("status") != "error"))
                if tool == "bg_manage":
                    res = self.bg_jobs.manage(wid, str(args.get("action") or "list"), str(args.get("job_id") or ""))
                    return to_tool_response(res, ok=(res.get("status") != "error"))
                return to_tool_response({"error": f"未知动态工具 {tool}"}, ok=False)

            if method in ("item/commandExecution/requestApproval", "execCommandApproval") and bg_enabled and strict_guide:
                raw_cmd = params.get("command") or params.get("cmd") or ""
                cmd_s = " ".join(str(x) for x in raw_cmd) if isinstance(raw_cmd, list) else str(raw_cmd)
                if re.search(r"(npm|pnpm|yarn)\s+(install|i|ci|run\s+(build|dev|test))|pytest|vitest|playwright\s+test|cargo\s+build|vite\s+build", cmd_s, re.I):
                    pg.append_audit({"kind": "bg_strict_guide_decline", "worker_id": wid, "command": cmd_s[:160]})
                    return {"decision": "decline"} if method == "item/commandExecution/requestApproval" else {"decision": "denied"}
            return base_handler(method, params)
        return handler

    def worker_turn(self, wid: str, prompt_text: str, seq: int, dids: list[str]) -> None:
        """工人独立进程容器执行；Mandate 作为授权约束注入（文字 scope），与 OS 沙箱解耦。"""
        w = self.workers[wid]
        srv = None
        turn_status = "exception"
        try:
            cwd_str = w.get("cwd") or ""
            branch = w.get("branch") or ""
            if not cwd_str or not Path(cwd_str).is_dir():
                cwd_str, branch = self.prepare_workspace(wid, w["title"])
            w["cwd"] = cwd_str
            w["branch"] = branch
            worker_cwd = Path(cwd_str)
            with self.cfg_lock:
                model = self.cfg["worker_model"]

            unattended = bool(self.cfg.get("unattended", True))
            bg_on = bool(self.cfg.get("bg_async_enabled", True))
            cwd_box = {"path": str(worker_cwd)}
            srv = AppServerClient(self.codex, on_server_request=self._make_worker_bg_handler(wid, cwd_box, unattended))
            if bg_on:
                srv.dynamic_tools = BG_TOOL_SPECS
            my_run = {"srv": srv, "seq": seq, "tid": None, "turn_id": None, "started_at": time.time(), "stall_stage": 0, "stall_warned_at": 0.0}
            with self.run_lock:
                self.active_runs[wid] = my_run

            real_tid = srv.ensure_thread(w["thread_id"], str(worker_cwd), model, "workspace-write") if w["thread_id"] else None
            if not real_tid:
                real_tid = srv.ensure_thread(None, str(worker_cwd), model, "workspace-write")
            my_run["tid"] = real_tid

            recovery = ""
            if w.get("needs_recovery"):
                recovery = (
                    "[系统恢复提示] 上一轮执行因调度器意外退出而中断。请先检查当前目录文件和 git status / git diff，"
                    "确认已生效的修改，不要重复执行副作用操作，再继续剩余任务。\n\n"
                )
                w["needs_recovery"] = False

            mandate_block = pg.mandate_instructions(w.get("mandate"))
            if self.cfg.get("memory_enabled", False):
                mb_w = self.memory.format_for_prompt()
                if mb_w:
                    mandate_block = mb_w + mandate_block
            if bg_on:
                mandate_block = ("【终端命令执行规则】本环境为你提供了 bg_run 与 bg_manage 工具用于执行所有 shell/终端命令。"
                                 "请一律优先用 bg_run 替代内置 bash：5 秒内完成的命令同步返回；超过 5 秒自动转后台返回 job_id，"
                                 "后台完成时系统会自动给你发完成事件消息，你可先继续干其他活。\n\n") + mandate_block
            if not w["thread_id"]:
                full_prompt = (
                    recovery + mandate_block + "\n\n"
                    f"你是负责此工单的工人会话，工作目录 {worker_cwd}。\n"
                    f"任务要求：\n{prompt_text}\n\n"
                    "完成后简洁汇报：改动文件列表、做了什么、测试是否通过、是否超出 Mandate 范围或需要用户拍板的事项。"
                )
            else:
                full_prompt = recovery + mandate_block + "\n\n" + prompt_text + "\n\n完成后汇报：改动文件列表、测试结果、是否超范围或需确认事项。"

            def on_turn_id(turn_id):
                my_run["turn_id"] = turn_id
                for did in dids:
                    self._record_delivery(did, wid, "turn_started", prompt_text)
                self.save_state()

            # 沙箱与 Mandate 解耦（官方默认 danger-full-access）
            mode = self.cfg.get("worker_sandbox", "danger_full_access")
            if mode == "danger_full_access":
                sp = {"type": "dangerFullAccess"}
            else:
                sp = {
                    "type": "workspaceWrite",
                    "networkAccess": "enabled",
                    "writableRoots": [str(worker_cwd)],
                    "excludeTmpdirEnvVar": False,
                    "excludeSlashTmp": False,
                }
            status, text = srv.run_turn(real_tid, full_prompt, model=model, cwd=str(worker_cwd),
                                       timeout_s=self.timeout, on_turn_id=on_turn_id,
                                       sandbox_policy=sp, approval_policy=("untrusted" if (bg_on and self.cfg.get("bg_strict_approval_guide")) else "never"), effort=(self.cfg.get("worker_effort") or None))
            turn_status = status
            for did in dids:
                self._record_delivery(did, wid, "completed", prompt_text)
            w["thread_id"] = real_tid
            report = text if status == "completed" else f"[本轮未正常完成 status={status}] {text}"
            # API 层失败（连接断开/非打断类失败且非超时）计入熔断；被看门狗主动 interrupt 的不算 API 故障
            if status == "completed" or status == "interrupted":
                self._note_api_result(True)
            else:
                self._note_api_result(False, report)
        except Exception as exc:
            report = f"[执行异常] {exc}"
            self._note_api_result(False, report)
        finally:
            exempt_pids: set[int] = set()
            auto_ports: set[int] = set()
            if self.cfg.get("auto_keep_report_ports", True) and report and not report.startswith("[执行异常]"):
                auto_ports = extract_local_ports(report)
            ports_to_keep = set(self.keep_ports) | auto_ports
            for port in ports_to_keep:
                lpid = find_listening_pid(port)
                if lpid:
                    exempt_pids.add(lpid)
                    if port in auto_ports and port not in self.keep_ports:
                        self.keep_ports.add(port)
            if auto_ports:
                with self.state_lock:
                    self.save_state()
            if srv is not None:
                srv.close_except(exempt_pids)
            for kp in sorted(exempt_pids):
                for p_try in ports_to_keep:
                    if find_listening_pid(p_try) == kp:
                        tag = "自动识别保留" if p_try in auto_ports else "保留名单"
                        print(f"\n[已保留网页服务] http://localhost:{p_try} 仍在运行（{tag}，/unkeep {p_try} 可关闭）", flush=True)
            with self.run_lock:
                if self.active_runs.get(wid) and self.active_runs[wid]["seq"] == seq:
                    self.active_runs.pop(wid, None)
        self.events.put(("done", wid, seq, w.get("thread_id"), w.get("branch", ""), w.get("cwd", ""), report, turn_status))


    # ---------- 协调线程 ----------

    def coordinator_loop(self) -> None:
        # 启动恢复：所有仍处于 queued/running 的用户提示词按原时间顺序重建进队列
        pending_uis = [
            (u_id, rec) for u_id, rec in self.user_inputs.items()
            if rec.get("status") in ("queued", "running", "pending")
        ]
        pending_uis.sort(key=lambda kv: kv[1].get("at", 0))
        for u_id, rec in pending_uis:
            if rec["status"] == "running":
                rec["recovered"] = True
            rec["status"] = "queued"
            if u_id not in self.user_queue:
                self.user_queue.append(u_id)
        if self.user_queue:
            self.save_state()
            print(f"\n[队列恢复] 从数据库恢复了 {len(self.user_queue)} 条排队提示词，将按顺序交给 Astra 处理。", flush=True)

        while not self.stop_event.is_set():
            try:
                first = self.events.get(timeout=0.2)
            except queue.Empty:
                try:
                    self.pump_queue()
                    self.maybe_start_router()
                    self.watchdog_tick()
                except Exception as exc:
                    print(f"\n[调度循环异常已忽略] {exc}", flush=True)
                continue
            batch = [first]
            last_arrival = time.time()
            cap = last_arrival + 0.15
            while time.time() < cap:
                wait_s = min(0.08 - (time.time() - last_arrival), cap - time.time())
                if wait_s <= 0:
                    break
                try:
                    batch.append(self.events.get(timeout=wait_s))
                    last_arrival = time.time()
                except queue.Empty:
                    break

            for item in batch:
                try:
                    kind = item[0]
                    if kind == "quit":
                        self.stop_event.set()
                    elif kind == "call":
                        item[1]()
                    elif kind == "user":
                        u_id = item[1]
                        rec = self.user_inputs.get(u_id)
                        if rec:
                            if rec.get("mode") == "steer":
                                # 插队优先于普通排队，但仍严格排在正在跑的这轮之后（或已被实时 steer 的不重复）
                                self.user_queue.insert(0, u_id)
                            else:
                                self.user_queue.append(u_id)
                            self.save_state()
                    elif kind == "bg_done":
                        _, wid, job_id, exit_code, tail_out = item
                        w = self.workers.get(wid)
                        if not w:
                            continue
                        bg_note = (
                            f"【后台任务完成事件】你之前通过 bg_run 启动的后台任务 {job_id} 已结束（退出码 {exit_code}）。\n"
                            f"命令输出尾部：\n{tail_out}\n请查看结果继续推进任务，完成后汇报。"
                        )
                        w.setdefault("inbox", []).append({"text": bg_note, "human": False, "delivery_id": self.new_delivery_id()})
                        if w.get("status") != "running":
                            w["status"] = "queued"
                            w["queued_at"] = time.time()
                        self.save_state()
                        self.pump_queue()
                    elif kind == "router_done":
                        ok, r_notes, r_human, r_uiids, err_txt = item[1]
                        self.router_busy = False
                        max_att = int(self.cfg.get("eval_max_attempts", 3))
                        delay_s = float(self.cfg.get("eval_retry_delay_s", 15))
                        if self._router_stop_requested:
                            # 用户手动 /stop 打断导致的结束：不自动重试，标记 cancelled
                            self._router_stop_requested = False
                            for u_id in r_uiids:
                                if u_id in self.user_inputs and self.user_inputs[u_id].get("status") == "running":
                                    self.user_inputs[u_id]["status"] = "cancelled"
                            self.save_state()
                            continue
                        if ok:
                            for u_id in r_uiids:
                                if u_id in self.user_inputs and self.user_inputs[u_id].get("status") == "running":
                                    self.user_inputs[u_id]["status"] = "done"
                            self._anon_batch_fails = 0
                            self.save_state()
                            self._note_api_result(True)
                        else:
                            still_retry_uids = []
                            exhausted_uids = []
                            for u_id in r_uiids:
                                u_rec = self.user_inputs.get(u_id)
                                if not u_rec or u_rec.get("status") != "running":
                                    continue
                                u_rec["attempts"] = int(u_rec.get("attempts", 0)) + 1
                                if u_rec["attempts"] >= max_att:
                                    u_rec["status"] = "unavailable"
                                    u_rec["unavailable_reason"] = f"连续 {u_rec['attempts']} 次超时/失败（最后：{str(err_txt or '')[:120]}）"
                                    exhausted_uids.append(u_id)
                                    pg.append_audit({"kind": "eval_unavailable", "input_id": u_id, "attempts": u_rec["attempts"], "text": u_rec["text"][:120]})
                                    self.ensure_outbox().enqueue(
                                        purpose="attention", ticket_id="router", conv_id="main",
                                        dedupe_key=f"eval-unavail-{u_id}",
                                        body=f"【提示】你排队的这条消息连续尝试 {u_rec['attempts']} 次仍未处理成功（可能 API 异常或超时），已暂时跳过不再自动重试。内容：{u_rec['text'][:120]}。你可以稍后重新发一次。",
                                    )
                                else:
                                    u_rec["status"] = "queued"
                                    still_retry_uids.append(u_id)
                            if exhausted_uids:
                                self.save_state()
                            # 无 uiid 的内部汇报批次失败超过上限也停止自动重试
                            if not r_uiids and not still_retry_uids:
                                self._anon_batch_fails = int(getattr(self, "_anon_batch_fails", 0)) + 1
                                if self._anon_batch_fails < max_att:
                                    self.pending_router_notes = r_notes + self.pending_router_notes
                                    self.router_retry_after = time.time() + delay_s
                                else:
                                    self._anon_batch_fails = 0
                            if still_retry_uids:
                                # 把需要重试的插回 user_queue 最前面，15 秒后继续
                                self.user_queue = still_retry_uids + self.user_queue
                                self.router_retry_after = time.time() + delay_s
                                self._note_api_result(False, err_txt or "router failed")
                                print(f"\n[本轮未完成，{delay_s:g} 秒后自动重试队首消息] {str(err_txt or '')[:100]}", flush=True)
                            else:
                                self._note_api_result(False, err_txt or "router failed")
                            self.save_state()
                        self.maybe_start_router()
                except Exception as exc:
                    print(f"\n[事件处理异常已隔离] {exc}", flush=True)
            try:
                self.save_state()
                self.pump_queue()
                self.maybe_start_router()
                self.watchdog_tick()
            except Exception as exc:
                print(f"\n[调度异常已隔离] {exc}", flush=True)
        self.shutdown()

    def maybe_start_router(self) -> None:
        if self.router_busy or self.stop_event.is_set() or time.time() < self.router_retry_after:
            return
        u_queue = getattr(self, "user_queue", None)
        if u_queue is None:
            self.user_queue = []
            u_queue = self.user_queue
        if self.paused and not (u_queue or self.pending_router_notes):
            return
        if self.paused and u_queue:
            # 有排队的用户新指令时自动解除暂停
            self.paused = False
            self._manual_pause = False
            self.api_fail_streak = 0
            self.router_retry_after = 0.0
        if self.paused:
            return

        if u_queue:
            # 严格 queue 语义：一次只送队首那一条用户消息给 Astra，处理完再送下一条
            u_id = u_queue.pop(0)
            u_rec = self.user_inputs.get(u_id)
            if not u_rec or u_rec.get("status") not in ("queued", "running"):
                # 已取消或完成的跳过，尝试下一条
                self.save_state()
                self.maybe_start_router()
                return
            u_rec["status"] = "running"
            prefix = "[恢复补发：上次中断未处理完的需求，请先核对历史避免重复已完成步骤] 用户说：" if u_rec.pop("recovered", False) else "用户说："
            notes = [prefix + u_rec["text"]]
            has_human = True
            uiids = [u_id]
        elif self.pending_router_notes:
            # 用户队列为空时处理内部事件（工人汇报等）攒批
            notes = list(self.pending_router_notes)
            has_human = self.pending_router_human
            uiids = []
            self.pending_router_notes = []
            self.pending_router_human = False
        else:
            return

        self.save_state()
        self.router_busy = True
        self.router_started_at = time.time()

        def job():
            try:
                ok = self.router_turn(notes, has_human, uiids)
                return (ok, notes, has_human, uiids, None)
            except Exception as exc:
                return (False, notes, has_human, uiids, str(exc))

        def done_cb(fut):
            try:
                self.events.put(("router_done", fut.result()))
            except Exception as exc:
                self.events.put(("router_done", (False, notes, has_human, uiids, str(exc))))

        self.router_exec.submit(job).add_done_callback(done_cb)

    def _note_api_result(self, ok: bool, err_text: str = "") -> None:
        with self.run_lock:
            if ok:
                self.api_fail_streak = 0
            else:
                self.api_fail_streak += 1

    def resume_processing(self) -> None:
        self._manual_pause = False
        self.paused = False
        with self.run_lock:
            self.api_fail_streak = 0
        # 本人执行 /resume 视为人工确认重试：把标记为 unavailable 的提示词重新置为 pending（清零尝试次数）
        revived = []
        for u_id, u_rec in sorted(self.user_inputs.items(), key=lambda kv: kv[1].get("at", 0)):
            if u_rec.get("status") == "unavailable":
                u_rec["status"] = "pending"
                u_rec["attempts"] = 0
                u_rec["unavailable_reason"] = ""
                self.pending_router_notes.append("用户说：" + u_rec["text"])
                self.pending_router_uiids.append(u_id)
                revived.append(u_id)
        if revived:
            self.pending_router_human = True
            print(f"[人工重试] 已将 {len(revived)} 条 unavailable 指令重新放回处理队列。", flush=True)
        self.router_retry_after = 0.0
        pending = list(self.paused_notes)
        self.paused_notes = []
        self.router_retry_after = 0.0
        for entry in pending:
            if isinstance(entry, tuple):
                txt, u_id = entry
                if u_id:
                    self.pending_router_uiids.append(u_id)
                self.pending_router_notes.append(txt if txt.startswith("用户说：") else txt)
                if txt.startswith("用户说："):
                    self.pending_router_human = True
            else:
                self.pending_router_notes.append(str(entry))
        self.save_state()
        print("\n[已恢复运行] 暂停已解除（手动暂停或熔断暂停），继续派发任务并处理暂存消息。", flush=True)
        self.maybe_start_router()

    def watchdog_tick(self, force: bool = False) -> None:
        if not self.cfg.get("watchdog_enabled", True):
            return
        now = time.time()
        if not force and (now - self.last_wd_time < float(self.cfg.get("watchdog_interval_s", 5))):
            return
        self.last_wd_time = now

        stall_timeout = float(self.cfg.get("stall_timeout_s", 480))
        kill_grace = float(self.cfg.get("stall_kill_grace_s", 180))
        router_timeout = float(self.cfg.get("router_stall_timeout_s", 600))
        api_threshold = int(self.cfg.get("api_fail_threshold", 5))

        # 1. 统计工人轮次成败用于熔断（在 done 回报里累计）：见下方 worker_turn 回调计数
        # 2. API 连续失败熔断：只暂停派发与主会话，不杀正在跑的工人
        with self.run_lock:
            fails = self.api_fail_streak
        if fails >= api_threshold and not self.paused:
            self.paused = True
            self.ensure_outbox().enqueue(
                purpose="attention",
                body=f"【看门狗熔断】模型/接口连续失败 {fails} 次（疑似欠费、限流或中转故障），已暂停派发新任务防止空耗。你回来后输入 /resume 恢复运行。",
                ticket_id="router", conv_id="main", dedupe_key=f"cb-pause-{int(now)}",
            )
            print(f"\n[看门狗熔断] 连续失败 {fails} 次，已暂停自动派发。输入 /resume 恢复。", flush=True)

        # 3. 工人停滞心跳巡检：先 steer 提醒 -> 宽限期无起色则原生 turn/interrupt，交回主会话决策
        with self.run_lock:
            runs_snapshot = list(self.active_runs.items())
        for wid, r in runs_snapshot:
            w = self.workers.get(wid)
            if not w or w.get("status") != "running":
                continue
            srv = r["srv"]
            if not srv.is_alive() or not r.get("tid") or not r.get("turn_id"):
                continue
            last_act = srv.last_activity_of(r["tid"]) or r.get("started_at", now)
            idle_for = now - last_act
            stage = r.get("stall_stage", 0)
            if stage == 0 and idle_for > stall_timeout:
                r["stall_stage"] = 1
                r["stall_warned_at"] = now
                try:
                    srv.steer(r["tid"], r["turn_id"],
                              "【看门狗提醒】你已较长时间没有可见进展。请立即简述卡在哪一步，换一种方法继续，或如实汇报困难，不要原地重复。")
                except Exception:
                    pass
                self.ensure_outbox().enqueue(
                    purpose="attention", ticket_id=wid, conv_id="main", dedupe_key=f"wd-stall-{wid}-s{r['seq']}",
                    body=f"【看门狗】工人 #{wid}（{w['title']}）约 {int(idle_for // 60)} 分钟无新进展，已发 steer 提醒它换方法/汇报现状。",
                )
            elif stage == 1 and (now - r.get("stall_warned_at", now)) > kill_grace:
                # 如果提醒后工人有过新活动，重置警告
                act_after = srv.last_activity_of(r["tid"]) or 0
                if act_after > r["stall_warned_at"]:
                    r["stall_stage"] = 0
                    print(f"\n[看门狗] 工人 #{wid} 已恢复活跃，解除停滞警告。", flush=True)
                else:
                    r["stall_stage"] = 2
                    srv.interrupt(r["tid"], r["turn_id"])
                    self.ensure_outbox().enqueue(
                        purpose="attention", ticket_id=wid, conv_id="main", dedupe_key=f"wd-int-{wid}-s{r['seq']}",
                        body=f"【看门狗介入】工人 #{wid}（{w['title']}）提醒后仍无进展，已原生打断当前轮（保留会话记忆）并交回 Astra 决定下一步。",
                    )

        # 4. 主会话卡死巡检（协调线程不阻塞，能实时管到 Astra）
        if self.router_busy and self.router_server is not None:
            rsrv = self.router_server
            if not rsrv.is_alive():
                # 主会话连接死了：关闭旧客户端释放 run_turn 阻塞，下一轮 ensure_router_server 自动重连恢复
                rsrv.close()
                self.ensure_outbox().enqueue(
                    purpose="attention", ticket_id="router", conv_id="main", dedupe_key=f"r-conn-{int(now)}",
                    body="【看门狗】检测到主会话服务连接断开，已自动清理连接，下一轮将自动重连并用 thread/resume 恢复原会话。",
                )
            elif self.router_thread_id and self.router_stall_alert_for != self.router_started_at:
                last_r_act = rsrv.last_activity_of(self.router_thread_id) or self.router_started_at
                if (now - last_r_act) > router_timeout:
                    self.router_stall_alert_for = self.router_started_at
                    rtid = rsrv.active_turn_id_of(self.router_thread_id)
                    if rtid:
                        rsrv.interrupt(self.router_thread_id, rtid)
                    self.ensure_outbox().enqueue(
                        purpose="attention", ticket_id="router", conv_id="main", dedupe_key=f"r-stall-{int(self.router_started_at)}",
                        body=f"【看门狗】主会话 Astra 超过 {int(router_timeout // 60)} 分钟无响应，已打断其卡死轮次并保留会话历史。",
                    )

        # 5. Slow Path：模型 Watchdog Session 定期语义体检（API 异常自动退避，不影响上方脚本 Fast Path）
        try:
            self.maybe_run_model_watchdog(force=force)
        except Exception as exc:
            self.wd_model_busy = False
            print(f"\n[模型看门狗] 触发异常已隔离（脚本快路径继续运行）：{exc}", flush=True)

    def ensure_wd_server(self) -> AppServerClient:
        with self.run_lock:
            if self.wd_server is not None and self.wd_server.is_alive():
                return self.wd_server
            if self.wd_server is not None:
                self.wd_server.close()
            self.wd_server = AppServerClient(self.codex, on_server_request=make_server_request_handler(True))
            return self.wd_server

    def maybe_run_model_watchdog(self, force: bool = False) -> None:
        if not self.cfg.get("wd_model_enabled", True) or self.paused or self.wd_model_busy:
            return
        interval = float(self.cfg.get("wd_model_interval_s", 120))
        now = time.time()
        if not force and (now - self.last_wd_model_run < interval):
            return
        # 收集正在运行的工人快照（供模型判断实质进展与目标偏离）
        cards = []
        with self.run_lock:
            for wid, r in list(self.active_runs.items()):
                w = self.workers.get(wid)
                if not w or w.get("status") != "running" or not r.get("turn_id") or not r.get("tid"):
                    continue
                srv = r["srv"]
                if not srv.is_alive():
                    continue
                la = srv.last_activity_of(r["tid"]) or r.get("started_at", now)
                act_items = srv.recent_items_of(r["tid"])
                cards.append({
                    "worker_id": wid,
                    "title": w.get("title", ""),
                    "mandate_scope": (w.get("mandate") or {}).get("scope", ""),
                    "task_goal": (w.get("orig_instruction") or "")[:400],
                    "idle_seconds": int(now - la),
                    "recent_activity": act_items if act_items else ["（暂未捕获到工具/消息完成事件，可能正在执行长命令）"],
                    "last_report_tail": (w.get("report") or "")[-400:],
                })
        if not cards:
            return

        self.last_wd_model_run = now
        self.wd_model_busy = True
        wd_model = self.cfg.get("watchdog_model") or self.cfg.get("worker_model")

        def job():
            try:
                srv = self.ensure_wd_server()
                schema = read_json(HOME_DIR / "wd_schema.json", None)
                prompt = (
                    "你是独立于主系统的外部 Watchdog 巡检会话（只读，不修改文件，不创建工单）。请评估以下正在运行的工人：\n"
                    "判断它们是否有实质进展、是否陷入原地重复无效循环、方向是否偏离任务目标或超出授权范围。\n"
                    "规则：有正常进展给 ok；轻微打转/低效/跑偏给 nudge 并写一句具体可操作的纠偏建议 advice；严重死循环或严重偏离目标给 stop 并在 advice 写明原因。\n\n"
                    "在跑工人详情（JSON）：\n" + json.dumps(cards, ensure_ascii=False, indent=2)
                )
                if self.wd_thread_id:
                    try:
                        tid = srv.ensure_thread(self.wd_thread_id, str(self.project), wd_model, "read-only")
                    except Exception:
                        tid = srv.ensure_thread(None, str(self.project), wd_model, "read-only")
                else:
                    tid = srv.ensure_thread(None, str(self.project), wd_model, "read-only")
                self.wd_thread_id = tid
                st, text = srv.run_turn(tid, prompt, model=wd_model, cwd=str(self.project), output_schema=schema, timeout_s=90, approval_policy="never")
                if st != "completed":
                    return ([], False)
                dec = parse_json_loose(text) or {}
                arr = dec.get("assessments")
                if not isinstance(arr, list):
                    return ([], False)
                return (arr, True)
            except Exception as exc:
                print(f"\n[模型看门狗] 本次巡检调用失败（API 可能异常，60 秒后重试，脚本快路径不受影响）：{str(exc)[:150]}", flush=True)
                return ([], False)

        def done_cb(fut):
            try:
                res = fut.result()
            except Exception:
                res = ([], False)
            self.events.put(("wd_model_result", res))

        self.wd_exec.submit(job).add_done_callback(done_cb)

    def apply_model_watchdog(self, assessments: list) -> None:
        """在协调线程中执行慢路径模型的判断（Python 执行 steer/interrupt，模型本身无执行权限，绝不创建工单）。"""
        now = time.time()
        for a in assessments:
            if not isinstance(a, dict):
                continue
            wid = str(a.get("worker_id") or "").strip()
            verdict = str(a.get("verdict") or "").strip()
            advice = str(a.get("advice") or "").strip()
            with self.run_lock:
                w = self.workers.get(wid)
                r = self.active_runs.get(wid)
            if not w or not r or w.get("status") != "running" or not r.get("tid") or not r.get("turn_id"):
                continue
            if not r["srv"].is_alive():
                continue
            if verdict == "ok":
                continue  # 没事保持安静（官方低打扰原则）
            if verdict == "nudge" and advice:
                if now - float(r.get("last_model_nudge_at", 0)) < 60:
                    continue  # 60 秒防刷冷却
                try:
                    r["srv"].steer(r["tid"], r["turn_id"], "【模型看门狗纠偏建议】" + advice)
                    r["last_model_nudge_at"] = now
                    # 同步更新快路径计时起点，避免快慢路径重复提醒
                    r["stall_warned_at"] = now
                    r["stall_stage"] = max(int(r.get("stall_stage", 0)), 1)
                    pg.append_audit({"kind": "wd_model_nudge", "worker_id": wid, "advice": advice})
                    print(f"\n[模型看门狗 · 纠偏] 向工人 #{wid} 发送针对性 steer：{advice[:80]}", flush=True)
                except Exception as exc:
                    print(f"\n[模型看门狗] 向 #{wid} 发送 steer 失败（本轮可能已结束）：{exc}", flush=True)
            elif verdict == "stop":
                r["srv"].interrupt(r["tid"], r["turn_id"])
                r["stall_stage"] = 2
                self.ensure_outbox().enqueue(
                    purpose="attention", ticket_id=wid, conv_id="main",
                    dedupe_key=f"wdm-stop-{wid}-s{r['seq']}",
                    body=f"【模型看门狗介入】模型巡检判断工人 #{wid}（{w['title']}）陷入严重无效循环或偏离目标，已打断当前轮并交回 Astra。理由：{advice[:200]}",
                )
                pg.append_audit({"kind": "wd_model_stop", "worker_id": wid, "advice": advice})
                print(f"\n[模型看门狗 · 打断] 已打断工人 #{wid}：{advice[:80]}", flush=True)
        self.save_state()

    def call_sync(self, fn):
        done = threading.Event()
        box = {}

        def wrap():
            try:
                box["v"] = fn()
            except Exception as exc:
                box["e"] = exc
            done.set()

        self.events.put(("call", wrap))
        done.wait(timeout=60)
        if "e" in box:
            raise box["e"]
        return box.get("v")

    def _end_running_assignment(self, w: dict, reason: str, report_text: str | None = None) -> None:
        aid = w.get("active_assignment_id")
        for a in w.get("assignments", []):
            if a.get("status") == "running" and (aid is None or a.get("assignment_id") == aid):
                a["status"] = "ended"
                a["ended_at"] = time.time()
                a["ended_reason"] = reason
        w["active_assignment_id"] = None

    def get_review_status(self, wid: str | None = None) -> str:
        enabled = bool(self.cfg.get("review_required", True))
        if wid:
            w = self.workers.get(wid)
            if not w:
                return f"工单 #{wid} 不存在。"
            st = w.get("review_status", "none")
            pd = w.get("pending_delivery")
            lines = [f"工单 #{wid}「{w['title']}」 审核状态：{st}（review_required={enabled}）", f"分支：{w.get('branch') or '-'}（用 /diff {wid} 查看代码改动）"]
            if pd and st == "pending":
                lines.append("待审交付说明：\n" + pd["body"])
                rid = pd.get("report_id")
                if rid and rid in self.reports:
                    lines.append("对应完整工人汇报（前 1200 字）：\n" + self.reports[rid]["text"][:1200])
            lines.append(f"确认交付：/deliver {wid} ｜ 继续返工：直接告诉 Astra 修改要求")
            return "\n".join(lines)
        pend = [(k, w) for k, w in self.workers.items() if w.get("review_status") == "pending"]
        lines = [f"当前 review_required（人工交付审核）={'开启' if enabled else '关闭'}，待审核交付共 {len(pend)} 项："]
        for k, w in pend:
            pd = w.get("pending_delivery") or {}
            lines.append(f"  - #{k} {w['title']}：{(pd.get('body') or '')[:70]}  （/review {k} 详情，/deliver {k} 交付）")
        lines.append("命令：/review on|off 开关审核 /review <编号> 详情 /deliver <编号> 确认交付")
        return "\n".join(lines)

    def deliver_ticket(self, wid: str) -> str:
        w = self.workers.get(wid)
        if not w:
            return f"工单 #{wid} 不存在。"
        pd = w.get("pending_delivery")
        if not pd or w.get("review_status") != "pending":
            return f"工单 #{wid} 当前没有处于待审核（pending）状态的交付物（当前审核状态：{w.get('review_status', 'none')}）。"
        # 正式交付：此刻才通过 Outbox 发出正式 result 回执！
        with self.store.atomic():
            w["review_status"] = "approved"
            self.save_state()
            self.ensure_outbox().enqueue(purpose="result", body=pd["body"], ticket_id=wid, conv_id="main")
        pg.append_audit({"kind": "delivery_confirmed_by_human", "ticket_id": wid})
        return f"已正式交付工单 #{wid}（审核通过，正式交付结果已通过 Outbox 发出）。"

    def assess_inferred_llm(self, title: str, instruction: str, scope: str, context_notes: list[str]) -> tuple[str, str]:
        """准入过滤 Slow Path：独立只读会话对 inferred 候选做语义研判（默认关闭 assess_enabled=False）。"""
        try:
            srv = self.ensure_router_server()
            schema = read_json(HOME_DIR / "assess_schema.json", None)
            rules = [r for r in self.policy.get("rules", []) if r.get("enabled")]
            enabled_ids = {str(r.get("id")) for r in rules}
            model = self.cfg.get("assessor_model") or self.cfg.get("worker_model") or self.cfg["router_model"]
            prompt = (
                "你是 SuperAgent 准入过滤中的慢路径语义评估器（只读研判，不执行任何代码、不修改文件）。\n"
                "请判断下面这条推断（inferred）候选任务是否应当建单。必须同时确认：\n"
                "1) 上下文明确指向当前这个本地项目（而非闲聊或讨论别的产品）；\n"
                "2) 参与者表达了明确的实施变更意图（而非假想偏好、疑问或抱怨）；\n"
                "3) 方向已明确到可以做一次小范围修改（方向未定的讨论不能建单）；\n"
                "4) 命中至少一条启用规则。拿不准一律 decision=ignore。\n\n"
                f"项目路径：{self.project}\n启用规则：{json.dumps(rules, ensure_ascii=False)}\n"
                f"候选标题：{title}\n候选指令：{instruction}\n候选范围：{scope}\n"
                "最近上下文：\n" + "\n".join(str(x) for x in context_notes[-4:])[:2000]
            )
            tid = srv.ensure_thread(self.assessor_thread_id, str(self.project), model, "read-only") if self.assessor_thread_id else srv.ensure_thread(None, str(self.project), model, "read-only")
            self.assessor_thread_id = tid
            st, text = srv.run_turn(tid, prompt, model=model, cwd=str(self.project), output_schema=schema, timeout_s=60)
            if st != "completed":
                return ("ignore", f"慢路径语义评估调用未成功（status={st}），按保守原则不放行")
            dec = parse_json_loose(text) or {}
            matched_ok = any(isinstance(ra, dict) and ra.get("matched") is True and str(ra.get("rule_id")) in enabled_ids
                             for ra in (dec.get("rule_assessments") or []))
            ok = (dec.get("decision") == "accept" and dec.get("project_targeted") is True
                  and dec.get("intent_clear") is True and dec.get("direction_settled") is True and matched_ok)
            return ("accept" if ok else "ignore", str(dec.get("reason") or "语义条件未全部满足")[:300])
        except Exception as exc:
            return ("ignore", f"慢路径语义评估异常（保守不放行）：{str(exc)[:150]}")

    def stop_worker(self, wid: str) -> str:
        self._cmd_stop("/stop " + str(wid))
        return "已处理"

    def close_ticket(self, wid: str) -> str:
        w = self.workers.get(wid)
        if not w:
            return f"工单 #{wid} 不存在。"
        if w.get("status") == "running" or w.get("active_assignment_id"):
            return f"工单 #{wid} 当前还有正在执行的 Assignment，请先 /stop {wid} 停止执行后再关闭。"
        w["inbox"] = []
        w["ticket_state"] = "ended"
        w["ended_reason"] = "closed"
        w["status"] = "idle"
        if self.bg_jobs is not None:
            self.bg_jobs.stop_worker(wid, set())
        self.save_state()
        pg.append_audit({"kind": "ticket_closed", "ticket_id": wid})
        return f"工单 #{wid} 已正常关闭归档（ticket_state=ended/closed，共执行 {len(w.get('assignments', []))} 次 Assignment）。"

    def reopen_ticket(self, wid: str) -> str:
        w = self.workers.get(wid)
        if not w:
            return f"工单 #{wid} 不存在。"
        w["ticket_state"] = "open"
        w["ended_reason"] = None
        if w.get("status") not in ("running",):
            w["status"] = "idle"
        self.save_state()
        pg.append_audit({"kind": "ticket_reopened", "ticket_id": wid})
        return f"工单 #{wid} 已重新打开（open），可继续通过 Astra 下发 continue 指令。"

    def list_assignments(self, wid: str | None = None) -> str:
        lines = []
        ids = [wid] if wid else sorted(self.workers.keys(), key=lambda x: int(x) if x.isdigit() else 999)
        for tid in ids:
            w = self.workers.get(tid)
            if not w:
                continue
            lines.append(f"工单 #{tid} [{w.get('ticket_state', 'open')}/{w.get('ended_reason') or '-'}] {w['title']} 当前状态={w.get('status')}")
            asgs = w.get("assignments", [])
            if not asgs:
                lines.append("  （尚无 Assignment 执行记录）")
            for a in asgs[-8:]:
                lines.append(f"  {a['assignment_id']} [{a['status']}] 结束原因={a.get('ended_reason') or '-'} 指令={a.get('prompt_summary', '')[:60]}")
        return "\n".join(lines) if lines else "暂无工单。"

    def reset_session(self) -> None:
        def _do():
            # 先停止所有在跑工人的单轮 app-server 与后台任务，防止重置后旧线程继续写脏数据
            with self.run_lock:
                old_runs = list(self.active_runs.items())
                for wid, r in old_runs:
                    self.cancelled_runs.add((wid, int(r.get("seq", 0))))
                self.active_runs.clear()
            for wid, r in old_runs:
                try:
                    r["srv"].close_except(set())
                except Exception:
                    pass
            if self.bg_jobs is not None:
                self.bg_jobs.shutdown_all()
            # 重置前的未处理提示词销账，避免重启后把旧会话的提示词补发进新会话
            for u_rec in self.user_inputs.values():
                if u_rec.get("status") == "pending":
                    u_rec["status"] = "done"
                    u_rec["last_error"] = "已由 /new 重置会话时归档"
            self.pending_router_notes = []
            self.pending_router_uiids = []
            self.paused_notes = []
            self.recent_done_wids = []
            self.system_notes = []
            self.paused = False
            self.router_thread_id = None
            self.workers = {}
            self.save_state()
        self.call_sync(_do)
        print("已重置当前会话与工单列表（已停止旧任务；历史汇报与链式召回档案保留备查，全局配置不变）。下条消息开全新会话。", flush=True)

    # ---------- 用户交互 ----------

    def run(self) -> None:
        self.ensure_outbox()
        self.ensure_router_server()
        t = threading.Thread(target=self.coordinator_loop, daemon=True)
        t.start()
        self._quit_requested = False
        print("\n=== SuperAgent 已启动 ===")
        print(f"项目目录：{self.project}（本项目运行数据均在 .superagent/ 内）")
        print(f"模型：主会话 {self.cfg['router_model']}（只读） | 工人 {self.cfg['worker_model']} | 槽位 {self.max_workers}")
        print(f"当前特性：交互=默认queue排队(急事/steer插话) | 沙箱={self.cfg.get('worker_sandbox', 'danger_full_access')} "
              f"| 异步后台bg_run={'开' if self.cfg.get('bg_async_enabled') else '关'} "
              f"| 后台看门狗={'开' if self.cfg.get('watchdog_enabled') else '关'}")
        print("直接打字给 Astra 排队提需求；/steer 立即纠偏；/stop 全部停下待命（不退出）；/help 查看全部 9 条命令。")
        try:
            while not self._quit_requested:
                try:
                    line = input("\n你> ").strip()
                except (EOFError, KeyboardInterrupt):
                    line = "/quit"
                if not line:
                    continue
                if self.handle_user_command(line):
                    continue
                if line.startswith("/") or line.startswith("@"):
                    print("未知命令：" + line.split()[0] + "（输入 /help 查看全部命令）")
                    continue
                ob = self.ensure_outbox()
                ack_id = uuid.uuid4().hex[:12]
                ob.enqueue(purpose="acknowledgement", body="已收到你的需求并加入队列（编号 " + ack_id + "），Astra 将按顺序处理：" + line[:50],
                           ticket_id="router", conv_id="main", dedupe_key="ack-" + ack_id)
                self.submit_user_text(line)
        finally:
            self.shutdown()

    # ---------- 统一命令路由（所有斜杠命令集中在此处理） ----------

    def _command_table(self) -> dict[str, object]:
        return {
            "/help": self._cmd_help,
            "/queue": self._cmd_queue,
            "/steer": self._cmd_steer,
            "/workers": self._cmd_workers,
            "/stop": self._cmd_stop,
            "/merge": self._cmd_merge,
            "/model": self._cmd_model,
            "/skill": self._cmd_skill,
            "/quit": self._cmd_quit,
            "/exit": self._cmd_quit,
        }

    # 已移至后台自动处理、不再作为用户日常命令的旧命令（敲了给友好提示，不会当需求发给 Astra）
    _RETIRED_CMDS = {
        "/new", "/review", "/deliver", "/close", "/reopen", "/assignments",
        "/outbox", "/policy", "/mode", "/rule", "/mandate", "/authorize", "/memory",
        "/pause", "/resume", "/watchdog", "/gate", "/merge-force", "/diff",
        "/sandbox", "/keep", "/unkeep", "/assign",
    }

    def handle_user_command(self, line: str) -> bool:
        if line in ("exit", "quit"):
            line = "/quit"
        if line.startswith("@"):
            self._cmd_retired(line)
            return True
        head = line.split()[0]
        handlers = self._command_table()
        if head in handlers:
            handlers[head](line)
            return True
        if head in self._RETIRED_CMDS:
            print("该管理功能已移到后台自动处理，直接打字告诉 Astra 你的意思就行（例如：“合并 1 号工人”“我同意改接口”）。")
            print("当前保留的日常命令只有 9 条，输入 /help 查看。")
            return True
        return False

    def _cmd_retired(self, line: str) -> None:
        print("直接打字告诉主会话 Astra 即可（默认排队处理）；想立即插话请用 /steer <内容>。")

    def _parse_wid_arg(self, line: str) -> str | None:
        parts = line.split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip():
            return None
        return parts[1].strip().split()[0].lstrip("#")

    def _cmd_quit(self, line: str) -> None:
        self.ensure_outbox().tick_once()
        self._quit_requested = True
        self.events.put(("quit",))

    def _cmd_help(self, line: str) -> None:
        arg = line[len("/help"):].strip().lower()
        total = sum(len(items) for _, items in COMMAND_GROUPS)
        if not arg:
            print(f"=== SuperAgent 命令总览（共 {total} 条；参数 <x> 必填、[x] 可选；直接打字为给 Astra 的需求） ===")
            for title, items in COMMAND_GROUPS:
                print(f"\n【{title}】")
                for usage, desc in items:
                    print(f"  {usage:<46} {desc}")
            return
        matched_any = False
        for title, items in COMMAND_GROUPS:
            sub = [(u, d) for u, d in items if arg in u.lower() or arg in d.lower()]
            if sub:
                matched_any = True
                print(f"【{title}】")
                for u, d in sub:
                    print(f"  {u:<46} {d}")
        if not matched_any:
            print(f"没有匹配关键词「{arg}」的命令，直接输入 /help 查看全部命令。")

    def _cmd_workers(self, line: str) -> None:
        rows = self.call_sync(lambda: list(self.workers.items()))
        if not rows:
            print("当前还没有工人。直接打字给 Astra 说需求，它会安排工人干活。")
            return
        st_map = {"running": "忙碌中", "queued": "排队等槽位", "idle": "空闲"}
        lines = ["当前工人列表："]
        for wid, w in sorted(rows, key=lambda kv: int(kv[0]) if kv[0].isdigit() else 999):
            st_cn = st_map.get(w.get("status"), w.get("status", "空闲"))
            rep = (w.get("report") or "").strip().replace("\n", " ")[:60]
            lines.append(f"  工人 #{wid} [{st_cn}] {w.get('title', '')}  | 目录: {w.get('cwd') or '(未分配)'}")
            if rep:
                lines.append(f"      最近汇报: {rep}")
        print("\n".join(lines))

    def _cmd_assignments(self, line: str) -> None:
        arg = line[len("/assignments"):].strip()
        wid = arg.lstrip("#") if arg else None
        print(self.call_sync(lambda: self.list_assignments(wid)), flush=True)

    def _cmd_review(self, line: str) -> None:
        arg = line[len("/review"):].strip()
        if arg.lower() in ("on", "off"):
            val = (arg.lower() == "on")
            with self.cfg_lock:
                self.cfg["review_required"] = val
                try:
                    write_json(CONFIG_PATH, self.cfg)
                except Exception:
                    pass
            print("交付前人工审核 review_required 已设为 " + str(val) + "。")
            return
        wid = arg.lstrip("#") if arg else None
        print(self.call_sync(lambda: self.get_review_status(wid)), flush=True)

    def _cmd_deliver(self, line: str) -> None:
        wid = self._parse_wid_arg(line)
        if not wid:
            print("用法：/deliver <编号>（例如 /deliver 1）")
            return
        print(self.call_sync(lambda: self.deliver_ticket(wid)), flush=True)

    def _cmd_close(self, line: str) -> None:
        wid = self._parse_wid_arg(line)
        if not wid:
            print("用法：/close <编号>（正常关闭归档已完成的工单）")
            return
        print(self.call_sync(lambda: self.close_ticket(wid)), flush=True)

    def _cmd_reopen(self, line: str) -> None:
        wid = self._parse_wid_arg(line)
        if not wid:
            print("用法：/reopen <编号>（重新打开已结束或已停止的工单）")
            return
        print(self.call_sync(lambda: self.reopen_ticket(wid)), flush=True)

    def _cmd_diff(self, line: str) -> None:
        wid = self._parse_wid_arg(line)
        if not wid:
            print("用法：/diff <编号>")
            return
        print(self.call_sync(lambda: self.diff_worker(wid)), flush=True)

    def _cmd_queue(self, line: str) -> None:
        running_uis = [(u_id, r) for u_id, r in self.user_inputs.items() if r.get("status") == "running"]
        q_ids = [u_id for u_id in self.user_queue if u_id in self.user_inputs and self.user_inputs[u_id].get("status") == "queued"]
        lines = []
        if running_uis:
            for u_id, r in running_uis:
                lines.append(f"  [正在处理] {r['text'][:90]}")
        if q_ids:
            lines.append(f"排队等待 {len(q_ids)} 条（按先后顺序依次处理）：")
            for idx, u_id in enumerate(q_ids, 1):
                t_str = time.strftime("%H:%M:%S", time.localtime(self.user_inputs[u_id].get("at", time.time())))
                lines.append(f"  {idx}. ({t_str}) {self.user_inputs[u_id]['text'][:80]}")
        elif not running_uis:
            lines.append("当前队列为空，没有排队的消息。直接打字即可给主会话排队发送需求。")
        lines.append("提示：普通打字=排队等它依次处理；/steer <内容>=立即插话纠偏当前思考；/stop=清空队列并停下所有工作。")
        print("\n".join(lines))

    # ---------- GUI / 外部程序调用的编程接口（不依赖终端 input/print） ----------

    def steer_main(self, content: str) -> dict:
        """在协调线程内调用：Astra 忙时原生 turn/steer 插入当前轮，闲时插队首立即处理。返回结果说明。"""
        content = (content or "").strip()
        if not content:
            return {"ok": False, "mode": "error", "message": "内容不能为空"}
        if self.router_busy and self.router_thread_id and self.router_server and self.router_server.is_alive():
            turn_id = self.router_server.active_turn_id_of(self.router_thread_id)
            if turn_id:
                try:
                    self.router_server.steer(self.router_thread_id, turn_id, content)
                    u_id = uuid.uuid4().hex[:12]
                    self.user_inputs[u_id] = {"text": content, "mode": "steer", "status": "steered", "at": time.time(), "attempts": 0}
                    self.record_object("in-" + u_id, "input", "steer: " + content[:70], content, links=[])
                    self.save_state()
                    return {"ok": True, "mode": "steered", "message": "已实时插入 Astra 当前思考轮"}
                except Exception:
                    pass
        self.submit_user_text(content, mode="steer")
        return {"ok": True, "mode": "steer_queued", "message": "Astra 当前空闲或本轮刚结束，已插队首立即优先处理"}

    def api_send(self, text: str, mode: str = "queue") -> dict:
        text = (text or "").strip()
        if not text:
            return {"ok": False, "error": "text 不能为空"}
        if mode == "steer":
            return self.call_sync(lambda: self.steer_main(text))
        u_id = self.submit_user_text(text, mode="queue")
        ack_id = uuid.uuid4().hex[:12]
        self.ensure_outbox().enqueue(
            purpose="acknowledgement", body=f"已收到你的需求并加入队列（编号 {ack_id}），Astra 将按顺序处理：" + text[:50],
            ticket_id="router", conv_id="main", dedupe_key="ack-" + ack_id,
        )
        return {"ok": True, "mode": "queue", "id": u_id, "message": "已加入排队队列"}

    def api_queue_remove(self, uiid: str) -> dict:
        def _rm():
            if uiid in self.user_queue:
                self.user_queue = [u for u in self.user_queue if u != uiid]
            rec = self.user_inputs.get(uiid)
            if rec and rec.get("status") == "queued":
                rec["status"] = "cancelled"
            self.save_state()
            return True
        ok = self.call_sync(_rm)
        return {"ok": ok}

    def api_queue_edit(self, uiid: str, new_text: str) -> dict:
        new_text = (new_text or "").strip()
        if not new_text:
            return {"ok": False, "error": "内容不能为空"}
        def _ed():
            rec = self.user_inputs.get(uiid)
            if rec and rec.get("status") == "queued":
                rec["text"] = new_text
                self.save_state()
                return True
            return False
        return {"ok": bool(self.call_sync(_ed))}

    def api_queue_steer_now(self, uiid: str) -> dict:
        """将队列中某一条消息立即以 steer 发出：先移出队列并作废原排队项，再执行 steer_main。"""
        def _take():
            rec = self.user_inputs.get(uiid)
            if not rec or rec.get("status") != "queued":
                return None
            if uiid in self.user_queue:
                self.user_queue = [u for u in self.user_queue if u != uiid]
            txt = rec["text"]
            rec["status"] = "cancelled"
            self.save_state()
            return txt
        txt = self.call_sync(_take)
        if not txt:
            return {"ok": False, "error": "该消息不在排队状态中（可能已被处理）"}
        return self.call_sync(lambda: self.steer_main(txt))

    def api_queue_snapshot(self) -> dict:
        running = [{"id": k, "text": r["text"], "at": r.get("at")} for k, r in self.user_inputs.items() if r.get("status") == "running"]
        q_ids = [u for u in self.user_queue if u in self.user_inputs and self.user_inputs[u].get("status") == "queued"]
        queued = [{"id": u, "text": self.user_inputs[u]["text"], "at": self.user_inputs[u].get("at")} for u in q_ids]
        return {"running": running, "queued": queued, "queue_length": len(queued)}

    def api_workers_snapshot(self) -> list[dict]:
        st_map = {"running": "忙碌中", "queued": "排队等槽位", "idle": "空闲"}
        out = []
        with self.run_lock:
            runs_snap = dict(self.active_runs)
        for wid, w in sorted(self.workers.items(), key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else 999):
            acts = []
            r = runs_snap.get(wid)
            if r and r.get("srv") and hasattr(r["srv"], "recent_items_of"):
                try:
                    acts = r["srv"].recent_items_of(r.get("tid"))[-5:] if r.get("tid") else []
                except Exception:
                    acts = []
            out.append({
                "id": wid, "title": w.get("title", ""), "status": w.get("status", "idle"),
                "status_label": st_map.get(w.get("status"), "空闲"),
                "cwd": w.get("cwd") or "", "branch": w.get("branch") or "",
                "report": w.get("report") or "", "recent_activity": acts,
            })
        return out

    def api_stop(self, target: str | None = None) -> str:
        target = str(target or "").strip().lstrip("#")
        if not target:
            return self.call_sync(self._stop_all_now)
        def _one():
            # 复用与 _cmd_stop 单停一致的逻辑（静默执行返回字符串）
            w = self.workers.get(target)
            if not w:
                return f"没有编号为 #{target} 的工人。"
            keep_pids = {p for port in self.keep_ports for p in [find_listening_pid(port)] if p}
            with self.run_lock:
                r = self.active_runs.pop(target, None)
                if r:
                    self.cancelled_runs.add((target, int(r.get("seq", 0))))
            if r:
                try:
                    if r.get("tid") and r.get("turn_id"):
                        r["srv"].interrupt(r["tid"], r["turn_id"])
                except Exception:
                    pass
                try:
                    r["srv"].close_except(keep_pids)
                except Exception:
                    pass
            if self.bg_jobs is not None:
                self.bg_jobs.stop_worker(target, keep_pids)
            w["inbox"] = []
            w["status"] = "idle"
            self.save_state()
            return f"已单独停止工人 #{target}（{w['title']}）。"
        return self.call_sync(_one)

    def api_merge(self, worker_id: str) -> str:
        return self.call_sync(lambda: self.merge_worker(str(worker_id).lstrip("#"), force=False))

    def api_state(self) -> dict:
        _uis = sorted(self.user_inputs.values(), key=lambda r: r.get("at", 0))
        _first_u = _uis[0]["text"] if _uis else ""
        _last_u_at = max([r.get("at", 0) for r in _uis], default=0)
        return {
            "project": str(self.project),
            "first_prompt": _first_u,
            "last_user_at": _last_u_at,
            "paused": bool(self.paused),
            "router_busy": bool(self.router_busy),
            "models": {"router": self.cfg.get("router_model"), "worker": self.cfg.get("worker_model")},
            "worker_sandbox": self.cfg.get("worker_sandbox", "danger_full_access"),
            "router_effort": self.cfg.get("router_effort", ""),
            "worker_effort": self.cfg.get("worker_effort", ""),
            "active_skills": list(self.active_skills),
            "queue": self.api_queue_snapshot(),
            "workers": self.api_workers_snapshot(),
        }

    def api_messages(self, since_id: int = 0, limit: int = 50) -> list[dict]:
        """供 GUI 增量拉取 Outbox 发出的回执作为聊天消息流（按 id 升序）。"""
        ob = self.ensure_outbox()
        with ob.lock:
            rows = ob.conn.execute(
                "SELECT id, purpose, ticket_id, body, status, created_at, sent_at FROM outbox WHERE id > ? ORDER BY id ASC LIMIT ?",
                (int(since_id), int(limit)),
            ).fetchall()
        return [dict(r) for r in rows]

    def _cmd_steer(self, line: str) -> None:
        content = line[len("/steer"):].strip()
        if not content:
            print("用法：/steer <你要插入的话>（例如：/steer 先别改主题，先修登录按钮）")
            return

        res = self.call_sync(lambda: self.steer_main(content))
        print(res["message"])

    def _stop_all_now(self) -> str:
        """无参 /stop：不退出程序，立即打断主会话思考、所有工人、后台任务并清空排队队列，保留会话记忆。"""
        keep_pids = {p for port in self.keep_ports for p in [find_listening_pid(port)] if p}
        # 1. 打断主会话 Astra 当前轮，标记不打自动重试
        if self.router_busy and self.router_thread_id and self.router_server and self.router_server.is_alive():
            self._router_stop_requested = True
            tid_turn = self.router_server.active_turn_id_of(self.router_thread_id)
            if tid_turn:
                try:
                    self.router_server.interrupt(self.router_thread_id, tid_turn)
                except Exception:
                    pass
        # 2. 打断所有运行中的工人并清掉它们的当前轮汇报回调（防止旧汇报再触发 Astra）
        with self.run_lock:
            old_runs = list(self.active_runs.items())
            for wid, r in old_runs:
                self.cancelled_runs.add((wid, int(r.get("seq", 0))))
            self.active_runs.clear()
        for wid, r in old_runs:
            try:
                if r.get("tid") and r.get("turn_id"):
                    r["srv"].interrupt(r["tid"], r["turn_id"])
            except Exception:
                pass
            try:
                r["srv"].close_except(keep_pids)
            except Exception:
                pass
        # 3. 停后台命令
        for wid in list(self.workers.keys()):
            if self.bg_jobs is not None:
                self.bg_jobs.stop_worker(wid, keep_pids)
        # 4. 更新工人状态为空闲并清空工人 inbox；清空所有排队提示词
        for w in self.workers.values():
            w["inbox"] = []
            w["status"] = "idle"
        n_cancel = 0
        for u_rec in self.user_inputs.values():
            if u_rec.get("status") in ("queued", "running"):
                u_rec["status"] = "cancelled"
                n_cancel += 1
        self.user_queue = []
        self.pending_router_notes = []
        self.pending_router_uiids = []
        self.pending_router_human = False
        self.paused_notes = []
        self.paused = False
        self._manual_pause = False
        self.router_retry_after = 0.0
        self.save_state()
        pg.append_audit({"kind": "stop_all_manual"})
        return f"已全部停下（SuperAgent 程序未退出，会话记忆完整保留）：打断了 Astra 思考、停止了 {len(old_runs)} 个在跑工人与后台命令，清空了 {n_cancel} 条排队消息。随时可以接着对我说下一步。"

    def _cmd_stop(self, line: str) -> None:
        wid = self._parse_wid_arg(line)
        print(self.api_stop(wid), flush=True)

    def _cmd_skill(self, line: str) -> None:
        arg = line[len("/skill"):].strip()
        sk_mgr = self.skill_manager
        skills = sk_mgr.scan()

        def _show_list():
            lines = [f"=== 可用技能（已合并去重，共 {len(skills)} 个；当前已选 {len(self.active_skills)} 个） ==="]
            selected = set(k.lower() for k in self.active_skills)
            for i, s in enumerate(skills, 1):
                mark = "[已选]" if s["key"] in selected else "      "
                lines.append(f"  {i:>2}. {mark} {s['name']}（{s['source']}）：{s['description'][:60]}")
            if self.active_skills:
                lines.append("当前已选：" + ", ".join(self.active_skills))
            lines.append("用法：/skill <编号或名字> 添加使用 ｜ /skill off <编号或名字> 取消 ｜ /skill clear 清空已选")
            return "\n".join(lines)

        if not arg:
            print(_show_list())
            return
        if arg.lower() == "clear":
            self.active_skills = []
            self.save_state()
            print("已清空全部已选技能。")
            return
        if arg.lower().startswith("off "):
            target = sk_mgr.find(arg[4:].strip())
            if not target:
                print("没有找到该技能，输入 /skill 查看编号。")
                return
            self.active_skills = [k for k in self.active_skills if k.lower() != target["key"].lower()]
            self.save_state()
            print(f"已取消技能 [{target['name']}]。当前剩余已选 {len(self.active_skills)} 个（脚本下一轮起不再注入）。")
            return
        # 支持一次添加一个或多个（按空格分隔，但名字含连字符不含空格；简单按整串优先、再按空格分词）
        candidates = [arg]
        target_one = sk_mgr.find(arg)
        if not target_one and " " in arg:
            candidates = [x for x in arg.split() if x]
        added = []
        for c in candidates:
            sk = sk_mgr.find(c)
            if not sk:
                print(f"未找到技能「{c}」，输入 /skill 查看完整编号与名称。")
                continue
            if sk["key"] not in [k.lower() for k in self.active_skills]:
                self.active_skills.append(sk["key"])
                added.append(sk["name"])
        self.save_state()
        if added:
            print("已由脚本加载技能：" + "、".join(added) + "。下次 Astra 处理消息时会自动带上这些技能的说明与脚本目录路径。")
        print(f"当前生效技能列表：{self.active_skills or '(空)'}")
    def _cmd_merge(self, line: str) -> None:
        wid = self._parse_wid_arg(line)
        if not wid:
            print("用法：/merge <编号>（合并前先过 Merge Gate 检查）")
            return
        print(self.call_sync(lambda: self.merge_worker(wid, force=False)), flush=True)

    def _cmd_merge_force(self, line: str) -> None:
        wid = self._parse_wid_arg(line)
        if not wid:
            print("用法：/merge-force <编号>（本人强制合并，仍查黑名单）")
            return
        print(self.call_sync(lambda: self.merge_worker(wid, force=True)), flush=True)

    def _cmd_gate(self, line: str) -> None:
        self.call_sync(lambda: self.handle_gate_command(line))

    def _cmd_sandbox(self, line: str) -> None:
        parts = line.split()
        val = None
        if len(parts) >= 2 and parts[1] in ("web", "local", "网页"):
            val = "workspace_write_net"
        elif len(parts) >= 2 and parts[1] in ("full", "danger", "all", "全放开"):
            val = "danger_full_access"
        elif len(parts) == 1:
            print(f"当前沙箱档：{self.cfg.get('worker_sandbox')}（unattended={self.cfg.get('unattended', True)}）")
            sel = input("1) 全放开档 danger_full_access（默认，免审批）  2) 目录写沙箱档 workspace_write_net  (回车取消): ").strip()
            if sel not in ("1", "2"):
                return
            val = "danger_full_access" if sel == "1" else "workspace_write_net"
        else:
            print("用法：/sandbox [web|full]（web=目录写+联网；full=全放开）")
            return
        self.cfg["worker_sandbox"] = val
        write_json(CONFIG_PATH, self.cfg)
        print(f"已切换工人沙箱档为：{val}（下一轮起生效）")

    def _cmd_keep(self, line: str) -> None:
        parts = line.split()
        if len(parts) == 1:
            print(f"当前保留端口名单：{sorted(self.keep_ports) or '(空)'}")
            for port in sorted(self.keep_ports):
                print(f"  端口 {port} -> PID {find_listening_pid(port) or '(当前未监听)'}")
            print("用法：/keep <端口> 加入保留 | /unkeep <端口> 移出并关闭服务")
            return
        try:
            port = int(parts[1])
        except ValueError:
            print("端口应为数字，如 /keep 5173")
            return
        self.keep_ports.add(port)
        self.save_state()
        lpid = find_listening_pid(port)
        print(f"已保留端口 {port}" + (f"（PID={lpid}）" if lpid else "（当前暂无监听，之后监听也受保护）"))

    def _cmd_unkeep(self, line: str) -> None:
        parts = line.split()
        if len(parts) < 2 or not parts[1].isdigit():
            print("用法：/unkeep <端口>，如 /unkeep 5173")
            return
        port = int(parts[1])
        lpid = find_listening_pid(port)
        self.keep_ports.discard(port)
        self.save_state()
        if lpid and lpid != os.getpid():
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(lpid)], capture_output=True)
            print(f"已取消保留端口 {port} 并关闭服务进程（PID={lpid}）。")
        else:
            print(f"已取消保留端口 {port}。")

    def _cmd_outbox(self, line: str) -> None:
        ob = self.ensure_outbox()
        arg = line[len("/outbox"):].strip()
        if arg.startswith("withdraw") or arg.startswith("cancel"):
            parts = arg.split()
            if len(parts) < 2:
                print("用法：/outbox withdraw <行ID 或 dedupe_key>（撤回未发出的消息，含慢重试中的消息）")
                return
            ok_w = ob.withdraw(parts[1] if not parts[1].isdigit() else int(parts[1]))
            print("已撤回该待发消息（不再发送和重试）。" if ok_w else "撤回失败：未找到该待发消息（可能已发出或已撤回）。")
            return
        if arg.startswith("retry"):
            n_retry = ob.retry_problem()
            print(f"已把 {n_retry} 条异常慢重试消息重置并立即尝试发送。")
            return
        st = ob.list_status(12)
        print("发件箱统计：" + str(st["counts"]))
        if st["problems"]:
            print("异常慢重试中的消息（后台按 20s~300s 自动重试直到发出）：")
            for p in st["problems"]:
                print(f"  [id={p['id']}] ({p['purpose']}) {p['body'][:80]} -> {p['receipt_note']}")
        for r in st["recent"]:
            st_label = "异常慢重试" if r.get("is_problem") else r["status"]
            print(f"  [id={r['id']}] ({r['purpose']}) {st_label} 失败{r['failed_count']}次 | {r['body'][:60]}")

    def _cmd_watchdog(self, line: str) -> None:
        runs_info = []
        with self.run_lock:
            for wid, r in self.active_runs.items():
                la = r["srv"].last_activity_of(r.get("tid")) if r.get("tid") else None
                idle_s = int(time.time() - la) if la else 0
                runs_info.append(f"#{wid} 已 {idle_s}s 无新动作(阶段{r.get('stall_stage',0)})")
        pause_kind = "手动暂停" if getattr(self, "_manual_pause", False) and self.paused else ("熔断暂停" if self.paused else "运行中")
        print(f"看门狗：脚本巡检启用={self.cfg.get('watchdog_enabled', True)}，模型慢巡检={self.cfg.get('wd_model_enabled', True)}，当前状态={pause_kind}，连续API失败={self.api_fail_streak} 次")
        print(f"阈值：停滞提醒 {self.cfg.get('stall_timeout_s')}s / 打断宽限 {self.cfg.get('stall_kill_grace_s')}s / 主会话超时 {self.cfg.get('router_stall_timeout_s')}s / 熔断阈值 {self.cfg.get('api_fail_threshold')} 次")
        print("在跑工人：" + ("，".join(runs_info) if runs_info else "无"))

    def _cmd_pause(self, line: str) -> None:
        def _p():
            if self.paused:
                print("当前已处于暂停状态（输入 /resume 可恢复）。")
                return
            self._manual_pause = True
            self.paused = True
            self.save_state()
            print("已手动暂停：不再派发新任务和开启新的主会话轮次（正在跑的工人把当前轮跑完不中断）。输入 /resume 恢复。")
        self.call_sync(_p)

    def _cmd_resume(self, line: str) -> None:
        self._manual_pause = False
        self.events.put(("resume",))
        print("已发送恢复指令：解除手动暂停/熔断暂停，并重新排队未处理提示词（含 unavailable 人工重试）。")

    def _cmd_policy_sub(self, line: str) -> None:
        self.call_sync(lambda: self.handle_policy_command(line))

    def _cmd_memory(self, line: str) -> None:
        def _mem():
            arg = line[len("/memory"):].strip()
            if arg.lower() == "clear":
                self.memory.clear()
                return "已清空本项目长期记忆。"
            if arg.startswith("add "):
                txt = arg[4:].strip()
                if not txt:
                    return "用法：/memory add <一句经验事实>"
                self.memory.add_manual(txt)
                return "已添加记忆：" + txt[:80]
            if arg.startswith("del "):
                ok = self.memory.remove(arg[4:].strip())
                return "已删除该条记忆。" if ok else "未找到该编号，先用 /memory 查看编号（如 M01）。"
            lines = [f"本项目长期记忆（共 {len(self.memory.facts)} 条，自动注入开关 memory_enabled={self.cfg.get('memory_enabled', False)}）："]
            for i, f in enumerate(self.memory.facts, 1):
                lines.append("  [" + MemoryStore.code_of(i) + "] " + f["text"] + "  （来源：" + f.get("source_ticket", "") + "）")
            lines.append("文件位置：" + str(self.memory.md_path))
            return "\n".join(lines)
        print(self.call_sync(_mem), flush=True)

    def _cmd_model(self, line: str) -> None:
        self.handle_model_command(line)

    def _cmd_new(self, line: str) -> None:
        # 新版 reset_session 已能安全停止并清理在跑任务，直接执行即可
        self.reset_session()

    def _reload_policy_if_changed(self) -> None:
        pol = pg.load_policy()
        self.policy = pol

    def _revalidate_all_mandates(self) -> list[str]:
        changed = []
        for wid, w in self.workers.items():
            ok, why = pg.revalidate_mandate(w.get("mandate"), self.policy)
            if not ok and w["status"] == "running":
                changed.append("#" + wid + "（运行中但授权已失效：" + why + "，可用 /stop " + wid + " 停止或 /authorize 重新授权）")
            elif not ok:
                changed.append("#" + wid + "（" + why + "）")
        return changed

    def handle_policy_command(self, cmd: str) -> None:
        parts = cmd.split()
        self._reload_policy_if_changed()
        pol = self.policy

        if parts[:3] == ["/policy", "assess", "on"] or parts[:3] == ["/policy", "assess", "off"]:
            pol["assess_enabled"] = (parts[2] == "on")
            pol["version"] = int(pol.get("version", 1)) + 1
            pg.save_policy(pol)
            self.policy = pol
            pg.append_audit({"kind": "assess_enabled", "assess_enabled": pol["assess_enabled"], "version": pol["version"]})
            print("LLM 慢路径语义评估 assess_enabled 已设为 " + str(pol["assess_enabled"]) + "（需 gate_enabled 也为 true 时对 inferred 候选生效）。")
            return

        if parts[:3] == ["/policy", "gate", "on"] or parts[:3] == ["/policy", "gate", "off"]:
            pol["gate_enabled"] = (parts[2] == "on")
            pol["version"] = int(pol.get("version", 1)) + 1
            pg.save_policy(pol)
            self.policy = pol
            pg.append_audit({"kind": "policy_gate_enabled", "gate_enabled": pol["gate_enabled"], "version": pol["version"]})
            print("准入门禁 gate_enabled 已设为 " + str(pol["gate_enabled"]) + "（版本 v" + str(pol["version"]) + "）。关闭时所有工单直通 explicit 授权。")
            return

        if parts and parts[0] == "/policy":
            print("\n=== 准入门禁策略（Policy v" + str(pol.get("version")) + "） ===")
            print(f"开关状态：gate_enabled={pol.get('gate_enabled', False)}（准入总开关），assess_enabled={pol.get('assess_enabled', False)}（LLM 慢路径评估，需门禁开启）")
            print("inferred 阶梯模式：", pol.get("mode"), "（explicit 本人指令始终可用；off 拒绝推断活 / observe 影子记录不执行 / auto 命中规则放行）")
            for r in pol.get("rules", []):
                mark = "启用" if r.get("enabled", True) else "停用"
                print("  [" + mark + "] " + r["id"] + "  " + r.get("name", "") + "  pattern=" + str(r.get("pattern")))
            print("影子记录（观察模式未执行）条数：" + str(len(self.shadow_items)))
            for s in self.shadow_items[-5:]:
                print("  - " + s["title"] + " -> 规则 " + str(s.get("matched_rules")))
            try:
                lines = pg.AUDIT_PATH.read_text(encoding="utf-8").splitlines()[-5:] if pg.AUDIT_PATH.exists() else []
                if lines:
                    print("最近 5 条审计记录：")
                    for ln in lines:
                        print("  " + ln[:180])
            except Exception:
                pass
            return

        if parts and parts[0] == "/mode":
            if len(parts) < 2 or parts[1] not in ("auto", "observe", "off"):
                print("用法：/mode auto | /mode observe | /mode off")
                return
            pol["mode"] = parts[1]
            pol["version"] = int(pol.get("version", 1)) + 1
            pg.save_policy(pol)
            self.policy = pol
            pg.append_audit({"kind": "policy_mode", "mode": pol["mode"], "version": pol["version"]})
            revoked = self._revalidate_all_mandates()
            print("已切换 inferred 模式为 " + pol["mode"] + "（策略版本升至 v" + str(pol["version"]) + "）")
            if revoked:
                print("重验后暂停授权的旧工单：\n  " + "\n  ".join(revoked))
            return

        if parts and parts[0] == "/rule":
            if len(parts) < 3 or parts[2] not in ("on", "off"):
                print("用法：/rule <规则id> on|off")
                return
            rid, on_off = parts[1], parts[2]
            found = False
            for r in pol.get("rules", []):
                if r["id"] == rid:
                    r["enabled"] = (on_off == "on")
                    found = True
            if not found:
                print("找不到规则：" + rid)
                return
            pol["version"] = int(pol.get("version", 1)) + 1
            pg.save_policy(pol)
            self.policy = pol
            pg.append_audit({"kind": "policy_rule", "rule_id": rid, "enabled": on_off == "on", "version": pol["version"]})
            revoked = self._revalidate_all_mandates()
            print("规则 " + rid + " 已" + ("启用" if on_off == "on" else "停用") + "（版本 v" + str(pol["version"]) + "）")
            if revoked:
                print("重验后暂停授权的 inferred 工单：\n  " + "\n  ".join(revoked))
            return

        if parts and parts[0] == "/mandate":
            target = parts[1].lstrip("#") if len(parts) > 1 else ""
            ids = [target] if target else sorted(self.workers.keys(), key=lambda x: int(x) if x.isdigit() else 999)
            for wid in ids:
                w = self.workers.get(wid)
                if not w:
                    print("工人 #" + wid + " 不存在。")
                    continue
                ok, why = pg.revalidate_mandate(w.get("mandate"), self.policy)
                m = w.get("mandate") or {}
                print("工人 #" + wid + " Mandate [" + m.get("mandate_id", "") + "] 强度=" + str(m.get("strength")) + " 当前有效=" + str(ok) + "(" + why + ")")
                print("  scope（授权范围描述）:", m.get("scope"))
                print("  依据:", m.get("basis"))
            return

        if parts and parts[0] == "/authorize":
            if len(parts) < 2:
                print("用法：/authorize <工人编号> [新的授权范围描述...]（例如 /authorize 1 授权修改登录模块前端与后端接口；不带文字则恢复 explicit 授权保留原范围）")
                return
            wid = parts[1].lstrip("#")
            w = self.workers.get(wid)
            if not w:
                print("工人 #" + wid + " 不存在。")
                return
            m = dict(w.get("mandate") or pg.legacy_mandate(w.get("title", "")))
            if len(parts) > 2:
                m["scope"] = " ".join(parts[2:])[:500]
            m["strength"] = "explicit"
            m["authorized_by"] = "human"
            m["policy_version"] = self.policy.get("version", 1)
            m["basis"] = dict(m.get("basis") or {}, human_note="用户本人执行 /authorize 确认/扩大授权")
            w["mandate"] = m
            pg.append_audit({"kind": "human_authorize", "worker_id": wid, "scope": m["scope"], "mandate_id": m.get("mandate_id")})
            self.save_state()
            print("已为工人 #" + wid + " 签发本人 explicit 授权，Mandate scope = " + m["scope"])
            return

        print("未知策略命令。")

    def handle_model_command(self, line: str) -> None:
        parts = line.split()
        try:
            models = list_codex_models(self.codex) or ["gpt-6.3-astra", "gpt-6.2-sol"]
        except Exception:
            models = ["gpt-6.3-astra", "gpt-6.2-sol"]
        with self.cfg_lock:
            if len(parts) >= 2 and parts[1] in ("router", "main", "主", "worker", "工"):
                is_r = parts[1] in ("router", "main", "主")
                key = "router_model" if is_r else "worker_model"
                label = "主会话（只读总管）" if is_r else "工作会话（工人）"
                self.cfg[key] = parts[2] if len(parts) == 3 else pick_model(label, models, self.cfg[key])
            else:
                print(f"当前模型：主会话 = {self.cfg['router_model']} | 工人 = {self.cfg['worker_model']}")
                sel = input("要改哪个？ 1) 主会话  2) 工人  3) 两个都改  (回车取消): ").strip()
                if sel not in ("1", "2", "3"):
                    return
                if sel in ("1", "3"):
                    self.cfg["router_model"] = pick_model("主会话（只读总管）", models, self.cfg["router_model"])
                if sel in ("2", "3"):
                    self.cfg["worker_model"] = pick_model("工作会话（工人）", models, self.cfg["worker_model"])
            write_json(CONFIG_PATH, self.cfg)
        print(f"已更新并保存：主会话={self.cfg['router_model']}，工人={self.cfg['worker_model']}（下一轮生效）")

    def shutdown(self) -> None:
        if getattr(self, "_shutdown_complete", False):
            return
        self._shutdown_complete = True
        if self.outbox is not None:
            self.outbox.close()
        self.stop_event.set()
        self.executor.shutdown(wait=False, cancel_futures=True)
        self.router_exec.shutdown(wait=False, cancel_futures=True)
        self.wd_exec.shutdown(wait=False, cancel_futures=True)
        with self.run_lock:
            runs = list(self.active_runs.values())
            self.active_runs.clear()
            rs = self.router_server
            self.router_server = None
        for r in runs:
            r["srv"].close()
        if rs is not None:
            rs.close()
        if self.wd_server is not None:
            self.wd_server.close()
            self.wd_server = None
        if self.bg_jobs is not None:
            self.bg_jobs.shutdown_all()
        self.save_state()
        if getattr(self, "store", None) is not None:
            self.store.close()


def self_test() -> None:
    import tempfile
    global STATE_DIR
    orig_dir = STATE_DIR
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp_p = Path(tmp)
        STATE_DIR = tmp_p / "states"
        try:
            proj = tmp_p / "proj"
            proj.mkdir()
            fake_srv = FakeServer()
            cfg = dict(DEFAULTS, router_model="r", worker_model="w")
            sa = SuperAgent(proj, cfg, "codex")
            sa.router_server = fake_srv

            # 1. Astra 来源（human=False）对正在运行的工人 continue 也走 steer
            sa.workers["1"] = {"title": "活1", "status": "running", "thread_id": "t1", "cwd": str(proj), "branch": "",
                               "report": "", "inbox": [], "run_seq": 1, "run_human": False}
            sa.active_runs["1"] = {"srv": fake_srv, "seq": 1, "tid": "t1", "turn_id": "turn-1"}
            sa.dispatch_existing("1", "Astra追加：先改登录模块", human=False, delivery_id="msg-001")
            assert fake_srv.steered == [("t1", "turn-1", "Astra追加：先改登录模块")], fake_srv.steered
            assert sa.workers["1"]["inbox"] == [], "steer 后不应产生提示词排队"
            assert sa.deliveries["msg-001"]["state"] == "steered"

            # 2. 真实重启后同 delivery_id 不重发
            sa2 = SuperAgent(proj, cfg, "codex")
            sa2.router_server = fake_srv
            sa2.active_runs["1"] = {"srv": fake_srv, "seq": 1, "tid": "t1", "turn_id": "turn-1"}
            sa2.dispatch_existing("1", "Astra追加：先改登录模块", human=False, delivery_id="msg-001")
            assert len(fake_srv.steered) == 1, f"重启后已投递消息不应重发：{fake_srv.steered}"

            # 3. 空闲工人的任务进入槽位缓冲后同 ID 去重
            sa2.workers["2"] = {"title": "活2", "status": "idle", "thread_id": None, "cwd": "", "branch": "",
                                "report": "", "inbox": [], "run_seq": 0, "run_human": False}
            sa2.pump_queue = lambda: None  # 模拟槽位满不启动
            sa2.dispatch_existing("2", "排队任务B", human=False, delivery_id="msg-002")
            sa2.dispatch_existing("2", "排队任务B", human=False, delivery_id="msg-002")
            assert len(sa2.workers["2"]["inbox"]) == 1
            sa.stop_event.set()
            sa.shutdown()
            sa2.stop_event.set()
            sa2.shutdown()
        finally:
            STATE_DIR = orig_dir
    mi = pg.mandate_instructions({"strength": "inferred", "scope": "只改按钮样式"})
    assert "dropped" in mi and "只改按钮样式" in mi
    print("SELF-TEST PASSED（Astra 指令 steer / 无 queue / 重启防重 / 官方 Mandate 文字约束注入）")


def self_test() -> None:
    """内置自检（不调模型、零 Token）：验证 steer 投递去重、重启防重、槽位缓冲去重与 Mandate 文字约束注入。"""
    import tempfile
    orig_policy_path = pg.POLICY_PATH
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp_p = Path(tmp)
        pg.POLICY_PATH = tmp_p / "policy.json"
        proj = tmp_p / "proj"
        proj.mkdir()
        fake_srv = FakeServer()
        cfg = dict(DEFAULTS, router_model="r", worker_model="w", wd_model_enabled=False)
        try:
            sa_obj = SuperAgent(proj, cfg, "codex")
            sa_obj.outbox = Outbox(store=sa_obj.store, channel=_NullChannel())
            sa_obj.router_server = fake_srv

            # 1. Astra 来源（human=False）对运行中工人 continue 也走 steer
            sa_obj.workers["1"] = {"title": "活1", "status": "running", "thread_id": "t1", "cwd": str(proj), "branch": "",
                                   "report": "", "inbox": [], "run_seq": 1, "run_human": False}
            sa_obj.active_runs["1"] = {"srv": fake_srv, "seq": 1, "tid": "t1", "turn_id": "turn-1"}
            sa_obj.dispatch_existing("1", "Astra追加：先改登录模块", human=False, delivery_id="msg-001")
            assert fake_srv.steered == [("t1", "turn-1", "Astra追加：先改登录模块")], fake_srv.steered
            assert sa_obj.workers["1"]["inbox"] == [], "steer 后不应产生提示词排队"
            assert sa_obj.deliveries["msg-001"]["state"] == "steered"

            # 2. 真实重启后同一 delivery_id 不重发（验证 SQLite 账本持久化生效）
            sa_obj.shutdown()
            sa_obj2 = SuperAgent(proj, cfg, "codex")
            sa_obj2.outbox = Outbox(store=sa_obj2.store, channel=_NullChannel())
            sa_obj2.router_server = fake_srv
            sa_obj2.active_runs["1"] = {"srv": fake_srv, "seq": 1, "tid": "t1", "turn_id": "turn-1"}
            sa_obj2.dispatch_existing("1", "Astra追加：先改登录模块", human=False, delivery_id="msg-001")
            assert len(fake_srv.steered) == 1, f"重启后已投递消息不应重发：{fake_srv.steered}"

            # 3. 空闲工人的任务进入槽位缓冲后同 ID 去重
            sa_obj2.workers["2"] = {"title": "活2", "status": "idle", "thread_id": None, "cwd": "", "branch": "",
                                    "report": "", "inbox": [], "run_seq": 0, "run_human": False}
            sa_obj2.pump_queue = lambda: None
            sa_obj2.dispatch_existing("2", "排队任务B", human=False, delivery_id="msg-002")
            sa_obj2.dispatch_existing("2", "排队任务B", human=False, delivery_id="msg-002")
            assert len(sa_obj2.workers["2"]["inbox"]) == 1

            # 4. 9 条极简命令收敛 + 队列默认模型
            cnt = sum(len(items) for _, items in COMMAND_GROUPS)
            assert cnt == 9, f"日常命令应为 9 条，实际 {cnt}"
            sa_obj2.shutdown()
        finally:
            pg.POLICY_PATH = orig_policy_path

    mi = pg.mandate_instructions({"strength": "inferred", "scope": "只改按钮样式"})
    assert "dropped" in mi and "只改按钮样式" in mi
    print("SELF-TEST PASSED（Astra steer / 无 queue 提示词积压 / SQLite重启防重 / Mandate注入 / 9条命令）")


class FakeServer:
    def __init__(self):
        self.steered = []
        self.interrupted = []
    def is_alive(self): return True
    def steer(self, tid, turn_id, text): self.steered.append((tid, turn_id, text))
    def interrupt(self, tid, turn_id): self.interrupted.append((tid, turn_id))
    def close(self): pass
    def close_except(self, p): return []


class _NullChannel:
    def send(self, item): return "ok"


def main() -> None:
    parser = argparse.ArgumentParser(description="SuperAgent（长期主会话 + 默认 queue 排队 + steer 插话 + 极简命令）")
    parser.add_argument("--project", default=".", help="项目目录，默认当前工作目录")
    parser.add_argument("--self-test", action="store_true", help="运行本地自检（不调用模型）")
    parser.add_argument("--serve", action="store_true", help="启动本地 HTTP 后端服务供 GUI 连接（不进入终端输入循环）")
    parser.add_argument("--host", default="127.0.0.1", help="--serve 模式监听地址，默认 127.0.0.1")
    parser.add_argument("--port", type=int, default=8765, help="--serve 模式监听端口，默认 8765")
    args = parser.parse_args()

    if args.self_test:
        self_test()
        return

    project = Path(args.project).resolve()
    project.mkdir(parents=True, exist_ok=True)
    codex_bin = resolve_codex_bin()
    if args.serve:
        cfg = read_json(CONFIG_PATH, {})
        for k, v in DEFAULTS.items():
            cfg.setdefault(k, v)
        if not cfg.get("router_model"):
            cfg["router_model"] = "gpt-6.3-astra"
        if not cfg.get("worker_model"):
            cfg["worker_model"] = "gpt-6.2-sol"
        write_json(CONFIG_PATH, cfg)
    else:
        cfg = load_config(codex_bin)

    if args.serve:
        from gui_api import GuiApiServer
        app = SuperAgent(project, cfg, codex_bin)
        app.ensure_outbox()
        t = threading.Thread(target=app.coordinator_loop, daemon=True, name="coordinator")
        t.start()
        api = GuiApiServer(app, host=args.host, port=args.port)
        api.start()
        print(f"=== SuperAgent GUI 后端服务已启动: http://{args.host}:{api.port} ===", flush=True)
        print(f"项目：{project}  | 接口文档见 README.md《开发 GUI 对接指南》", flush=True)
        try:
            while True:
                time.sleep(1)
        except (KeyboardInterrupt, SystemExit):
            pass
        finally:
            api.stop()
            app.shutdown()
        return

    app = SuperAgent(project, cfg, codex_bin)
    try:
        app.run()
    finally:
        app.shutdown()


if __name__ == "__main__":
    main()
