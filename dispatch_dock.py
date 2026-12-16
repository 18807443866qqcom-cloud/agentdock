"""Generate AgentDock helper sources through the managed gateway (dsh/codebuddy only).

One-off build helper kept as a worked example: every CLI invocation now goes
through ModelGateway, so it cannot bypass the Codex guard or the budget ledger.
"""
from concurrent.futures import ThreadPoolExecutor, as_completed
from clients import setup_path, stamp, Path
from events import read, write_json
from batch import select_batch
from metrics import summarize
from settings import load_config
from gateway import ModelGateway
from policy import route_for

setup_path()
out = Path("runs/dock-build")
out.mkdir(exist_ok=False)
spec = """AgentDock Python file policy.py defines order(route,mode,override=None). route: unique nonempty list of 'dsh','codebuddy','codex' or ['local']. mode 'balanced' keeps order; 'save' moves codex last; 'strict' removes codex even if sole (empty list allowed); 'focus' moves codex first if present. Stable. override if not None moves that remote client to front, adding it even if missing, except codex in strict is ignored. Always return fresh list; local never changes. Invalid mode or unknown override (including local) raises ValueError."""
jobs = {
    'feature_crud': ('policy.py', spec + ' Write compact Python 3.10 function only.'),
    'audit': ('test_policy.py', spec + ' Write Python unittest test module checking all behaviors including no mutation. from policy import order. At most 35 lines.'),
    'frontend_ui': ('AgentCard.cs', 'Write a single compact WPF C#5 class AgentCard : Border (no namespace). Width auto, height 76, dark #19222F, rounded corners. Constructor public AgentCard(string name,string accent) builds layout and sets accent dot, white title top left, status top right, detail second line and muted stats last line. Provide public void Refresh(string status, string detail, string stats, bool busy). Truncate long text, Chinese compatible. Include using statements. No dependencies outside WPF .NET Framework. 55 lines max.'),
}
cfg = load_config()
mode = (cfg.get("runtime") or {}).get("mode", "save")
gateway = ModelGateway(cfg, out, runs_dir=Path("runs"), allowed=("dsh", "codebuddy"))
routes = {k: route_for(k, cfg, mode=mode) for k in jobs}
pending = dict(jobs)
rows = []
while pending:
    wave, chosen_agents = {}, set()
    for role in sorted(pending, key=lambda r: -len(routes.get(r, []))):
        route = routes.get(role) or []
        agent = next((a for a in route if a in ("dsh", "codebuddy") and a not in chosen_agents), None)
        if agent:
            wave[role] = agent
            chosen_agents.add(agent)
    if not wave:
        raise SystemExit("no allowed candidate for: " + ", ".join(pending))
    with ThreadPoolExecutor(len(wave)) as pool:
        futs = {pool.submit(gateway.call, agent, 'No tools. Return raw source only, no Markdown. ' + pending[role][1],
                            out / role, lean=True, effort='medium', role=role, task=role): (role, agent)
                for role, agent in wave.items()}
        for f in as_completed(futs):
            role, agent = futs[f]
            r = f.result()
            r['ok'] = r['kind'] == 'candidate'
            rows.append(r)
            if r['ok']:
                (out / pending[role][0]).write_text(r['answer'] + '\n', encoding='utf8')
            print(stamp(), role, agent, r['kind'], flush=True)
            write_json(out / 'summary.json', summarize(rows))
            pending.pop(role, None)
gateway.close()
