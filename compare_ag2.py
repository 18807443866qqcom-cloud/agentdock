"""Run both arms offline by default. --live sends managed CLI prompts (Codex blocked by runtime.json)."""
from orchestrator import ROOT, execute, read, write_json, setup_path, datetime, load_config
import sys, json
from importlib.metadata import version


def legacy_replay_cfg(max_calls=3):
    """Keeps the historical demo plan replayable (fixtures expect balanced routes incl. Codex receipts)."""
    cfg = dict(load_config(ROOT), effort="medium", max_calls=max_calls)
    cfg["runtime"] = {"mode": "balanced", "allow_codex": True, "require_codex_approval": False,
                      "max_agent_retries": 2, "allow_automatic_fallback": True}
    cfg["budget"] = dict(cfg.get("budget") or {}, max_codex_calls=None, max_codex_tokens=None)
    return cfg


def compare(folder, live=False):
    setup_path()
    folder.mkdir(exist_ok=False, parents=True)
    plan = read(ROOT / 'demo.json')
    cfg = legacy_replay_cfg(3)
    out = {"live": live, "ag2_version": version("ag2"), "arms": {}}
    results = []
    for engine in ("python", "ag2"):
        dest = folder / engine
        print(dest, flush=True)
        settings = dict(cfg, engine=engine)
        success = execute(plan, settings, dest, None if live else ROOT / 'runs/demo')
        write_json(dest / 'settings.json', settings)
        s = read(dest / 'tasks.json')
        results.append(s)
        rows = s['attempts']
        tokens = sum(r['input'] + r['output'] for r in rows) if all(r.get('input') is not None and r.get('output') is not None for r in rows) else None
        out['arms'][engine] = dict(success=success, elapsed=s['elapsed'], tokens=tokens, summary=s['summary'])
        write_json(folder / 'comparison.json', out)

    def signature(s):
        return sorted((r["task"], r["agent"], r.get("prompt_sha256"), r.get("effort")) for r in s["attempts"])

    out['matched'] = signature(results[0]) == signature(results[1]) and all(x['success'] for x in out['arms'].values())
    out["same_data"] = all(read(folder / 'python/outputs' / name) == read(folder / 'ag2/outputs' / name)
                           for name in ("items.json", "boundary.json", "best.json", "accept.json")) if out['matched'] else False
    write_json(folder / 'comparison.json', out)
    print(json.dumps(out, ensure_ascii=False), flush=True)
    return out


if __name__ == "__main__":
    result = compare(ROOT / 'runs' / ('ab-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f')), '--live' in sys.argv)
    sys.exit(0 if result['same_data'] else 1)
