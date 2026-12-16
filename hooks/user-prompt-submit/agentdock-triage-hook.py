#!/usr/bin/env python
"""UserPromptSubmit hook: judge, BEFORE every turn, whether AgentDock is needed.

Reads the hook JSON from stdin, runs AgentDock's deterministic local triage
(no model calls, no budget), and prints a short text block that the host
injects as context so the assistant cannot silently skip the decision.

Design rules:
  * Never blocks the prompt (always exit 0).
  * Any failure degrades to empty output; a broken hook must never break chat.
  * Every decision is appended to ~/.agentdock/triage-hook-events.jsonl so
    "did this turn actually go through the judgment?" is auditable.

Configure AGENTDOCK_HOME to your clone location; by default the repo root is
inferred from this file's position (<repo>/hooks/user-prompt-submit/).
"""
from __future__ import annotations

import datetime
import json
import os
import sys
from pathlib import Path

ROOT = Path(os.environ.get("AGENTDOCK_HOME") or Path(__file__).resolve().parents[2])
LOG = Path.home() / ".agentdock" / "triage-hook-events.jsonl"


def _now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _emit(text: str) -> None:
    if text:
        sys.stdout.write(text)
    sys.stdout.flush()


def _audit(rec: dict) -> None:
    try:
        rec["ts"] = _now()
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def main() -> None:
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", "replace")
        payload = json.loads(raw) if raw.lstrip().startswith("{") else {}
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}

    prompt = (payload.get("prompt") or payload.get("message")
              or payload.get("user_prompt") or payload.get("text") or "")
    prompt = str(prompt).strip()
    # slash commands / empty prompts: inject nothing
    if not prompt or prompt.startswith("/"):
        return

    try:
        sys.path.insert(0, str(ROOT))
        import triage as tri
        from settings import load_config
        cfg = load_config(ROOT)
        res = tri.triage(prompt, cfg)
    except Exception as exc:
        _audit({"error": str(exc)[:200], "prompt_head": prompt[:100]})
        return

    decision = str(res.get("decision") or "general")
    need = bool(res.get("need_plugin"))
    reason = str(res.get("reason") or "")[:300]
    plan = res.get("plan") or {}
    tasks = plan.get("tasks") or []
    kinds = "、".join(str(t.get("kind")) for t in tasks[:8])
    warnings = plan.get("warnings") or []

    lines = [
        "【AgentDock 分诊钩子｜本轮需求已自动判定，禁止跳过判断】",
        "decision=%s | need_plugin=%s | template=%s" % (
            decision, need, res.get("template_id") or plan.get("template") or "-"),
        "分诊理由：%s" % reason,
    ]
    if tasks:
        lines.append("计划：%d 个任务（%s）；模板=%s；警告=%s" % (
            len(tasks), kinds or "-", plan.get("template") or "-",
            "；".join(str(w) for w in warnings[:2]) or "无"))
    if need:
        lines += [
            "【强制流程】本轮判定为需要 AgentDock：必须按分诊结论走插件，不得由通用助手直接完成工程任务。",
            "1) 本结论即 agentdock_triage 的结果，无需重复分诊；",
            "2) template → agentdock_preview 再 agentdock_run；workflow（含 agent_edit）→ 展示/确认计划后 agentdock_run；",
            "3) agentdock_run 返回后按 owner_acceptance 验收 report.md、edit_*.diff.txt 与产物，质量过关才汇总交付。",
        ]
    else:
        lines.append("本轮判定不需要 AgentDock：由通用助手直接处理，不要调用插件。")

    _audit({"decision": decision, "need_plugin": need, "task_count": len(tasks),
            "template": res.get("template_id") or plan.get("template"),
            "prompt_head": prompt[:100]})
    _emit("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
