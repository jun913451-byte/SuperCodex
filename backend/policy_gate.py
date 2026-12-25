"""
B（Policy 准入门禁 + 信任阶梯）与 #7（Mandate 工单授权书）—— 严格按 DeepSeek 官方语义。

官方对齐点：
1. Mandate.scope 是文字范围描述（string），不是文件路径数组；Mandate 与 OS 沙箱（danger-full-access）解耦。
2. Strength 由系统按来源判定：explicit=本人直接指令；inferred=模型推断/内部反馈触发。模型不可自报。
3. inferred 阶梯（off / observe / auto）：off 拒绝；observe 影子记录不执行；auto 须命中启用规则。
4. Mandate 不可由普通任务消息（continue/steer）修改；续跑前按当前 Policy 重验（revalidate）依据规则是否仍有效。
5. Mandate 通过 mandateInstructions 注入工人约束（inferred 限规则内单模块小改，超范围须停止上报而非扩权）。
6. 交付把关在规则/人审阅，宿主不做文件级合并锁。
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from pathlib import Path

HOME_DIR = Path.home() / ".superagent"
POLICY_PATH = HOME_DIR / "policy.json"
AUDIT_PATH = HOME_DIR / "policy_audit.jsonl"

DEFAULT_RULES = [
    {
        "id": "web-dev",
        "name": "本地网页与前端功能开发",
        "enabled": True,
        "pattern": r"(网页|前端|页面|组件|样式|css|html|tsx|jsx|vue|react|ui|页面样式|按钮|布局)",
    },
    {
        "id": "bugfix-test",
        "name": "缺陷修复与测试验证",
        "enabled": True,
        "pattern": r"(修复|bug|报错|测试|test|fix|验证|回归)",
    },
    {
        "id": "refactor-doc",
        "name": "小范围重构与文档整理",
        "enabled": False,
        "pattern": r"(重构|refactor|文档|readme|注释|清理)",
    },
]


def default_policy() -> dict:
    return {
        "version": 1,
        "mode": "auto",          # off | observe | auto（控制 inferred 推断候选的阶梯）
        "gate_enabled": False,
        "assess_enabled": False,    # LLM 慢路径语义评估开关（默认 false；需 gate_enabled 也为 true 时对 inferred 生效）     # 准入门禁总开关（纯本地口述场景默认 false 直通；接外部来源后设 true 启用）
        "rules": DEFAULT_RULES,
    }


def threading_ident() -> int:
    import threading
    return threading.get_ident()


def load_policy(path: Path | None = None) -> dict:
    path = path or POLICY_PATH
    pol = None
    try:
        if path.exists():
            pol = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pol = None
    if not pol or not isinstance(pol, dict):
        pol = default_policy()
        save_policy(pol, path)
    pol.setdefault("version", 1)
    pol.setdefault("mode", "auto")
    pol.setdefault("gate_enabled", False)
    pol.setdefault("assess_enabled", False)
    pol.setdefault("rules", [])
    return pol


def save_policy(pol: dict, path: Path | None = None) -> None:
    path = path or POLICY_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading_ident()}.tmp")
    tmp.write_text(json.dumps(pol, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def append_audit(record: dict, path: Path | None = None) -> None:
    path = path or AUDIT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = dict(record, at=time.time())
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def match_rules(policy: dict, text: str) -> list[str]:
    matched = []
    t = (text or "").lower()
    for r in policy.get("rules") or []:
        if not r.get("enabled", True):
            continue
        pat = str(r.get("pattern") or "")
        if not pat:
            continue
        try:
            ok = re.search(pat, text or "", re.I) is not None
        except re.error:
            ok = pat.lower() in t
        if ok:
            matched.append(r["id"])
    return matched


def evaluate_gate(policy: dict, title: str, instruction: str, strength: str) -> dict:
    if not policy.get("gate_enabled", False):
        return {
            "strength": "explicit", "matched_rules": [], "policy_version": policy.get("version", 1),
            "outcome": "accept", "reason": "本地纯口述模式：准入门禁直通放行（gate_enabled=false）",
        }
    matched = match_rules(policy, f"{title}\n{instruction}")
    mode = policy.get("mode", "auto")
    base = {"strength": strength, "matched_rules": matched, "policy_version": policy.get("version", 1)}
    if strength == "explicit":
        return dict(base, outcome="accept", reason="本人明确指令（explicit），直接放行")
    if mode == "off":
        return dict(base, outcome="ignore", reason="策略模式为 off，推断任务（inferred）不放行")
    if not matched:
        return dict(base, outcome="ignore", reason="推断任务（inferred）未命中任何启用的准入规则，按策略拒绝自我扩权")
    if mode == "observe":
        return dict(base, outcome="shadow", reason=f"观察模式：命中规则 {matched}，记录为 would accept 但不实际执行")
    return dict(base, outcome="accept", reason=f"auto 模式：推断任务命中准入规则 {matched}，放行")


def make_mandate(gate: dict, policy: dict, scope_text: str, title: str, human_note: str = "") -> dict:
    scope_str = str(scope_text or title or "本工单任务描述范围内").strip()[:500]
    return {
        "mandate_id": f"m-{uuid.uuid4().hex[:10]}",
        "policy_version": policy.get("version", 1),
        "strength": gate["strength"] if policy.get("gate_enabled", False) else "explicit",
        "scope": scope_str,  # 官方 string 类型：授权业务范围文字描述
        "basis": {
            "rules": gate.get("matched_rules", []),
            "reason": gate.get("reason", ""),
            "human_note": (human_note or "")[:200],
            "task_title": title,
        },
        "created_at": time.time(),
        "authorized_by": "human" if gate["strength"] == "explicit" else "policy-rule",
    }


def legacy_mandate(title: str) -> dict:
    return {
        "mandate_id": f"m-legacy-{uuid.uuid4().hex[:8]}",
        "policy_version": 1,
        "strength": "explicit",
        "scope": str(title or "本工单任务范围内")[:300],
        "basis": {"rules": [], "reason": "历史工单迁移的默认本人授权", "task_title": title},
        "created_at": time.time(),
        "authorized_by": "human",
    }


def revalidate_mandate(mandate: dict | None, policy: dict, current_text: str = "") -> tuple[bool, str]:
    if not mandate:
        return False, "缺少 Mandate 授权书，需先签发授权"
    if mandate.get("strength") == "explicit":
        return True, "explicit 本人授权有效"
    mode = policy.get("mode", "auto")
    if mode == "off":
        return False, f"inferred 授权在策略 off 模式下暂停（当前策略版本 v{policy.get('version')}）"
    enabled_ids = {r["id"] for r in policy.get("rules", []) if r.get("enabled", True)}
    basis_rules = set((mandate.get("basis") or {}).get("rules") or [])
    if not (basis_rules & enabled_ids):
        return False, f"授权依据的规则 {sorted(basis_rules)} 已被禁用或删除（当前策略版本 v{policy.get('version')}），Mandate 失效"
    return True, f"授权依据规则 {sorted(basis_rules & enabled_ids)} 仍有效"


def mandate_instructions(mandate: dict | None) -> str:
    """对齐官方 mandateInstructions：根据授权强度生成工人的范围约束说明。"""
    if not mandate:
        return ""
    scope = str(mandate.get("scope") or "").strip()
    strength = mandate.get("strength", "explicit")
    if strength == "inferred":
        # 官方原版 inferred 语义：仅单模块小改动，公共接口/行为变更/新产品决策/需澄清时停止上报，不扩范围
        return (
            f"【本单 Mandate 授权范围】{scope}\n"
            "【授权强度：inferred（推断性有限授权）】这是有限度的推断授权。请独立核实这确实是授权规则范围内、"
            "单一模块内的小改动；如果涉及公共接口或对外行为变更、新交互、产品方向决策或需要用户拍板的澄清，"
            "请停止并如实汇报为“超出推断授权范围，待确认（dropped）”，不要自行扩大范围。"
        )
    return (
        f"【本单 Mandate 授权范围】{scope}\n"
        "【授权强度：explicit（本人明确授权）】请在上述授权范围内完成工作。后续追加消息不能自动扩大此范围；"
        "如确需超出范围，请先在汇报中说明并等待主会话与用户确认。"
    )
