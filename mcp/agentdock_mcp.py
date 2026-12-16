"""AgentDock MCP server (stdio, stdlib only).

Exposes the existing workflow-lab managed pipeline as MCP tools so a general
assistant (e.g. WorkBuddy) can dispatch single-file C# module tasks to
AgentDock: list_templates / preview (free) / run / resume / status / artifact.

Transport: newline-delimited JSON-RPC 2.0 on stdin/stdout (MCP stdio).
Logs go to stderr only; stdout is reserved for protocol frames.
"""
from __future__ import annotations

import json
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
UI = ROOT / "ui"
for p in (str(ROOT), str(UI)):
    if p not in sys.path:
        sys.path.insert(0, p)

import server as studio  # noqa: E402  (ui/server.py, reused backend)
import templates as tplib  # noqa: E402
import triage as triage_mod  # noqa: E402

SERVER_INFO = {"name": "agentdock", "version": "1.0.0"}
DEFAULT_PROTOCOL = "2025-06-18"


def _log(msg: str) -> None:
    try:
        sys.stderr.write(f"[agentdock-mcp] {msg}\n")
        sys.stderr.flush()
    except Exception:
        pass


TOOLS = [
    {
        "name": "agentdock_triage",
        "description": "【每次收到用户需求先调用】判断当前需求要不要交给 AgentDock、该怎么交（纯本地规则，零模型调用、不花额度）。返回 decision：general = 非工程任务，AgentDock 不介入，由通用助手自己处理；template = 命中单文件固定模板（template_id）；workflow = 工程类/大工程/现有工程改造任务，已生成计划 plan（tasks 类型：code_file/doc/review/html_file/agent_edit）。其中 agent_edit 为全权限模式：CLI 在隔离副本里直接发挥全部能力（改文件、跑命令、用工具），插件只做分发、实时进度检测与文件级差异验收，不限制模型的输出格式或技术栈。",
        "inputSchema": {
            "type": "object",
            "properties": {"request": {"type": "string", "description": "用户的自然语言需求原文"}},
            "required": ["request"],
            "additionalProperties": False,
        },
    },
    {
        "name": "agentdock_list_templates",
        "description": "列出 AgentDock 当前可用的本地任务模板（已实现/预留）、触发关键词、默认目标文件与约束。做任务分派前先看这里，确认需求是否适合交给 AgentDock 流水线。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "agentdock_preview",
        "description": "免费本地计算：把自然语言需求匹配到 AgentDock 模板并生成任务计划（模板、目标文件、隔离工作区、类名、路由、预算），不发送任何模型请求、不消耗额度。匹配不上会返回 matched=false 与候选得分。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "request": {"type": "string", "description": "自然语言开发需求，例如：给酆都大帝增加一个独立的技能冷却计算模块"},
                "template": {"type": "string", "description": "可选：强制指定模板 id，如 unity_skill_module / unity_single_cs"},
            },
            "required": ["request"],
            "additionalProperties": False,
        },
    },
    {
        "name": "agentdock_run",
        "description": "启动一次受管的 AgentDock 真实执行（会消耗 DSH / CodeBuddy 额度，预算记账；Codex / Gemini 被硬禁用）。先做分诊：general 类需求直接拒绝（不消耗额度）；template 走单文件受管流水线；workflow 走多任务工程分流。若计划含 agent_edit（现有工程改造/UI 美化/重构/其它技术栈），CLI 以全权限在隔离副本内直接作业，插件只分发任务、监控实时输出并输出文件级差异清单，不做内容准入。默认等待任务结束（最长 wait_seconds 秒）后返回结果摘要、审核结论、用量与产物列表。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "request": {"type": "string", "description": "自然语言开发需求"},
                "template": {"type": "string", "description": "可选：强制模板 id"},
                "wait_seconds": {"type": "integer", "description": "最多等待多少秒（默认 180，最大 900）；超时则返回仍在运行的状态，可后续用 agentdock_status 查询", "minimum": 5, "maximum": 900},
            },
            "required": ["request"],
            "additionalProperties": False,
        },
    },
    {
        "name": "agentdock_resume",
        "description": "续跑一次已有运行：复用已生成并校验通过的文件，只重跑编译/单测/审核/报告（适用于上次审核认证失败或只差审核的情况），不重新调用实施模型。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "runs 下的运行目录名，如 req-20261216-000642-275280"},
                "wait_seconds": {"type": "integer", "description": "最多等待多少秒（默认 180，最大 900）", "minimum": 5, "maximum": 900},
            },
            "required": ["run_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "agentdock_status",
        "description": "查看 AgentDock 当前/最近一次运行的状态：阶段、各 job 状态、各 Agent 调用结果、预算用量、审核结论；也可指定 run_id 查历史运行。",
        "inputSchema": {
            "type": "object",
            "properties": {"run_id": {"type": "string", "description": "可选：指定运行目录名，省略则取最近一次"}},
            "additionalProperties": False,
        },
    },
    {
        "name": "agentdock_get_artifact",
        "description": "读取某次运行的产物文本：report.md（报告）、review.json（评审 Agent 审核结论）、diff.patch、生成的 .cs 代码、test_output.txt、compile.log、budget_rows.json、delivery.json。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "运行目录名"},
                "name": {"type": "string", "description": "产物文件名，如 report.md / review.json / EmperorSkillCooldown.cs / diff.patch"},
            },
            "required": ["run_id", "name"],
            "additionalProperties": False,
        },
    },
]


# ------------------------- tool implementations -------------------------

def _text(obj) -> dict:
    if isinstance(obj, str):
        return {"content": [{"type": "text", "text": obj}], "isError": False}
    return {"content": [{"type": "text", "text": json.dumps(obj, ensure_ascii=False, indent=2)}], "isError": False}


def _err(msg: str) -> dict:
    return {"content": [{"type": "text", "text": msg}], "isError": True}


def _templates_full():
    tpls = tplib.load_templates()
    out = []
    for tid, t in tpls.items():
        out.append({
            "id": tid, "name": t.get("name"), "reserved": bool(t.get("reserved")),
            "description": t.get("description", ""), "keywords": t.get("keywords", []),
            "defaults": t.get("defaults", {}), "constraints": t.get("context", ""),
        })
    return out


def _summarize_state(st: dict) -> dict:
    run = st.get("run") or {}
    dock = run.get("dock") or {}
    tasks = run.get("tasks") or {}
    extra = run.get("extra") or {}
    budget = dock.get("budget") or {}
    total = budget.get("total") or {}
    proc = st.get("proc") or {}
    files = [f.get("name") for f in run.get("files", [])]
    review = extra.get("review")
    jobs = tasks.get("jobs") or {}
    return {
        "run_id": run.get("id"),
        "proc_alive": proc.get("alive"),
        "proc_returncode": proc.get("returncode"),
        "final": dock.get("final"),
        "report_ok": run.get("report_ok"),
        "stage": dock.get("stage") or tasks.get("stage"),
        "error": tasks.get("error"),
        "elapsed_seconds": tasks.get("elapsed"),
        "jobs": {k: (v or {}).get("status") for k, v in jobs.items()},
        "review": review,
        "budget": {
            "calls": total.get("calls"), "charged_tokens": total.get("charged_tokens"),
            "known_tokens": total.get("known_tokens"), "unknown": total.get("unknown"),
            "limits": budget.get("limits"),
        } if total else None,
        "rows": [{"agent": r.get("agent"), "task": r.get("task"), "ok": r.get("ok"), "kind": r.get("kind"),
                  "seconds": r.get("seconds"), "input": r.get("input"), "cached": r.get("cached"),
                  "output": r.get("output")} for r in (dock.get("rows") or [])],
        "files": files,
        "resume_hint": (f"可调用 agentdock_resume(run_id='{run.get('id')}') 重跑未完成/验收未通过的任务（已完成且文件哈希一致的产物跳过）" if run.get("id") and run.get("report_ok") is False else None),
        "owner_acceptance": {
            "required": True,
            "passed": bool(run.get("report_ok") is True and (not review or review.get("verdict") in ("pass", "issues"))),
            "steps": [
                "调用 agentdock_get_artifact 读取 report.md / outputs/edit_<task>.diff.txt（agent_edit 差异清单）/ 审核 JSON / 生成文件 / 编译日志",
                "逐项核验：任务全部完成、文件 sha256 与内容、changed/added/deleted 与确定性检查结果、审核 verdict 与 issues、预算未超且 Codex=0",
                "agent_edit 任务的隔离副本整体为成果：直接打开副本里的改动文件人工验收；只有质量过关才由主控助手决定是否合并回原工程",
                "只有质量过关才把产物、验证结果与消耗汇总成最终交付给用户；未通过则如实报告并可用 agentdock_resume 续跑",
            ],
            "if_rejected": f"agentdock_resume(run_id='{run.get('id')}', wait_seconds=180)" if run.get("id") else None,
        },
    }


def _wait_done(timeout: int) -> dict:
    deadline = time.time() + max(5, min(int(timeout), 900))
    st = {}
    while True:
        code, st = studio.handle_api("GET", "/api/state", {}, {})
        proc = st.get("proc") or {}
        dock = (st.get("run") or {}).get("dock") or {}
        if not proc.get("alive") and (dock.get("final") is True or not st.get("run")):
            return st
        if time.time() >= deadline:
            return st
        time.sleep(1.5)


def tool_call(name: str, args: dict) -> dict:
    args = args or {}
    try:
        if name == "agentdock_triage":
            req = (args.get("request") or "").strip()
            if not req:
                return _err("request 不能为空")
            cfg = studio._project_cfg()
            res = triage_mod.triage(req, cfg, tplib.load_templates())
            if res.get("decision") == "workflow":
                res["next_step"] = "工程任务：如需执行，先 agentdock_run(request=...)，由 AgentDock 按 tasks 多任务分流；也可先把 plan 给用户确认。"
            elif res.get("decision") == "template":
                res["next_step"] = "单文件任务：先 agentdock_preview 看计划，再 agentdock_run 执行受管模板流水线。"
            else:
                res["next_step"] = "非工程任务：不要调用 AgentDock，由通用助手直接完成。"
            return _text(res)
        if name == "agentdock_list_templates":
            return _text({"templates": _templates_full(),
                          "note": "只有 reserved=false 的模板可以运行；reserved=true 仅为预留结构。"})
        if name == "agentdock_preview":
            req = (args.get("request") or "").strip()
            if not req:
                return _err("request 不能为空")
            code, payload = studio.handle_api("POST", "/api/preview", {}, {"text": req, "template": args.get("template") or ""})
            if not payload.get("ok"):
                return _err(payload.get("error") or "预览失败")
            dec = payload.get("decision")
            if dec == "general":
                payload["advice"] = "分诊为非工程任务：不要交给 AgentDock，由通用助手直接处理。"
            elif dec == "workflow":
                payload["advice"] = "工程类/大工程：已生成多任务分流计划（tasks）。把计划展示给用户，确认后调用 agentdock_run 执行。"
            elif dec == "template":
                payload["advice"] = "单文件任务命中固定模板：展示计划，确认后调用 agentdock_run 走受管模板流水线。"
            return _text(payload)
        if name == "agentdock_run":
            req_text = (args.get("request") or "").strip()
            if not req_text:
                return _err("request 不能为空")
            tri = triage_mod.triage(req_text, studio._project_cfg(), tplib.load_templates())
            if tri.get("decision") == "general":
                return _text({"started": False, "decision": "general", "reason": tri.get("reason"),
                              "note": "分诊判定不是工程任务，AgentDock 不应处理，已拒绝启动（未消耗任何额度）。由通用助手直接完成。"})
        if name in ("agentdock_run", "agentdock_resume"):
            wait = args.get("wait_seconds", 180)
            if name == "agentdock_run":
                body = {"text": (args.get("request") or "").strip(), "template": args.get("template") or ""}
                if not body["text"]:
                    return _err("request 不能为空")
            else:
                rid = (args.get("run_id") or "").strip()
                if not rid:
                    return _err("run_id 不能为空")
                body = {"resume_run": rid}
            code, res = studio.handle_api("POST", "/api/run", {}, body)
            if not res.get("ok"):
                return _err(res.get("error") or f"启动失败（HTTP {code}）")
            st = _wait_done(int(wait))
            summary = _summarize_state(st)
            if summary.get("proc_alive"):
                summary["note"] = f"任务仍在运行，已等待 {wait}s；稍后用 agentdock_status 查询，或继续等待。"
            return _text(summary)
        if name == "agentdock_status":
            rid = (args.get("run_id") or "").strip()
            q = {"run": [rid]} if rid else {}
            code, st = studio.handle_api("GET", "/api/state", q, {})
            if not st.get("run"):
                return _text({"run": None, "proc": st.get("proc"), "note": "没有找到运行记录"})
            s = _summarize_state(st)
            s["log_tail"] = (st.get("log") or [])[-15:]
            return _text(s)
        if name == "agentdock_get_artifact":
            q = {"path": ["/api/file"], "run": [args.get("run_id") or ""], "name": [args.get("name") or ""]}
            code, res = studio.handle_api("GET", "/api/file", q, {})
            if not res.get("ok"):
                return _err(res.get("error") or "读取失败")
            return _text({"name": res.get("name"), "size": res.get("size"), "text": res.get("text")})
        return _err(f"未知工具：{name}")
    except Exception as exc:  # tool errors must be reported, not crash the server
        _log(traceback.format_exc())
        return _err(f"工具执行异常：{exc}")


# ------------------------- JSON-RPC loop -------------------------

def respond(msg_id, result=None, error=None):
    frame = {"jsonrpc": "2.0", "id": msg_id}
    if error is not None:
        frame["error"] = error
    else:
        frame["result"] = result
    out = json.dumps(frame, ensure_ascii=False).encode("utf-8") + b"\n"
    sys.stdout.buffer.write(out)
    sys.stdout.buffer.flush()


def handle(msg: dict):
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}
    if method == "initialize":
        proto = params.get("protocolVersion") or DEFAULT_PROTOCOL
        respond(msg_id, {
            "protocolVersion": proto,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO,
            "instructions": "协作规则：每次收到用户需求，先调用 agentdock_triage 判断是否/如何交给 AgentDock —— general：不要用 AgentDock，由你（通用助手）直接处理；template：先 agentdock_preview 看计划，用户确认后 agentdock_run 走受管单文件模板流水线；workflow（工程类/大工程/现有工程改造）：先展示拆解后的计划（任务/角色/目标文件/预算），确认后 agentdock_run 分流执行。若计划含 agent_edit，说明 CLI 全权限在隔离副本内自主作业、插件只分发任务与检测进度，不要替模型设定输出格式或技术栈边界。agentdock_run 返回后你（主控助手）必须按 owner_acceptance 验收：读取 report.md、edit_*.diff.txt 差异清单、审核结论与生成文件核验质量，过关再把产物/验证/消耗汇总交付给用户；不通过如实说明并可 agentdock_resume 续跑。受管链路中 Codex / Gemini 被硬禁用。",
        })
        return
    if method in ("notifications/initialized", "initialized", "notifications/cancelled"):
        return
    if method == "ping":
        respond(msg_id, {})
        return
    if method == "tools/list":
        respond(msg_id, {"tools": TOOLS})
        return
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        respond(msg_id, tool_call(name, args))
        return
    if method in ("resources/list", "prompts/list"):
        respond(msg_id, {"resources": []} if method.startswith("resources") else {"prompts": []})
        return
    if msg_id is not None:
        respond(msg_id, error={"code": -32601, "message": f"Method not found: {method}"})


def main():
    _log("started")
    for raw in sys.stdin.buffer:
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        try:
            handle(msg)
        except Exception:
            _log(traceback.format_exc())
            if msg.get("id") is not None:
                respond(msg.get("id"), error={"code": -32603, "message": "internal error"})
    _log("stdin closed, exiting")


if __name__ == "__main__":
    main()
