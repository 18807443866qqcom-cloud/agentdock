"""General engineering workflow runner (managed multi-task dispatcher).

Consumes a workflow plan (see triage.build_workflow_plan):
  tasks[]: {id, kind: code_file|doc|review, role, prompt, target?, class_name?,
            namespace?, depends_on[], priority, title}
Executes each task through gateway.ModelGateway (budget reservation / Codex
guard / token settlement), routes roles via policy.route_for (save mode:
CodeBuddy develops, DSH reviews/backs up; Codex hard-disabled), validates and
writes generated artifacts into an isolated workspace via sandbox, verifies
C# with local Mono compiler, and writes artifacts/report.

No model-generated command is ever executed; model output is data only.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

import csbuild
import m1_runner as m1
import sandbox
from clients import stamp
from dock import Dock
from events import read, write_json
from gateway import BudgetExceeded, GatewayError, ModelGateway, PolicyBlocked
from policy import route_for

ROOT = Path(__file__).resolve().parent


class WorkflowBlocked(RuntimeError):
    pass


def _slug_ok(s: str) -> bool:
    return bool(re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", s or ""))


def _fingerprint(plan: dict, cfg: dict) -> str:
    sem = {"plan": plan, "lean_dsh": bool(cfg.get("lean_dsh")), "effort": cfg.get("effort", "medium")}
    return hashlib.sha256(json.dumps(sem, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def _relax_cfg(cfg: dict) -> dict:
    """Roomier resource envelope for full-capability CLI edits.

    This only relaxes *resource* limits (budget/timeout), never the CLI's
    capabilities. The dispatcher still does no content gating: it dispatches,
    watches progress, and reports the resulting diff.
    """
    c = dict(cfg)
    b = dict(c.get("budget") or {})
    floors = {"max_total_calls": 8, "max_total_tokens": 300000, "max_task_tokens": 200000,
              "max_dsh_calls": 6, "max_codebuddy_calls": 6, "max_dsh_tokens": 200000,
              "max_codebuddy_tokens": 200000, "max_runtime_minutes": 90, "max_fix_rounds": 2}
    for k, floor in floors.items():
        try:
            b[k] = max(int(b.get(k) or 0), floor)
        except (TypeError, ValueError):
            b[k] = floor
    c["budget"] = b
    try:
        c["timeout"] = max(float(c.get("timeout") or 300), 600)
    except (TypeError, ValueError):
        c["timeout"] = 600
    try:
        c["call_hard_timeout"] = max(float(c.get("call_hard_timeout") or 900), 1800)
    except (TypeError, ValueError):
        c["call_hard_timeout"] = 1800
    c["max_fix_rounds"] = max(int(c.get("max_fix_rounds") or b.get("max_fix_rounds") or 1), 1)
    # one isolated workspace => one CLI at a time, so file-level progress
    # detection stays attributable to a single call
    c["parallel"] = 1
    return c


def _snapshot_files(root):
    root = Path(root)
    out = {}
    skip_dirs = (".git", "__pycache__", "node_modules", ".venv-ag2", "bin", "obj")
    for p in root.rglob("*"):
        if p.is_symlink() or not p.is_file():
            continue
        if any(part in skip_dirs for part in p.parts):
            continue
        try:
            data = p.read_bytes()
        except OSError:
            continue
        out[p.relative_to(root).as_posix()] = (hashlib.sha256(data).hexdigest(), len(data))
    return out


def _diff_snapshots(before, after):
    changed = sorted(k for k in after if k in before and after[k][0] != before[k][0])
    added = sorted(k for k in after if k not in before)
    deleted = sorted(k for k in before if k not in after)
    return changed, added, deleted


def cleanup_workspace(workspace, keep_rel):
    """Delete non-deliverable files left in the isolated workspace.

    `keep_rel` is the allowlist of relative deliverable paths (code/doc/html
    from task outputs). Everything else under the workspace is removed, then
    empty directories are pruned bottom-up. Returns removed relative paths.
    """
    ws = Path(workspace).resolve()
    keep = set()
    for rel in keep_rel or []:
        if not rel:
            continue
        try:
            keep.add((ws / rel).resolve())
        except OSError:
            pass
    removed = []
    if not ws.is_dir():
        return removed
    entries = sorted(ws.rglob("*"), key=lambda p: len(p.parts), reverse=True)
    for p in entries:
        try:
            if p.is_symlink() or p.is_file():
                rp = p.resolve()
                if rp not in keep and (rp == ws or ws in rp.parents):
                    rel = p.relative_to(ws).as_posix()
                    p.unlink()
                    removed.append(rel)
            elif p.is_dir():
                if p == ws:
                    continue
                try:
                    next(p.iterdir())
                except StopIteration:
                    p.rmdir()
        except OSError:
            pass
    return sorted(removed)


def _strip_fence(text: str) -> str:
    s = (text or "").strip()
    m = re.fullmatch(r"```(?:\w+)?\s*\n(.*?)\n```", s, re.S)
    if m:
        s = m.group(1).strip()
    return s


def _find_node() -> str | None:
    node = shutil.which("node")
    if node:
        return node
    try:
        cands = sorted((Path.home() / ".workbuddy" / "binaries" / "node" / "versions").glob("*/node.exe"))
        if cands:
            return str(cands[-1])
    except OSError:
        pass
    return None


def _find_edge() -> str | None:
    for cand in (shutil.which("msedge"),
                 r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                 r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if cand and Path(cand).is_file():
            return cand
    return None


AGENT_LABELS = {"dsh": "DeepSeek DSH", "codebuddy": "CodeBuddy", "codex": "Codex"}


def _agent_label(agent) -> str:
    return AGENT_LABELS.get(agent or "", agent or "模型")


def _task_prompt(task: dict, request: str, dep_ctx: str, feedback: str | None, agent=None) -> str:
    kind = task["kind"]
    if kind == "html_file":
        p = task.get("prompt") or ("编写一个完整的单文件 HTML5 网页游戏。\n用户需求：" + (request or ""))
        p += "\n规则：不要在磁盘留下任何临时/调试/中间文件；交付只保留目标 HTML 成果。"
        if feedback:
            p += "\n\n上一轮输出未通过本地验收，请修复后重新输出完整 HTML 源码（不要 Markdown 围栏或解释）：\n" + feedback[:2400] + "\n"
        return p
    if kind == "agent_edit":
        # Full-capability dispatch: no code fences, no JSON schema, no "only
        # return the file" constraint. The CLI works directly in its cwd.
        p = ("你是 " + _agent_label(agent) + "，拥有当前工作目录的完整读写与命令执行权限。"
             "当前工作目录就是本次任务的隔离工程副本，请直接在其中完成需求：可以创建、修改、删除文件，"
             "运行构建/检查命令，调用你自己的工具，充分发挥你的全部能力。\n\n"
             "用户总体需求：" + (request or "").strip() + "\n\n当前任务：" + (task.get("prompt") or "").strip() + "\n\n"
             "约定：只在当前工作目录内作业，不要访问或改动工作区之外的目录；"
             "完成后用自然语言简述你做了什么即可，不需要按任何特定格式返回代码，也不需要生成额外报告文件。\n")
        if dep_ctx:
            p += "\n可参考的上游产物（仅作上下文）：\n" + dep_ctx
        if feedback:
            p += "\n进度检测提示（上一轮结果）：\n" + feedback[:1600] + "\n"
        return p
    base = "用户总体需求：" + (request or "").strip() + "\n\n当前任务：" + task.get("prompt", "") + "\n"
    if kind == "code_file":
        p = ("你是 " + _agent_label(agent) + "，负责实现一个 C# 源文件。只返回该 C# 文件的完整源码，"
             "不要 Markdown 代码围栏，不要任何解释或额外文字。\n\n" + base +
             "\n目标文件：" + task["target"] + "\n类名：" + task.get("class_name", "") +
             "\n命名空间：" + task.get("namespace", "PhantomWayfarer") + "\n"
             "契约：仅使用 System 命名空间，不引用 UnityEngine 或任何外部库；只能有一个 public sealed class，"
             "类名与上面一致；不访问文件/网络/进程、不使用反射、无静态可变字段；兼容 C# 9。\n"
             "规则：不要创建或保留任何临时文件、草稿、日志等非成果文件；只输出目标文件内容。\n")
    elif kind == "doc":
        p = ("你是 " + _agent_label(agent) + "，负责编写一份 Markdown 文档。只返回文档正文，不要代码围栏，不要额外解释。\n\n" + base +
             "\n目标文件：" + task["target"] + "\n要求：结构清晰、内容准确、与已有产物一致，使用中文。\n"
             "规则：不要创建或保留任何临时文件、草稿、中间产物；只输出文档正文。\n")
    else:  # review
        p = ("你是 " + _agent_label(agent) + "，对以下由其他模型生成的工程产物做独立只读审核。不要重写代码、不要调用工具、不要创建或修改任何文件。\n\n" + base +
             "\n只返回严格 JSON（不要 Markdown 围栏）："
             "{\"verdict\":\"pass 或 issues\",\"summary\":\"一句话结论\","
             "\"issues\":[{\"severity\":\"high|medium|low\",\"note\":\"问题说明\"}]}\n\n"
             "待审核产物：\n" + dep_ctx)
    if kind != "review" and dep_ctx:
        p += "\n可参考的上游产物（仅作上下文）：\n" + dep_ctx
    if feedback:
        p += "\n上一轮输出未通过本地校验，请修复后重新输出完整内容：\n" + feedback[:2400] + "\n"
    return p


class WorkflowRunner:
    def __init__(self, plan: dict, cfg: dict, folder, gateway=None, resume: bool = False):
        self.plan = plan
        self.tasks = list(plan.get("tasks") or [])
        self.has_edit = any(t.get("kind") == "agent_edit" for t in self.tasks)
        cfg = _relax_cfg(cfg) if self.has_edit else cfg
        self.cfg = cfg
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.resume = bool(resume)
        self.jobs = {t["id"]: t for t in self.tasks}
        self._validate_plan()
        # isolated workspace under <root>/experiments/
        ws_rel = (plan.get("workspace") or ("experiments/workflows/" + self.folder.name)).replace("\\", "/")
        if "<run>" in ws_rel or ws_rel.endswith("/<run>"):
            ws_rel = ws_rel.replace("<run>", self.folder.name)
        self.workspace = sandbox.ensure_workspace(ROOT / ws_rel, ROOT)
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.plan = dict(self.plan, workspace=ws_rel)
        self.source_snapshot = None
        if self.has_edit:
            # Never clobber an existing isolated copy on resume.
            if not self.resume and not any(self.workspace.iterdir()):
                self._prepare_edit_workspace()
            else:
                self.source_snapshot = _snapshot_files(self.workspace)
        self.gateway = gateway or ModelGateway(cfg, self.folder, runs_dir=ROOT / "runs")
        self.own_gateway = gateway is None
        self.ledger = getattr(self.gateway, "ledger", None)
        rt = cfg.get("runtime") if isinstance(cfg.get("runtime"), dict) else {}
        self.mode = rt.get("mode") or "save"
        mf = self.cfg.get("max_fix_rounds", 1)
        self.max_fix = max(0, int(mf if mf is not None else 1))
        fp = _fingerprint({"tasks": self.tasks, "workspace": ws_rel, "request": plan.get("request", "")}, cfg)
        statefile = self.folder / "tasks.json"
        if statefile.is_file():
            old = read(statefile)
            if old.get("fingerprint") != fp:
                raise WorkflowBlocked("resume fingerprint mismatch: plan changed")
            self.state = old
            for j in self.state["jobs"].values():
                if j.get("status") == "running":
                    j["status"] = "pending"
                elif j.get("status") in ("failed", "blocked"):
                    # resume re-attempts unfinished work; completed outputs are still hash-verified below
                    j["status"] = "pending"
                    j["failures"] = 0
                    j.pop("error", None)
            self.state.pop("error", None)
        else:
            self.state = {
                "kind": "workflow", "fingerprint": fp, "stage": "preflight",
                "start": stamp(), "elapsed": 0.0, "end": None,
                "jobs": {t["id"]: {"status": "pending", "tries": 0, "failures": 0, "agent": None} for t in self.tasks},
                "attempts": [], "disabled": [], "outputs": {}, "routing": {},
            }
        self.state.setdefault("attempts", [])
        self.state.setdefault("disabled", [])
        self.state.setdefault("outputs", {})
        self.state.setdefault("routing", {})
        self._prev_elapsed = float(self.state.get("elapsed") or 0.0)
        self._t0 = time.monotonic()
        self.dock = Dock(self.folder, dict(self.plan, name=self.plan.get("name", "工程任务")), False,
                         ledger=self.ledger, runtime=cfg.get("runtime"))

    # ---------- validation ----------
    def _prepare_edit_workspace(self):
        """Copy the source project into the isolated workspace for agent_edit tasks."""
        src = Path(self.plan.get("source_root") or ROOT)
        if not src.is_dir():
            raise WorkflowBlocked("source_root not found: %s" % src)
        ignore = shutil.ignore_patterns(
            ".git", ".venv-ag2", "__pycache__", "runs", "experiments", "dist", "node_modules",
            "budget.db", "*.pyc", "*.zip", "AgentDock*.png", "_shot*", "_budget_*", "_game_*",
            "_term_*", "_chain_*", "_stream_*", "_swap_*", "_playtest*", "budget-*.json")
        try:
            shutil.copytree(src, self.workspace, ignore=ignore, dirs_exist_ok=True)
        except shutil.Error as exc:
            raise WorkflowBlocked("prepare isolated workspace failed: %s" % exc)
        # Keep an empty runs/ skeleton so tools that read <root>/runs/dock.json
        # (e.g. AgentDock.exe --check) can resolve their state path in the copy.
        try:
            (self.workspace / "runs").mkdir(exist_ok=True)
        except OSError:
            pass
        self.source_snapshot = _snapshot_files(self.workspace)
        self.plan = dict(self.plan, source_root=str(src), source_note="isolated copy under experiments/workflows")

    def _validate_plan(self):
        if not self.tasks:
            raise WorkflowBlocked("workflow plan has no tasks")
        if len(self.tasks) > 8:
            raise WorkflowBlocked("too many tasks (max 8)")
        ids = [t.get("id") for t in self.tasks]
        if len(ids) != len(set(ids)) or not all(_slug_ok(i) for i in ids):
            raise WorkflowBlocked("invalid or duplicate task id")
        for t in self.tasks:
            if t.get("kind") not in ("code_file", "doc", "review", "html_file", "agent_edit"):
                raise WorkflowBlocked("unsupported task kind: %r" % (t.get("kind"),))
            if not set(t.get("depends_on") or []) <= set(ids):
                raise WorkflowBlocked("unknown dependency in %s" % t["id"])
            if t["kind"] in ("code_file", "doc", "html_file"):
                rel = t.get("target")
                if not rel or not isinstance(rel, str):
                    raise WorkflowBlocked("task %s missing target" % t["id"])
                ext = ".cs" if t["kind"] == "code_file" else (".md" if t["kind"] == "doc" else ".html")
                # real boundary check: absolute / .. / drive / extension / symlink handled by sandbox at write time
                if Path(rel).is_absolute() or rel.startswith(("/", "\\")) or ":" in rel or ".." in Path(rel).parts:
                    raise WorkflowBlocked("unsafe target path in %s: %r" % (t["id"], rel))
                if not rel.lower().endswith(ext):
                    raise WorkflowBlocked("target extension mismatch in %s: %r" % (t["id"], rel))
            if t.get("kind") == "code_file":
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", t.get("class_name", "") or ""):
                    raise WorkflowBlocked("task %s missing/invalid class_name" % t["id"])
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", t.get("namespace", "") or ""):
                    raise WorkflowBlocked("task %s missing/invalid namespace" % t["id"])
        # cycle check
        seen = set()
        for _ in self.tasks:
            seen.update(t["id"] for t in self.tasks if set(t.get("depends_on") or []) <= seen)
        if seen != set(ids):
            raise WorkflowBlocked("cyclic dependency in workflow plan")

    def save(self):
        self.state["budget"] = self.ledger.summary() if self.ledger is not None else None
        self.state["workspace"] = str(self.workspace)
        self.state["elapsed"] = round(self._prev_elapsed + (time.monotonic() - self._t0), 3)
        write_json(self.folder / "tasks.json", self.state)

    def push(self, final=False):
        self.state["stage"] = self.state.get("stage", "")
        try:
            self.dock.push(self.jobs, self.state, final)
        except Exception:
            pass

    def _log_attempt(self, rec: dict, task_id: str, attempt: int, ok: bool | None, note: str = ""):
        entry = dict(rec)
        entry["task"] = task_id
        entry["attempt"] = attempt
        entry["ok"] = bool(ok)
        if note:
            entry["note"] = note
        self.state["attempts"].append(entry)

    # ---------- task execution (runs in worker thread) ----------
    def _dep_context(self, task: dict) -> str:
        blocks = []
        for did in task.get("depends_on") or []:
            out = self.state["outputs"].get(did)
            if out and out.get("type") == "agent_edit":
                ch = ", ".join((out.get("changed") or [])[:20])
                ad = ", ".join((out.get("added") or [])[:20])
                blocks.append("### %s (agent_edit 改动)\nchanged: %s\nadded: %s\n工作区: %s" % (
                    did, ch or "-", ad or "-", out.get("workspace", "")))
            if out and out.get("type") in ("code_file", "doc", "html_file") and out.get("path"):
                try:
                    txt = (self.workspace / out["path"]).read_text(encoding="utf-8", errors="replace")
                    blocks.append("### %s (%s)\n%s" % (did, out["path"], txt[:12000]))
                except OSError:
                    pass
        return "\n\n".join(blocks)

    def _review_context(self, task: dict) -> str:
        blocks = []
        for tid, out in self.state["outputs"].items():
            if tid == task["id"]:
                continue
            if out.get("type") in ("code_file", "doc", "html_file") and out.get("path"):
                try:
                    txt = (self.workspace / out["path"]).read_text(encoding="utf-8", errors="replace")
                    blocks.append("### %s (%s)\n%s" % (tid, out["path"], txt[:40000]))
                except OSError:
                    pass
        return "\n\n".join(blocks) if blocks else "（暂无已生成的产物）"

    def _check_build_wpf(self):
        """Deterministic build check on the isolated copy (progress info only)."""
        script = self.workspace / "build-dock.ps1"
        if not script.is_file():
            return {"ok": None, "note": "build-dock.ps1 不在隔离副本中，跳过编译检查"}
        import os
        ps = (shutil.which("powershell") or shutil.which("pwsh")
              or str(Path(os.environ.get("SystemRoot", r"C:\Windows")) /
                     "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"))
        if not Path(ps).is_file():
            return {"ok": None, "note": "powershell 不可用，跳过编译检查"}
        # AgentDock.exe --check reads <root>/runs/<dir>/dock.json. The isolated
        # copy has no runs/ content, so provide a temporary minimal state file
        # purely as check scaffolding, then remove it before the diff snapshot.
        check_dir = self.workspace / "runs" / "_wpf_check"
        created = False
        try:
            check_dir.mkdir(parents=True, exist_ok=True)
            (check_dir / "dock.json").write_text(json.dumps({
                "nonce": "wpf-check", "owner": 0, "updated": 0, "final": True,
                "title": "WPF 编译自检", "stopped": False, "paused": False,
                "offline": False, "mode": "save",
                "done": 0, "total": 0, "cards": {}, "waiting": [], "log": ["wpf check"], "rows": [],
            }, ensure_ascii=False), encoding="utf-8")
            created = True
        except OSError:
            pass
        try:
            pr = subprocess.run([ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                                cwd=str(self.workspace), capture_output=True, timeout=240,
                                encoding="utf-8", errors="replace")
            return {"ok": pr.returncode == 0, "rc": pr.returncode,
                    "stdout": (pr.stdout or "")[-3000:], "stderr": (pr.stderr or "")[-3000:]}
        except Exception as exc:
            return {"ok": None, "note": "编译检查异常：%s" % exc}
        finally:
            if created:
                shutil.rmtree(check_dir, ignore_errors=True)

    def _finish_agent_edit(self, task: dict, rec: dict, tid: str):
        """Progress detection only: observe the file-level diff, never gate content."""
        before = self.source_snapshot or {}
        after = _snapshot_files(self.workspace)
        changed, added, deleted = _diff_snapshots(before, after)
        checks = {}
        if "build_wpf" in (task.get("verify") or []):
            checks["build_wpf"] = self._check_build_wpf()
        out = {
            "type": "agent_edit", "path": None,
            "changed": changed, "added": added, "deleted": deleted,
            "verify": checks, "answer_preview": (rec.get("answer") or "")[:6000],
            "workspace": str(self.workspace), "cwd": str(self.workspace),
            "agent": rec.get("agent"), "seconds": rec.get("seconds"),
        }
        outdir = self.folder / "outputs"
        outdir.mkdir(exist_ok=True)
        write_json(outdir / ("edit_%s.json" % tid), out)
        lines = ["agent_edit 进度检测差异清单：%s" % task.get("title", tid),
                 "工作区：%s" % self.workspace, "CLI：%s" % rec.get("agent"),
                 "", "changed (%d):" % len(changed)] + ["  M " + x for x in changed] + [
                 "", "added (%d):" % len(added)] + ["  A " + x for x in added] + [
                 "", "deleted (%d):" % len(deleted)] + ["  D " + x for x in deleted] + [
                 "", "verify: " + json.dumps(checks, ensure_ascii=False)[:3000],
                 "", "模型回复摘录：", out["answer_preview"]]
        (outdir / ("edit_%s.diff.txt" % tid)).write_text("\n".join(lines) + "\n", encoding="utf-8")
        if not (changed or added or deleted):
            return rec, "retry", ("CLI 已完成回复，但进度检测未发现任何文件改动；"
                                  "请直接在当前工作目录里完成实际文件修改，不要只回复说明文字。")
        self.source_snapshot = after
        return rec, "ok", out

    def _run_task(self, task: dict, agent: str, attempt: int, route: list, feedback: str | None):
        """Execute one attempt. Returns (rec, outcome). outcome: ok|retry|switch|fail|blocked."""
        tid = task["id"]
        folder = self.folder / "logs" / ("%s-%d" % (tid, attempt))
        kind = task["kind"]
        if kind == "review":
            dep_ctx = self._review_context(task)
        else:
            dep_ctx = self._dep_context(task)
        prompt = _task_prompt(task, self.plan.get("request", ""), dep_ctx, feedback, agent=agent)
        try:
            kw = dict(lean=self.cfg.get("lean_dsh", True), effort=self.cfg.get("effort", "medium"),
                      role=task["role"], task=tid,
                      has_deps=bool(task.get("depends_on")) or bool(dep_ctx))
            if kind == "agent_edit":
                kw["cwd"] = str(self.workspace)
            rec = self.gateway.call(agent, prompt, folder, timeout=self.cfg.get("timeout", 180), **kw)
        except (BudgetExceeded, PolicyBlocked) as exc:
            return {"agent": agent, "kind": "blocked", "answer": "", "error": str(exc)[:240], "seconds": 0,
                    "input": None, "cached": None, "output": None, "reasoning": None}, "blocked", str(exc)
        except GatewayError as exc:
            return {"agent": agent, "kind": "blocked", "answer": "", "error": str(exc)[:240], "seconds": 0,
                    "input": None, "cached": None, "output": None, "reasoning": None}, "blocked", str(exc)
        if rec.get("kind") != "candidate":
            ekind = rec.get("kind") or "failed"
            outcome = "switch" if (ekind in ("auth", "quota", "model", "unavailable", "process", "timeout") and len(route) > 1) else "fail"
            return rec, outcome, "call returned %s: %s" % (ekind, str(rec.get("error") or "")[:200])

        raw = rec.get("answer", "")
        if kind == "agent_edit":
            return self._finish_agent_edit(task, rec, tid)
        if kind == "code_file":
            code = m1.clean_code(raw)
            err = m1.validate_code(code, task.get("namespace", "PhantomWayfarer"), task["class_name"])
            if err:
                return rec, "retry", "code validation failed: " + err
            try:
                write = sandbox.write_text_safe(self.workspace, task["target"], code,
                                                allowlist=[task["target"]], allowed_ext=(".cs",))
            except sandbox.BoundaryError as exc:
                return rec, "fail", "sandbox refused write: %s" % exc
            # local compile verification
            build_dir = self.folder / "build"
            build_dir.mkdir(parents=True, exist_ok=True)
            comp = csbuild.compile_files([str(self.workspace / task["target"])], build_dir / (tid + ".dll"), target="library")
            (self.folder / "outputs").mkdir(exist_ok=True)
            (self.folder / "outputs" / ("compile_%s.log" % tid)).write_text(
                "exit=%s\n--- stdout ---\n%s\n--- stderr ---\n%s\n" % (comp["rc"], comp["stdout"], comp["stderr"]),
                encoding="utf-8")
            if not comp["ok"]:
                return rec, "retry", "C# compile failed:\n" + (comp["stderr"] or comp["stdout"])[:2000]
            return rec, "ok", {"type": "code_file", "path": write["path"], "sha256": write["sha256"],
                               "bytes": write["bytes"], "compile_ok": True}
        if kind == "html_file":
            html_text = _strip_fence(raw).strip()
            if len(html_text.encode("utf-8")) < 4000:
                return rec, "retry", "HTML output too short (%d bytes)" % len(html_text.encode("utf-8"))
            low = html_text.lower()
            need_canvas = bool(task.get("game"))
            if "<script" not in low or "</html>" not in low or (need_canvas and "<canvas" not in low):
                return rec, "retry", "HTML must be a complete single file with inline <script> and </html>" + (
                    " and <canvas> (game task)" if need_canvas else "")
            if re.search(r'(?:src|href)\s*=\s*["\']https?://', html_text, re.I):
                return rec, "retry", "external resource reference is not allowed (must be fully self-contained)"
            try:
                write = sandbox.write_text_safe(self.workspace, task["target"], html_text + "\n",
                                                allowlist=[task["target"]], allowed_ext=(".html",), max_bytes=800 * 1024)
            except sandbox.BoundaryError as exc:
                return rec, "fail", "sandbox refused write: %s" % exc
            out_dir = self.folder / "outputs"
            out_dir.mkdir(exist_ok=True)
            # 1) inline JS syntax check (node --check)
            scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html_text, re.S | re.I)
            js = "\n;\n".join(s for s in scripts if s.strip())
            js_ok = False
            js_note = "no inline script"
            if js.strip():
                jsf = self.folder / "build" / (tid + ".js")
                jsf.parent.mkdir(parents=True, exist_ok=True)
                jsf.write_text(js, encoding="utf-8")
                node = _find_node()
                if node:
                    try:
                        pr = subprocess.run([node, "--check", str(jsf)], capture_output=True, timeout=40,
                                            encoding="utf-8", errors="replace")
                        (out_dir / ("jscheck_%s.log" % tid)).write_text(
                            "exit=%s\n--- stdout ---\n%s\n--- stderr ---\n%s\n" % (pr.returncode, pr.stdout, pr.stderr),
                            encoding="utf-8")
                        if pr.returncode != 0:
                            return rec, "retry", "JS syntax check failed:\n" + (pr.stderr or pr.stdout)[:1800]
                        js_ok = True
                        js_note = "node --check ok"
                    except Exception as exc:
                        js_note = "node check error: %s" % exc
                else:
                    js_note = "node not found (skipped)"
            # 2) headless Edge render smoke test: page must render to a real screenshot
            shot = out_dir / ("preview_%s.png" % tid)
            shot_ok = False
            shot_note = "edge not found (skipped)"
            edge = None if self.cfg.get("skip_headless_render") else _find_edge()
            if self.cfg.get("skip_headless_render"):
                shot_note = "skipped by config (unit test)"
                shot_ok = None
            if edge:
                url = (self.workspace / task["target"]).resolve().as_uri()
                try:
                    if shot.exists():
                        shot.unlink()
                    pr = subprocess.run([edge, "--headless=new", "--disable-gpu", "--hide-scrollbars",
                                         "--window-size=1280,800", "--virtual-time-budget=4000",
                                         "--screenshot=" + str(shot), url],
                                        capture_output=True, timeout=60, encoding="utf-8", errors="replace")
                    size = shot.stat().st_size if shot.exists() else 0
                    (out_dir / ("render_%s.log" % tid)).write_text(
                        "exit=%s shot_bytes=%s\n--- stdout ---\n%s\n--- stderr ---\n%s\n" % (
                            pr.returncode, size, (pr.stdout or "")[-1500:], (pr.stderr or "")[-1500:]),
                        encoding="utf-8")
                    if size < 5000:
                        return rec, "retry", "headless browser render produced no usable screenshot (bytes=%d): %s" % (
                            size, (pr.stderr or "")[:600])
                    shot_ok = True
                    shot_note = "edge render ok (%d bytes)" % size
                except subprocess.TimeoutExpired:
                    return rec, "retry", "headless browser render timed out"
                except OSError as exc:
                    shot_note = "edge launch error: %s" % exc
            return rec, "ok", {"type": "html_file", "path": write["path"], "sha256": write["sha256"],
                               "bytes": write["bytes"], "js_ok": js_ok, "js_note": js_note,
                               "render_ok": shot_ok, "render_note": shot_note,
                               "screenshot": ("preview_%s.png" % tid) if shot.exists() else None}
        if kind == "doc":
            doc = _strip_fence(raw).strip()
            if len(doc.encode("utf-8")) < 40:
                return rec, "retry", "document too short"
            try:
                write = sandbox.write_text_safe(self.workspace, task["target"], doc + "\n",
                                                allowlist=[task["target"]], allowed_ext=(".md",), max_bytes=256 * 1024)
            except sandbox.BoundaryError as exc:
                return rec, "fail", "sandbox refused write: %s" % exc
            return rec, "ok", {"type": "doc", "path": write["path"], "sha256": write["sha256"], "bytes": write["bytes"]}
        # review
        from templates import extract_json
        data = extract_json(raw)
        if not isinstance(data, dict) or data.get("verdict") not in ("pass", "issues"):
            return rec, "retry", "review output was not valid verdict JSON"
        issues = data.get("issues") if isinstance(data.get("issues"), list) else []
        out = {"type": "review", "verdict": data["verdict"], "summary": str(data.get("summary", ""))[:600], "issues": issues}
        write_json(self.folder / "outputs" / ("review_%s.json" % tid), out)
        return rec, "ok", out

    # ---------- main loop ----------
    def run(self):
        self.state["stage"] = "preflight"
        self.save()
        self.push()
        try:
            if hasattr(self.gateway, "preflight"):
                self.gateway.preflight()
            if self.ledger is not None and hasattr(self.ledger, "mark_unknown_open"):
                self.ledger.mark_unknown_open()
        except Exception as exc:
            return self._blocked("preflight failed: %s" % exc)
        # resume: verify completed artifacts still match
        for tid, st in self.state["jobs"].items():
            if st["status"] != "done":
                continue
            t = self.jobs[tid]
            out = self.state["outputs"].get(tid) or {}
            if t["kind"] in ("code_file", "doc"):
                p = self.workspace / (out.get("path") or t.get("target", ""))
                if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest() != out.get("sha256"):
                    st["status"] = "pending"
                    self.state["outputs"].pop(tid, None)
        self.state["stage"] = "implement"
        self.save()
        started = time.monotonic()
        rt_min = self.cfg.get("max_runtime_minutes") or (self.cfg.get("budget") or {}).get("max_runtime_minutes")
        parallel = max(1, min(int(self.cfg.get("parallel", 3) or 1), 3))
        active = {}
        feedback = {}
        try:
            with ThreadPoolExecutor(parallel) as pool:
                while True:
                    self.dock.commands()
                    self.push()
                    if self.dock.stop:
                        for st in self.state["jobs"].values():
                            if st["status"] in ("pending", "running"):
                                st["status"] = "blocked"
                                st["error"] = "stopped by user"
                        break
                    if rt_min and time.monotonic() - started > float(rt_min) * 60:
                        for st in self.state["jobs"].values():
                            if st["status"] == "pending":
                                st["status"] = "blocked"
                                st["error"] = "runtime budget exceeded"
                        break
                    busy_agents = {a for (_, a) in active.values()}
                    busy_tasks = set()
                    progressed = False
                    for tid, st in self.state["jobs"].items():
                        if st["status"] != "pending" or tid in busy_tasks:
                            continue
                        t = self.jobs[tid]
                        deps = list(t.get("depends_on") or [])
                        dep_states = [self.state["jobs"][d]["status"] for d in deps]
                        if any(x in ("failed", "blocked") for x in dep_states):
                            st["status"] = "blocked"
                            st["error"] = "dependency failed/blocked: " + ",".join(deps)
                            progressed = True
                            continue
                        if any(x != "done" for x in dep_states):
                            continue
                        if st.get("route") is None:
                            try:
                                rt = route_for(t["role"], self.cfg, mode=self.mode)
                            except ValueError as exc:
                                st["status"] = "blocked"
                                st["error"] = str(exc)
                                progressed = True
                                continue
                            st["route"] = [a for a in rt if a not in self.state["disabled"]] if rt != ["local"] else rt
                            st["index"] = 0
                            st["failures"] = 0
                            self.state["routing"][tid] = {"role": t["role"], "route": rt}
                        route = [a for a in (st.get("route") or []) if a not in self.state["disabled"]]
                        if not route:
                            st["status"] = "blocked"
                            st["error"] = "no allowed/available candidate (codex disabled or channels unavailable)"
                            progressed = True
                            continue
                        idx = min(st.get("index", 0), len(route) - 1)
                        agent = route[idx]
                        if agent == "local":  # local tasks are deterministic writes only; not used by triage
                            st["status"] = "failed"
                            st["error"] = "local task without action"
                            progressed = True
                            continue
                        if agent in busy_agents:
                            continue
                        st["status"] = "running"
                        st["agent"] = agent
                        st["tries"] += 1
                        attempt = st["tries"]
                        st["route"] = route
                        busy_tasks.add(tid)
                        busy_agents.add(agent)
                        self.save()
                        fb = feedback.get(tid)
                        fut = pool.submit(self._run_task, t, agent, attempt, route, fb)
                        active[fut] = (tid, agent)
                        progressed = True
                    if not active:
                        if progressed:
                            continue
                        break
                    done, _ = wait(active, timeout=0.4, return_when=FIRST_COMPLETED)
                    for fut in done:
                        tid, agent = active.pop(fut)
                        st = self.state["jobs"][tid]
                        try:
                            rec, outcome, detail = fut.result()
                        except Exception as exc:  # defensive: worker bug
                            rec, outcome, detail = {"agent": agent, "kind": "process_error", "error": str(exc)[:240]}, "fail", str(exc)
                        if outcome == "ok":
                            self.state["outputs"][tid] = detail
                            self._log_attempt(rec, tid, st["tries"], True)
                            st["status"] = "done"
                            st["failures"] = 0
                            st["agent"] = agent
                            feedback.pop(tid, None)
                        elif outcome == "retry":
                            self._log_attempt(rec, tid, st["tries"], False, detail)
                            st["failures"] = st.get("failures", 0) + 1
                            if st["failures"] <= self.max_fix:
                                feedback[tid] = str(detail)
                                st["tries"] = st.get("tries", 0)  # next try increments normally; do not count extra
                                st["status"] = "pending"
                                self.state["last_feedback"] = {tid: str(detail)[:500]}
                            else:
                                st["status"] = "failed"
                                st["error"] = str(detail)[:400]
                        elif outcome == "switch":
                            self._log_attempt(rec, tid, st["tries"], False, detail)
                            self.state["disabled"].append(agent)
                            st["agent"] = None
                            remaining = [a for a in st.get("route", []) if a not in self.state["disabled"]]
                            if remaining and bool((self.cfg.get("runtime") or {}).get("allow_automatic_fallback", True)):
                                st["status"] = "pending"
                                st["route"] = remaining
                                st["index"] = 0
                            else:
                                st["status"] = "failed"
                                st["error"] = "agent %s unavailable: %s" % (agent, detail[:200])
                        elif outcome == "blocked":
                            self._log_attempt(rec, tid, st["tries"], False, detail)
                            st["status"] = "blocked"
                            st["error"] = str(detail)[:400]
                        else:  # fail
                            self._log_attempt(rec, tid, st["tries"], False, detail)
                            st["status"] = "failed"
                            st["error"] = str(detail)[:400]
                        self.save()
        except Exception as exc:
            self._finish_state()
            return {"ok": False, "error": "workflow crashed: %s: %s" % (type(exc).__name__, exc),
                    "report": str(self.folder / "report.md")}
        # finalize
        self.state["stage"] = "report"
        self._finish_state()
        self._write_report()
        self.state["stage"] = "done" if all(s["status"] == "done" for s in self.state["jobs"].values()) else "blocked"
        self.save()
        self.push(final=True)
        if self.own_gateway:
            try:
                self.gateway.close()
            except Exception:
                pass
        ok = all(s["status"] == "done" for s in self.state["jobs"].values())
        failed = {k: v.get("error") for k, v in self.state["jobs"].items() if v["status"] != "done"}
        reviews = {k: v for k, v in self.state["outputs"].items() if v.get("type") == "review"}
        return {"ok": ok, "error": None if ok else json.dumps(failed, ensure_ascii=False)[:500],
                "report": str(self.folder / "report.md"), "workspace": str(self.workspace),
                "tasks": self.state, "reviews": reviews}

    def _blocked(self, reason: str):
        self.state["stage"] = "blocked"
        self.state["error"] = reason
        self._finish_state()
        self.save()
        self.push(final=True)
        if self.own_gateway:
            try:
                self.gateway.close()
            except Exception:
                pass
        return {"ok": False, "error": reason, "report": None, "tasks": self.state}

    def _finish_state(self):
        if self.state.get("end") is None:
            self.state["end"] = stamp()
        self.save()

    def _write_report(self):
        s = self.state
        out = self.folder / "outputs"
        out.mkdir(exist_ok=True)
        # Full-capability agent_edit: the whole isolated copy IS the deliverable,
        # so never prune it. For classic data-only tasks, delete leftovers.
        if self.has_edit:
            cleaned = []
            keep = ["<isolated project workspace preserved>"]
            s["cleanup"] = {"removed": [], "kept": keep,
                            "skipped": "agent_edit 隔离副本整体为成果，不做清理；改动清单见 outputs/edit_*.diff.txt"}
        else:
            keep = [o.get("path") for o in s["outputs"].values()
                    if o.get("type") in ("code_file", "doc", "html_file") and o.get("path")]
            cleaned = cleanup_workspace(self.workspace, keep)
            s["cleanup"] = {"removed": cleaned, "kept": keep}
        (out / "task_results.json").write_text(json.dumps(s["outputs"], ensure_ascii=False, indent=2), encoding="utf-8")
        budget = self.ledger.summary() if self.ledger is not None else None
        rows = []
        if self.ledger is not None and hasattr(self.ledger, "rows"):
            try:
                rows = self.ledger.rows()
            except Exception:
                rows = []
        write_json(out / "budget_rows.json", rows)
        # copy generated files into outputs/ so the Studio frontend can preview them
        for tid, o in s["outputs"].items():
            if o.get("type") in ("code_file", "doc", "html_file") and o.get("path"):
                try:
                    (out / Path(o["path"]).name).write_bytes((self.workspace / o["path"]).read_bytes())
                except OSError:
                    pass
        total = (budget or {}).get("total") or {}
        by = (budget or {}).get("by_agent") or {}
        lim = (budget or {}).get("limits") or {}
        md = []
        md.append("# 工程分流执行报告：%s\n" % self.plan.get("name", "工程任务"))
        md.append("- 运行目录：`%s`" % self.folder.name)
        md.append("- 需求原文：%s" % (self.plan.get("request", "").strip().replace("\n", " ")))
        md.append("- 隔离工作区：`%s`" % self.workspace)
        md.append("- 模式：工程分流 workflow（模板命中：%s）" % self.plan.get("template", "workflow_engineering"))
        md.append("- 执行结果：**%s**\n" % ("成功" if all(x["status"] == "done" for x in s["jobs"].values()) else "未完全成功"))
        md.append("## 任务与分流结果\n")
        md.append("| 任务 | 类型 | 角色 | Agent | 状态 | 尝试 | 目标 | 说明 |")
        md.append("|---|---|---|---|---|---:|---|---|")
        for tid, t in self.jobs.items():
            st = s["jobs"][tid]
            o = s["outputs"].get(tid) or {}
            note = o.get("summary") if o.get("type") == "review" else (st.get("error") or "")
            md.append("| %s %s | %s | %s | %s | %s | %d | %s | %s |" % (
                tid, t.get("title", "")[:24].replace("|", " "), t["kind"], t["role"], st.get("agent") or "-",
                st["status"], st.get("tries", 0),
                o.get("path") or t.get("target") or ("隔离副本" if t["kind"] == "agent_edit" else "-"),
                str(note or "").replace("|", " ").replace("\n", " ")[:70]))
        md.append("\n## 交付文件（仅写入隔离工作区）\n")
        any_file = False
        for tid, o in s["outputs"].items():
            if o.get("path"):
                any_file = True
                md.append("- `%s`（sha256 `%s`，%s bytes）" % (o["path"], o.get("sha256", ""), o.get("bytes", "?")))
            if o.get("type") == "review":
                md.append("- 审核 `%s`：**%s** — %s" % (tid, o.get("verdict"), o.get("summary", "")))
        if not any_file:
            md.append("- （无单文件产物）")
        edits = {k: v for k, v in s["outputs"].items() if v.get("type") == "agent_edit"}
        if edits:
            md.append("\n## CLI 全权限执行与进度检测（agent_edit）\n")
            md.append("- 插件职责：只做需求分诊、任务分发、进程与实时输出监控、文件级差异检测；不做内容准入、不要求模型按格式输出。")
            md.append("- CLI 启动参数：DSH `--permission-mode danger-full-access --approval-policy never`；CodeBuddy `--tools default --permission-mode bypassPermissions --dangerously-skip-permissions`。")
            md.append("- CLI 工作目录：隔离工程副本（原工程只读）；改动清单由快照哈希对比得出，不由模型自述。\n")
            for k, v in edits.items():
                md.append("### %s（%s，%.1fs）\n" % (k, v.get("agent") or "-", float(v.get("seconds") or 0)))
                for label, key in (("修改", "changed"), ("新增", "added"), ("删除", "deleted")):
                    items = v.get(key) or []
                    md.append("- %s %d 项：%s" % (label, len(items), "、".join(items[:25]) + ("…" if len(items) > 25 else "") or "-"))
                chk = v.get("verify") or {}
                if chk:
                    md.append("- 确定性检查：`%s`" % json.dumps(chk, ensure_ascii=False)[:1200])
                md.append("- 清单文件：`outputs/edit_%s.json`、`outputs/edit_%s.diff.txt`" % (k, k))
                if v.get("answer_preview"):
                    md.append("- 模型回复摘录：%s" % str(v["answer_preview"])[:400].replace("\n", " ").replace("|", " "))
                md.append("")
        md.append("\n## 预算与用量（仅统计经 ModelGateway 的受管调用）\n")
        if total:
            md.append("| Agent | 调用 | 已知 Token | 记账 Token | 输入 | 缓存 | 输出 | 未知次数 |")
            md.append("|---|---:|---:|---:|---:|---:|---:|---:|")
            for a, x in by.items():
                md.append("| %s | %d | %s | %s | %s | %s | %s | %d |" % (
                    a, x.get("calls", 0), f"{x.get('known_tokens', 0):,}", f"{x.get('charged_tokens', 0):,}",
                    f"{x.get('input', 0):,}", f"{x.get('cached', 0):,}", f"{x.get('output', 0):,}", x.get("unknown", 0)))
            md.append("\n- 合计：调用 %s 次，已知输入 %s / 缓存 %s / 输出 %s，记账 %s Token，未知用量 %s 次" % (
                total.get("calls", 0), f"{total.get('input', 0):,}", f"{total.get('cached', 0):,}",
                f"{total.get('output', 0):,}", f"{total.get('charged_tokens', 0):,}", total.get("unknown", 0)))
            md.append("- 限制：max_total_calls=%s, max_total_tokens=%s, max_dsh_calls=%s, max_codebuddy_calls=%s, max_codex_calls=%s" % (
                lim.get("max_total_calls"), lim.get("max_total_tokens"), lim.get("max_dsh_calls"),
                lim.get("max_codebuddy_calls"), lim.get("max_codex_calls")))
        else:
            md.append("- 无预算记录")
        md.append("- Codex 自动/手动调用：0（策略 allow_codex=false、max_codex_calls=0，网关进程启动前硬拦截）")
        md.append("- 未知用量不记为 0；空白项表示该通道回执未给出。\n")
        md.append("## 边界\n")
        if self.has_edit:
            md.append("- 原工程只读：先把源工程复制成隔离副本 `%s`，CLI 以该副本为工作目录全权限执行；原工程未被改动。" % self.workspace)
            md.append("- 传统单文件任务（code_file/doc/html_file）仍是「模型输出当数据校验后写入」；agent_edit 任务则由 CLI 在副本内自主使用工具与命令，插件不解析、不改写、不限制其输出。")
            md.append("- 隔离副本整体视为成果，任务结束不执行非成果文件清理；如需合并回原工程，由主控助手验收后决定。")
            md.append("- 插件只记录 PID、实时输出（`live.json` / `live.text.txt` / `live.stdout.txt` / `live.stderr.txt`）与文件级快照差异。")
        else:
            md.append("- 所有写入均限定在隔离工作区并通过路径白名单/穿越检查；未修改原 Unity 工程、已发布游戏或 EmperorLab。")
            md.append("- 模型输出仅当作数据校验后写入，未执行模型生成的任何命令。")
            md.append("- 非成果文件清理：任务结束已清理工作区内临时/非成果文件 %d 项%s；工作区只保留成果交付物。" % (
                len(cleaned), ("（" + ", ".join(cleaned[:8]) + ("…" if len(cleaned) > 8 else "") + "）") if cleaned else ""))
            md.append("- Unity Editor 工程级编译/实机运行未执行（只做本地 Mono 独立编译与文件级校验）。")
        md.append("\n## 验收与交付（主控助手核验清单）\n")
        md.append("1. 读取本报告、`outputs/task_results.json` 与 `outputs/budget_rows.json`，核对任务全部完成、失败/阻塞为 0。")
        if self.has_edit:
            md.append("2. 阅读 `outputs/edit_<task>.diff.txt` 与 `edit_<task>.json`：逐项核对 changed/added/deleted、确定性检查结果与模型回复摘录；再直接打开隔离副本里的改动文件人工验收。")
            md.append("3. 核对预算：调用不超上限、Codex 调用为 0、未知用量不当作 0。")
            md.append("4. 质量过关后由主控助手把改动汇总/串联成最终成果；只有验收通过才决定是否把副本中的改动合并回原工程。未通过可执行 `dispatch.py --resume-run %s` 续跑。\n" % self.folder.name)
        else:
            md.append("2. 逐项核对生成文件与 sha256、本地编译日志 `outputs/compile_*.log`，以及审核任务的 verdict；有 issues 时阅读并判断是否可接受。")
            md.append("3. 核对预算：调用不超上限、Codex 调用为 0、未知用量不当作 0。")
            md.append("4. 质量过关后由主控助手把产物、审核结论与用量汇总成最终交付；未通过可执行 `dispatch.py --resume-run %s` 续跑（已完成且哈希一致的任务跳过）。\n" % self.folder.name)
        (self.folder / "report.md").write_text("\n".join(md) + "\n", encoding="utf-8")


def run(plan: dict, cfg: dict, folder, gateway=None, resume: bool = False) -> dict:
    try:
        runner = WorkflowRunner(plan, cfg, folder, gateway=gateway, resume=resume)
    except (WorkflowBlocked, sandbox.BoundaryError) as exc:
        return {"ok": False, "error": str(exc), "report": None}
    return runner.run()
