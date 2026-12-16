"""Offline preflight checks. Never sends model requests.

Run directly for a report:  python preflight.py
"""
import importlib.util
import json
import shutil
import sys
from pathlib import Path

import clients
import csbuild
import sandbox


def checks(cfg=None, *, workspace=None, need_compiler=True, root=None):
    root = Path(root or Path(__file__).resolve().parent)
    out = []

    def add(name, ok, detail, required=True):
        out.append({"check": name, "ok": bool(ok), "detail": str(detail), "required": bool(required)})

    add("python", sys.version_info >= (3, 10), sys.version.split()[0])
    add("git", bool(shutil.which("git")), shutil.which("git") or "git not found", required=False)

    dsh = shutil.which("dsh")
    add("dsh_cli", bool(dsh), dsh or "dsh not found")
    if dsh:
        try:
            clients.check_profile()
            add("dsh_profile", True, "bailian3 / deepseek-v4.1-flash via BAILIAN3_API_KEY matched")
        except Exception as exc:  # noqa: BLE001
            add("dsh_profile", False, "%s: %s" % (type(exc).__name__, exc))

    cb = shutil.which("codebuddy.cmd") or shutil.which("codebuddy")
    cb_detail = cb or "codebuddy not found"
    if cb:
        try:
            cmd = clients.command("codebuddy")
            cb_detail = " -> ".join(str(c) for c in cmd[:2])
            add("codebuddy_cli", bool(cmd and cmd[0]), cb_detail)
        except Exception as exc:  # noqa: BLE001
            add("codebuddy_cli", False, "%s: %s" % (type(exc).__name__, exc))
    else:
        add("codebuddy_cli", False, cb_detail)

    add("ag2", importlib.util.find_spec("ag2") is not None,
        "available" if importlib.util.find_spec("ag2") is not None else "not in this interpreter (optional, venv-ag2 provides 1.4.2)",
        required=False)

    loc = csbuild.locate()
    add("cs_compiler", loc["ok"], "mono=%s compiler=%s" % (loc["mono"], loc["compiler"]), required=need_compiler)

    try:
        free = shutil.disk_usage(root).free // (1024 * 1024)
        add("disk_space", free >= 200, "%d MB free at %s" % (free, root))
    except OSError as exc:
        add("disk_space", False, str(exc))

    if cfg is not None:
        from policy import codex_policy
        allow, limit = codex_policy(cfg)
        rt = cfg.get("runtime") if isinstance(cfg.get("runtime"), dict) else {}
        configured = bool(rt) or isinstance(cfg.get("budget"), dict)
        if configured:
            add("codex_guard", (not allow) and limit == 0,
                "allow_codex=%s max_codex_calls=%s" % (rt.get("allow_codex"), limit))
            b = cfg.get("budget") if isinstance(cfg.get("budget"), dict) else {}
            add("budget_configured", bool(b) and b.get("max_total_calls", 0) >= 1,
                "max_total_calls=%s max_total_tokens=%s" % (b.get("max_total_calls"), b.get("max_total_tokens")),
                required=False)
        else:
            add("codex_guard", True, "no runtime/budget files; legacy mode", required=False)
        add("gemini_disabled", True, "Gemini/Antigravity are not integrated in clients.py")

    if workspace is not None:
        try:
            sandbox.ensure_workspace(workspace, root=root)
            add("workspace_boundary", True, str(workspace))
        except sandbox.BoundaryError as exc:
            add("workspace_boundary", False, str(exc))

    tdir = root / "templates"
    tfiles = sorted(p.name for p in tdir.glob("*.json")) if tdir.is_dir() else []
    add("templates", bool(tfiles), ", ".join(tfiles) or "templates dir missing", required=False)

    add("target_compiler", csbuild.available(), "local C# compile/run", required=False)
    return out


def main():
    from settings import load_config
    cfg = load_config()
    rows = checks(cfg, need_compiler=True)
    bad = [r for r in rows if not r["ok"] and r["required"]]
    for r in rows:
        mark = "OK  " if r["ok"] else ("FAIL" if r["required"] else "WARN")
        print("[%s] %-20s %s" % (mark, r["check"], r["detail"]))
    print(json.dumps({"ok": not bad, "failures": [r["check"] for r in bad]}, ensure_ascii=False))
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
