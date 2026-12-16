"""M0/M1 infrastructure tests: policy guard, ledger, gateway, sandbox, templates, runner."""
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import clients
from events import read, write_json
from gateway import BudgetExceeded, ModelGateway, PolicyBlocked
from ledger import Budget, estimate_tokens, historical_samples
from policy import codex_policy, route_for
from sandbox import BoundaryError, ensure_workspace, write_text_safe
from settings import ROOT, fingerprint, load_config
import templates as tplib


def cfg_live():
    return load_config(ROOT)


class SettingsTest(unittest.TestCase):
    def test_split_config(self):
        cfg = cfg_live()
        self.assertEqual(set(cfg["routes"]), set(cfg["downgrade"]) | {"frontend_ui", "feature_crud", "qa_test",
                                                                      "docs_config", "log_compress",
                                                                      "integration_qa", "asset_ops",
                                                                      "architect", "modeling", "algorithm", "refactor", "audit"})
        self.assertEqual(cfg["runtime"]["mode"], "save")
        self.assertEqual(cfg["budget"]["max_total_calls"], 5)
        self.assertEqual(cfg["max_calls"], 5)
        self.assertEqual(cfg["effort"], "medium")
        self.assertEqual(codex_policy(cfg), (False, 0))

    def test_fingerprint_ignores_operational_knobs(self):
        plan = read(ROOT / "demo.json")
        base = cfg_live()
        fp = fingerprint(plan, base, False)
        changed = copy.deepcopy(base)
        changed["budget"]["max_total_tokens"] = 999999
        changed["parallel"] = 1
        changed["max_retries"] = 0
        changed["runtime"]["mode"] = "balanced"
        changed["timeout"] = 10
        self.assertEqual(fingerprint(plan, changed, False), fp)
        other_plan = copy.deepcopy(plan)
        other_plan["tasks"][0]["prompt"] += " "
        self.assertNotEqual(fingerprint(other_plan, base, False), fp)
        self.assertNotEqual(fingerprint(plan, dict(base, effort="high"), False), fp)
        self.assertNotEqual(fingerprint(plan, base, True), fp)


class LedgerTest(unittest.TestCase):
    def test_budget_lifecycle_and_caps(self):
        cfg = cfg_live()
        with tempfile.TemporaryDirectory() as t:
            b = Budget(Path(t) / "budget.db", cfg)
            try:
                self.assertFalse(b.check("codex", 100)[0])
                rid, reason = b.reserve("dsh", "impl", "feature_crud", 8000)
                self.assertIsNotNone(rid)
                s = b.summary()
                self.assertEqual(s["total"]["reserved_open"], 1)
                self.assertEqual(s["total"]["charged_tokens"], 8000)
                b.settle(rid, {"input": 1000, "cached": 200, "output": 300, "reasoning": 50, "kind": "candidate"})
                s = b.summary()
                self.assertEqual(s["by_agent"]["dsh"]["known_tokens"], 1300)
                self.assertEqual(s["by_agent"]["dsh"]["charged_tokens"], 1300)
                self.assertEqual(s["by_agent"]["dsh"]["cached"], 200)
                rid2, _ = b.reserve("dsh", "fix", "feature_crud", 8000)
                b.settle(rid2, {"input": None, "output": None, "kind": "auth"})
                s = b.summary()
                self.assertEqual(s["total"]["unknown"], 1)
                self.assertEqual(s["by_agent"]["dsh"]["charged_tokens"], 1300 + 8000)
                # orphan reservation becomes unknown charge
                b.reserve("dsh", "fix2", "feature_crud", 8000)
                self.assertEqual(b.mark_unknown_open(), 1)
                self.assertEqual(b.summary()["by_agent"]["dsh"]["unknown"], 2)
                # third dsh call hits max_dsh_calls=3
                ok, why = b.check("dsh", 1000)
                self.assertFalse(ok)
                self.assertIn("call cap", why)
            finally:
                b.close()

    def test_release_and_cap_reasons(self):
        cfg = cfg_live()
        with tempfile.TemporaryDirectory() as t:
            b = Budget(Path(t) / "b.db", cfg)
            try:
                rid, _ = b.reserve("dsh", "impl", "feature_crud", 8000)
                b.release(rid, "executable missing")
                self.assertEqual(b.summary()["total"]["calls"], 0)
                self.assertTrue(b.check("codebuddy", 16000)[0])
                ok, why = b.check("codebuddy", 30001)
                self.assertFalse(ok)
                self.assertIn("max_task_tokens", why)
            finally:
                b.close()
        cfg2 = copy.deepcopy(cfg)
        cfg2["budget"]["max_task_tokens"] = None
        with tempfile.TemporaryDirectory() as t:
            b = Budget(Path(t) / "b.db", cfg2)
            try:
                ok, why = b.check("codebuddy", 45000)
                self.assertFalse(ok)
                self.assertIn("token budget", why)
            finally:
                b.close()

    def test_estimate_uses_history_only_with_enough_samples(self):
        buckets = historical_samples(ROOT / "fixtures")
        self.assertTrue(buckets)
        est, src = estimate_tokens("dsh", buckets=buckets)
        self.assertEqual(src, "conservative_default")
        self.assertEqual(est, 8000)
        b2 = {"dsh|feature_crud|medium|1|0": [1000, 2000, 3000, 4000]}
        est2, src2 = estimate_tokens("dsh", "feature_crud", "medium", True, False, b2)
        self.assertTrue(src2.startswith("history_p90"))
        self.assertGreaterEqual(est2, 3600)


class GatewayTest(unittest.TestCase):
    def make(self, tmp, **over):
        cfg = cfg_live()
        cfg.update(over)
        folder = Path(tmp) / "run"
        gw = ModelGateway(cfg, folder, runs_dir=ROOT / "runs")
        return cfg, folder, gw

    def test_codex_refused_before_any_call(self):
        with tempfile.TemporaryDirectory() as t, patch("clients.call", side_effect=AssertionError("must not launch")):
            cfg, folder, gw = self.make(t)
            with self.assertRaises(PolicyBlocked):
                gw.call("codex", "hi", folder / "logs/x", task="x")
            self.assertEqual(gw.ledger.rows(), [])
            with self.assertRaises(PolicyBlocked):
                gw.call("gemini", "hi", folder / "logs/y", task="y")
            gw.close()

    def test_call_reserves_settles_and_registers_pid(self):
        cfg = None
        def fake_call(agent, prompt, folder, timeout=180, lean=False, effort="medium", on_start=None,
                      hard_timeout=None, **kw):
            if on_start:
                on_start(4321)
            return dict(agent=agent, kind="candidate", answer="ok", seconds=0.01, code=0,
                        input=1000, cached=600, output=200, reasoning=None, start="s", end="e")
        with tempfile.TemporaryDirectory() as t, patch("clients.call", side_effect=fake_call):
            cfg, folder, gw = self.make(t)
            rec = gw.call("codebuddy", "prompt", folder / "logs/impl-1", role="feature_crud", task="impl")
            self.assertEqual(rec["kind"], "candidate")
            rows = gw.ledger.rows()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["status"], "settled")
            self.assertEqual(rows[0]["actual_total"], 1200)
            self.assertEqual(rows[0]["pid"], 4321)
            self.assertEqual(rows[0]["agent"], "codebuddy")
            self.assertFalse(rec["ok"])
            s = gw.summary()
            self.assertEqual(s["by_agent"]["codebuddy"]["charged_tokens"], 1200)
            self.assertEqual(s["codex"]["calls"], 0)
            gw.close()

    def test_call_budget_refuses_before_launch(self):
        calls = []
        def fake_call(agent, *a, **kw):
            calls.append(agent)
            return dict(agent=agent, kind="candidate", answer="ok", seconds=0.01, code=0, input=10, output=5)
        with tempfile.TemporaryDirectory() as t, patch("clients.call", side_effect=fake_call):
            cfg = cfg_live()
            cfg["budget"] = dict(cfg["budget"], max_dsh_calls=1)
            folder = Path(t) / "run"
            gw = ModelGateway(cfg, folder, runs_dir=ROOT / "runs")
            gw.call("dsh", "p", folder / "logs/a", task="a")
            with self.assertRaises(BudgetExceeded):
                gw.call("dsh", "p", folder / "logs/b", task="b")
            self.assertEqual(calls, ["dsh"])
            self.assertEqual(len(gw.ledger.rows()), 1)
            gw.close()

    def test_unknown_usage_charged_conservatively(self):
        def fake_call(agent, *a, **kw):
            return dict(agent=agent, kind="auth", answer="", seconds=0.01, code=1, input=None, output=None, error="401")
        with tempfile.TemporaryDirectory() as t, patch("clients.call", side_effect=fake_call):
            cfg, folder, gw = self.make(t)
            try:
                est, src = gw.estimate("dsh", None, "medium", True, False)
                gw.call("dsh", "p", folder / "logs/a", task="a")
                s = gw.summary()
                self.assertEqual(s["total"]["unknown"], 1)
                self.assertEqual(s["by_agent"]["dsh"]["charged_tokens"], est)
                self.assertGreater(est, 0)
                row = gw.ledger.rows()[0]
                self.assertEqual(row["status"], "unknown")
                self.assertEqual(row["est_total"], est)
            finally:
                gw.close()


class SandboxTest(unittest.TestCase):
    def test_workspace_and_target_boundaries(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "experiments") as t:
            ws = ensure_workspace(t)
            self.assertTrue(ws.is_dir() or ws.parent.is_dir())
            ok = write_text_safe(ws, "Assets/Scripts/V3/X.cs", "class X {}\n", allowlist=["Assets/Scripts/V3/X.cs"])
            self.assertEqual(ok["path"], "Assets/Scripts/V3/X.cs")
            for bad in ("../evil.cs", "/abs.cs", "C:/abs.cs", "Assets/evil.txt", "Assets/Scripts/V3/Y.cs"):
                with self.assertRaises(BoundaryError, msg=bad):
                    write_text_safe(ws, bad, "x", allowlist=["Assets/Scripts/V3/X.cs"])
            with self.assertRaises(BoundaryError):
                write_text_safe(ws, "Assets/Scripts/V3/X.cs", "x" * 70000, allowlist=["Assets/Scripts/V3/X.cs"])
        with self.assertRaises(BoundaryError):
            ensure_workspace(ROOT / "runs")
        with self.assertRaises(BoundaryError):
            ensure_workspace(Path("C:/nonexistent-protected-project"))


class TemplatesTest(unittest.TestCase):
    def test_local_matching(self):
        t = tplib.load_templates()
        for tid in ("unity_single_cs", "unity_skill_module"):
            self.assertIn(tid, t)
            self.assertFalse(t[tid].get("reserved"))
        r = tplib.match_request("给酆都大帝增加一个独立的技能冷却计算模块", t)
        self.assertTrue(r["matched"])
        self.assertEqual(r["template_id"], "unity_skill_module")
        r2 = tplib.match_request("给大帝加个cd冷却模块", t)
        self.assertTrue(r2["matched"])
        self.assertEqual(r2["template_id"], "unity_skill_module")
        r3 = tplib.match_request("新建一个 C# 单文件工具类辅助类", t)
        self.assertTrue(r3["matched"])
        self.assertEqual(r3["template_id"], "unity_single_cs")
        r4 = tplib.match_request("帮我订一份午餐", t)
        self.assertFalse(r4["matched"])

    def test_dsh_classifier_validates_id(self):
        class FakeGW:
            def __init__(self, answer):
                self.answer = answer
                self.calls = []
            def call(self, agent, prompt, folder, **kw):
                self.calls.append((agent, kw))
                return dict(kind="candidate", answer=self.answer, input=10, output=5)
        t = tplib.load_templates()
        gw = FakeGW('{"template_id":"unity_single_cs","params":{"class_name":"Foo"}}')
        r = tplib.classify_with_dsh("做点东西", gw, ROOT / "runs" / "tmp", templates=t)
        self.assertTrue(r["matched"])
        self.assertEqual(r["template_id"], "unity_single_cs")
        self.assertEqual(gw.calls[0][0], "dsh")
        gw2 = FakeGW('{"template_id":"rm -rf /"}')
        r2 = tplib.classify_with_dsh("做点东西", gw2, ROOT / "runs" / "tmp", templates=t)
        self.assertFalse(r2["matched"])
        self.assertIn("invalid template id", r2["reason"])


class DispatchTest(unittest.TestCase):
    def test_preview_sends_nothing(self):
        import dispatch
        with patch("gateway.ModelGateway", side_effect=AssertionError("preview must not call gateway")):
            rc = dispatch.main(["给酆都大帝增加一个独立的技能冷却计算模块"])
        self.assertEqual(rc, 0)

    def test_plan_build_and_unknown_template(self):
        import dispatch
        t = tplib.load_templates()
        plan = dispatch.build_plan("unity_skill_module", t["unity_skill_module"], "给酆都大帝增加一个独立的技能冷却计算模块")
        self.assertEqual(plan["target_file"], "Assets/Scripts/V3/EmperorSkillCooldown.cs")
        self.assertEqual(plan["class_name"], "EmperorSkillCooldown")
        self.assertIn("review", plan["verify"])
        with patch("dispatch.execute_plan") as ex:
            rc = dispatch.main(["--template", "unity_shader", "--run", "x"])
            self.assertEqual(rc, 2)
            ex.assert_not_called()


class RunnerOfflineTest(unittest.TestCase):
    SOURCE = (
        "using System;\n\nnamespace PhantomWayfarer\n{\n"
        "    /// <summary>Offline test double for runner plumbing; not the M1 experiment artifact.</summary>\n"
        "    public sealed class TestModule\n    {\n"
        "        private readonly int _baseValue;\n"
        "        public TestModule(int baseValue) { _baseValue = baseValue < 0 ? 0 : baseValue; }\n"
        "        public int BaseValue { get { return _baseValue; } }\n"
        "        public int Add(int a, int b) { return a + b + _baseValue; }\n"
        "        public int Clamp(int v) { return v < 0 ? 0 : v > 100 ? 100 : v; }\n"
        "    }\n}\n"
    )

    def test_runner_single_cs_compile_only(self):
        import m1_runner
        cfg = cfg_live()
        cfg["engine"] = "ag2"
        cfg["budget"] = dict(cfg["budget"], max_total_calls=5, max_dsh_calls=3, max_codebuddy_calls=2,
                             max_total_tokens=60000, max_dsh_tokens=40000, max_codebuddy_tokens=40000)
        ws_dir = Path(tempfile.mkdtemp(prefix="ut-", dir=ROOT / "experiments"))
        (ROOT / "runs").mkdir(exist_ok=True)
        run_dir = Path(tempfile.mkdtemp(prefix="ut-m1-", dir=ROOT / "runs"))
        try:
            ws_rel = "experiments/" + ws_dir.name
            plan = {"name": "unit test single cs", "request": "新建一个 C# 单文件工具类", "template": "unity_single_cs",
                    "workspace": ws_rel, "target_file": "Assets/Scripts/V3/TestModule.cs",
                    "class_name": "TestModule", "namespace": "PhantomWayfarer",
                    "verify": ["compile"], "harness": None, "report": "", "params": {}}
            gw = ModelGateway(cfg, run_dir / "gw", runs_dir=ROOT / "runs")
            def fake_call(agent, prompt, folder, **kw):
                folder = Path(folder)
                folder.mkdir(parents=True, exist_ok=True)
                rid, _ = gw.ledger.reserve(agent, kw.get("task") or "impl", kw.get("role"), 100)
                rec = dict(agent=agent, kind="candidate", answer=self.SOURCE, seconds=0.01, code=0,
                           input=1200, cached=200, output=300, reasoning=None, role=kw.get("role"),
                           effort="medium", lean=True, has_deps=False, task=kw.get("task"), attempt=1)
                gw.ledger.settle(rid, rec)
                write_json(folder / "receipt.json", rec)
                return rec
            gw.call = fake_call
            gw.preflight = lambda: []  # offline test: no CLI availability check
            res = m1_runner.run(plan, cfg, run_dir, gateway=gw)
            self.assertTrue(res["ok"], res.get("error"))
            out = run_dir / "outputs"
            self.assertTrue((out / "TestModule.cs").is_file())
            self.assertTrue((out / "diff.patch").read_text(encoding="utf-8").startswith("--- /dev/null"))
            self.assertTrue((out / "compile.log").is_file())
            self.assertTrue((run_dir / "report.md").is_file())
            self.assertTrue(read(out / "original_check.json")["unchanged"])
            state = read(run_dir / "tasks.json")
            self.assertEqual(state["jobs"]["impl"]["status"], "done")
            self.assertEqual(state["routing"]["impl"]["agent"], "codebuddy")
            self.assertEqual(state["routing"]["impl"]["via"], "ag2")
            self.assertEqual(state["budget"]["by_agent"]["codebuddy"]["calls"], 1)
            self.assertNotIn("codex", state["budget"]["by_agent"])
            dock = read(run_dir / "dock.json")
            self.assertIn("budget", dock)
            self.assertTrue(dock["final"])
            self.assertEqual(dock["mode"], "save")
        finally:
            shutil.rmtree(ws_dir, ignore_errors=True)
            shutil.rmtree(run_dir, ignore_errors=True)


    def test_resume_review_only(self):
        import m1_runner
        cfg = cfg_live()
        cfg["engine"] = "ag2"
        cfg["budget"] = dict(cfg["budget"], max_total_calls=8, max_dsh_calls=3, max_codebuddy_calls=4,
                             max_total_tokens=60000, max_dsh_tokens=40000, max_codebuddy_tokens=40000)
        ws_dir = Path(tempfile.mkdtemp(prefix="ut-", dir=ROOT / "experiments"))
        run_dir = Path(tempfile.mkdtemp(prefix="ut-m1r-", dir=ROOT / "runs"))
        state = {"review_ok": False, "impl_calls": 0, "review_calls": 0}
        try:
            def make_gw(name):
                gw = ModelGateway(cfg, run_dir / name, runs_dir=ROOT / "runs")

                def fake_call(agent, prompt, folder, **kw):
                    task = kw.get("task")
                    role = kw.get("role")
                    rid, _ = gw.ledger.reserve(agent, task, role, 100)
                    if task == "impl":
                        state["impl_calls"] += 1
                        rec = dict(agent=agent, ok=True, kind="candidate", answer=self.SOURCE, seconds=0.01, code=0,
                                   input=1200, cached=200, output=300, reasoning=None)
                    else:
                        state["review_calls"] += 1
                        ans = '{"verdict":"pass","summary":"looks fine","issues":[]}' if state["review_ok"] else "plain text, not JSON"
                        rec = dict(agent=agent, ok=True, kind="candidate", answer=ans, seconds=0.01, code=0,
                                   input=900, cached=0, output=80, reasoning=None)
                    rec.update(role=role, effort="medium", lean=True, has_deps=False, task=task, attempt=1)
                    gw.ledger.settle(rid, rec)
                    Path(folder).mkdir(parents=True, exist_ok=True)
                    write_json(Path(folder) / "receipt.json", rec)
                    return rec
                gw.call = fake_call
                gw.preflight = lambda: []  # offline test: no CLI availability check
                return gw
            gw1 = make_gw("gw1")
            plan = {"name": "unit test single cs", "request": "新建一个 C# 单文件工具类", "template": "unity_single_cs",
                    "workspace": "experiments/" + ws_dir.name, "target_file": "Assets/Scripts/V3/TestModule.cs",
                    "class_name": "TestModule", "namespace": "PhantomWayfarer",
                    "verify": ["compile", "review"], "harness": None, "report": "", "params": {}}
            r1 = m1_runner.run(plan, cfg, run_dir, gateway=gw1)
            self.assertFalse(r1["ok"])
            self.assertIn("review not completed", r1["error"])
            self.assertEqual(state["impl_calls"], 1)
            st1 = read(run_dir / "tasks.json")
            self.assertEqual(st1["jobs"]["impl"]["status"], "done")
            # resume with review fixed: must NOT call DSH again
            state["review_ok"] = True
            gw2 = make_gw("gw2")
            r2 = m1_runner.run(plan, cfg, run_dir, gateway=gw2, resume=True)
            self.assertTrue(r2["ok"], r2.get("error"))
            self.assertEqual(state["impl_calls"], 1)
            self.assertEqual(r2["review"]["verdict"], "pass")
            self.assertGreaterEqual(state["review_calls"], 3)
            st2 = read(run_dir / "tasks.json")
            self.assertEqual(st2["jobs"]["review"]["status"], "done")
            self.assertTrue(read(run_dir / "outputs" / "original_check.json")["unchanged"])
        finally:
            shutil.rmtree(ws_dir, ignore_errors=True)
            shutil.rmtree(run_dir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
