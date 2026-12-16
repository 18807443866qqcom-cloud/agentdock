"""Tests for the single-file HTML5 artifact path (html_file task kind)."""
import shutil
import tempfile
import unittest
from pathlib import Path

import triage
import workflow_runner
from test_workflow import FakeGateway, cfg_for

ROOT = Path(__file__).resolve().parent


def sample_html(extra: str = "") -> str:
    pad = "<!-- " + ("填充说明 " * 700) + " -->"
    return (
        "<!DOCTYPE html><html lang='zh'><head><meta charset='utf-8'><title>测试小游戏</title></head>"
        "<body><canvas id='c' width='640' height='360'></canvas><script>\n"
        "const c=document.getElementById('c').getContext('2d');\n"
        "function loop(){c.fillStyle='#123';c.fillRect(0,0,640,360);"
        "c.fillStyle='#6fe7c3';c.fillRect(100,100,120,80);requestAnimationFrame(loop);}\n"
        "loop();\n</script>" + pad + extra + "</body></html>"
    )


class HtmlArtifactTest(unittest.TestCase):
    def _cleanup(self, run_dir, ws):
        for path in (run_dir, ws):
            if path and Path(path).exists():
                shutil.rmtree(path, ignore_errors=True)

    def test_game_request_routes_to_html_file_workflow(self):
        res = triage.triage("帮我生成一个小型的类元气骑士的游戏", cfg_for())
        self.assertEqual(res["decision"], "workflow")
        self.assertTrue(res["need_plugin"])
        t = res["plan"]["tasks"][0]
        self.assertEqual(t["kind"], "html_file")
        self.assertEqual(t["role"], "feature_crud")
        self.assertTrue(t["target"].endswith("index.html"))
        self.assertIn("Canvas", t["prompt"])

    def test_html_game_runner_writes_and_checks(self):
        cfg = cfg_for(max_total_calls=2, max_dsh_calls=1, max_task_tokens=60000, max_fix_rounds=0)
        cfg["skip_headless_render"] = True
        plan = triage.triage("帮我生成一个小型的类元气骑士的游戏", cfg)["plan"]
        tid = plan["tasks"][0]["id"]
        run_dir = Path(tempfile.mkdtemp(prefix="ut-wf-", dir=ROOT / "runs"))
        ws = ROOT / "experiments" / "workflows" / run_dir.name
        gw = FakeGateway(cfg, run_dir, {tid: sample_html()})
        try:
            res = workflow_runner.run(plan, cfg, run_dir, gateway=gw)
            self.assertTrue(res["ok"], res.get("error"))
            target = ws / "games" / "soul-knight-mini" / "index.html"
            self.assertTrue(target.is_file())
            out = res["tasks"]["outputs"][tid]
            self.assertEqual(out["type"], "html_file")
            self.assertTrue(out["js_ok"])
            self.assertGreater(out["bytes"], 4000)
            self.assertTrue((run_dir / "outputs" / "index.html").is_file())
            self.assertTrue((run_dir / "outputs" / ("jscheck_%s.log" % tid)).is_file())
            self.assertEqual([c[0] for c in gw.calls], ["codebuddy"])
        finally:
            gw.close()
            self._cleanup(run_dir, ws)

    def test_html_external_resource_rejected(self):
        cfg = cfg_for(max_total_calls=2, max_dsh_calls=1, max_task_tokens=60000, max_fix_rounds=0)
        cfg["skip_headless_render"] = True
        plan = triage.triage("帮我生成一个小型的类元气骑士的游戏", cfg)["plan"]
        tid = plan["tasks"][0]["id"]
        run_dir = Path(tempfile.mkdtemp(prefix="ut-wf-", dir=ROOT / "runs"))
        ws = ROOT / "experiments" / "workflows" / run_dir.name
        bad = sample_html("<script src=\"https://example.com/x.js\"></script>")
        gw = FakeGateway(cfg, run_dir, {tid: bad})
        try:
            res = workflow_runner.run(plan, cfg, run_dir, gateway=gw)
            self.assertFalse(res["ok"])
            self.assertEqual(res["tasks"]["jobs"][tid]["status"], "failed")
            self.assertFalse((ws / "games" / "soul-knight-mini" / "index.html").exists())
        finally:
            gw.close()
            self._cleanup(run_dir, ws)


    def test_generic_html_with_review_chain_no_canvas_needed(self):
        text = ("生成一个单文件 HTML 小页面：标题显示「链路测试」，页面中央显示当前时间并每秒更新，带一个按钮点击后计数。\n"
                "然后对页面代码做一次独立代码审查。")
        cfg = cfg_for(max_total_calls=4, max_dsh_calls=2, max_codebuddy_calls=2,
                      max_dsh_tokens=60000, max_codebuddy_tokens=40000,
                      max_task_tokens=60000, max_fix_rounds=0)
        cfg["skip_headless_render"] = True
        trip = triage.triage(text, cfg)
        self.assertEqual(trip["decision"], "workflow")
        plan = trip["plan"]
        self.assertEqual([t["kind"] for t in plan["tasks"]], ["html_file", "review"])
        html = ("<!DOCTYPE html><html lang='zh'><head><meta charset='utf-8'><title>链路测试</title></head>"
                "<body><h1>链路测试</h1><div id='clock'></div><button id='b'>0</button><script>\n"
                "let n=0;document.getElementById('b').onclick=()=>{n++;document.getElementById('b').textContent=n;};\n"
                "setInterval(()=>{document.getElementById('clock').textContent=new Date().toLocaleString();},1000);\n"
                "</script><!-- " + ("说明 " * 900) + " --></body></html>")
        answers = {plan["tasks"][0]["id"]: html,
                   plan["tasks"][1]["id"]: '{"verdict":"pass","summary":"ok","issues":[]}'}
        run_dir = Path(tempfile.mkdtemp(prefix="ut-wf-", dir=ROOT / "runs"))
        ws = ROOT / "experiments" / "workflows" / run_dir.name
        gw = FakeGateway(cfg, run_dir, answers)
        try:
            res = workflow_runner.run(plan, cfg, run_dir, gateway=gw)
            self.assertTrue(res["ok"], res.get("error"))
            self.assertTrue((ws / "webapp" / "index.html").is_file())
            self.assertEqual([c[0] for c in gw.calls], ["codebuddy", "dsh"])
            self.assertEqual(res["tasks"]["outputs"][plan["tasks"][1]["id"]]["verdict"], "pass")
        finally:
            gw.close()
            self._cleanup(run_dir, ws)


if __name__ == "__main__":
    unittest.main()
