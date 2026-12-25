"""
GuiApiServer：为 SuperAgent 提供的本地 HTTP 后端接口（纯标准库实现，支持 CORS）。

供用户自研 GUI（网页 / Electron / Tauri / Python 桌面等）直接通过 HTTP 调用驱动 SuperAgent，
无需模拟键盘往命令行黑窗口敲字、也无需解析终端文本。

默认监听 http://127.0.0.1:8765 ，启动方式：superagent --serve [--port 8765]
"""

from __future__ import annotations

import json
import threading
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
from pathlib import Path


def _resolve_user_path(root, raw_path: str) -> Path:
    """解析聊天链接/路径：支持绝对本地路径、file:// URL、项目相对路径、纯文件名在项目内查找。"""
    import re as _re
    from urllib.parse import unquote as _unq
    from urllib.parse import unquote as _unq
    s = str(raw_path or "").strip().strip('"').strip("'")
    # 统一解码 Markdown 解析器或浏览器对路径中的中文/空格做的百分号编码（如 %E6%B5%8B、%20）
    s = _unq(s)
    if s.lower().startswith("file://"):
        s = _unq(s[7:])
        if _re.match(r"^/[A-Za-z]:", s):
            s = s[1:]
        s = s.split("#")[0].split("?")[0]
    else:
        s = _re.sub(r"#L\d+$", "", s)
    p = Path(s)
    if p.is_absolute():
        return p.resolve()
    base = Path(str(root)).resolve()
    cand = (base / s).resolve()
    if cand.exists():
        return cand
    # 纯文件名或简单相对路径在项目内查找匹配文件（忽略依赖目录）
    norm_rel = s.replace("\\", "/")
    for found in base.rglob(s if ("/" not in norm_rel and "\\" not in s) else Path(norm_rel).name):
        parts = set(found.parts)
        if parts & {".git", "node_modules", ".superagent", "__pycache__"}:
            continue
        if "/" not in norm_rel or str(found.relative_to(base)).replace("\\", "/").endswith(norm_rel):
            return found.resolve()
    return cand


def _fs_resolve(root, raw: str) -> dict:
    t = _resolve_user_path(root, raw)
    exists = t.exists()
    is_dir = t.is_dir() if exists else False
    ext = t.suffix.lower().lstrip(".") if t.name else ""
    is_img = ext in ("png", "jpg", "jpeg", "gif", "webp", "svg", "ico", "bmp")
    size = t.stat().st_size if exists and not is_dir else 0
    return {"ok": True, "input": raw, "abs": str(t), "name": t.name or str(t), "ext": ext,
            "exists": exists, "is_dir": is_dir, "is_image": is_img, "size": size}


def _clean_spawn_env():
    import os as _os
    return {k: v for k, v in _os.environ.items() if k.upper() != "ELECTRON_RUN_AS_NODE"}


def _open_default_app(abs_path: str) -> dict:
    import subprocess as _sp
    import shutil as _sh
    env = _clean_spawn_env()
    ext = Path(abs_path).suffix.lower()
    # .md 优先使用 Typora（兼容 Windows 注册表误指向无 .exe 的 bin\typora 脚本的情况）
    if ext in (".md", ".markdown"):
        typ_candidates = []
        w_cli = _sh.which("typora.exe") or _sh.which("typora")
        if w_cli and Path(w_cli).exists() and w_cli.lower().endswith(".exe"):
            typ_candidates.append(w_cli)
        typ_candidates += [
            r"C:\Program Files\Typora\bin\typora.exe",
            r"C:\Program Files\Typora\Typora.exe",
            r"C:\Program Files (x86)\Typora\Typora.exe",
            str(Path.home() / "AppData" / "Local" / "Programs" / "Typora" / "Typora.exe"),
        ]
        for tc in typ_candidates:
            if Path(tc).exists():
                try:
                    _sp.Popen([tc, abs_path], env=env, close_fds=True,
                              creationflags=0x00000008 | 0x00000200 if _sp.__name__ == "subprocess" else 0)
                    return {"ok": True, "opener": "typora", "exe": tc}
                except Exception as e:
                    return {"ok": False, "error": "Typora 启动失败: " + str(e)}
    # 其它文件走 explorer.exe（使用系统默认关联），用干净环境避免 Electron 变量污染
    try:
        _sp.Popen(["explorer.exe", abs_path], env=env, close_fds=True)
        return {"ok": True, "opener": "default-shell"}
    except Exception as e:
        return {"ok": False, "error": "打开失败: " + str(e)}


def _safe_project_path(root, rel_path: str) -> Path:
    base = Path(str(root)).resolve()
    target = Path(str(rel_path or "")).resolve() if Path(str(rel_path or "")).is_absolute() else (base / str(rel_path or "")).resolve()
    if not target.is_relative_to(base):
        raise ValueError("路径越界：只能访问当前项目目录内的文件")
    return target


def _find_editor_cmd(abs_path: str) -> list:
    import shutil as _sh
    code_cli = _sh.which("code")
    if code_cli:
        return [code_cli, abs_path]
    for c in (r"C:\Users\Admin\AppData\Local\Programs\Microsoft VS Code\Code.exe", r"C:\Program Files\Microsoft VS Code\Code.exe"):
        if Path(c).exists():
            return [c, abs_path]
    return [_sh.which("notepad") or r"C:\Windows\System32\notepad.exe", abs_path]


def _fs_list(root, rel: str) -> dict:
    target = _safe_project_path(root, rel)
    if not target.exists() or not target.is_dir():
        return {"ok": False, "error": "目录不存在"}
    skip = {".git", "node_modules", "__pycache__", ".superagent", ".venv", "venv", ".next"}
    base = Path(str(root)).resolve()
    entries = []
    try:
        children = list(target.iterdir())
    except Exception as e:
        return {"ok": False, "error": str(e)}
    for ch in children:
        if ch.name in skip:
            continue
        try:
            st = ch.stat()
            is_dir = ch.is_dir()
            entries.append({
                "name": ch.name, "rel": ch.relative_to(base).as_posix(), "abs": str(ch.resolve()),
                "is_dir": is_dir, "size": 0 if is_dir else st.st_size, "mtime": st.st_mtime,
            })
        except Exception:
            continue
    entries.sort(key=lambda x: (0 if x["is_dir"] else 1, x["name"].lower()))
    entries = entries[:500]
    rel_path_str = "" if target == base else target.relative_to(base).as_posix()
    return {"ok": True, "path": rel_path_str, "items": entries}


def _fs_read(root, rel: str) -> dict:
    target = _resolve_user_path(root, rel)
    if not target.exists() or target.is_dir():
        return {"ok": False, "error": "目标不是文件或不存在"}
    size = target.stat().st_size
    raw = target.read_bytes()[:200 * 1024]
    if b"\x00" in raw[:8192]:
        return {"ok": False, "error": "二进制或图片文件不支持文本预览（可用右键“打开”查看）", "size": size}
    text = raw.decode("utf-8", errors="replace")
    rel_str = target.relative_to(Path(str(root)).resolve()).as_posix()
    return {"ok": True, "name": target.name, "rel": rel_str, "abs": str(target), "size": size,
            "truncated": size > 200 * 1024, "content": text}


def _git_status(root) -> dict:
    import subprocess as _sp
    rdir = str(root)
    p1 = _sp.run(["git", "-C", rdir, "rev-parse", "--is-inside-work-tree"], capture_output=True, text=True, timeout=8)
    if p1.returncode != 0 or "true" not in (p1.stdout or ""):
        return {"ok": True, "is_git": False, "branch": "", "changes": []}
    pb = _sp.run(["git", "-C", rdir, "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, timeout=8)
    branch = (pb.stdout or "").strip() or "HEAD"
    ps = _sp.run(["git", "-C", rdir, "status", "--porcelain"], capture_output=True, text=True, timeout=10)
    changes = []
    for ln in (ps.stdout or "").splitlines():
        if len(ln) < 4:
            continue
        code = ln[:2]
        fpath = ln[3:].strip()
        if " -> " in fpath:
            fpath = fpath.split(" -> ")[-1]
        if len(fpath) >= 2 and fpath[0] == '"' and fpath[-1] == '"':
            fpath = fpath[1:-1]
        try:
            abs_p = (Path(rdir) / fpath).resolve()
            if not abs_p.is_relative_to(Path(rdir).resolve()):
                continue
            changes.append({"code": code, "status": code.strip() or "M", "path": fpath, "rel": fpath, "abs": str(abs_p)})
        except Exception:
            continue
    return {"ok": True, "is_git": True, "branch": branch, "changes": changes[:300]}


class GuiApiServer:
    def __init__(self, app, host: str = "127.0.0.1", port: int = 8765):
        self.app = app
        self.host = host
        self.port = int(port)
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass  # 静默 HTTP 访问日志，保持控制台清爽

            def _cors(self):
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")

            def _send_json(self, obj, status: int = 200):
                data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self._cors()
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except Exception:
                    pass

            def _send_bytes(self, data: bytes, content_type: str):
                self.send_response(200)
                self._cors()
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except Exception:
                    pass

            def _body(self) -> dict:
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    if length <= 0:
                        return {}
                    raw = self.rfile.read(length).decode("utf-8")
                    return json.loads(raw) if raw.strip() else {}
                except Exception:
                    return {}

            def do_OPTIONS(self):
                self.send_response(204)
                self._cors()
                self.end_headers()

            def do_GET(self):
                u = urlparse(self.path)
                path = u.path.rstrip("/") or "/"
                qs = parse_qs(u.query)
                try:
                    if path == "/api/health":
                        self._send_json({"ok": True, "project": str(outer.app.project), "name": "SuperAgent"})
                    elif path == "/api/state":
                        self._send_json({"ok": True, **outer.app.api_state()})
                    elif path == "/api/messages":
                        # 默认不传 since_id 时返回最近 50 条；传了 since_id 则返回 id > since_id 的增量
                        if "since_id" in qs:
                            since_id = int(qs["since_id"][0])
                            msgs = outer.app.api_messages(since_id=since_id, limit=100)
                        else:
                            ob = outer.app.ensure_outbox()
                            with ob.lock:
                                rows = ob.conn.execute(
                                    "SELECT id, purpose, ticket_id, body, status, created_at, sent_at FROM outbox ORDER BY id DESC LIMIT 50"
                                ).fetchall()
                            msgs = [dict(r) for r in reversed(rows)]
                        self._send_json({"ok": True, "messages": msgs})
                    elif path == "/api/skills":
                        def _sk_list():
                            items = outer.app.skill_manager.scan()
                            selected = set(k.lower() for k in outer.app.active_skills)
                            return [{
                                "index": i, "name": s["name"], "description": s["description"],
                                "source": s["source"], "selected": s["key"] in selected,
                            } for i, s in enumerate(items, 1)]
                        self._send_json({"ok": True, "skills": outer.app.call_sync(_sk_list), "active_skills": outer.app.active_skills})
                    elif path == "/api/models":
                        def _m_list():
                            return {
                                "current": {"router": outer.app.cfg.get("router_model"), "worker": outer.app.cfg.get("worker_model")},
                                "available": outer.app.api_list_models_safe(),
                                "efforts": outer.app.api_list_efforts_safe(),
                                "effort": outer.app.cfg.get("reasoning_effort") or "",
                            }
                        self._send_json({"ok": True, **outer.app.call_sync(_m_list)})
                    elif path == "/api/fs/list":
                        rel = (qs.get("path") or [""])[0]
                        self._send_json(_fs_list(outer.app.project, rel))
                    elif path == "/api/fs/read":
                        rel = (qs.get("path") or [""])[0]
                        self._send_json(_fs_read(outer.app.project, rel))
                    elif path == "/api/git/diff":
                        import subprocess as sp
                        import tempfile
                        import time

                        wid = (qs.get("worker_id") or [""])[0]
                        worker = outer.app.workers.get(wid) or {}
                        project = Path(outer.app.project).resolve()
                        cwd = Path(worker.get("cwd") or project).resolve()
                        limit = 500 * 1024
                        deadline = time.monotonic() + 15

                        def git(folder, *args, remaining=limit, codes=(0,)):
                            # Bound Python memory even when Git emits a large patch.
                            timeout = deadline - time.monotonic()
                            if timeout <= 0:
                                raise sp.TimeoutExpired("git", 15)
                            with tempfile.TemporaryFile() as out:
                                result = sp.run(
                                    ["git", "--no-optional-locks", "-c", "core.quotepath=false",
                                     "-c", "core.bigFileThreshold=500k", *args],
                                    cwd=folder, env=_clean_spawn_env(), encoding="utf-8", errors="replace",
                                    stdout=out, stderr=sp.DEVNULL, timeout=min(12, timeout))
                                if result.returncode not in codes:
                                    raise ValueError("无法读取 Git 基线，请检查工人分支和工作目录。")
                                out.seek(0)
                                return out.read(remaining + 1)

                        def worker_patch():
                            if not worker:
                                raise ValueError("工人不存在。")
                            if not worker.get("branch") or not worker.get("cwd") or not (cwd / ".git").exists():
                                raise ValueError("该工人没有独立的 Git 工作区，暂无可比较的变更。")
                            # Include commits since divergence and the worktree's current index and edits.
                            head = git(project, "rev-parse", "--verify", "HEAD").decode().strip()
                            base = git(cwd, "merge-base", head, "HEAD").decode().strip()
                            flags = ("--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-relative")
                            patch = bytearray(git(cwd, "diff", *flags, base, "--"))
                            if len(patch) > limit:
                                return patch, True
                            # merge_worker will add untracked files. Preview without touching the index.
                            names = git(cwd, "ls-files", "--others", "--exclude-standard", "-z")
                            paths = names.split(b"\0")[:-1]
                            partial = len(names) > limit or len(paths) > 80
                            for path_bytes in paths[:80]:
                                name = path_bytes.decode("utf-8", "replace")
                                if time.monotonic() >= deadline or len(patch) >= limit:
                                    return patch, True
                                if (cwd / name).is_dir():
                                    partial = True
                                    continue
                                patch.extend(git(cwd, "diff", "--no-index", *flags, "--", "/dev/null", name,
                                                 remaining=limit - len(patch), codes=(0, 1)))
                            return patch, partial or len(patch) > limit

                        raw, message, truncated = "", "", False
                        try:
                            patch, truncated = worker_patch()
                            raw = patch[:limit].decode("utf-8", "replace")
                            if truncated:
                                message = "仅显示部分变更（最多 500 KB、80 个新增文件）。"
                            elif not raw:
                                message = "没有待合并的变更。"
                        except ValueError as exc:
                            message = str(exc)
                        except sp.TimeoutExpired:
                            message = "读取变更超时，请稍后重试。"
                        except OSError:
                            message = "Git 或工作目录不可用。"
                        self._send_json({"ok": True, "raw": raw, "files": [], "truncated": truncated, "message": message})
                    elif path == "/api/git/status":
                        self._send_json(_git_status(outer.app.project))
                    elif path == "/api/fs/resolve":
                        raw_p = (qs.get("path") or [""])[0]
                        self._send_json(_fs_resolve(outer.app.project, raw_p))
                    elif path == "/api/fs/raw":
                        import mimetypes as _mt
                        raw_p = (qs.get("path") or [""])[0]
                        t = _resolve_user_path(outer.app.project, raw_p)
                        if not t.exists() or t.is_dir() or t.stat().st_size > 25 * 1024 * 1024:
                            self._send_json({"ok": False, "error": "文件不存在或过大"}, status=404)
                        else:
                            ctype = _mt.guess_type(str(t))[0] or "application/octet-stream"
                            if ctype.startswith("text/") or ctype in ("image/svg+xml", "application/json"):
                                ctype += "; charset=utf-8"
                            self._send_bytes(t.read_bytes(), ctype)
                    else:
                        self._send_json({"ok": False, "error": "未知接口路径 " + path}, status=404)
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=500)

            def do_POST(self):
                u = urlparse(self.path)
                path = u.path.rstrip("/")
                body = self._body()
                try:
                    if path == "/api/send":
                        text = str(body.get("text") or "").strip()
                        mode = str(body.get("mode") or "queue")
                        res = outer.app.api_send(text, mode)
                        self._send_json(res, status=200 if res.get("ok") else 400)
                    elif path == "/api/queue/remove":
                        uid = str(body.get("id") or "").strip()
                        self._send_json(outer.app.api_queue_remove(uid))
                    elif path == "/api/queue/edit":
                        uid = str(body.get("id") or "").strip()
                        txt = str(body.get("text") or "")
                        self._send_json(outer.app.api_queue_edit(uid, txt))
                    elif path == "/api/queue/steer":
                        uid = str(body.get("id") or "").strip()
                        self._send_json(outer.app.api_queue_steer_now(uid))
                    elif path == "/api/stop":
                        target = body.get("target")
                        msg = outer.app.api_stop(target)
                        self._send_json({"ok": True, "message": msg})
                    elif path == "/api/quit":
                        self._send_json({"ok": True, "message": "SuperAgent 后端正在退出并清理进程"})
                        import os as _os
                        def _do_quit():
                            import time as _t
                            _t.sleep(0.25)
                            try:
                                outer.app.shutdown()
                            except Exception:
                                pass
                            _os._exit(0)
                        threading.Thread(target=_do_quit, daemon=True).start()
                    elif path == "/api/effort":
                        ef = str(body.get("effort") or "").strip()
                        role = str(body.get("role") or "router").strip()
                        key_name = "worker_effort" if role == "worker" else "router_effort"
                        def _set_ef():
                            outer.app.cfg[key_name] = ef
                            import superagent as _sa
                            cur = _sa.read_json(_sa.CONFIG_PATH, {})
                            cur.update(outer.app.cfg)
                            _sa.write_json(_sa.CONFIG_PATH, cur)
                            return ef
                        val = outer.app.call_sync(_set_ef)
                        self._send_json({"ok": True, "role": role, key_name: val})
                    elif path == "/api/merge":
                        wid = str(body.get("worker_id") or "").strip()
                        if not wid:
                            self._send_json({"ok": False, "error": "缺少 worker_id"}, status=400)
                            return
                        msg = outer.app.api_merge(wid)
                        self._send_json({"ok": True, "message": msg})
                    elif path == "/api/sandbox":
                        mode = str(body.get("mode") or "full").lower()
                        sb_val = "workspace_write_net" if mode in ("web", "workspace") else "danger_full_access"
                        def _set_sb():
                            outer.app.cfg["worker_sandbox"] = sb_val
                            import superagent as _sa
                            cur = _sa.read_json(_sa.CONFIG_PATH, {})
                            cur.update(outer.app.cfg)
                            _sa.write_json(_sa.CONFIG_PATH, cur)
                            return sb_val
                        val = outer.app.call_sync(_set_sb)
                        self._send_json({"ok": True, "worker_sandbox": val})
                    elif path == "/api/fs/write":
                        rel = str(body.get("path") or "")
                        content = body.get("content")
                        if not isinstance(content, str) or len(content.encode("utf-8")) > 1024 * 1024:
                            self._send_json({"ok": False, "error": "内容须为字符串且不超过 1MB"}, status=400)
                            return
                        t = _resolve_user_path(outer.app.project, rel)
                        if not t.parent.exists():
                            self._send_json({"ok": False, "error": "所在目录不存在"}, status=404)
                            return
                        t.write_text(content, encoding="utf-8")
                        self._send_json({"ok": True, "size": len(content.encode("utf-8"))})
                    elif path == "/api/fs/open":
                        rel = str(body.get("path") or "")
                        t = _resolve_user_path(outer.app.project, rel)
                        if not t.exists():
                            self._send_json({"ok": False, "error": "文件不存在"}, status=404)
                        else:
                            res_open = _open_default_app(str(t))
                            self._send_json(res_open, status=200 if res_open.get("ok") else 500)
                    elif path == "/api/fs/reveal":
                        rel = str(body.get("path") or "")
                        t = _resolve_user_path(outer.app.project, rel)
                        if not t.exists():
                            self._send_json({"ok": False, "error": "文件不存在"}, status=404)
                        else:
                            import subprocess as _sp
                            if t.is_dir():
                                _sp.Popen(["explorer.exe", str(t)], env=_clean_spawn_env())
                            else:
                                _sp.Popen(["explorer.exe", "/select," + str(t)], env=_clean_spawn_env())
                            self._send_json({"ok": True})
                    elif path == "/api/fs/editor":
                        rel = str(body.get("path") or "")
                        t = _resolve_user_path(outer.app.project, rel)
                        if not t.exists():
                            self._send_json({"ok": False, "error": "文件不存在"}, status=404)
                        else:
                            import subprocess as _sp
                            cmd = _find_editor_cmd(str(t))
                            _sp.Popen(cmd, env=_clean_spawn_env())
                            self._send_json({"ok": True, "editor": cmd[0]})
                    elif path == "/api/model":
                        role = str(body.get("role") or "")
                        model_name = str(body.get("model") or "").strip()
                        if role not in ("router", "worker") or not model_name:
                            self._send_json({"ok": False, "error": "role 须为 router/worker 且提供 model"}, status=400)
                            return

                        def _set_m():
                            key = "router_model" if role == "router" else "worker_model"
                            with outer.app.cfg_lock:
                                outer.app.cfg[key] = model_name
                            from pathlib import Path as _P
                            # 写回全局 config.json 保持下次启动一致
                            cfg_file = outer.app.store.db_path.parents[1]  # 不用此路径，直接用 CONFIG_PATH
                            import superagent as _sa
                            cur = _sa.read_json(_sa.CONFIG_PATH, {})
                            cur.update(outer.app.cfg)
                            _sa.write_json(_sa.CONFIG_PATH, cur)
                            return {"router": outer.app.cfg.get("router_model"), "worker": outer.app.cfg.get("worker_model")}

                        cur_m = outer.app.call_sync(_set_m)
                        self._send_json({"ok": True, "models": cur_m})
                    else:
                        self._send_json({"ok": False, "error": "未知接口路径 " + path}, status=404)
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=500)

        self.httpd = ThreadingHTTPServer((self.host, self.port), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = None

    def start(self) -> None:
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True, name="gui-api-http")
        self.thread.start()

    def stop(self) -> None:
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass
