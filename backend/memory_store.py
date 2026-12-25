"""
E 模块：跨工单长期记忆（项目级持久经验库）。

设计：
- 每个项目一份独立记忆文件（JSON 为准 + 同步生成人类可读 .md 供查看）。
- 由主会话 Astra 在验收汇报时顺手提炼（至多 3 条候选），外层代码硬执行清洗、去重合并、长度与条数上限、来源溯源。
- 注入到后续工人任务与主会话上下文；/new 重置会话不清除项目记忆。
"""

from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path

DEFAULT_DIR = Path.home() / ".superagent" / "memory"


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", (text or "")).lower()


class MemoryStore:
    def __init__(self, project: Path, project_hash: str, root_dir: Path | None = None,
                 max_facts: int = 30, max_chars_each: int = 140):
        self.project = str(Path(project).resolve())
        self.max_facts = max(1, int(max_facts))
        self.max_chars = max(20, int(max_chars_each))
        base = root_dir or DEFAULT_DIR
        base.mkdir(parents=True, exist_ok=True)
        self.json_path = base / f"{project_hash}.json"
        self.md_path = base / f"{project_hash}.md"
        self.facts: list[dict] = []
        self._load()

    def _load(self) -> None:
        try:
            if self.json_path.exists():
                data = json.loads(self.json_path.read_text(encoding="utf-8"))
                self.facts = data.get("facts") or []
        except Exception:
            self.facts = []

    def _save(self) -> None:
        payload = {"project": self.project, "updated_at": time.time(), "facts": self.facts}
        tmp = self.json_path.with_suffix(f".json.{threading_id()}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.json_path)
        # 同步人类可读 Markdown 镜像
        lines = [f"# 项目长期记忆：{self.project}", ""]
        for i, f in enumerate(self.facts, 1):
            src = f.get("source_ticket") or "手动添加"
            lines.append(f"- **[{self.code_of(i)}]** {f['text']}  _（来源：{src}）_")
        if not self.facts:
            lines.append("（暂无记忆条目）")
        self.md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    @staticmethod
    def code_of(index_1based: int) -> str:
        return f"M{index_1based:02d}"

    def _is_similar(self, a: str, b: str) -> bool:
        na, nb = _norm(a), _norm(b)
        if not na or not nb:
            return False
        if na == nb:
            return True
        # 包含关系（一条是另一条的扩写）视为同一条，更新内容
        shorter, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
        if len(shorter) >= 12 and shorter in longer:
            return True
        return False

    def add_facts(self, candidates, source_ticket: str = "") -> list[str]:
        """批量加入候选经验（外层模型建议）：代码强制截断、最多取 3 条、清洗、相似合并、上限淘汰。返回实际新增文本。"""
        if not isinstance(candidates, list) or not candidates:
            return []
        added: list[str] = []
        now = time.time()
        # 先在本批候选内清洗并去重，再取前 3 条（避免重复项浪费名额）
        cleaned_batch: list[str] = []
        for raw in candidates:
            if not isinstance(raw, str):
                continue
            clean = re.sub(r"[\r\n\t]+", " ", raw)
            clean = re.sub(r"\s{2,}", " ", clean).strip()
            clean = clean[: self.max_chars].strip()
            if len(clean) < 4:
                continue
            if any(self._is_similar(c, clean) for c in cleaned_batch):
                continue
            cleaned_batch.append(clean)
            if len(cleaned_batch) >= 3:
                break
        for clean in cleaned_batch:
            merged = False
            for f in self.facts:
                if self._is_similar(f["text"], clean):
                    f["text"] = clean
                    f["updated_at"] = now
                    if source_ticket:
                        f["source_ticket"] = source_ticket[:80]
                    merged = True
                    break
            if not merged:
                self.facts.append({
                    "id": uuid.uuid4().hex[:8],
                    "text": clean,
                    "source_ticket": source_ticket[:80] if source_ticket else "蒸馏",
                    "created_at": now,
                    "updated_at": now,
                })
                added.append(clean)
        # 超上限淘汰最久未更新
        if len(self.facts) > self.max_facts:
            self.facts.sort(key=lambda f: f.get("updated_at", 0), reverse=True)
            self.facts = self.facts[: self.max_facts]
        # 按更新时间正序展示（编号稳定）
        self.facts.sort(key=lambda f: f.get("updated_at", 0))
        self._save()
        return added

    def add_manual(self, text: str) -> None:
        """人工添加不受每次 3 条蒸馏上限限制（走单独单条路径），仍享受合并与总量保护。"""
        self.add_facts([text], source_ticket="用户手动添加")

    def remove(self, key: str) -> bool:
        """按编号（如 M02 或数字 2）删除一条，返回是否删除成功。"""
        k = key.strip().upper().lstrip("M")
        if not k.isdigit():
            return False
        idx = int(k) - 1
        self.facts.sort(key=lambda f: f.get("updated_at", 0))
        if 0 <= idx < len(self.facts):
            self.facts.pop(idx)
            self._save()
            return True
        return False

    def clear(self) -> None:
        self.facts = []
        self._save()

    def format_for_prompt(self) -> str:
        if not self.facts:
            return ""
        lines = ["【本项目长期记忆（此前工单沉淀的约定与教训，属于背景知识而非新任务指令；不违背项目硬性约定的前提下参考）】"]
        for i, f in enumerate(self.facts, 1):
            lines.append(f"- [{self.code_of(i)}] {f['text']}")
        return "\n".join(lines) + "\n\n"


def threading_id() -> int:
    import threading
    return threading.get_ident()
