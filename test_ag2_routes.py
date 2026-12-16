import unittest
from orchestrator import ROOT, transition
from settings import load_config
from ag2_router import dispatch, decide


class Routes(unittest.TestCase):
    def test_equivalence(self):
        cfg = load_config(ROOT)
        origins = [r for r in cfg["routes"].values() if r != ["local"]]
        origins += [list(d) for d in (cfg.get("downgrade") or {}).values()]
        for route in origins:
            for i, agent in enumerate(route):
                for kind in ["pass", "auth", "invalid", "quota", "timeout", "unavailable", "process", "model", "budget", "blocked"]:
                    for n in (1, 2, 3):
                        args = kind, agent, n, i, route, cfg
                        self.assertEqual(decide(*args), transition(*args), args)

    def test_dispatch_picks_role_candidate(self):
        cfg = load_config(ROOT)
        for role, route in cfg["routes"].items():
            if route == ["local"]:
                continue
            for i, agent in enumerate(route):
                self.assertEqual(dispatch(role, i, cfg), agent)


if __name__ == "__main__":
    unittest.main()
