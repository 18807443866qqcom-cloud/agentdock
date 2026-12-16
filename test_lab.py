"""Offline regression tests, no CLI calls. Reads desensitized fixtures."""
import copy, contextlib, io, json, random, tempfile, unittest, zipfile
from pathlib import Path
from unittest.mock import patch
from checks import oracle, select_batch, verify, check_cases, ROOT
from events import normalize, read
from orchestrator import execute, transition, validate
from metrics import summarize
from settings import load_config


def legacy_replay_cfg():
    """Demo replay needs balanced routes with historical Codex receipts; live guard stays untouched in runtime.json."""
    cfg = dict(load_config(ROOT), effort="medium")
    cfg["runtime"] = {"mode": "balanced", "allow_codex": True, "require_codex_approval": False,
                      "max_agent_retries": 2, "allow_automatic_fallback": True}
    cfg["budget"] = dict(cfg.get("budget") or {}, max_codex_calls=None, max_codex_tokens=None)
    # historical offline fixtures were recorded under the legacy role mapping
    cfg["routes"] = {
        "architect": ["codex"], "modeling": ["codex"], "algorithm": ["codex"],
        "frontend_ui": ["codebuddy", "codex"], "refactor": ["codex"],
        "feature_crud": ["dsh", "codex"], "qa_test": ["codebuddy", "dsh", "codex"],
        "docs_config": ["dsh", "codebuddy", "codex"], "log_compress": ["dsh", "codex"],
        "audit": ["codex"], "integration_qa": ["local"], "asset_ops": ["local"],
    }
    cfg["downgrade"] = {"architect": ["dsh"], "modeling": ["dsh"], "algorithm": ["dsh", "codebuddy"],
                        "refactor": ["dsh", "codebuddy"], "audit": ["codebuddy", "dsh"]}
    return cfg


CFG = legacy_replay_cfg()
PLAN = read(ROOT / 'demo.json')
FIX = (ROOT / 'fixtures') if (ROOT / 'fixtures' / 'demo').exists() else (ROOT / 'runs')
RUN = FIX


def receipt(path):
    return read(RUN / path / 'receipt.json')


class FakeGateway:
    """Deterministic stand-in for ModelGateway in unit tests; never spawns a CLI."""
    calls = []

    def __init__(self, cfg, folder, runs_dir=None, **kw):
        self.cfg = cfg
        self.ledger = None
        self.closed = False

    def call(self, agent, prompt, folder, **kw):
        FakeGateway.calls.append((agent, folder))
        kind = 'auth' if agent == 'codebuddy' else 'candidate'
        return dict(agent=agent, kind=kind, answer='[1]', seconds=1, ok=False,
                    error='401 Authentication required' if kind == 'auth' else '',
                    input=None, output=None, cached=None, reasoning=None)

    def close(self):
        self.closed = True


class Lab(unittest.TestCase):
    def test_reviewed_source(self):
        for job, folder in [('batch', 'batch-1'), ('usage', 'usage-1')]:
            verify({'check': job}, receipt('live/logs/' + folder)['answer'])

    def test_all_fixtures(self):
        for folder in ('live/logs/cases-2', 'lean/logs/cases-1', 'buddy/logs/cases-3'):
            self.assertEqual(len(check_cases(json.loads(receipt(folder)['answer']))), 5)

    def test_optimizer_oracle(self):
        rng = random.Random(20261215)
        for _ in range(500):
            items = [dict(id=str(i), agent=rng.choice("abcdef"), priority=rng.randrange(1, 14),
                          files=rng.sample(['A', 'a', 'B', 'c', 'd', 'e', 'f'], rng.randrange(3))) for i in range(rng.randrange(10))]
            rng.shuffle(items)
            before = copy.deepcopy(items)
            limit = rng.randrange(6)
            self.assertEqual(oracle(items, limit), select_batch(items, limit))
            self.assertEqual(before, items)
        full = [dict(id=str(i), agent=str(i), files=[], priority=i + 1) for i in range(12)]
        self.assertEqual(select_batch(full, 2), ['10', '11'])

    def test_metrics(self):
        rows = [dict(agent='a', input=10, cached=7, output=5, reasoning=3, ok=True, seconds=.1114),
                dict(agent='a', input=20, cached=None, output=4, ok=False, seconds=.1114)]
        self.assertEqual(summarize(rows), {'a': dict(calls=2, ok=1, input=30, cached=None, output=9,
                                                     reasoning=None, seconds=.223, total=39)})
        rows[0]['input'] = None
        self.assertIsNone(summarize(rows)['a']['total'])
        self.assertEqual(summarize([]), {})

    def test_failures_and_codebuddy_array(self):
        meta = dict(agent='codebuddy', code=0)
        for s, k in [('401 Authentication required', 'auth'), ('400 model [x] is not allowed', 'model'), ('429', 'quota'), ('', 'empty')]:
            self.assertEqual(normalize(meta, '', s)['kind'], k)
        x = normalize(meta, '[{"type":"result","result":"ok","usage":{"input_tokens":2,"cache_read_input_tokens":3,"cache_creation_input_tokens":0,"output_tokens":1}}]', '')
        self.assertEqual((x["answer"], x["input"]), ("ok", 5))

    def test_accounting(self):
        out = '{"phase":"step_end","usage":{"inputTokens":15,"cacheReadTokens":2,"cacheWriteTokens":0,"outputTokens":3,"totalTokens":20}}\n{"type":"final","text":"ok"}'
        self.assertEqual(normalize(dict(agent="dsh", code=0), out, '')["input"], 17)

    def test_escalation(self):
        for n in range(1, 4):
            self.assertEqual(transition('invalid', 'dsh', n, 0, ['dsh', 'codex'], CFG), ('pending', int(n == 3)))
        self.assertEqual(transition('invalid', 'codex', 1, 1, ['dsh', 'codex'], CFG), ('failed', 1))
        self.assertEqual(transition('budget', 'dsh', 1, 0, ['dsh'], CFG), ('blocked', 0))

    def test_cycle(self):
        clone = copy.deepcopy(PLAN)
        clone["tasks"][0]["depends_on"] = ["delivery"]
        self.assertRaises(ValueError, validate, clone, CFG)

    def test_replay_resume(self):
        with tempfile.TemporaryDirectory() as t, contextlib.redirect_stdout(io.StringIO()):
            out = Path(t)
            self.assertTrue(execute(PLAN, CFG, out, RUN / 'demo'))
            self.assertIsNone(zipfile.ZipFile(out / 'delivery.zip').testzip())
            saved = read(out / 'tasks.json')
            self.assertEqual(saved["summary"], read(RUN / 'demo/tasks.json')["summary"])
            with patch('orchestrator.result', side_effect=AssertionError):
                self.assertTrue(execute(PLAN, CFG, out, RUN / 'demo'))
            self.assertEqual(saved, read(out / 'tasks.json'))
            (out / 'outputs/items.json').write_text("[]")
            self.assertRaises(ValueError, execute, PLAN, CFG, out, RUN / 'demo')

    def test_401_redirect_and_budget(self):
        FakeGateway.calls = []
        plan = {'tasks': [dict(id='x', role='qa_test', priority=1, depends_on=[], prompt='x', check='exact_json', expected=[1]),
                          dict(id='pack', role='asset_ops', priority=1, depends_on=['x'], check='zip')]}
        for n in (1, 2):
            with tempfile.TemporaryDirectory() as t, patch('orchestrator.ModelGateway', FakeGateway), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(execute(plan, dict(CFG, max_calls=n), Path(t)), n == 2)
                s = read(Path(t) / 'tasks.json')
                self.assertEqual([r['agent'] for r in s['attempts']], ['codebuddy', 'dsh'][:n])
                self.assertEqual(s['jobs']['pack']['status'], 'done' if n == 2 else 'blocked')


if __name__ == '__main__':
    unittest.main()
