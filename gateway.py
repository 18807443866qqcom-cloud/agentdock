"""Unified managed model-call gateway (ModelGateway).

Every managed CLI invocation must pass through ModelGateway.call(), which enforces:
  availability -> whitelist/agent enable -> permission level -> Codex guard ->
  budget check -> persisted reservation -> per-agent concurrency -> process launch
  (with PID registration) -> timeout -> result normalization -> token settlement -> log.

CLI clients started outside this gateway (e.g. the Codex desktop chat or a manually
started CLI) are explicitly out of scope and are NOT tracked or counted here.
"""
import threading
from pathlib import Path

import clients
import csbuild
import preflight
from events import write_json
from ledger import Budget, estimate_tokens, historical_samples
from policy import codex_policy

AGENTS = ("dsh", "codebuddy", "codex")
_ACTIVE = {}
_ACTIVE_LOCK = threading.Lock()


class GatewayError(RuntimeError):
    """Base error for pre-launch refusals (no model call happened)."""


class PolicyBlocked(GatewayError):
    """Agent not allowed for this run (e.g. Codex disabled)."""


class BudgetExceeded(GatewayError):
    """Call or token budget refused the request."""


class ModelGateway:
    def __init__(self, cfg, run_folder, ledger=None, runs_dir=None, allowed=("dsh", "codebuddy"),
                 permission="danger_full_access"):
        self.cfg = cfg
        self.folder = Path(run_folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.allowed = tuple(allowed)
        self.permission = permission
        root = Path(__file__).resolve().parent
        self.runs_dir = Path(runs_dir or (root / "runs"))
        self.buckets = historical_samples(self.runs_dir)
        self.ledger = ledger or Budget(self.folder / "budget.db", cfg)
        self.calls = []
        self._lock = threading.Lock()
        self._preflight_cache = None

    # ---------- pre-launch ----------
    def preflight(self, refresh=False):
        if self._preflight_cache is None or refresh:
            result = preflight.checks(self.cfg, need_compiler=False)
            self._preflight_cache = result
            bad = [c for c in result if not c["ok"] and c.get("required", True)]
            if bad:
                raise GatewayError("preflight failed: " + "; ".join("%s: %s" % (c["check"], c["detail"]) for c in bad))
        return self._preflight_cache

    def estimate(self, agent, role=None, effort=None, lean=None, has_deps=False):
        effort = effort or self.cfg.get("effort", "medium")
        lean = bool(self.cfg.get("lean_dsh", True)) if lean is None else bool(lean)
        return estimate_tokens(agent, role, effort, lean, has_deps, self.buckets)

    def _authorize(self, agent, est):
        if agent not in AGENTS:
            raise PolicyBlocked("unknown agent: %r" % (agent,))
        if agent == "codex":
            allow, limit = codex_policy(self.cfg)
            if not allow:
                raise PolicyBlocked("codex is disabled for this run (allow_codex=false / max_codex_calls=0)")
            if limit is not None and self.ledger.calls_agent("codex") >= limit:
                raise BudgetExceeded("codex call cap reached (%d)" % limit)
        if agent not in self.allowed:
            raise PolicyBlocked("%s is not an enabled agent for this run" % agent)
        if self.permission not in ("read_only", "workspace_write", "danger_full_access"):
            raise PolicyBlocked("invalid permission level: %r" % (self.permission,))
        ok, reason = self.ledger.check(agent, est)
        if not ok:
            raise BudgetExceeded(reason)

    # ---------- managed call ----------
    def call(self, agent, prompt, folder, timeout=None, lean=None, effort=None, role=None, task=None,
             has_deps=False, cwd=None):
        """Launch one managed CLI call. Raises GatewayError before any process starts if refused."""
        folder = Path(folder)
        timeout = timeout or self.cfg.get("timeout", 180)
        effort = effort or self.cfg.get("effort", "medium")
        lean = bool(self.cfg.get("lean_dsh", True)) if lean is None else bool(lean)
        est, est_src = self.estimate(agent, role, effort, lean, has_deps)

        with self._lock:
            self._authorize(agent, est)
            with _ACTIVE_LOCK:
                if agent in _ACTIVE:
                    raise BudgetExceeded("%s already has an in-flight call (single in-flight per agent)" % agent)
                _ACTIVE[agent] = {"folder": str(folder), "pid": None}
        started = clients.stamp()
        res_id, reason = self.ledger.reserve(agent, task or folder.name, role, est, started)
        if res_id is None:
            with _ACTIVE_LOCK:
                _ACTIVE.pop(agent, None)
            raise BudgetExceeded(reason)

        def on_start(pid):
            self.ledger.attach_pid(res_id, pid)
            with _ACTIVE_LOCK:
                if agent in _ACTIVE:
                    _ACTIVE[agent]["pid"] = pid

        try:
            try:
                rec = clients.call(agent, prompt, folder, timeout=timeout, lean=lean, effort=effort,
                                   on_start=on_start, hard_timeout=self.cfg.get("call_hard_timeout", 900),
                                   cwd=cwd)
            except FileNotFoundError as exc:
                self.ledger.release(res_id, "executable not found: %s" % exc)
                raise GatewayError("client executable not found for %s" % agent) from exc
            except Exception as exc:
                self.ledger.settle(res_id, {"input": None, "output": None, "kind": "process_error"})
                raise GatewayError("%s launch failed: %s: %s" % (agent, type(exc).__name__, exc)) from exc
            finally:
                with _ACTIVE_LOCK:
                    _ACTIVE.pop(agent, None)
            rec.update(role=role, effort=effort, lean=lean, has_deps=bool(has_deps),
                       estimate_tokens=est, estimate_source=est_src, task=task or rec.get("task"),
                       cwd=str(cwd) if cwd else None)
            rec["ok"] = False
            try:
                write_json(folder / "receipt.json", rec)
            except OSError:
                pass
            self.ledger.settle(res_id, rec)
            with self._lock:
                self.calls.append({"agent": agent, "task": task, "role": role, "folder": str(folder),
                                   "kind": rec.get("kind"), "ok": rec.get("ok"),
                                   "reservation": res_id, "estimate": est, "estimate_source": est_src})
            return rec
        except Exception:
            with _ACTIVE_LOCK:
                _ACTIVE.pop(agent, None)
            raise

    def summary(self):
        return self.ledger.summary()

    def close(self):
        self.ledger.close()

    def total_managed_calls(self):
        return len(self.calls)
