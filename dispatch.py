"""Independent command-line entry for AgentDock templates.

Preview is the default (zero model calls). Add --run to execute through the
managed M1 runner. The same backend is intended to be reused by a future
AgentDock input box; no Codex chat or Codex CLI is involved.
"""
import argparse
import importlib.util
import json
from datetime import datetime
from pathlib import Path

import templates as tplib
import triage as tri_module
from clients import setup_path
from events import write_json
from policy import codex_policy, route_for
from settings import load_config, runtime_of

ROOT = Path(__file__).resolve().parent


def build_plan(tid, tpl, text, overrides=None):
    params = dict(tpl.get("defaults") or {})
    overrides = overrides or {}
    for k in ("class_name", "target_file", "namespace", "workspace", "report"):
        if overrides.get(k):
            params[k] = overrides[k]
    if isinstance(overrides.get("params"), dict):
        params.update(overrides["params"])
    return {
        "name": (tpl.get("name") or tid) + " · " + text.strip().replace("\n", " ")[:40],
        "request": text.strip(), "template": tid, "kind": tpl.get("kind"),
        "workspace": params.get("workspace"), "target_file": params.get("target_file"),
        "class_name": params.get("class_name"), "namespace": params.get("namespace"),
        "role": params.get("role", "feature_crud"), "review_role": params.get("review_role", "qa_test"),
        "verify": list(params.get("verify") or ["compile"]), "harness": params.get("harness"),
        "report": params.get("report", ""), "params": params,
        "stages": ["match", "plan", "budget_reserve", "route", "generate", "sandbox_write",
                   "compile", "test", "review", "report"],
    }


def preview(plan, cfg, match):
    rt = runtime_of(cfg)
    b = cfg.get("budget") if isinstance(cfg.get("budget"), dict) else {}
    allow, limit = codex_policy(cfg)
    print("=== 任务计划预览（默认模式，未发送任何模型请求） ===")
    print("模板匹配：%s（方式：%s，得分 %s）" % (match.get("template_id"), match.get("source", "local_keywords"), match.get("score", "-")))
    print("任务名称：%s" % plan["name"])
    print("目标文件：%s" % plan["target_file"])
    print("隔离工作区：%s" % plan["workspace"])
    print("命名空间 / 类名：%s / %s" % (plan["namespace"], plan["class_name"]))
    print("调度策略：mode=%s allow_codex=%s max_codex_calls=%s（Codex 禁止调用）" % (rt.get("mode"), rt.get("allow_codex"), limit))
    print("预算上限：total_calls=%s total_tokens=%s dsh_calls=%s codebuddy_calls=%s task_tokens=%s" % (
        b.get("max_total_calls"), b.get("max_total_tokens"), b.get("max_dsh_calls"),
        b.get("max_codebuddy_calls"), b.get("max_task_tokens")))
    try:
        print("路由：impl role=%s → %s" % (plan["role"], route_for(plan["role"], cfg)))
        if "review" in plan["verify"]:
            print("      review role=%s → %s" % (plan["review_role"], route_for(plan["review_role"], cfg)))
    except ValueError as exc:
        print("路由解析失败：%s" % exc)
    print("阶段：%s" % " → ".join(plan["stages"]))
    print("确认执行请追加 --run")


def execute_plan(plan, cfg, folder=None, resume=False):
    if cfg.get("engine") != "ag2" and importlib.util.find_spec("ag2") is not None:
        cfg = dict(cfg, engine="ag2")
    if folder is None:
        folder = ROOT / "runs" / ("req-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
        folder.mkdir(parents=True, exist_ok=False)
    if not folder.is_dir() or folder.parent != ROOT / "runs":
        print("非法运行目录：%s（必须位于 runs/ 下）" % folder)
        return 2
    write_json(folder / "request.json", {"request": plan["request"], "plan": plan, "entry": "dispatch.py",
                                         "resumed": bool(resume)})
    import m1_runner
    print("运行目录：%s%s" % (folder, "（续跑）" if resume else ""))
    res = m1_runner.run(plan, cfg, folder, resume=resume)
    print("结果：%s" % ("PASS" if res.get("ok") else "FAIL/BLOCKED: " + str(res.get("error"))))
    print("报告：%s" % res.get("report", folder / "report.md"))
    if res.get("review"):
        print("独立审核：%s - %s" % (res["review"].get("verdict"), res["review"].get("summary", "")))
    return 0 if res.get("ok") else 1


def print_workflow_preview(plan, cfg):
    rt = runtime_of(cfg)
    b = cfg.get("budget") if isinstance(cfg.get("budget"), dict) else {}
    print("=== 工程分诊：AgentDock 多任务分流计划（默认模式，未发送任何模型请求） ===")
    print("计划名称：%s" % plan.get("name"))
    print("任务数量：%d 个（模板命中：%s）" % (len(plan.get("tasks") or []), plan.get("template", "workflow_engineering")))
    for t in plan.get("tasks") or []:
        try:
            cands = route_for(t["role"], cfg)
            route_txt = " → ".join(cands) if cands else "(无可用候选，会被阻塞)"
        except ValueError as exc:
            route_txt = "路由错误: %s" % exc
        print("  - %-22s [%s/%s] %s  目标=%s" % (t["id"], t["kind"], t["role"], route_txt, t.get("target") or "-"))
        print("      %s" % (t.get("title") or "")[:70])
        if t.get("depends_on"):
            print("      依赖: %s" % ", ".join(t["depends_on"]))
    for w in plan.get("warnings") or []:
        print("  ⚠ %s" % w)
    edit = any(t.get("kind") == "agent_edit" for t in (plan.get("tasks") or []))
    if edit:
        print("策略：mode=%s allow_codex=%s（Codex 禁止调用）；agent_edit 全权限模式：CLI 在隔离副本内直接发挥全部能力，插件只做分发、实时进度检测与差异验收" % (
            rt.get("mode"), rt.get("allow_codex")))
    else:
        print("策略：mode=%s allow_codex=%s max_codex_calls=%s（Codex 禁止调用；大工程按角色分流给 CodeBuddy 开发 / DSH 审核，本地 Python 负责校验写入与编译）" % (
            rt.get("mode"), rt.get("allow_codex"), b.get("max_codex_calls")))
    print("预算上限：total_calls=%s total_tokens=%s dsh_calls=%s codebuddy_calls=%s task_tokens=%s" % (
        b.get("max_total_calls"), b.get("max_total_tokens"), b.get("max_dsh_calls"),
        b.get("max_codebuddy_calls"), b.get("max_task_tokens")))
    if edit:
        print("资源策略：agent_edit 执行时自动放宽预算/超时上限（不限制 CLI 能力），源工程：%s" % (
            plan.get("source_root") or "AgentDock 工程根目录"))
    print("写入边界：隔离工作区 %s（原工程只读；agent_edit 由 CLI 在副本内自主写入，不做内容准入）" % plan.get("workspace"))
    print("阶段：%s" % " → ".join(plan.get("stages") or []))


def run_workflow(plan, cfg, do_run):
    print_workflow_preview(plan, cfg)
    if not do_run:
        print("确认执行请追加 --run")
        return 0
    folder = ROOT / "runs" / ("req-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    folder.mkdir(parents=True, exist_ok=False)
    plan = dict(plan, workspace=(plan.get("workspace") or "experiments/workflows/<run>").replace("<run>", folder.name))
    write_json(folder / "request.json", {"request": plan.get("request", ""), "plan": plan, "entry": "dispatch.py",
                                         "triage": "workflow"})
    import workflow_runner
    print("运行目录：%s" % folder)
    res = workflow_runner.run(plan, cfg, folder)
    print("结果：%s" % ("PASS" if res.get("ok") else "FAIL/BLOCKED: " + str(res.get("error"))))
    print("报告：%s" % res.get("report"))
    for tid, rv in (res.get("reviews") or {}).items():
        print("审核 %s：%s - %s" % (tid, rv.get("verdict"), rv.get("summary", "")))
    return 0 if res.get("ok") else 1


def main(argv=None):
    setup_path()
    ap = argparse.ArgumentParser(description="AgentDock 独立需求入口（不经过 Codex 聊天）")
    ap.add_argument("request", nargs="?", help="自然语言需求")
    ap.add_argument("--request", dest="request_file", type=Path, help="从文件读取需求文本")
    ap.add_argument("--run", action="store_true", help="真正执行（默认只预览计划）")
    ap.add_argument("--template", help="强制指定模板 id")
    ap.add_argument("--class-name")
    ap.add_argument("--target-file")
    ap.add_argument("--namespace")
    ap.add_argument("--workspace")
    ap.add_argument("--report")
    ap.add_argument("--resume-run", help="续跑既有运行目录（runs/<name>）：复用已接受的生成文件，仅重跑验收/审核/报告")
    ap.add_argument("--list-templates", action="store_true")
    args = ap.parse_args(argv)
    templates = tplib.load_templates()
    if args.list_templates:
        for tid, t in templates.items():
            print("%-18s %s%s" % (tid, t.get("name"), "  [reserved]" if t.get("reserved") else ""))
        return 0
    cfg = load_config(ROOT)
    if args.resume_run:
        import re as _re
        if not _re.fullmatch(r"[A-Za-z0-9_.-]+", args.resume_run):
            print("非法运行目录名：%s" % args.resume_run)
            return 2
        folder = ROOT / "runs" / args.resume_run
        tf = folder / "tasks.json"
        if tf.is_file():
            try:
                kind = json.loads(tf.read_text(encoding="utf-8")).get("kind")
            except ValueError:
                kind = None
            if kind == "workflow":
                rf = folder / "request.json"
                if not rf.is_file():
                    print("缺少 request.json，无法续跑工作流：%s" % folder)
                    return 2
                plan = json.loads(rf.read_text(encoding="utf-8")).get("plan")
                if not isinstance(plan, dict):
                    print("request.json 中缺少计划：%s" % folder)
                    return 2
                print("续跑工程分流运行目录：%s（模板 %s）" % (folder, plan.get("template")))
                import workflow_runner
                res = workflow_runner.run(plan, cfg, folder, resume=True)
                print("结果：%s" % ("PASS" if res.get("ok") else "FAIL/BLOCKED: " + str(res.get("error"))))
                print("报告：%s" % res.get("report"))
                for tid, rv in (res.get("reviews") or {}).items():
                    print("审核 %s：%s - %s" % (tid, rv.get("verdict"), rv.get("summary", "")))
                return 0 if res.get("ok") else 1
        pf = folder / "plan.json"
        if not pf.is_file():
            print("未找到可续跑的计划文件：%s" % pf)
            return 2
        plan = json.loads(pf.read_text(encoding="utf-8"))
        print("续跑运行目录：%s（模板 %s）" % (folder, plan.get("template")))
        return execute_plan(plan, cfg, folder, resume=True)
    text = args.request or ""
    if args.request_file:
        if not args.request_file.is_file():
            print("需求文件不存在：%s" % args.request_file)
            return 2
        text = args.request_file.read_text(encoding="utf-8-sig")
    if not text.strip():
        ap.print_help()
        return 2
    cfg = load_config(ROOT)
    overrides = {k: getattr(args, k) for k in ("class_name", "target_file", "namespace", "workspace", "report")}
    if args.template:
        if args.template not in templates:
            print("未知模板：%s" % args.template)
            return 2
        match = {"matched": True, "template_id": args.template, "source": "cli_arg"}
        tpl = templates[match["template_id"]]
        if tpl.get("reserved"):
            print("模板 %s 为预留模板，尚未实现运行器。" % args.template)
            return 2
        plan = build_plan(args.template, tpl, text, overrides)
        preview(plan, cfg, match)
        if not args.run:
            return 0
        return execute_plan(plan, cfg)
    tri = tri_module.triage(text, cfg, templates)
    if tri.get("decision") == "template":
        tid = tri["template_id"]
        tpl = templates[tid]
        plan = build_plan(tid, tpl, text, overrides)
        preview(plan, cfg, tri.get("match") or {"matched": True, "template_id": tid, "source": "local_keywords"})
        if not args.run:
            return 0
        return execute_plan(plan, cfg)
    if tri.get("decision") == "workflow":
        plan = dict(tri["plan"])
        if overrides.get("workspace"):
            plan["workspace"] = overrides["workspace"]
        return run_workflow(plan, cfg, args.run)
    print("分诊结论：[general] %s" % tri.get("reason"))
    print("该需求不属于工程开发任务（或无法拆出可执行任务），AgentDock 不处理；请由通用助手直接完成。")
    return 3


def run_unmatched(text, templates, cfg, overrides):
    from gateway import ModelGateway
    if cfg.get("engine") != "ag2" and importlib.util.find_spec("ag2") is not None:
        cfg = dict(cfg, engine="ag2")
    folder = ROOT / "runs" / ("req-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    folder.mkdir(parents=True, exist_ok=False)
    gw = ModelGateway(cfg, folder, runs_dir=ROOT / "runs")
    cls = tplib.classify_with_dsh(text, gw, folder / "logs" / "classify", templates=templates)
    print("DSH 辅助分类：%s（%s）" % (cls.get("template_id"), cls.get("reason", "ok")))
    if not cls.get("matched"):
        gw.close()
        return 3
    tid = cls["template_id"]
    tpl = templates[tid]
    if tpl.get("reserved"):
        gw.close()
        print("模板 %s 为预留模板，尚未实现运行器。" % tid)
        return 2
    ov = dict(overrides)
    ov["params"] = cls.get("params") or {}
    plan = build_plan(tid, tpl, text, ov)
    preview(plan, cfg, {"template_id": tid, "source": "dsh_classifier"})
    import m1_runner
    write_json(folder / "request.json", {"request": plan["request"], "plan": plan, "entry": "dispatch.py",
                                        "classification": {k: v for k, v in cls.items() if k != "receipt"}})
    print("运行目录：%s" % folder)
    res = m1_runner.run(plan, cfg, folder, gateway=gw)
    print("结果：%s" % ("PASS" if res.get("ok") else "FAIL/BLOCKED: " + str(res.get("error"))))
    print("报告：%s" % res.get("report", folder / "report.md"))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
