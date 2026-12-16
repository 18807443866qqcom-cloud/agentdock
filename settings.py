"""Configuration loader and resumability fingerprint.

Files under the project root:
  config.json   base runtime settings (parallel, timeout, lean_dsh, effort)
  routes.json   role -> candidate route + downgrade routes used when Codex is forbidden
  budget.json   call/token limits for managed runs
  runtime.json  policy mode and Codex controls (allow_codex, approvals, retries)

Secrets never live here. load_config() returns one merged dict shaped like the
legacy config.json so existing callers keep working.
"""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _read(path, default=None):
    if not path.is_file():
        return {} if default is None else default
    return json.loads(path.read_text(encoding="utf-8-sig"))


def load_config(root=None, *, budget=True, runtime=True, routes=True):
    root = Path(root or ROOT)
    cfg = dict(_read(root / "config.json"))
    if routes:
        r = _read(root / "routes.json")
        if "routes" in r:
            cfg["routes"] = r["routes"]
        if "downgrade" in r:
            cfg["downgrade"] = r["downgrade"]
    if "routes" not in cfg:
        raise ValueError("routes.json or config.json must define routes")
    if budget:
        b = _read(root / "budget.json")
        cfg["budget"] = b
        if "max_total_calls" in b:
            cfg["max_calls"] = b["max_total_calls"]
        for k in ("max_retries", "max_total_tokens", "max_task_tokens", "max_codex_calls",
                  "max_dsh_calls", "max_codebuddy_calls", "max_codex_tokens", "max_dsh_tokens",
                  "max_codebuddy_tokens", "max_runtime_minutes", "max_fix_rounds"):
            if k in b and k not in cfg:
                cfg[k] = b[k]
    if runtime:
        cfg["runtime"] = _read(root / "runtime.json")
    return cfg


def runtime_of(cfg):
    rt = cfg.get("runtime")
    return rt if isinstance(rt, dict) else {}


def budget_of(cfg):
    b = cfg.get("budget")
    return b if isinstance(b, dict) else {}


def fingerprint(plan, cfg, offline):
    """Semantic fingerprint used to guard resume.

    Operational knobs (budget limits, parallel, retries, timeout, mode, pause
    state) are deliberately excluded so they can be adjusted between resumes.
    Anything that changes task semantics (plan, lean flag, effort, engine) is
    included; a mismatch refuses to resume and asks for a fresh run.
    """
    semantic = {
        "plan": plan,
        "lean_dsh": bool(cfg.get("lean_dsh")),
        "effort": cfg.get("effort", "medium"),
        "engine": cfg.get("engine", "python"),
    }
    blob = json.dumps([semantic, bool(offline)], sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()
