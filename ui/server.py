"""AgentDock Studio backend: local-only HTTP server for the no-terminal frontend.

Uses only the Python standard library plus the existing workflow-lab modules
(templates / settings / policy / dispatch). No model calls happen here; the UI
shells out to dispatch.py, which is the same backend as the CLI.
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import templates as tplib  # noqa: E402
import triage as tri_module  # noqa: E402
from clients import setup_path  # noqa: E402
from policy import codex_policy, route_for  # noqa: E402
from settings import load_config, runtime_of  # noqa: E402

setup_path()

LOCK = threading.Lock()
PROC: dict = {"popen": None, "sid": None, "started": None, "returncode": None, "run_hint": None}
LOG: deque = deque(maxlen=400)


def _log(line: str) -> None:
    ts = datetime.now().strftime("%H:%M:%S")
    with LOCK:
        LOG.append(f"{ts}  {line}")


def _project_cfg() -> dict:
    try:
        return load_config(ROOT)
    except Exception as exc:  # config error should surface in UI, not crash server
        _log(f"配置读取失败: {exc}")
        return {}


def _templates() -> list:
    try:
        tpls = tplib.load_templates()
    except Exception as exc:
        _log(f"模板读取失败: {exc}")
        return []
    out = []
    for tid, t in tpls.items():
        out.append({
            "id": tid,
            "name": t.get("name") or tid,
            "reserved": bool(t.get("reserved")),
            "kind": t.get("kind"),
            "defaults": {k: (t.get("defaults") or {}).get(k) for k in ("target_file", "class_name", "namespace", "workspace")},
        })
    return out


def _limits(cfg: dict) -> dict:
    rt = runtime_of(cfg)
    allow, limit = codex_policy(cfg)
    b = cfg.get("budget") if isinstance(cfg.get("budget"), dict) else {}
    return {
        "runtime": {k: rt.get(k) for k in ("mode", "allow_codex", "require_codex_approval", "max_codex_calls",
                                           "max_agent_retries", "allow_automatic_fallback")},
        "budget": b,
        "codex": {"allowed": allow, "max_calls": limit},
        "engine": cfg.get("engine"),
        "lean_dsh": cfg.get("lean_dsh"),
        "effort": cfg.get("effort"),
        "timeout": cfg.get("timeout"),
    }


def _safe_run(name: str) -> Path | None:
    if not name or not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
        return None
    d = ROOT / "runs" / name
    return d if d.is_dir() else None


def _run_dirs():
    runs = ROOT / "runs"
    if not runs.is_dir():
        return []
    dirs = [p for p in runs.iterdir() if p.is_dir() and p.name.startswith(("req-", "ui-"))
            and ((p / "tasks.json").is_file() or (p / "dock.json").is_file() or (p / "report.md").is_file())]
    return sorted(dirs, key=lambda p: p.stat().st_mtime, reverse=True)


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return None


def _run_summary(d: Path) -> dict:
    dock = _read_json(d / "dock.json") or {}
    tasks = _read_json(d / "tasks.json") or {}
    report = d / "report.md"
    ok = None
    if report.is_file():
        try:
            ok = "执行结果：**成功**" in report.read_text(encoding="utf-8", errors="replace")
        except OSError:
            ok = None
    return {
        "id": d.name,
        "title": dock.get("title") or (tasks.get("summary") and d.name) or d.name,
        "updated": dock.get("updated") or d.stat().st_mtime,
        "final": bool(dock.get("final")),
        "ok": ok,
        "stage": dock.get("stage") or tasks.get("stage") or "",
        "elapsed": tasks.get("elapsed"),
        "done": dock.get("done"),
        "total": dock.get("total"),
        "mode": dock.get("mode"),
    }


def _latest_run_id() -> str | None:
    with LOCK:
        hint = PROC.get("run_hint")
    if hint and _safe_run(hint) and (ROOT / "runs" / hint / "dock.json").is_file():
        return hint
    for d in _run_dirs():
        if (d / "dock.json").is_file() or (d / "tasks.json").is_file():
            return d.name
    return None


def _file_list(d: Path) -> list:
    items = []
    out = d / "outputs"
    if out.is_dir():
        for p in sorted(out.iterdir()):
            if p.is_file():
                items.append({"name": p.name, "dir": "outputs", "size": p.stat().st_size})
    if (d / "report.md").is_file():
        items.append({"name": "report.md", "dir": ".", "size": (d / "report.md").stat().st_size})
    return items


def _read_dock(run_dir: Path) -> dict:
    d = _safe_run(run_dir.name) if run_dir else None
    if not d:
        return {}
    dock = _read_json(d / "dock.json") or {}
    tasks = _read_json(d / "tasks.json") or {}
    summary = {}
    if d.joinpath("outputs", "review.json").is_file():
        summary["review"] = _read_json(d / "outputs" / "review.json")
    tr = _read_json(d / "outputs" / "task_results.json")
    if isinstance(tr, dict):
        summary["task_results"] = tr
        reviews = {k: v for k, v in tr.items() if isinstance(v, dict) and v.get("type") == "review"}
        if reviews and "review" not in summary:
            verdicts = [v.get("verdict") for v in reviews.values()]
            summary["review"] = {
                "verdict": "issues" if "issues" in verdicts else ("pass" if "pass" in verdicts else "unparsed"),
                "summary": "；".join("%s: %s" % (k, v.get("summary", "")) for k, v in reviews.items())[:500],
                "issues": [i for v in reviews.values() for i in (v.get("issues") or [])],
            }
    if d.joinpath("outputs", "delivery.json").is_file():
        summary["delivery"] = _read_json(d / "outputs" / "delivery.json")
    if d.joinpath("outputs", "original_check.json").is_file():
        summary["original_check"] = _read_json(d / "outputs" / "original_check.json")
    return {
        "id": d.name,
        "dock": dock,
        "tasks": {
            "kind": tasks.get("kind"),
            "stage": tasks.get("stage"),
            "elapsed": tasks.get("elapsed"),
            "fix_rounds": tasks.get("fix_rounds"),
            "jobs": tasks.get("jobs"),
            "error": tasks.get("error"),
            "fingerprint": tasks.get("fingerprint"),
        },
        "workflow": tasks.get("kind") == "workflow",
        "extra": summary,
        "files": _file_list(d),
        "report_ok": _run_summary(d).get("ok"),
        "resumed": bool((_read_json(d / "request.json") or {}).get("resumed")),
    }


def _proc_state() -> dict:
    with LOCK:
        p = PROC.get("popen")
        alive = bool(p and p.poll() is None)
        return {
            "alive": alive,
            "returncode": None if alive else (p.poll() if p else PROC.get("returncode")),
            "started": PROC.get("started"),
            "run_hint": PROC.get("run_hint"),
            "pid": p.pid if p else None,
        }


def _spawn(args: list, hint: str | None = None) -> None:
    py = str(ROOT / ".venv-ag2" / "Scripts" / "python.exe")
    if not Path(py).is_file():
        py = sys.executable
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
    p = subprocess.Popen([py, "-X", "utf8", str(ROOT / "dispatch.py"), *args], cwd=str(ROOT),
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         text=True, encoding="utf-8", errors="replace", bufsize=1,
                         creationflags=flags, env=env)
    with LOCK:
        PROC.update(popen=p, started=time.time(), returncode=None, run_hint=hint)
    _log("已启动 dispatch.py " + " ".join(args[:2]))

    def pump():
        assert p.stdout is not None
        for line in p.stdout:
            line = line.rstrip("\r\n")
            if line:
                _log(line)
        rc = p.wait()
        with LOCK:
            PROC["returncode"] = rc
        _log(f"调度进程结束，退出码 {rc}")

    threading.Thread(target=pump, daemon=True).start()


def _tail_text(path: Path, max_bytes: int = 12000) -> str:
    try:
        size = path.stat().st_size
        with open(path, "rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def _live_payload(run_id):
    d = _safe_run(run_id) if run_id else None
    agents = {}
    if d and (d / "logs").is_dir():
        entries = []
        for sub in (d / "logs").iterdir():
            if not sub.is_dir():
                continue
            meta = _read_json(sub / "live.json")
            if not isinstance(meta, dict):
                continue
            entries.append((str(meta.get("started") or ""), sub.stat().st_mtime, meta, sub))
        entries.sort(key=lambda x: (x[0], x[1]))
        for _started, _mtime, meta, sub in entries:
            agent = meta.get("agent") or "?"
            agents[agent] = {
                "agent": agent, "task": meta.get("task"), "pid": meta.get("pid"),
                "status": meta.get("status"), "kind": meta.get("kind"),
                "ok": bool(meta.get("ok")) or (meta.get("kind") == "candidate" and meta.get("status") == "done"),
                "rc": meta.get("rc"), "started": meta.get("started"), "ended": meta.get("ended"),
                "seconds": meta.get("seconds"),
                "cmd": " ".join(str(x) for x in (meta.get("cmd") or [])),
                "stdout": _tail_text(sub / "live.stdout.txt"),
                "stderr": _tail_text(sub / "live.stderr.txt"),
                "progress": _tail_text(sub / "live.text.txt", 40000),
                "log_dir": sub.name,
            }
    return {"run": (d.name if d else None), "agents": agents, "generated": time.time()}


def _preview_payload(text: str, template: str | None) -> dict:
    cfg = _project_cfg()
    tpls = tplib.load_templates()
    if template:
        if template not in tpls:
            return {"ok": False, "error": f"未知模板：{template}"}
        tid = template
        tpl = tpls[tid]
        if tpl.get("reserved"):
            return {"ok": True, "matched": False, "decision": "general", "reserved": True, "template_id": tid,
                    "triage": {"need_plugin": False, "decision": "general", "reason": f"模板 {tid} 是预留模板，暂无运行器。"},
                    "limits": _limits(cfg)}
        plan = dispatch_build_plan(tid, tpl, text)
        routes = {}
        try:
            routes["impl"] = {"role": plan["role"], "candidates": route_for(plan["role"], cfg)}
            if "review" in plan["verify"]:
                routes["review"] = {"role": plan["review_role"], "candidates": route_for(plan["review_role"], cfg)}
        except ValueError as exc:
            routes["error"] = str(exc)
        return {"ok": True, "matched": True, "decision": "template", "reserved": False,
                "match": {"matched": True, "template_id": tid, "source": "manual"}, "plan": plan,
                "routes": routes, "limits": _limits(cfg)}
    tri = tri_module.triage(text, cfg, tpls)
    decision = tri.get("decision")
    if decision == "template":
        tid = tri["template_id"]
        tpl = tpls[tid]
        plan = dispatch_build_plan(tid, tpl, text)
        routes = {}
        try:
            routes["impl"] = {"role": plan["role"], "candidates": route_for(plan["role"], cfg)}
            if "review" in plan["verify"]:
                routes["review"] = {"role": plan["review_role"], "candidates": route_for(plan["review_role"], cfg)}
        except ValueError as exc:
            routes["error"] = str(exc)
        return {"ok": True, "matched": True, "decision": "template", "reserved": False, "triage": tri,
                "match": tri.get("match"), "plan": plan, "routes": routes, "limits": _limits(cfg)}
    if decision == "workflow":
        task_routes = {}
        for t in tri["plan"].get("tasks", []):
            try:
                task_routes[t["id"]] = route_for(t["role"], cfg)
            except ValueError as exc:
                task_routes[t["id"]] = ["<错误: %s>" % exc]
        return {"ok": True, "matched": False, "decision": "workflow", "triage": tri, "plan": tri["plan"],
                "task_routes": task_routes, "limits": _limits(cfg)}
    return {"ok": True, "matched": False, "decision": "general", "triage": tri,
            "match": {"matched": False, "reason": tri.get("reason")}, "limits": _limits(cfg)}


def dispatch_build_plan(tid, tpl, text):
    import dispatch as _d
    return _d.build_plan(tid, tpl, text, None)


def handle_api(method: str, path: str, query: dict, body: dict):
    if path == "/api/bootstrap" and method == "GET":
        cfg = _project_cfg()
        return 200, {
            "project": str(ROOT),
            "templates": _templates(),
            "limits": _limits(cfg),
            "recent": [_run_summary(d) for d in _run_dirs()[:12]],
            "has_venv": (ROOT / ".venv-ag2" / "Scripts" / "python.exe").is_file(),
        }
    if path == "/api/state" and method == "GET":
        rid = (query.get("run") or [None])[0] or _latest_run_id()
        with LOCK:
            log = list(LOG)
        proc = _proc_state()
        run = _read_dock(_safe_run(rid)) if rid and _safe_run(rid) else {}
        return 200, {"proc": proc, "run": run, "log": log[-120:]}
    if path == "/api/live" and method == "GET":
        rid = (query.get("run") or [None])[0] or _latest_run_id()
        return 200, _live_payload(rid)
    if path == "/api/preview" and method == "POST":
        text = (body.get("text") or "").strip()
        if not text:
            return 400, {"ok": False, "error": "需求不能为空"}
        return 200, _preview_payload(text, (body.get("template") or "").strip() or None)
    if path == "/api/run" and method == "POST":
        if _proc_state()["alive"]:
            return 409, {"ok": False, "error": "已有任务在运行，请等待结束"}
        resume = (body.get("resume_run") or "").strip()
        if resume:
            if not _safe_run(resume):
                return 400, {"ok": False, "error": f"运行目录不存在：{resume}"}
            _spawn(["--resume-run", resume], hint=resume)
            return 200, {"ok": True, "started": True, "mode": "resume", "run": resume}
        text = (body.get("text") or "").strip()
        if not text:
            return 400, {"ok": False, "error": "需求不能为空"}
        args = [text, "--run"]
        tpl = (body.get("template") or "").strip()
        if tpl:
            args += ["--template", tpl]
        _spawn(args, hint=None)
        return 200, {"ok": True, "started": True, "mode": "run"}
    if path == "/api/stop" and method == "POST":
        run = (body.get("run") or "").strip()
        d = _safe_run(run)
        if d:
            dock = _read_json(d / "dock.json") or {}
            nonce = dock.get("nonce")
            if nonce:
                controls = d / ("cmd-" + nonce)
                controls.mkdir(exist_ok=True)
                (controls / ("ui-stop-" + datetime.now().strftime("%H%M%S%f") + ".cmd")).write_text("stop\n", encoding="utf-8")
                _log("已向运行发送停止指令（等待当前调用结束）")
        return 200, {"ok": True}
    if path == "/api/file" and method == "GET":
        run = (query.get("run") or [""])[0]
        name = (query.get("name") or [""])[0]
        d = _safe_run(run)
        if not d or not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
            return 400, {"ok": False, "error": "非法参数"}
        target = None
        if name == "report.md" and (d / "report.md").is_file():
            target = d / "report.md"
        elif (d / "outputs" / name).is_file():
            target = d / "outputs" / name
        if not target:
            return 404, {"ok": False, "error": "文件不存在"}
        text = target.read_text(encoding="utf-8", errors="replace")
        return 200, {"ok": True, "name": name, "size": target.stat().st_size, "text": text[:400_000]}
    if path == "/api/open" and method == "POST":
        run = (body.get("run") or "").strip()
        target = _safe_run(run) or ROOT
        try:
            os.startfile(str(target))  # type: ignore[attr-defined]
        except Exception as exc:
            return 500, {"ok": False, "error": str(exc)}
        return 200, {"ok": True, "path": str(target)}
    return 404, {"ok": False, "error": "not found"}


class Handler(BaseHTTPRequestHandler):
    server_version = "AgentDockStudio/1.0"

    def log_message(self, fmt, *args):  # keep stdout clean
        return

    def _send(self, code: int, payload, ctype="application/json; charset=utf-8"):
        if isinstance(payload, (dict, list)):
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        elif isinstance(payload, bytes):
            data = payload
        else:
            data = str(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            f = HERE / "index.html"
            if not f.is_file():
                return self._send(404, "index.html missing")
            return self._send(200, f.read_bytes(), "text/html; charset=utf-8")
        if u.path == "/favicon.ico":
            return self._send(204, b"")
        if u.path.startswith("/api/"):
            q = parse_qs(u.query)
            try:
                code, payload = handle_api("GET", u.path, q, {})
            except Exception as exc:
                _log(f"API 错误 {u.path}: {exc}")
                code, payload = 500, {"ok": False, "error": str(exc)}
            return self._send(code, payload)
        return self._send(404, "not found")

    def do_POST(self):
        u = urlparse(self.path)
        if not u.path.startswith("/api/"):
            return self._send(404, {"ok": False})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b"{}"
            body = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            body = {}
        try:
            code, payload = handle_api("POST", u.path, {}, body)
        except Exception as exc:
            _log(f"API 错误 {u.path}: {exc}")
            code, payload = 500, {"ok": False, "error": str(exc)}
        return self._send(code, payload)


def pick_port(preferred=8765) -> int:
    for p in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", p))
                return s.getsockname()[1]
            except OSError:
                continue
    raise SystemExit("no free port")


def open_window(url: str) -> None:
    edge = None
    for cand in (shutil_which("msedge"), r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                 r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if cand and Path(cand).is_file():
            edge = cand
            break
    try:
        if edge:
            subprocess.Popen([edge, f"--app={url}", "--window-size=1380,900", "--disable-features=Translate"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
    except Exception:
        pass
    try:
        webbrowser.open(url)
    except Exception:
        pass


def shutil_which(name: str):
    import shutil
    return shutil.which(name)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="AgentDock Studio local UI server")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--open", action="store_true", help="open the desktop window (Edge app mode)")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args(argv)
    port = pick_port(args.port)
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}/"
    _log(f"AgentDock Studio 已启动: {url}")
    if args.open and not args.no_browser:
        threading.Timer(0.6, lambda: open_window(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
