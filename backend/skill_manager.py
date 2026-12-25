"""
SkillManager：由脚本确定性驱动 Skill 的发现、去重、选择与内容注入。

来源目录（Agent 通用目录 + Codex 专属目录，含系统内置技能子目录与项目本地目录）：
- 项目内：.agents/skills、.codex/skills
- 用户全局：~/.codex/skills、~/.agents/skills
扫描所有含 SKILL.md 的技能目录，解析 name 与 description，按名称合并去重。
选中后由脚本把 SKILL.md 正文连同其资源目录路径直接拼入发给 Astra 的上下文块（不依赖模型自行寻找）。
"""

from __future__ import annotations

import re
from pathlib import Path


def _parse_skill_md(md_path: Path, fallback_name: str) -> tuple[str, str, str]:
    try:
        text = md_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return fallback_name, "", ""
    name = fallback_name
    desc = ""
    m = re.match(r"^\ufeff?---\s*\r?\n(.*?)\r?\n---\s*\r?\n", text, re.S)
    body = text
    if m:
        front = m.group(1)
        nm = re.search(r"^name:\s*(.+)$", front, re.M)
        ds = re.search(r"^description:\s*(.+)$", front, re.M | re.S)
        if nm:
            name = nm.group(1).strip().strip('"').strip("'")
        if ds:
            raw_d = ds.group(1).strip()
            # 处理 YAML 多行折叠符
            raw_d = re.sub(r"^>[+-]?\s*", "", raw_d)
            desc = re.sub(r"\s+", " ", raw_d).strip()[:220]
        body = text[m.end():]
    if not desc:
        # 取正文第一段非标题文字作为简介
        for ln in body.splitlines():
            ln_s = ln.strip()
            if ln_s and not ln_s.startswith("#") and not ln_s.startswith("---"):
                desc = ln_s[:160]
                break
    return name, desc, body.strip()


class SkillManager:
    def __init__(self, project: Path | None = None, extra_roots: list[Path] | None = None):
        self.project = Path(project).resolve() if project else None
        roots: list[tuple[str, Path, int]] = []
        # (来源标签, 目录路径, 优先级数字越小越优先)
        if self.project:
            roots.append(("项目.codex", self.project / ".codex" / "skills", 0))
            roots.append(("项目.agents", self.project / ".agents" / "skills", 1))
        home = Path.home()
        roots.append(("Codex", home / ".codex" / "skills", 2))
        roots.append(("Agent", home / ".agents" / "skills", 3))
        if extra_roots:
            for idx, r in enumerate(extra_roots):
                roots.append(("自定义", Path(r), 10 + idx))
        self.roots = roots
        self.skills: list[dict] = []

    def scan(self) -> list[dict]:
        """扫描并去重：同 skill 名（忽略大小写）只保留最高优先级来源的一份。"""
        by_key: dict[str, dict] = {}
        for label, root, prio in self.roots:
            if not root.is_dir():
                continue
            md_files = sorted(root.rglob("SKILL.md"), key=lambda p: str(p).count("\\") + str(p).count("/"))
            # 避免 SKILL.md 同名嵌套重复：收集所有候选按优先级与目录深度排序
            candidates = sorted(md_files, key=lambda p: (str(p.parent.relative_to(root)).count("/") + str(p.parent.relative_to(root)).count("\\"), str(p)))
            for md in candidates:
                folder = md.parent
                # 跳过 .system 容器本身的假匹配，使用技能目录名
                fname = folder.name
                if fname.lower() == "skills":
                    continue
                name, desc, body = _parse_skill_md(md, fname)
                key = name.strip().lower()
                cand = {
                    "key": key, "name": name, "description": desc, "source": label,
                    "dir": str(folder), "md_path": str(md), "priority": prio, "body": body,
                }
                if key not in by_key or prio < by_key[key]["priority"]:
                    by_key[key] = cand
        self.skills = sorted(by_key.values(), key=lambda s: (s["name"].lower(), s["source"]))
        return self.skills

    def find(self, name_or_index) -> dict | None:
        if not self.skills:
            self.scan()
        s = str(name_or_index).strip()
        if s.isdigit():
            idx = int(s) - 1
            return self.skills[idx] if 0 <= idx < len(self.skills) else None
        key = s.lower()
        for sk in self.skills:
            if sk["name"].lower() == key or sk["key"] == key:
                return sk
        for sk in self.skills:
            if key in sk["name"].lower():
                return sk
        return None

    def build_injection_block(self, selected_keys: list[str]) -> str:
        """脚本把已选 skill 的完整正文与资源路径拼成确定性上下文块。"""
        if not selected_keys:
            return ""
        self.scan()
        lookup = {s["key"]: s for s in self.skills}
        # 兼容按名字选的 key（小写归一）
        parts = ["【已加载 Skill（由系统脚本注入，请严格遵循其中工作流程；附带的脚本/参考文件可到对应目录路径运行或读取）】"]
        found_any = False
        for k in selected_keys:
            sk = lookup.get(str(k).strip().lower())
            if not sk:
                continue
            found_any = True
            body = sk["body"][:16000]
            parts.append(f"=== Skill: {sk['name']}（目录：{sk['dir']}） ===\n{body}")
        return ("\n\n".join(parts) + "\n\n") if found_any else ""
