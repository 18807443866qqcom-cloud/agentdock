import unittest, subprocess, sys, time, tempfile
from pathlib import Path
from dock import Dock, ROOT, track, release
from unittest.mock import patch
from orchestrator import execute, read
from settings import load_config


class FakeGateway:
    def __init__(self, cfg, folder, runs_dir=None, **kw):
        self.ledger = None

    def call(self, *a, **kw):
        raise AssertionError("Codex-only task must be blocked before any model call")

    def close(self):
        pass


class DockTest(unittest.TestCase):
    def test_owned_controls(self):
        cfg = {"routes": {"feature_crud": ["dsh", "codex"]},
               "runtime": {"mode": "balanced", "allow_codex": True, "require_codex_approval": False}}
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            with patch("dock.ROOT", root):
                run = root / "runs" / "test"
                run.mkdir(parents=True)
                mon = Dock(run, {}, None, runtime=cfg["runtime"])
                def issue(text):
                    (mon.controls / '1.cmd').write_text(text)
                    mon.commands()
                issue('pause')
                self.assertTrue(mon.paused)
                issue('resume')
                self.assertFalse(mon.paused)
                issue('assign test codebuddy')
                self.assertEqual(mon.route('test', {'tries': 0}, 'feature_crud', cfg)[0], 'codebuddy')
                p = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(10)'])
                key = run / 'logs' / 'case'
                track(key, p)
                try:
                    issue("stop")
                    self.assertTrue(mon.stop)
                    self.assertIsNotNone(p.wait(timeout=3))
                finally:
                    release(key)
                    if p.poll() is None:
                        p.kill()

    def test_codex_disabled_blocks_without_calling(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'dock-mode.txt').write_text('save')
            cfg = load_config(ROOT)
            cfg["downgrade"] = {}
            cfg["runtime"] = dict(cfg["runtime"], mode="save", allow_codex=False, max_codex_calls=0)
            plan = read(ROOT / 'demo.json')
            plan['tasks'] = plan['tasks'][:1]  # role=algorithm, Codex-only without downgrade
            with patch('dock.ROOT', root), patch('orchestrator.ModelGateway', FakeGateway):
                self.assertFalse(execute(plan, cfg, root / 'runs' / 'blocked'))
                s = read(root / 'runs' / 'blocked' / 'tasks.json')
                self.assertEqual(s['jobs']['best']['status'], 'failed')
                self.assertIn('no allowed candidate', s['jobs']['best']['error'])


if __name__ == "__main__":
    unittest.main()
