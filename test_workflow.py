"""Tests for triage (demand triage/plan draft) and workflow_runner (multi-task dispatcher).

No real model calls: FakeGateway settles a real SQLite Budget ledger and returns canned answers.
"""
import shutil
import tempfile
import unittest
from pathlib import Path

import triage
import workflow_runner
from events import write_json
from gateway import BudgetExceeded
from ledger import Budget
from settings import load_config

ROOT = Path(__file__).resolve().parent

CS_TMPL = '''using System;

namespace PhantomWayfarer
{
    public sealed class __CLS__
    {
        private readonly string[] _items = new string[0];

        public int Count
        {
            get { return _items.Length; }
        }

        public bool IsEmpty()
        {
            return _items.Length == 0;
        }

        public string Describe(string prefix)
        {
            if (prefix == null) prefix = "";
            return prefix + ":" + _items.Length;
        }
    }
}
'''
DOC = "# 使用说明\n\n本文件说明 UserService 与 OrderService 的接口用法、调用顺序与注意事项。\n"
REVIEW = '{"verdict":"pass","summary":"代码结构清晰，未发现逻辑问题","issues":[]}'

BIG_REQ = (
    "给项目做一次模块化重构：\n"
    "1. 新增 UserService.cs 用户服务类，提供用户注册和查询接口\n"
    "2. 新增 OrderService.cs 订单服务类，提供下单与订单查询接口\n"
    "3. 为上面两个模块写一份 README.md 使用文档\n"
    "4. 对以上代码做一次独立代码审查"
)


def cfg_for(**budget):
    cfg = load_config(ROOT)
    b = dict(cfg.get("budget") or {})
    b.update({"max_total_calls": 10, "max_dsh_calls": 8, "max_codebuddy_calls": 4,
              "max_total_tokens": 200000, "max_dsh_tokens": 100000, "max_codebuddy_tokens": 50000})
    b.update(budget)
    cfg["budget"] = b
    for k in ("max_fix_rounds", "max_agent_retries", "max_total_calls", "max_total_tokens",
              "max_dsh_calls", "max_dsh_tokens", "max_codebuddy_calls", "max_codebuddy_tokens"):
        if k in b:
            cfg[k] = b[k]
    return cfg


class FakeGateway:
    """Deterministic gateway double that reserves/settles through a real Budget ledger."""

    def __init__(self, cfg, folder, answers, on_call=None):
        self.cfg = cfg
        self.ledger = Budget(Path(folder) / "budget.db", cfg)
        self.answers = answers
        self.calls = []
        self.cwds = []
        self.on_call = on_call
        self.closed = False

    def preflight(self):
        return []

    def close(self):
        if not self.closed:
            self.closed = True
            self.ledger.close()

    def call(self, agent, prompt, folder, timeout=None, lean=None, effort=None, role=None, task=None,
             has_deps=False, cwd=None):
        rid, why = self.ledger.reserve(agent, task, role, 2000)
        if rid is None:
            raise BudgetExceeded(why)
        ans = self.answers.get(task, "")
        if isinstance(ans, list):
            seen = sum(1 for c in self.calls if c[2] == task)
            ans = ans[min(seen, len(ans) - 1)]
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        self.cwds.append(cwd)
        if self.on_call is not None:
            self.on_call(Path(cwd) if cwd else folder, task, ans)
        rec = dict(agent=agent, kind="candidate", answer=ans, seconds=0.01, code=0,
                   input=800, cached=100, output=400, reasoning=None, task=task, role=role, ok=False)
        self.ledger.settle(rid, rec)
        write_json(folder / "receipt.json", rec)
        self.calls.append((agent, role, task))
        return rec


class TriageTest(unittest.TestCase):
    def test_general_request_not_for_agentdock(self):
        res = triage.triage("检查一下我的电脑内存，给我一份清理C盘的方案，不做只出方案", cfg_for())
        self.assertEqual(res["decision"], "general")
        self.assertFalse(res["need_plugin"])
        self.assertNotIn("plan", res)

    def test_non_engineering_chat(self):
        for text in ("帮我把这段话翻译成英文", "帮我写一篇关于秋天的作文", "提醒我明天下午三点开会"):
            res = triage.triage(text, cfg_for())
            self.assertEqual(res["decision"], "general", text)

    def test_template_single_module(self):
        text = ("给酆都大帝增加一个独立的技能冷却计算模块：新增独立 C# 文件 EmperorSkillCooldown.cs，"
                "支持普通与震怒冷却、暂停恢复、状态切换保留进度、边界处理")
        res = triage.triage(text, cfg_for())
        self.assertEqual(res["decision"], "template")
        self.assertEqual(res["template_id"], "unity_skill_module")

    def test_workflow_plan_multi_task(self):
        res = triage.triage(BIG_REQ, cfg_for())
        self.assertEqual(res["decision"], "workflow")
        plan = res["plan"]
        kinds = [t["kind"] for t in plan["tasks"]]
        self.assertEqual(kinds.count("code_file"), 2, plan["tasks"])
        self.assertEqual(kinds.count("doc"), 1)
        self.assertEqual(kinds.count("review"), 1)
        ids = {t["id"] for t in plan["tasks"]}
        review = next(t for t in plan["tasks"] if t["kind"] == "review")
        self.assertEqual(set(review["depends_on"]), ids - {review["id"]})
        doc = next(t for t in plan["tasks"] if t["kind"] == "doc")
        self.assertEqual(doc["target"], "README.md")
        self.assertTrue(set(doc["depends_on"]))
        for t in plan["tasks"]:
            if t["kind"] == "code_file":
                self.assertTrue(t["target"].endswith(".cs"))
                self.assertFalse(Path(t["target"]).is_absolute())
                self.assertNotIn("..", Path(t["target"]).parts)
                self.assertEqual(t["namespace"], "PhantomWayfarer")

    def test_budget_warning_when_plan_exceeds_calls(self):
        plan = triage.build_workflow_plan(BIG_REQ, cfg_for(max_total_calls=1))
        self.assertTrue(plan["warnings"])
        self.assertIn("max_total_calls", plan["warnings"][0])

    def test_unmatched_engineering_gets_workflow(self):
        text = "给现有项目新增一个数据校验类 DataValidator.cs，提供邮箱与手机号格式校验静态方法"
        res = triage.triage(text, cfg_for())
        self.assertEqual(res["decision"], "workflow")
        self.assertEqual(res["plan"]["tasks"][0]["kind"], "code_file")

    def test_non_csharp_stack_routes_to_full_capability_cli(self):
        # Full-capability policy: no tech stack is refused; the CLI does the
        # real work on an isolated copy instead of being told "not supported".
        res = triage.triage("用 Python 写一个命令行工具，读取 CSV 并统计每列缺失值", cfg_for())
        self.assertEqual(res["decision"], "workflow")
        self.assertTrue(res["need_plugin"])
        self.assertEqual(res["plan"]["tasks"][0]["kind"], "agent_edit")

    def test_ui_beautify_request_routes_to_agent_edit(self):
        res = triage.triage(
            "调用一下美化UI的技能，把侧边栏美化一下，同时在模型工作和待机的不同状态加两套不同的动效和特效",
            cfg_for())
        self.assertEqual(res["decision"], "workflow")
        self.assertTrue(res["need_plugin"])
        plan = res["plan"]
        self.assertEqual(plan["template"], "workflow_agent_edit")
        self.assertEqual(plan["edit_mode"], "full_capability")
        task = plan["tasks"][0]
        self.assertEqual(task["kind"], "agent_edit")
        self.assertEqual(task["role"], "feature_crud")
        self.assertIn("diff", task["verify"])
        self.assertIn("build_wpf", task["verify"])

    def test_other_stack_clause_is_agent_edit(self):
        plan = triage.build_workflow_plan("用 Python 写一个命令行工具，读取 CSV 并统计每列缺失值")
        self.assertEqual(plan["tasks"][0]["kind"], "agent_edit")


class WorkflowRunnerTest(unittest.TestCase):
    def _cleanup(self, run_dir, ws):
        import time
        for path in (run_dir, ws):
            if not path:
                continue
            for _ in range(5):
                try:
                    if Path(path).exists():
                        shutil.rmtree(path, ignore_errors=False)
                    break
                except OSError:
                    time.sleep(0.15)

    def test_multi_task_workflow_success(self):
        cfg = cfg_for()
        plan = triage.triage(BIG_REQ, cfg)["plan"]
        run_dir = Path(tempfile.mkdtemp(prefix="ut-wf-", dir=ROOT / "runs"))
        ws = ROOT / "experiments" / "workflows" / run_dir.name
        answers = {}
        for t in plan["tasks"]:
            if t["kind"] == "code_file":
                answers[t["id"]] = CS_TMPL.replace('__CLS__', t["class_name"])
            elif t["kind"] == "doc":
                answers[t["id"]] = DOC
            else:
                answers[t["id"]] = REVIEW
        gw = FakeGateway(cfg, run_dir, answers)
        try:
            res = workflow_runner.run(plan, cfg, run_dir, gateway=gw)
            self.assertTrue(res["ok"], res.get("error"))
            self.assertTrue((ws / "UserService.cs").is_file())
            self.assertTrue((ws / "OrderService.cs").is_file())
            self.assertTrue((ws / "README.md").is_file())
            self.assertIn("UserService", (ws / "UserService.cs").read_text(encoding="utf-8"))
            tasks = res["tasks"]["jobs"]
            self.assertTrue(all(v["status"] == "done" for v in tasks.values()))
            # routing: CodeBuddy develops (2 code + 1 doc = 3), DSH reviews (1); no Codex anywhere
            self.assertEqual([c[0] for c in gw.calls].count("codebuddy"), 3)
            self.assertEqual([c[0] for c in gw.calls].count("dsh"), 1)
            self.assertNotIn("codex", [c[0] for c in gw.calls])
            self.assertEqual(len(gw.ledger.rows()), 4)
            self.assertTrue((run_dir / "report.md").is_file())
            self.assertTrue((run_dir / "tasks.json").is_file())
            self.assertTrue((run_dir / "outputs" / "task_results.json").is_file())
            self.assertEqual(len(list((run_dir / "outputs").glob("compile_*.log"))), 2)
            review = next(v for v in res["tasks"]["outputs"].values() if v.get("type") == "review")
            self.assertEqual(review["verdict"], "pass")
            report = (run_dir / "report.md").read_text(encoding="utf-8")
            self.assertIn("工程分流执行报告", report)
            self.assertIn("Codex 自动/手动调用：0", report)
        finally:
            gw.close()
            self._cleanup(run_dir, ws)

    def test_invalid_code_retried_then_fixed(self):
        cfg = cfg_for()
        run_dir = Path(tempfile.mkdtemp(prefix="ut-wf-", dir=ROOT / "runs"))
        ws = ROOT / "experiments" / "workflows" / run_dir.name
        plan = {"kind": "workflow", "template": "workflow_engineering", "name": "重试测试",
                "request": "新增 DemoHelper 类", "workspace": "experiments/workflows/<run>",
                "tasks": [{"id": "t1_demo", "title": "DemoHelper", "kind": "code_file", "role": "feature_crud",
                           "prompt": "新增 DemoHelper 类", "depends_on": [], "priority": 50,
                           "target": "Assets/Scripts/V3/DemoHelper.cs", "class_name": "DemoHelper",
                           "namespace": "PhantomWayfarer", "verify": ["compile"]}]}
        gw = FakeGateway(cfg, run_dir, {"t1_demo": ["not valid code", CS_TMPL.replace('__CLS__', "DemoHelper")]})
        try:
            res = workflow_runner.run(plan, cfg, run_dir, gateway=gw)
            self.assertTrue(res["ok"], res.get("error"))
            attempts = res["tasks"]["attempts"]
            self.assertEqual(len(attempts), 2)
            self.assertFalse(attempts[0]["ok"])
            self.assertTrue(attempts[1]["ok"])
            self.assertEqual(len(gw.calls), 2)
            self.assertTrue((ws / "Assets" / "Scripts" / "V3" / "DemoHelper.cs").is_file())
        finally:
            gw.close()
            self._cleanup(run_dir, ws)

    def test_resume_skips_already_done_tasks(self):
        cfg = cfg_for()
        plan = {"kind": "workflow", "template": "workflow_engineering", "name": "续跑测试",
                "request": "新增 ResumeHelper 类", "workspace": "experiments/workflows/<run>",
                "tasks": [{"id": "t1_resume", "title": "ResumeHelper", "kind": "code_file", "role": "feature_crud",
                           "prompt": "新增 ResumeHelper 类", "depends_on": [], "priority": 50,
                           "target": "Assets/Scripts/V3/ResumeHelper.cs", "class_name": "ResumeHelper",
                           "namespace": "PhantomWayfarer", "verify": ["compile"]}]}
        run_dir = Path(tempfile.mkdtemp(prefix="ut-wf-", dir=ROOT / "runs"))
        ws = ROOT / "experiments" / "workflows" / run_dir.name
        gw1 = FakeGateway(cfg, run_dir, {"t1_resume": CS_TMPL.replace('__CLS__', "ResumeHelper")})
        try:
            r1 = workflow_runner.run(plan, cfg, run_dir, gateway=gw1)
            self.assertTrue(r1["ok"], r1.get("error"))
            self.assertEqual(len(gw1.calls), 1)
            gw1.close()
            # second run: same plan, resume=True -> completed task with matching sha256 must not call the model again
            gw2 = FakeGateway(cfg, run_dir, {"t1_resume": "SHOULD_NOT_BE_USED"})
            try:
                r2 = workflow_runner.run(plan, cfg, run_dir, gateway=gw2, resume=True)
                self.assertTrue(r2["ok"], r2.get("error"))
                self.assertEqual(gw2.calls, [])
                self.assertTrue((ws / "Assets" / "Scripts" / "V3" / "ResumeHelper.cs").is_file())
            finally:
                gw2.close()
        finally:
            self._cleanup(run_dir, ws)

    def test_resume_retries_failed_task(self):
        cfg = cfg_for(max_total_calls=4, max_dsh_calls=2, max_task_tokens=60000, max_fix_rounds=0)
        plan = {"kind": "workflow", "template": "workflow_engineering", "name": "失败续跑",
                "request": "新增 RetryHelper 类", "workspace": "experiments/workflows/<run>",
                "tasks": [{"id": "t1_retry", "title": "RetryHelper", "kind": "code_file", "role": "feature_crud",
                           "prompt": "新增 RetryHelper 类", "depends_on": [], "priority": 50,
                           "target": "Assets/Scripts/V3/RetryHelper.cs", "class_name": "RetryHelper",
                           "namespace": "PhantomWayfarer", "verify": ["compile"]}]}
        run_dir = Path(tempfile.mkdtemp(prefix="ut-wf-", dir=ROOT / "runs"))
        ws = ROOT / "experiments" / "workflows" / run_dir.name
        gw1 = FakeGateway(cfg, run_dir, {"t1_retry": "bad output"})
        try:
            r1 = workflow_runner.run(plan, cfg, run_dir, gateway=gw1)
            self.assertFalse(r1["ok"])
            self.assertEqual(r1["tasks"]["jobs"]["t1_retry"]["status"], "failed")
            gw1.close()
            gw2 = FakeGateway(cfg, run_dir, {"t1_retry": CS_TMPL.replace('__CLS__', "RetryHelper")})
            try:
                r2 = workflow_runner.run(plan, cfg, run_dir, gateway=gw2, resume=True)
                self.assertTrue(r2["ok"], r2.get("error"))
                self.assertEqual(r2["tasks"]["jobs"]["t1_retry"]["status"], "done")
                self.assertEqual(len(gw2.calls), 1)
                self.assertTrue((ws / "Assets" / "Scripts" / "V3" / "RetryHelper.cs").is_file())
            finally:
                gw2.close()
        finally:
            self._cleanup(run_dir, ws)

    def test_path_traversal_rejected_before_any_call(self):
        cfg = cfg_for()
        run_dir = Path(tempfile.mkdtemp(prefix="ut-wf-", dir=ROOT / "runs"))
        ws = ROOT / "experiments" / "workflows" / run_dir.name
        plan = {"kind": "workflow", "template": "workflow_engineering", "name": "越界测试",
                "request": "x", "workspace": "experiments/workflows/<run>",
                "tasks": [{"id": "t1_evil", "title": "evil", "kind": "code_file", "role": "feature_crud",
                           "prompt": "x", "depends_on": [], "priority": 50, "target": "../evil.cs",
                           "class_name": "Evil", "namespace": "PhantomWayfarer"}]}
        gw = FakeGateway(cfg, run_dir, {"t1_evil": CS_TMPL.replace('__CLS__', "Evil")})
        try:
            res = workflow_runner.run(plan, cfg, run_dir, gateway=gw)
            self.assertFalse(res["ok"])
            self.assertIn("unsafe target path", res.get("error") or "")
            self.assertEqual(gw.calls, [])
            self.assertFalse((run_dir.parent / "evil.cs").exists())
        finally:
            gw.close()
            self._cleanup(run_dir, ws)

    def test_budget_exhaustion_blocks_remaining_tasks(self):
        cfg = cfg_for(max_total_calls=1)
        run_dir = Path(tempfile.mkdtemp(prefix="ut-wf-", dir=ROOT / "runs"))
        ws = ROOT / "experiments" / "workflows" / run_dir.name
        plan = {"kind": "workflow", "template": "workflow_engineering", "name": "预算测试",
                "request": "x", "workspace": "experiments/workflows/<run>",
                "tasks": [
                    {"id": "t1_one", "title": "One", "kind": "code_file", "role": "feature_crud", "prompt": "x",
                     "depends_on": [], "priority": 50, "target": "Assets/Scripts/V3/One.cs",
                     "class_name": "One", "namespace": "PhantomWayfarer"},
                    {"id": "t2_two", "title": "Two", "kind": "code_file", "role": "feature_crud", "prompt": "x",
                     "depends_on": [], "priority": 50, "target": "Assets/Scripts/V3/Two.cs",
                     "class_name": "Two", "namespace": "PhantomWayfarer"}]}
        gw = FakeGateway(cfg, run_dir, {"t1_one": CS_TMPL.replace('__CLS__', "One"), "t2_two": CS_TMPL.replace('__CLS__', "Two")})
        try:
            res = workflow_runner.run(plan, cfg, run_dir, gateway=gw)
            self.assertFalse(res["ok"])
            statuses = {k: v["status"] for k, v in res["tasks"]["jobs"].items()}
            self.assertEqual(statuses["t1_one"], "done")
            self.assertEqual(statuses["t2_two"], "blocked")
            self.assertEqual(len(gw.calls), 1)
        finally:
            gw.close()
            self._cleanup(run_dir, ws)


class RoleSwapTest(unittest.TestCase):
    def test_codebuddy_develops_dsh_reviews(self):
        from policy import route_for
        import clients
        cfg = cfg_for()
        self.assertEqual(route_for("feature_crud", cfg, mode="save")[0], "codebuddy")
        self.assertEqual(route_for("docs_config", cfg, mode="save")[0], "codebuddy")
        self.assertEqual(route_for("qa_test", cfg, mode="save")[0], "dsh")
        self.assertEqual(route_for("audit", cfg, mode="save")[0], "dsh")
        self.assertEqual(route_for("refactor", cfg, mode="save")[0], "codebuddy")
        clients.setup_path()
        cmd = clients.command("codebuddy")
        self.assertIn("--output-format", cmd)
        self.assertEqual(cmd[cmd.index("--output-format") + 1], "stream-json")
        self.assertEqual(cmd[cmd.index("--model") + 1], "deepseek-v4.1-flash")
        self.assertEqual(cmd[cmd.index("--tools") + 1], "default")
        self.assertIn("bypassPermissions", cmd)
        self.assertIn("--dangerously-skip-permissions", cmd)
        dcmd = clients.command("dsh", lean=True)
        self.assertTrue(any(x.endswith("dsh-bailian.yml") for x in dcmd))
        self.assertFalse(any(x.endswith("lean.yml") for x in dcmd))
        self.assertEqual(dcmd[dcmd.index("--permission-mode") + 1], "danger-full-access")


class WorkspaceCleanupTest(unittest.TestCase):
    def test_cleanup_workspace_keeps_only_deliverables(self):
        from workflow_runner import cleanup_workspace
        with tempfile.TemporaryDirectory() as t:
            ws = Path(t) / "ws"
            (ws / "webapp").mkdir(parents=True)
            keep = ws / "webapp" / "index.html"
            keep.write_text("<html>ok</html>", encoding="utf-8")
            (ws / "scratch.py").write_text("temp", encoding="utf-8")
            (ws / "notes").mkdir()
            (ws / "notes" / "draft.log").write_text("draft", encoding="utf-8")
            (ws / "notes" / "deep").mkdir()
            (ws / "notes" / "deep" / "x.tmp").write_text("x", encoding="utf-8")
            removed = cleanup_workspace(ws, ["webapp/index.html"])
            self.assertTrue(keep.is_file())
            self.assertEqual(removed, ["notes/deep/x.tmp", "notes/draft.log", "scratch.py"])
            self.assertFalse((ws / "notes").exists())
            self.assertFalse((ws / "scratch.py").exists())
            self.assertTrue((ws / "webapp").is_dir())

    def test_task_prompts_require_deleting_non_deliverables(self):
        import workflow_runner as wr
        p_html = triage.triage("生成一个单文件 HTML 小页面，标题显示「测试」", cfg_for())["plan"]["tasks"][0]["prompt"]
        self.assertIn("不要在磁盘留下任何临时", p_html)
        task = {"id": "t1_x", "kind": "code_file", "role": "feature_crud", "prompt": "新增 X 类",
                "target": "Assets/Scripts/V3/X.cs", "class_name": "X", "namespace": "PhantomWayfarer"}
        p_code = wr._task_prompt(task, "新增 X 类", "", None)
        self.assertIn("不要创建或保留任何临时文件", p_code)


class AgentEditTest(unittest.TestCase):
    """Full-capability CLI edit path: dispatch + progress detection only."""

    def _mini_project(self):
        t = tempfile.TemporaryDirectory(prefix="ut-edit-src-")
        p = Path(t.name)
        (p / "src").mkdir()
        (p / "src" / "App.cs").write_text("// before\n", encoding="utf-8")
        (p / "README.md").write_text("# mini project\n", encoding="utf-8")
        return t, p

    def _edit_plan(self, src, verify=None):
        return {
            "kind": "workflow", "template": "workflow_agent_edit", "name": "全权限改造测试",
            "request": "美化侧边栏界面并加动效", "workspace": "experiments/workflows/<run>",
            "source_root": str(src), "edit_mode": "full_capability",
            "tasks": [{"id": "t1_edit", "title": "美化侧边栏", "kind": "agent_edit",
                       "role": "feature_crud", "prompt": "美化侧边栏界面并加动效",
                       "depends_on": [], "priority": 50, "target": None,
                       "verify": verify or ["diff"]}],
        }

    def _cleanup(self, run_dir, ws):
        import time
        for path in (run_dir, ws):
            for _ in range(5):
                try:
                    if Path(path).exists():
                        shutil.rmtree(path, ignore_errors=False)
                    break
                except OSError:
                    time.sleep(0.15)

    def test_diff_snapshots(self):
        before = {"a.txt": ("h1", 1), "b.txt": ("h2", 2)}
        after = {"a.txt": ("hX", 3), "c.txt": ("h3", 1)}
        ch, ad, de = workflow_runner._diff_snapshots(before, after)
        self.assertEqual(ch, ["a.txt"])
        self.assertEqual(ad, ["c.txt"])
        self.assertEqual(de, ["b.txt"])

    def test_edit_prompt_has_no_output_format_constraint(self):
        task = {"id": "t1_edit", "kind": "agent_edit", "role": "feature_crud", "prompt": "美化侧边栏"}
        p = workflow_runner._task_prompt(task, "美化侧边栏", "", None, agent="codebuddy")
        self.assertIn("完整读写", p)
        self.assertIn("CodeBuddy", p)
        self.assertNotIn("只返回", p)
        self.assertNotIn("不要 Markdown", p)
        self.assertNotIn("严格 JSON", p)

    def test_relax_cfg_only_relaxes_resources(self):
        c = workflow_runner._relax_cfg({"budget": {"max_total_calls": 5, "max_total_tokens": 60000},
                                       "timeout": 300, "call_hard_timeout": 900, "parallel": 3})
        self.assertEqual(c["budget"]["max_total_calls"], 8)
        self.assertGreaterEqual(c["budget"]["max_total_tokens"], 300000)
        self.assertGreaterEqual(c["call_hard_timeout"], 1800)
        self.assertGreaterEqual(c["timeout"], 600)
        self.assertEqual(c["parallel"], 1)

    def test_clients_and_gateway_accept_cwd(self):
        import inspect
        import clients
        from gateway import ModelGateway
        self.assertIn("cwd", inspect.signature(clients.call).parameters)
        self.assertIn("cwd", inspect.signature(ModelGateway.call).parameters)

    def test_agent_edit_runner_observes_diff_and_preserves_workspace(self):
        cfg = cfg_for()
        src_t, src = self._mini_project()
        run_dir = Path(tempfile.mkdtemp(prefix="ut-edit-", dir=ROOT / "runs"))
        ws = ROOT / "experiments" / "workflows" / run_dir.name
        plan = self._edit_plan(src)

        def mutate(cwd, task, ans):
            (cwd / "src" / "App.cs").write_text("// after (CLI full capability)\n", encoding="utf-8")
            (cwd / "src" / "Extra.cs").write_text("// added\n", encoding="utf-8")

        gw = FakeGateway(cfg, run_dir, {"t1_edit": "已直接改好文件"}, on_call=mutate)
        try:
            res = workflow_runner.run(plan, cfg, run_dir, gateway=gw)
            self.assertTrue(res["ok"], res.get("error"))
            out = res["tasks"]["outputs"]["t1_edit"]
            self.assertEqual(out["type"], "agent_edit")
            self.assertIn("src/App.cs", out["changed"])
            self.assertIn("src/Extra.cs", out["added"])
            self.assertEqual(out["workspace"], str(ws))
            self.assertEqual(Path(gw.cwds[0]).resolve(), ws.resolve())
            # isolated copy is the deliverable: nothing may be pruned
            self.assertTrue((ws / "README.md").is_file())
            self.assertTrue((ws / "src" / "App.cs").is_file())
            self.assertEqual(res["tasks"]["cleanup"]["removed"], [])
            self.assertTrue((run_dir / "outputs" / "edit_t1_edit.json").is_file())
            diff = (run_dir / "outputs" / "edit_t1_edit.diff.txt").read_text(encoding="utf-8")
            self.assertIn("M src/App.cs", diff)
            self.assertIn("A src/Extra.cs", diff)
            report = (run_dir / "report.md").read_text(encoding="utf-8")
            self.assertIn("CLI 全权限执行与进度检测", report)
            self.assertIn("隔离副本整体视为成果", report)
            self.assertIn("Codex 自动/手动调用：0", report)
            # the source project itself is untouched
            self.assertEqual((src / "src" / "App.cs").read_text(encoding="utf-8"), "// before\n")
        finally:
            gw.close()
            self._cleanup(run_dir, ws)
            src_t.cleanup()

    def test_build_wpf_check_prepares_and_cleans_scaffold(self):
        import unittest.mock as mock
        t = tempfile.TemporaryDirectory(prefix="ut-wpf-")
        try:
            ws = Path(t.name)
            (ws / "build-dock.ps1").write_text("# fake build script\n", encoding="utf-8")
            r = workflow_runner.WorkflowRunner.__new__(workflow_runner.WorkflowRunner)
            r.workspace = ws
            seen = {}

            def fake_run(cmd, **kw):
                seen["cwd"] = kw.get("cwd")
                seen["dock"] = (ws / "runs" / "_wpf_check" / "dock.json").read_text(encoding="utf-8")
                return type("P", (), {"returncode": 0, "stdout": "UI check exit 0", "stderr": ""})()

            with mock.patch("workflow_runner.subprocess.run", side_effect=fake_run):
                res = r._check_build_wpf()
            self.assertTrue(res["ok"])
            self.assertEqual(res["rc"], 0)
            self.assertIn("title", seen["dock"])
            self.assertEqual(Path(seen["cwd"]).resolve(), ws.resolve())
            self.assertFalse((ws / "runs" / "_wpf_check").exists())
        finally:
            t.cleanup()

    def test_agent_edit_no_change_is_retried_not_gated_on_content(self):
        cfg = cfg_for()
        src_t, src = self._mini_project()
        run_dir = Path(tempfile.mkdtemp(prefix="ut-edit-empty-", dir=ROOT / "runs"))
        ws = ROOT / "experiments" / "workflows" / run_dir.name
        gw = FakeGateway(cfg, run_dir, {"t1_edit": "只回复了说明文字，没有调用工具"})
        try:
            res = workflow_runner.run(self._edit_plan(src), cfg, run_dir, gateway=gw)
            self.assertFalse(res["ok"])
            self.assertGreaterEqual(len(gw.calls), 2)  # retried purely on progress detection
            self.assertIn("进度检测未发现", str(res["tasks"]["jobs"]["t1_edit"].get("error")))
            diff = (run_dir / "outputs" / "edit_t1_edit.diff.txt").read_text(encoding="utf-8")
            self.assertIn("changed (0)", diff)
        finally:
            gw.close()
            self._cleanup(run_dir, ws)
            src_t.cleanup()


if __name__ == "__main__":
    unittest.main()
