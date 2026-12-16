"""Three-tier routing policy with a hard Codex guard.

Modes
  save      (default)  Never schedule Codex. Roles whose route becomes empty are
                       replaced by routes.json["downgrade"][role]; if no downgrade
                       exists the task is blocked with a reason.
  balanced             Follow routes.json order. Codex is kept only when the
                       runtime allows it (allow_codex and max_codex_calls != 0);
                       require_codex_approval removes automatic Codex candidates
                       until explicitly approved.
  focus                Like balanced, but Codex (when allowed) is moved first.

Codex prohibitions are enforced here before any dispatch and again in
gateway.ModelGateway before any process is launched, so manual overrides,
role overrides, resumes and automatic fallbacks cannot bypass them.
"""
REMOTES = ("dsh", "codebuddy", "codex")
MODES = ("save", "balanced", "focus")


def codex_policy(cfg):
    """Return (allowed, max_calls). max_calls None means no explicit cap."""
    rt = cfg.get("runtime") if isinstance(cfg.get("runtime"), dict) else {}
    b = cfg.get("budget") if isinstance(cfg.get("budget"), dict) else {}
    allow = bool(rt.get("allow_codex", cfg.get("allow_codex", True)))
    limit = rt.get("max_codex_calls", b.get("max_codex_calls", cfg.get("max_codex_calls")))
    if limit is None:
        limit = None if allow else 0
    if limit is not None and limit <= 0:
        allow = False
    return allow, limit


def _valid_route(route):
    if route == ["local"]:
        return True
    return (isinstance(route, list) and bool(route)
            and all(c in REMOTES for c in route) and len(route) == len(set(route)))


def _valid_downgrade(route):
    return (isinstance(route, list) and bool(route)
            and all(c in ("dsh", "codebuddy") for c in route) and len(route) == len(set(route)))


def route_for(role, cfg, mode=None, override=None, approved_codex=False):
    """Resolve the ordered candidate list for a role. Never mutates cfg."""
    rt = cfg.get("runtime") if isinstance(cfg.get("runtime"), dict) else {}
    mode = mode or rt.get("mode") or cfg.get("mode") or "save"
    if mode not in MODES:
        raise ValueError("invalid mode: %r" % (mode,))
    routes = cfg.get("routes")
    if not isinstance(routes, dict) or role not in routes:
        raise ValueError("unknown role: %r" % (role,))
    base = routes[role]
    if not _valid_route(base):
        raise ValueError("invalid route for %s" % role)
    if override is not None and override not in REMOTES:
        raise ValueError("invalid override: %r" % (override,))
    if base == ["local"]:
        return ["local"]
    allow, limit = codex_policy(cfg)
    require_approval = bool(rt.get("require_codex_approval", False))
    codex_ok = allow and (approved_codex or not require_approval)
    result = list(base)
    if mode == "save" or not codex_ok:
        result = [c for c in result if c != "codex"]
    elif mode == "focus" and "codex" in result:
        result.remove("codex")
        result.insert(0, "codex")
    if not result:
        down = (cfg.get("downgrade") or {}).get(role)
        if _valid_downgrade(down):
            result = list(down)
    if override is not None:
        if override == "codex" and not codex_ok:
            pass  # hard block wins over any override
        else:
            result = [override] + [c for c in result if c != override]
    if not bool(rt.get("allow_automatic_fallback", True)) and len(result) > 1:
        result = result[:1]
    return result
