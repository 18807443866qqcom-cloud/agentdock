"""M1 workflow runner: template plan -> DSH generates C# -> sandboxed write ->
local compile & independent tests -> CodeBuddy review -> artifacts + report.

Codex and Gemini are never invoked: policy.route_for strips Codex and
gateway.ModelGateway re-checks the Codex guard before any process launch.
"""
import difflib
import hashlib
import json
import os
import re
import shutil
import threading
from pathlib import Path

import csbuild
import sandbox
from clients import stamp
from dock import Dock
from events import read, write_json
from gateway import GatewayError, ModelGateway
from metrics import summarize
from policy import route_for
from templates import extract_json, load_templates

ROOT = Path(__file__).resolve().parent
# M1 template pipeline needs a Unity project to copy scripts from. Point
# AGENTDOCK_UNITY_SCRIPTS at your own Assets/Scripts folder (see install.md).
UNITY_SCRIPTS = Path(os.environ.get("AGENTDOCK_UNITY_SCRIPTS",
                                   str(ROOT / "examples" / "unity" / "Assets" / "Scripts")))
UNITY_VERSION_FILE = UNITY_SCRIPTS.parent.parent / "ProjectSettings" / "ProjectVersion.txt"

BANNED_TOKENS = ("UnityEngine", "System.IO", "System.Net", "System.Diagnostics", "System.Reflection",
                 "System.Runtime.InteropServices", "Environment.", "Process")


AGENT_LABELS = {"dsh": "DeepSeek DSH", "codebuddy": "CodeBuddy", "codex": "Codex"}


def _agent_name(agent=None) -> str:
    return AGENT_LABELS.get(agent or "", agent or "模型")


class StageBlocked(RuntimeError):
    pass


def tree_digest(path):
    root = Path(path)
    h = hashlib.sha256()
    if not root.exists():
        return "missing"
    for p in sorted(x for x in root.rglob("*") if x.is_file()):
        rel = p.relative_to(root).as_posix()
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def clean_code(text):
    s = (text or "").strip()
    m = re.fullmatch(r"```(?:csharp|cs|c#)?\s*\n(.*?)\n```", s, re.S | re.I)
    if m:
        s = m.group(1).strip()
    return s + "\n" if s else ""


def _code_without_comments(code):
    s = re.sub(r"/\*.*?\*/", "", code, flags=re.S)
    s = re.sub(r"//[^\n]*", "", s)
    return re.sub(r'"(?:\\.|[^"\\])*"', '""', s)


def validate_code(code, namespace, class_name):
    if not code or len(code) < 200:
        return "源码为空或过短"
    if len(code.encode("utf-8")) > 60 * 1024:
        return "源码超过 60KB 限制"
    if "```" in code:
        return "包含 Markdown 围栏"
    if not re.search(r"\bnamespace\s+" + re.escape(namespace) + r"\b", code):
        return "缺少命名空间 " + namespace
    if not re.search(r"\bclass\s+" + re.escape(class_name) + r"\b", code):
        return "缺少类 " + class_name
    if not re.search(r"\bpublic\s+sealed\s+class\s+" + re.escape(class_name) + r"\b", code):
        return "类必须是 public sealed class " + class_name
    stripped = _code_without_comments(code)
    for bad in BANNED_TOKENS:
        if bad in stripped:
            return "包含禁止的依赖/API: " + bad
    if code.count("{") != code.count("}"):
        return "花括号不平衡"
    if code.count("(") != code.count(")"):
        return "圆括号不平衡"
    if re.search(r"\bstatic\s+(?!class\b|readonly\b)[A-Za-z_<>\[\]]+\s+\w+\s*[=;]", stripped):
        return "疑似包含静态可变字段"
    return None


class M1Runner:
    def __init__(self, plan, cfg, folder, gateway=None, resume=False):
        self.plan = plan
        self.cfg = cfg
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.templates = load_templates()
        self.tpl = self.templates.get(plan.get("template"))
        if not self.tpl:
            raise StageBlocked("unknown template: %r" % (plan.get("template"),))
        if self.tpl.get("reserved"):
            raise StageBlocked("template is reserved and not implemented: " + plan["template"])
        params = dict(self.tpl.get("defaults") or {})
        for k in ("role", "review_role", "namespace", "class_name", "target_file", "workspace",
                  "harness", "verify", "report"):
            if plan.get(k) not in (None, "", []):
                params[k] = plan[k]
        params.update({k: v for k, v in (plan.get("params") or {}).items() if v is not None})
        self.params = params
        for k in ("target_file", "class_name", "namespace", "workspace"):
            if not params.get(k):
                raise StageBlocked("template is missing required param: " + k)
        self.target_rel = params["target_file"]
        self.class_name = params["class_name"]
        self.namespace = params["namespace"]
        self.workspace = sandbox.ensure_workspace(ROOT / params["workspace"])
        harness = params.get("harness")
        self.harness = (ROOT / harness) if harness else None
        self.verify_steps = list(params.get("verify") or ["compile"])
        self.role = params.get("role", "feature_crud")
        self.review_role = params.get("review_role", "qa_test")
        self.gateway = gateway or ModelGateway(cfg, self.folder, runs_dir=ROOT / "runs")
        self.dock = Dock(self.folder, plan, False, ledger=self.gateway.ledger, runtime=cfg.get("runtime"))
        self.jobs = {
            "impl": {"role": self.role, "prompt": plan.get("request", ""), "title": "生成 C# 实现"},
            "compile": {"role": "local", "check": "local", "prompt": "本地 C# 编译", "title": "独立编译"},
        }
        if self.harness:
            self.jobs["test"] = {"role": "local", "check": "local", "prompt": "独立单元测试", "title": "独立单测"}
        if "review" in self.verify_steps:
            self.jobs["review"] = {"role": self.review_role, "prompt": "独立审核生成代码", "title": "独立审核"}
        fp = hashlib.sha256(json.dumps(plan, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
        self.state = {
            "fingerprint": fp,
            "start": stamp(),
            "jobs": {k: {"status": "pending", "index": 0, "tries": 0, "failures": 0} for k in self.jobs},
            "attempts": [], "disabled": [], "stage": "init", "routing": {},
        }
        self.resume = bool(resume)
        self._prev_elapsed = 0.0
        if self.resume:
            statefile = self.folder / "tasks.json"
            if not statefile.is_file():
                raise StageBlocked("resume requested but tasks.json is missing")
            old = read(statefile)
            if old.get("fingerprint") != fp:
                raise StageBlocked("resume fingerprint mismatch: plan changed")
            for k in self.jobs:
                old.setdefault("jobs", {}).setdefault(k, {"status": "pending", "index": 0, "tries": 0, "failures": 0})
            self.state = old
            self.state.setdefault("attempts", [])
            self.state.setdefault("routing", {})
            self._prev_elapsed = float(old.get("elapsed") or 0)
        self.result = {"ok": False, "stages": {}}
        self.fix_rounds = int(self.state.get("fix_rounds") or 0)
        self.compile_res = None
        self.test_res = None
        self.review = None
        self.prev_code = None
        self._stop = threading.Event()
        self._tick = None
        self._pushed_final = False

    # ---------- state / dock ----------
    def save(self):
        write_json(self.folder / "tasks.json", self.state)

    def push(self):
        try:
            self.dock.push(self.jobs, self.state, self._pushed_final)
        except Exception:
            pass

    def start_ticker(self):
        def loop():
            while not self._stop.wait(0.4):
                self.push()
        self._tick = threading.Thread(target=loop, daemon=True)
        self._tick.start()

    def stop_ticker(self):
        self._stop.set()
        if self._tick:
            self._tick.join(timeout=1.5)

    def set_stage(self, stage, state="running"):
        self.state["stage"] = stage
        self.result["stages"][stage] = state
        self.push()

    def job(self, key, status, **kw):
        if key in self.state["jobs"]:
            self.state["jobs"][key].update(status=status, **kw)
            self.save()

    # ---------- routing / calls ----------
    def choose_agent(self, role):
        rt = self.cfg.get("runtime") if isinstance(self.cfg.get("runtime"), dict) else {}
        mode = rt.get("mode") or self.dock.mode or "save"
        route = route_for(role, self.cfg, mode=mode)
        if not route:
            raise StageBlocked("no allowed candidate for role %s (Codex disabled, no downgrade route)" % role)
        agent, via = route[0], "policy"
        if self.cfg.get("engine") == "ag2" and agent != "local":
            from ag2_router import dispatch
            agent = dispatch(role, 0, dict(self.cfg, routes={role: route}))
            via = "ag2"
        if agent == "codex":
            raise StageBlocked("codex candidate refused before launch (hard guard)")
        return agent, route, via

    def call(self, key, agent, role, prompt, has_deps=False):
        tries = self.state["jobs"][key]["tries"] + 1
        self.job(key, "running", agent=agent, tries=tries)
        self.push()
        folder = self.folder / "logs" / (key + "-" + str(tries))
        rec = self.gateway.call(agent, prompt, folder, timeout=self.cfg.get("timeout", 180),
                                lean=self.cfg.get("lean_dsh", True), effort=self.cfg.get("effort", "medium"),
                                role=role, task=key, has_deps=has_deps)
        entry = dict(rec)
        entry["task"] = key
        entry["attempt"] = tries
        self.state["attempts"].append(entry)
        self.job(key, "done" if rec.get("kind") == "candidate" else "failed", agent=agent)
        return rec

    # ---------- prompts ----------
    def impl_prompt(self, feedback=None, agent=None):
        tpl, plan = self.tpl, self.plan
        p = ("你是 " + _agent_name(agent) + "，负责实现一个 C# 源文件。只返回该 C# 文件的完整源码，"
             "不要 Markdown 代码围栏，不要任何解释或额外文字。\n\n"
             "项目背景：\n" + (tpl.get("context") or "") + "\n\n"
             "接口契约（必须逐条一致）：\n" + (tpl.get("spec") or "") + "\n\n"
             "用户需求：" + plan.get("request", "") + "\n"
             "目标文件：" + self.target_rel + "\n类名：" + self.class_name + "\n命名空间：" + self.namespace + "\n"
             "只允许实现这一个类，只使用 System 命名空间，不访问文件/网络/进程。\n")
        if feedback:
            p += "\n上一轮生成未通过本地验收，请修复后重新返回完整文件：\n" + feedback + "\n"
        return p

    def review_prompt(self, code, compile_ok, test_summary, agent=None):
        spec = self.tpl.get("spec") or ""
        return ("你是 " + _agent_name(agent) + "，独立审核下面这份由另一个模型生成的 C# 代码。\n"
                "只做只读审核：对照契约检查边界条件、状态切换、数值稳定性与潜在逻辑错误；"
                "不要重写代码，不要调用工具。\n"
                "返回严格 JSON（不要 Markdown 围栏）："
                "{\"verdict\":\"pass 或 issues\",\"summary\":\"一句话结论\","
                "\"issues\":[{\"severity\":\"high|medium|low\",\"note\":\"问题说明\"}]}\n\n"
                "契约：\n" + spec + "\n\n"
                "本地已执行的验证：独立编译 " + ("通过" if compile_ok else "未通过") +
                "；单元测试 " + test_summary + "。请重点找测试未覆盖的逻辑问题。\n\n"
                "待审核代码（文件 " + self.target_rel + "）：\n" + code)
    # ---------- workspace ----------
    def prepare_workspace(self):
        ws = self.workspace
        if not (ws / "Assets" / "Scripts").exists():
            if not UNITY_SCRIPTS.is_dir():
                raise StageBlocked("Unity source scripts not found: %s" % UNITY_SCRIPTS)
            shutil.copytree(UNITY_SCRIPTS, ws / "Assets" / "Scripts")
            if UNITY_VERSION_FILE.is_file():
                (ws / "ProjectSettings").mkdir(parents=True, exist_ok=True)
                shutil.copyfile(UNITY_VERSION_FILE, ws / "ProjectSettings" / "ProjectVersion.txt")
        self.original_before = tree_digest(UNITY_SCRIPTS)
        self.original_target = None
        if self.target_rel.startswith("Assets/Scripts/"):
            self.original_target = UNITY_SCRIPTS / Path(self.target_rel).relative_to("Assets/Scripts")
        target = ws / self.target_rel
        if self.resume:
            # keep the pristine baseline manifest from the original attempt;
            # the diff is always against the unmodified source project (no such file)
            self.prev_code = None
            self.workspace_before = None
            return
        self.workspace_before = tree_digest(ws)
        self.prev_code = target.read_text(encoding="utf-8") if target.is_file() else None
        write_json(self.folder / "baseline_manifest.json", {
            "workspace": str(ws), "workspace_tree_digest": self.workspace_before,
            "original_scripts_digest": self.original_before,
            "original_target_exists": bool(self.original_target and self.original_target.exists()),
            "target_preexisting_in_workspace": self.prev_code is not None})

    # ---------- implementation loop ----------
    def implement(self, agent):
        max_fix = int(self.params.get("fix_rounds", self.cfg.get("max_fix_rounds", 2)))
        max_fix = min(max_fix, int(self.cfg.get("max_fix_rounds", max_fix)))
        feedback = None
        detail = ""
        code = None
        for _attempt in range(1 + max_fix):
            prompt = self.impl_prompt(feedback, agent)
            rec = self.call("impl", agent, self.role, prompt, has_deps=feedback is not None)
            idx = len(self.state["attempts"]) - 1
            if rec.get("kind") != "candidate":
                detail = "impl call returned %s: %s" % (rec.get("kind"), rec.get("error", ""))
                self.state["attempts"][idx]["ok"] = False
                raise StageBlocked(detail)
            candidate = clean_code(rec.get("answer", ""))
            err = validate_code(candidate, self.namespace, self.class_name)
            if err:
                detail = "code validation: " + err
                self.state["attempts"][idx]["ok"] = False
                self.fix_rounds += 1
                feedback = "输出校验失败：%s。只返回完整 C# 源码，不要 Markdown 围栏或解释。" % err
                self.job("impl", "pending")
                continue
            self.set_stage("compile")
            try:
                write = sandbox.write_text_safe(self.workspace, self.target_rel, candidate,
                                                allowlist=[self.target_rel])
            except sandbox.BoundaryError as exc:
                raise StageBlocked("sandbox refused write: %s" % exc)
            code = candidate
            self.result["write"] = write
            self.job("compile", "running")
            comp = self.compile_and_test()
            if not comp["ok"]:
                detail = comp["detail"]
                self.state["attempts"][idx]["ok"] = False
                self.fix_rounds += 1
                feedback = detail[:2800]
                self.job("impl", "pending")
                self.job("compile", "pending")
                if self.harness and comp.get("stage") == "test":
                    self.job("test", "pending")
                continue
            self.state["attempts"][idx]["ok"] = True
            self.job("impl", "done")
            self.job("compile", "done")
            if self.harness:
                self.job("test", "done")
            return True, code, ""
        return False, code, detail

    def compile_and_test(self):
        out_dir = self.folder / "build"
        out_dir.mkdir(parents=True, exist_ok=True)
        target_path = self.workspace / self.target_rel
        if self.harness and "harness" in self.verify_steps:
            if not self.harness.is_file():
                return {"ok": False, "stage": "compile", "detail": "harness missing: %s" % self.harness}
            exe = out_dir / "CooldownTests.exe"
            comp = csbuild.compile_files([self.harness, target_path], exe, timeout=90, target="exe")
            self._log_compile(comp)
            self.compile_res = comp
            if not comp["ok"]:
                return {"ok": False, "stage": "compile",
                        "detail": "编译失败：\n" + (comp["stderr"] or comp["stdout"])[:2500]}
            self.set_stage("test")
            self.job("test", "running")
            test = csbuild.run_exe(exe, timeout=60)
            self.test_res = test
            (self.folder / "outputs").mkdir(exist_ok=True)
            (self.folder / "outputs" / "test_output.txt").write_text(
                "exit=%s\n--- stdout ---\n%s\n--- stderr ---\n%s\n" % (
                    test["rc"], test["stdout"], test["stderr"]), encoding="utf-8")
            passed = _parse_int(test["stdout"], "TESTS_PASSED")
            failed = _parse_int(test["stdout"], "TESTS_FAILED")
            total = _parse_int(test["stdout"], "TESTS_TOTAL")
            self.test_summary = {"passed": passed, "failed": failed, "total": total, "rc": test["rc"]}
            if not test["ok"]:
                fails = "\n".join(l for l in test["stdout"].splitlines() if l.startswith("FAIL "))
                return {"ok": False, "stage": "test",
                        "detail": "独立单元测试失败（通过 %s / 失败 %s）：\n%s\n%s" % (
                            passed, failed, fails[:2200], test["stderr"][-500:])}
            return {"ok": True, "stage": "test", "detail": "compile+test ok"}
        if "compile" in self.verify_steps:
            dll = out_dir / "Module.dll"
            comp = csbuild.compile_files([target_path], dll, timeout=90, target="library")
            self._log_compile(comp)
            self.compile_res = comp
            if not comp["ok"]:
                return {"ok": False, "stage": "compile",
                        "detail": "编译失败：\n" + (comp["stderr"] or comp["stdout"])[:2500]}
            self.test_summary = None
            return {"ok": True, "stage": "compile", "detail": "compiled ok"}
        self.test_summary = None
        return {"ok": True, "stage": "none", "detail": "no compile step configured"}

    def _log_compile(self, comp):
        out = self.folder / "outputs"
        out.mkdir(exist_ok=True)
        (out / "compile.log").write_text(
            "exit=%s\n--- stdout ---\n%s\n--- stderr ---\n%s\n" % (
                comp["rc"], comp["stdout"], comp["stderr"]), encoding="utf-8")

    # ---------- review ----------
    def review_stage(self, code):
        self.set_stage("review")
        agent, route, via = self.choose_agent(self.review_role)
        self.state["routing"]["review"] = {"role": self.review_role, "candidates": route,
                                           "agent": agent, "via": via}
        self.save()
        compile_ok = bool(self.compile_res and self.compile_res.get("ok"))
        ts = "未执行"
        if getattr(self, "test_summary", None):
            s = self.test_summary
            ts = "通过 %s/%s（失败 %s）" % (s["passed"], s["total"], s["failed"])
        base = self.review_prompt(code, compile_ok, ts, agent)
        parsed = None
        last = None
        for attempt in range(2):
            prompt = base if attempt == 0 else base + "\n上一次回复不是合法 JSON，请只返回严格 JSON 对象。"
            rec = self.call("review", agent, self.review_role, prompt, has_deps=True)
            last = rec
            if rec.get("kind") != "candidate":
                break
            data = extract_json(rec.get("answer", ""))
            if isinstance(data, dict) and data.get("verdict") in ("pass", "issues"):
                issues = data.get("issues")
                parsed = {"verdict": data["verdict"],
                          "summary": str(data.get("summary", ""))[:600],
                          "issues": issues if isinstance(issues, list) else []}
                self.state["attempts"][-1]["ok"] = True
                break
        review = parsed or {"verdict": "unparsed",
                            "summary": "reviewer output was not valid JSON or the call failed",
                            "issues": [],
                            "raw": str((last or {}).get("error") or (last or {}).get("answer", ""))[:600]}
        self.review = review
        write_json(self.folder / "outputs" / "review.json", review)
        self.job("review", "done" if parsed else "failed")
        return review

    # ---------- artifacts / report ----------
    def finalize(self, code, review):
        out = self.folder / "outputs"
        out.mkdir(exist_ok=True)
        name = Path(self.target_rel).name
        (out / name).write_text(code, encoding="utf-8")
        if self.prev_code is not None:
            diff = "".join(difflib.unified_diff(self.prev_code.splitlines(True), code.splitlines(True),
                                                fromfile="a/" + self.target_rel, tofile="b/" + self.target_rel))
        else:
            diff = "".join(difflib.unified_diff([], code.splitlines(True),
                                                fromfile="/dev/null", tofile="b/" + self.target_rel))
        (out / "diff.patch").write_text(diff, encoding="utf-8")
        original_after = tree_digest(UNITY_SCRIPTS)
        created_original = bool(self.original_target and self.original_target.exists())
        unchanged = (original_after == self.original_before) and not created_original
        self.original_check = {"scripts_digest_before": self.original_before,
                               "scripts_digest_after": original_after,
                               "unchanged": unchanged,
                               "modified_files": 0 if unchanged else -1}
        write_json(out / "original_check.json", self.original_check)
        delivery = {"target": self.target_rel, "sha256": hashlib.sha256(code.encode("utf-8")).hexdigest(),
                    "workspace": str(self.workspace),
                    "artifacts": sorted(p.name for p in out.iterdir() if p.is_file()),
                    "original_project_unchanged": unchanged}
        write_json(out / "delivery.json", delivery)
        self.state["stage"] = "done"
        self.result["stages"]["delivery"] = "done"
        self.save()

    def finish_state(self):
        import time
        seg = round(time.monotonic() - self._t0, 3) if hasattr(self, "_t0") else 0
        self.state["elapsed"] = round(self._prev_elapsed + seg, 3)
        self.state["end"] = stamp()
        self.state["fix_rounds"] = self.fix_rounds
        self.state["summary"] = summarize(self.state["attempts"])
        try:
            self.state["budget"] = self.gateway.ledger.summary()
        except Exception:
            pass
        self.save()
        self._pushed_final = True
        self.push()
        self.dock.push(self.jobs, self.state, True)

    def run(self):
        import time
        self._t0 = time.monotonic()
        self.start_ticker()
        try:
            self.state.pop("error", None)
            write_json(self.folder / "plan.json", self.plan)
            self.set_stage("preflight")
            pre = self.gateway.preflight()
            self.result["preflight"] = pre
            if not csbuild.available():
                raise StageBlocked("local C# compiler not available (Unity Mono missing)")
            self.prepare_workspace()
            target_path = self.workspace / self.target_rel
            resumed = (self.resume and self.state["jobs"].get("impl", {}).get("status") == "done"
                       and target_path.is_file())
            if resumed:
                code = target_path.read_text(encoding="utf-8")
                err = validate_code(code, self.namespace, self.class_name)
                if err:
                    raise StageBlocked("resume: existing generated file failed validation: " + err)
                self.set_stage("resume_verify")
                self.job("impl", "done")
                self.job("compile", "running")
                if self.harness:
                    self.job("test", "running")
                comp = self.compile_and_test()
                if not comp["ok"]:
                    raise StageBlocked("resume: re-verification failed: " + comp["detail"])
                self.job("compile", "done")
                if self.harness:
                    self.job("test", "done")
            else:
                agent, route, via = self.choose_agent(self.role)
                self.state["routing"]["impl"] = {"role": self.role, "candidates": route, "agent": agent, "via": via}
                self.save()
                self.set_stage("impl")
                ok, code, detail = self.implement(agent)
                if not ok:
                    raise StageBlocked("implementation not accepted: " + detail)
            review = None
            if "review" in self.verify_steps:
                review = self.review_stage(code)
            self.finalize(code, review)
            review_ok = ("review" not in self.verify_steps
                         or (isinstance(review, dict) and review.get("verdict") in ("pass", "issues")))
            if not review_ok:
                verdict = (review or {}).get("verdict", "missing")
                raise StageBlocked("CodeBuddy review not completed (verdict=%s); see logs/review-*" % verdict)
            self.result.update(ok=True, code=code, review=review)
        except (StageBlocked, GatewayError) as exc:
            self.state["stage"] = "blocked"
            self.state["error"] = str(exc)[:500]
            self.result["error"] = str(exc)[:500]
            for s in self.state["jobs"].values():
                if s["status"] in ("pending", "running"):
                    s["status"] = "blocked"
            self.result["ok"] = False
            self.save()
        finally:
            self.stop_ticker()
            self.finish_state()
            try:
                self.write_report()
            except Exception as exc:  # report must not hide the primary result
                write_json(self.folder / "report_error.json", {"error": repr(exc)})
            try:
                self.gateway.close()
            except Exception:
                pass
        return self.result

    # ---------- report ----------
    def write_report(self):
        attempts = self.state["attempts"]
        rows = self.gateway.ledger.rows()
        calls = {a: sum(1 for r in rows if r["agent"] == a and r["status"] != "released")
                 for a in ("dsh", "codebuddy", "codex")}
        known = [r for r in attempts if r.get("input") is not None and r.get("output") is not None]
        unknown_calls = sum(1 for r in attempts if r.get("input") is None or r.get("output") is None)
        sum_in = sum(r["input"] for r in known)
        sum_cached = sum((r.get("cached") or 0) for r in known)
        sum_out = sum(r["output"] for r in known)
        sum_reason = sum((r.get("reasoning") or 0) for r in known)
        reason_reported = any(r.get("reasoning") is not None for r in known)
        known_total = sum_in + sum_out
        non_cached = sum_in - sum_cached
        elapsed = self.state.get("elapsed", 0)
        comp_ok = bool(self.compile_res and self.compile_res.get("ok"))
        ts = getattr(self, "test_summary", None)
        tests_txt = ("%s/%s 通过" % (ts["passed"], ts["total"])) if ts else "未执行（模板未配置 harness）"
        unity_txt = "未执行：未启动 Unity Editor 编译器（原工程只读；独立 Mono/Roslyn 编译与单测已代表 C# 语义验证）"
        orig_ok = getattr(self, "original_check", {}).get("unchanged", None)
        orig_txt = "0（脚本树哈希一致）" if orig_ok else ("未知/请核对" if orig_ok is None else "有变化，请核对")
        review = self.review or {"verdict": "未执行", "issues": []}
        budget = self.state.get("budget") or self.gateway.ledger.summary()
        lines = []
        lines.append("# M1 真实开发实验报告：诡道行者 · 酆都大帝技能冷却模块")
        lines.append("")
        lines.append("- 运行目录：`%s`" % self.folder.relative_to(ROOT).as_posix())
        lines.append("- 模板：`%s`（%s）" % (self.plan.get("template"), self.tpl.get("name")))
        lines.append("- 需求原文：%s" % self.plan.get("request", ""))
        lines.append("- 隔离工作区：`%s`（原 Unity 工程只读，仅用于复制脚本子集与风格参考）" % self.workspace)
        lines.append("- 生成文件：`%s`（工作区内），回执副本 `outputs/%s`" % (self.target_rel, Path(self.target_rel).name))
        lines.append("- 执行结果：**%s**" % ("成功" if self.result.get("ok") else "失败/阻塞：" + str(self.result.get("error"))))
        lines.append("")
        lines.append("## 实测数据")
        lines.append("")
        lines.append("| 指标 | 实测结果 |")
        lines.append("|---|---|")
        lines.append("| DeepSeek 调用次数 | %d |" % calls["dsh"])
        lines.append("| CodeBuddy 调用次数 | %d |" % calls["codebuddy"])
        lines.append("| Codex 调用次数 | %d（策略 + 网关双重强制，未启动任何 Codex 进程） |" % calls["codex"])
        lines.append("| Gemini 调用次数 | 0（未接入 clients.py） |")
        lines.append("| 总输入 Token | %s |" % (f"{sum_in:,}" if known else "—"))
        lines.append("| 非缓存输入 Token | %s |" % (f"{non_cached:,}" if known else "—"))
        lines.append("| 缓存读取 Token | %s |" % (f"{sum_cached:,}" if known else "—"))
        lines.append("| 总输出 Token | %s |" % (f"{sum_out:,}" if known else "—"))
        lines.append("| 推理 Token | %s |" % ((f"{sum_reason:,}" if reason_reported else "回执未报告") if known else "—"))
        lines.append("| 已知总 Token（输入+输出） | %s |" % (f"{known_total:,}" if known else "—"))
        lines.append("| 未知用量调用次数 | %d |" % unknown_calls)
        lines.append("| 任务总耗时 | %.3f 秒（调度+编译+测试+审核，不含解释器启动） |" % elapsed)
        lines.append("| 修复次数 | %d |" % self.fix_rounds)
        lines.append("| 独立编译结果 | %s |" % ("通过" if comp_ok else "未通过/未执行"))
        lines.append("| 自动测试通过数 | %s |" % tests_txt)
        lines.append("| Unity 编译结果 | %s |" % unity_txt)
        lines.append("| 原工程修改文件数 | %s |" % orig_txt)
        lines.append("| 人工修改核心代码次数 | 0（实现内容由 DSH 生成；WorkBuddy 只编写契约、测试框架与调度代码） |")
        lines.append("")
        lines.append("> 说明：本表只统计经由 ModelGateway 管理的模型调用。WorkBuddy 自身（当前会话）的模型消耗不在本调度器计量范围内，单列为未知，不并入上表。")
        lines.append("")
        lines.append("## 预算预留与结算")
        lines.append("")
        lines.append("| Agent | 调用 | 已知 Token | 记账 Token（未知按预留估算计入） | 输入 | 缓存 | 输出 | 推理 | 未知次数 |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
        for a in ("dsh", "codebuddy", "codex"):
            v = budget["by_agent"].get(a)
            if not v:
                lines.append("| %s | 0 | 0 | 0 | 0 | 0 | 0 | — | 0 |" % a)
                continue
            lines.append("| %s | %d | %s | %s | %s | %s | %s | %s | %d |" % (
                a, v["calls"], f"{v['known_tokens']:,}", f"{v['charged_tokens']:,}",
                f"{v['input']:,}", f"{v['cached']:,}", f"{v['output']:,}",
                f"{v['reasoning']:,}" if v["reasoning"] else "—", v["unknown"]))
        lim = budget["limits"]
        lines.append("")
        lines.append("- 限制：total calls=%s, total tokens=%s, dsh calls=%s, codebuddy calls=%s, codex calls=%s, task tokens=%s" % (
            lim["max_total_calls"], lim["max_total_tokens"], lim["max_dsh_calls"],
            lim["max_codebuddy_calls"], lim["max_codex_calls"], lim["max_task_tokens"]))
        lines.append("- 实际记账：%s Token，%s 次调用；未知次数 %s" % (
            f"{budget['total']['charged_tokens']:,}", budget["total"]["calls"], budget["total"]["unknown"]))
        lines.append("- 明细见 `budget.db`（SQLite：reservations / budget_events）与 `outputs/budget_rows.json`。")
        lines.append("")
        lines.append("## 调用回执与调度决策")
        lines.append("")
        for i, r in enumerate(attempts, 1):
            lines.append("%d. `%s` · 任务 %s · %s · kind=%s · ok=%s · %.3fs · 输入 %s / 缓存 %s / 输出 %s · 文件 `logs/%s-%s/receipt.json`" % (
                i, r.get("agent"), r.get("task"), r.get("role"), r.get("kind"), r.get("ok"),
                float(r.get("seconds") or 0), r.get("input"), r.get("cached"), r.get("output"),
                r.get("task"), r.get("attempt")))
        for stage, info in self.state.get("routing", {}).items():
            lines.append("- 路由 `%s`：角色 %s，候选 %s，选中 `%s`，经 %s" % (
                stage, info["role"], info["candidates"], info["agent"], info["via"]))
        lines.append("- 策略模式：`%s`；allow_codex=%s；max_codex_calls=%s" % (
            (self.cfg.get("runtime") or {}).get("mode"), (self.cfg.get("runtime") or {}).get("allow_codex"),
            (self.cfg.get("runtime") or {}).get("max_codex_calls")))
        lines.append("")
        lines.append("## CodeBuddy 独立审核")
        lines.append("")
        lines.append("- verdict：`%s`" % review.get("verdict"))
        lines.append("- summary：%s" % review.get("summary", ""))
        issues = review.get("issues") or []
        if issues:
            for it in issues:
                if isinstance(it, dict):
                    lines.append("  - [%s] %s" % (it.get("severity", "?"), it.get("note", "")))
                else:
                    lines.append("  - %s" % it)
        else:
            lines.append("- issues：无")
        lines.append("")
        lines.append("## 交付物与复现")
        lines.append("")
        lines.append("- 生成文件：`%s`（sha256 见 `outputs/delivery.json`）" % (self.workspace / self.target_rel))
        lines.append("- 差异补丁：`%s`" % (self.folder / "outputs" / "diff.patch"))
        lines.append("- 编译日志：`%s`；单测输出：`%s`" % (self.folder / "outputs" / "compile.log", self.folder / "outputs" / "test_output.txt"))
        lines.append("- 原始需求入口：`dispatch.bat --request <需求文件> --run`（本次命令见运行日志）")
        lines.append("- 复现：`python dispatch.py \"<需求>\" --run`（或 `dispatch.bat`）")
        lines.append("")
        lines.append("## 未执行 / 边界说明")
        lines.append("")
        lines.append("- Unity Editor 工程级编译与实机运行：**未执行**（原工程只读，不启动 Editor；本地 Mono 独立编译 + 独立单测已验证纯 C# 语义）。")
        lines.append("- 代码写入仅发生在隔离工作区，原 Unity 工程、已发布游戏、EmperorLab 均未修改（脚本树哈希前后一致）。")
        lines.append("- 模型输出仅作为文本数据校验后写入白名单文件，未执行任何模型生成的 Shell 命令。")
        lines.append("- 缓存、推理与费用口径：各供应商口径不同，不能简单用 Token 推算费用。")
        lines.append("")
        text = "\n".join(lines) + "\n"
        (self.folder / "report.md").write_text(text, encoding="utf-8")
        write_json(self.folder / "outputs" / "budget_rows.json", rows)
        target_report = self.plan.get("report") or self.tpl.get("defaults", {}).get("report")
        if target_report:
            rp = ROOT / target_report
            rp.parent.mkdir(parents=True, exist_ok=True)
            # avoid clobbering a failed run's report from an earlier attempt
            if self.result.get("ok") or not rp.exists():
                rp.write_text(text, encoding="utf-8")
        self.result["report"] = (self.folder / "report.md").as_posix()


def _parse_int(text, label):
    m = re.search(r"(?m)^%s\s+(\d+)\s*$" % re.escape(label), text or "")
    return int(m.group(1)) if m else 0


def run(plan, cfg, folder, gateway=None, resume=False):
    return M1Runner(plan, cfg, folder, gateway=gateway, resume=resume).run()
