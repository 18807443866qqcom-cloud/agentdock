"""SQLite-backed token/call budget ledger.

Lifecycle for every managed model call:
    estimate -> reserve (persisted before process start) -> launch -> settle -> release remainder

Rules
  * A reservation is charged at its estimate until settled with real usage.
  * Receipts without complete usage are settled as ``unknown`` and charged at
    the reserved estimate (conservative, never treated as zero).
  * Orphaned ``reserved`` rows found on resume (crash mid-call) are converted to
    ``unknown`` so they stay charged instead of silently vanishing.
  * Budget limits are read from the config dict; changing them between resumes
    is allowed because the run fingerprint excludes budget knobs.
"""
import json
import math
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

AGENTS = ("dsh", "codebuddy", "codex")
DEFAULT_EST = {"dsh": 8000, "codebuddy": 16000, "codex": 20000}
MIN_SAMPLES = 3


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _p90(values):
    s = sorted(values)
    if not s:
        return None
    idx = max(0, min(len(s) - 1, math.ceil(0.9 * len(s)) - 1))
    return s[idx]


def _bucket(agent, role, effort, lean, has_deps):
    return "|".join(str(x) for x in (agent, role or "-", effort or "medium",
                                     int(bool(lean)), int(bool(has_deps))))


def historical_samples(runs_dir):
    """Collect known token totals from completed runs grouped by bucket."""
    buckets = {}
    runs = Path(runs_dir)
    if not runs.is_dir():
        return buckets
    for p in sorted(runs.glob("*/tasks.json")):
        try:
            s = json.loads(p.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        for r in s.get("attempts", []):
            if r.get("input") is None or r.get("output") is None:
                continue
            agent = r.get("agent")
            if agent not in AGENTS:
                continue
            total = r["input"] + r["output"]
            key = _bucket(agent, r.get("role"), r.get("effort", "medium"),
                          r.get("lean", True), r.get("has_deps", False))
            buckets.setdefault(key, []).append(total)
    return buckets


def estimate_tokens(agent, role=None, effort="medium", lean=True, has_deps=False, buckets=None):
    """Return (estimated_total_tokens, source). Uses history p90 if enough samples."""
    buckets = buckets or {}
    key = _bucket(agent, role, effort, lean, has_deps)
    vals = buckets.get(key, [])
    if len(vals) < MIN_SAMPLES:
        # broaden to agent-level history before falling back
        pooled = [v for k, vs in buckets.items() if k.startswith(agent + "|") for v in vs]
        vals = pooled if len(pooled) >= MIN_SAMPLES else []
    if vals:
        p = _p90(vals)
        if p:
            return max(1, int(math.ceil(p * 1.25))), "history_p90_x1.25(n=%d)" % len(vals)
    return DEFAULT_EST.get(agent, 12000), "conservative_default"


class Budget:
    def __init__(self, path, cfg):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        b = cfg.get("budget") if isinstance(cfg.get("budget"), dict) else {}
        self.cfg = cfg
        self.max_total_calls = b.get("max_total_calls", cfg.get("max_calls", 6))
        self.max_total_tokens = b.get("max_total_tokens", cfg.get("max_total_tokens"))
        self.max_task_tokens = b.get("max_task_tokens", cfg.get("max_task_tokens"))
        self.per_calls = {a: b.get("max_%s_calls" % a, cfg.get("max_%s_calls" % a)) for a in AGENTS}
        self.per_tokens = {a: b.get("max_%s_tokens" % a, cfg.get("max_%s_tokens" % a)) for a in AGENTS}
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.path), timeout=15, isolation_level=None, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.execute("""CREATE TABLE IF NOT EXISTS reservations(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created TEXT NOT NULL, agent TEXT NOT NULL, role TEXT, task TEXT,
                est_total INTEGER NOT NULL, status TEXT NOT NULL,
                actual_input INTEGER, actual_cached INTEGER, actual_output INTEGER,
                actual_reasoning INTEGER, actual_total INTEGER,
                pid INTEGER, started TEXT, ended TEXT, note TEXT)""")
            self.conn.execute("""CREATE TABLE IF NOT EXISTS budget_events(
                id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT)""")

    # ---------- helpers ----------
    def _event(self, kind, detail):
        self.conn.execute("INSERT INTO budget_events(ts,kind,detail) VALUES(?,?,?)",
                          (_now(), kind, detail))

    @staticmethod
    def _charged(row):
        if row["status"] == "released":
            return 0
        if row["status"] == "settled" and row["actual_total"] is not None:
            return row["actual_total"]
        return row["est_total"]

    def _rows(self):
        return self.conn.execute("SELECT * FROM reservations").fetchall()

    def calls_agent(self, agent):
        rows = self._rows()
        return sum(1 for r in rows if r["agent"] == agent and r["status"] in ("reserved", "settled", "unknown"))

    def calls_total(self):
        return sum(1 for r in self._rows() if r["status"] in ("reserved", "settled", "unknown"))

    def charged_total(self):
        return sum(self._charged(r) for r in self._rows())

    def charged_agent(self, agent):
        return sum(self._charged(r) for r in self._rows() if r["agent"] == agent)

    # ---------- checks ----------
    def check(self, agent, est_total):
        """Return (ok, reason). Does not mutate."""
        from policy import codex_policy
        if agent not in AGENTS:
            return False, "agent %r not managed" % (agent,)
        if agent == "codex":
            allow, limit = codex_policy(self.cfg)
            if not allow:
                return False, "codex disabled (allow_codex=false or max_codex_calls=0)"
            if limit is not None and self.calls_agent("codex") >= limit:
                return False, "codex call cap reached (%d)" % limit
        if self.per_calls.get(agent) is not None and self.calls_agent(agent) >= self.per_calls[agent]:
            return False, "%s call cap reached (%d)" % (agent, self.per_calls[agent])
        if self.calls_total() >= self.max_total_calls:
            return False, "total call budget exhausted (%d)" % self.max_total_calls
        if self.max_task_tokens is not None and est_total > self.max_task_tokens:
            return False, "estimated task cost %d exceeds max_task_tokens %d" % (est_total, self.max_task_tokens)
        if self.max_total_tokens is not None and self.charged_total() + est_total > self.max_total_tokens:
            return False, "total token budget would be exceeded (%d + %d > %d)" % (
                self.charged_total(), est_total, self.max_total_tokens)
        cap = self.per_tokens.get(agent)
        if cap is not None and self.charged_agent(agent) + est_total > cap:
            return False, "%s token budget would be exceeded (%d + %d > %d)" % (
                agent, self.charged_agent(agent), est_total, cap)
        return True, "ok"

    # ---------- lifecycle ----------
    def reserve(self, agent, task, role, est_total, started=None):
        """Atomically check and persist a reservation. Returns (id, reason)."""
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                ok, reason = self.check(agent, est_total)
                if not ok:
                    self.conn.execute("ROLLBACK")
                    return None, reason
                cur = self.conn.execute(
                    "INSERT INTO reservations(created,agent,role,task,est_total,status,started) VALUES(?,?,?,?,?,?,?)",
                    (_now(), agent, role, task, int(est_total), "reserved", started or _now()))
                rid = cur.lastrowid
                self._event("reserve", "id=%s agent=%s task=%s est=%s" % (rid, agent, task, est_total))
                self.conn.execute("COMMIT")
                return rid, "ok"
            except Exception:
                self.conn.execute("ROLLBACK")
                raise

    def attach_pid(self, res_id, pid):
        with self._lock:
            self.conn.execute("UPDATE reservations SET pid=? WHERE id=?", (int(pid), int(res_id)))

    def settle(self, res_id, rec, ended=None):
        with self._lock:
            inp, out = rec.get("input"), rec.get("output")
            if isinstance(inp, int) and isinstance(out, int):
                total = inp + out
                self.conn.execute(
                    "UPDATE reservations SET status='settled',actual_input=?,actual_cached=?,actual_output=?,"
                    "actual_reasoning=?,actual_total=?,ended=?,note=? WHERE id=?",
                    (inp, rec.get("cached"), out, rec.get("reasoning"), total, ended or _now(),
                     rec.get("kind"), int(res_id)))
                self._event("settle", "id=%s total=%s kind=%s" % (res_id, total, rec.get("kind")))
            else:
                self.conn.execute(
                    "UPDATE reservations SET status='unknown',ended=?,note=? WHERE id=?",
                    (ended or _now(), "usage missing: %s" % rec.get("kind"), int(res_id)))
                self._event("unknown", "id=%s kind=%s charged=estimate" % (res_id, rec.get("kind")))

    def release(self, res_id, note="released"):
        with self._lock:
            self.conn.execute("UPDATE reservations SET status='released',ended=?,note=? WHERE id=?",
                              (_now(), note, int(res_id)))
            self._event("release", "id=%s %s" % (res_id, note))

    def mark_unknown_open(self):
        """Convert orphaned reservations from a crashed process into unknown charges."""
        with self._lock:
            n = self.conn.execute(
                "UPDATE reservations SET status='unknown',note='orphan reservation after crash' "
                "WHERE status='reserved'").rowcount
            if n:
                self._event("orphan_unknown", "%d reservation(s)" % n)
            return n

    # ---------- reporting ----------
    def summary(self):
        from policy import codex_policy
        with self._lock:
            rows = self._rows()
        total = {"calls": 0, "settled": 0, "unknown": 0, "reserved_open": 0, "released": 0,
                 "known_tokens": 0, "charged_tokens": 0, "input": 0, "cached": 0, "output": 0,
                 "reasoning": 0}
        by = {}
        for r in rows:
            st = r["status"]
            if st == "released":
                total["released"] += 1
                continue
            total["calls"] += 1
            total["charged_tokens"] += self._charged(r)
            if st == "reserved":
                total["reserved_open"] += 1
            elif st == "settled":
                total["settled"] += 1
                total["known_tokens"] += r["actual_total"] or 0
                total["input"] += r["actual_input"] or 0
                total["cached"] += r["actual_cached"] or 0
                total["output"] += r["actual_output"] or 0
                total["reasoning"] += r["actual_reasoning"] or 0
            else:
                total["unknown"] += 1
            a = by.setdefault(r["agent"], {"calls": 0, "known_tokens": 0, "charged_tokens": 0,
                                           "input": 0, "cached": 0, "output": 0, "reasoning": 0,
                                           "unknown": 0, "reserved_open": 0, "reserved_tokens": 0})
            a["calls"] += 1
            a["charged_tokens"] += self._charged(r)
            if st == "reserved":
                a["reserved_open"] += 1
                a["reserved_tokens"] += r["est_total"]
            elif st == "settled":
                a["known_tokens"] += r["actual_total"] or 0
                a["input"] += r["actual_input"] or 0
                a["cached"] += r["actual_cached"] or 0
                a["output"] += r["actual_output"] or 0
                a["reasoning"] += r["actual_reasoning"] or 0
            else:
                a["unknown"] += 1
        allow, limit = codex_policy(self.cfg)
        return {"total": total, "by_agent": by,
                "limits": {"max_total_calls": self.max_total_calls,
                           "max_total_tokens": self.max_total_tokens,
                           "max_task_tokens": self.max_task_tokens,
                           "max_dsh_calls": self.per_calls.get("dsh"),
                           "max_codebuddy_calls": self.per_calls.get("codebuddy"),
                           "max_codex_calls": limit,
                           "max_dsh_tokens": self.per_tokens.get("dsh"),
                           "max_codebuddy_tokens": self.per_tokens.get("codebuddy"),
                           "max_codex_tokens": self.per_tokens.get("codex")},
                "codex": {"allowed": allow, "max_calls": limit, "calls": self.calls_agent("codex")},
                "updated": _now()}

    def rows(self):
        with self._lock:
            return [dict(r) for r in self._rows()]

    def close(self):
        with self._lock:
            try:
                self.conn.close()
            except sqlite3.Error:
                pass
