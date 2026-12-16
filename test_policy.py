"""Tests for the three-tier routing policy and the hard Codex guard."""
import copy
import unittest
from settings import load_config, ROOT
from policy import route_for, codex_policy, MODES

BASE = load_config(ROOT)


def cfg_with(**rt):
    cfg = copy.deepcopy(BASE)
    cfg["runtime"] = dict(cfg.get("runtime") or {}, **rt)
    return cfg


class TestPolicy(unittest.TestCase):
    def test_config_is_save_mode_codex_disabled(self):
        allow, limit = codex_policy(BASE)
        self.assertFalse(allow)
        self.assertEqual(limit, 0)
        self.assertEqual(BASE["runtime"]["mode"], "save")
        self.assertFalse(BASE["runtime"]["allow_codex"])

    def test_save_mode_strips_codex_and_uses_downgrade(self):
        cfg = BASE
        for role in ("architect", "modeling", "algorithm", "refactor", "audit",
                     "frontend_ui", "feature_crud", "qa_test", "docs_config", "log_compress"):
            route = route_for(role, cfg)
            self.assertTrue(route, role)
            self.assertNotIn("codex", route, role)
        self.assertEqual(route_for("algorithm", cfg), ["codebuddy", "dsh"])
        self.assertEqual(route_for("audit", cfg), ["dsh"])
        self.assertEqual(route_for("feature_crud", cfg), ["codebuddy", "dsh"])

    def test_local_route_untouched(self):
        self.assertEqual(route_for("integration_qa", BASE), ["local"])
        self.assertEqual(route_for("asset_ops", BASE), ["local"])

    def test_balanced_respects_allow_codex(self):
        off = cfg_with(mode="balanced", allow_codex=False, max_codex_calls=0)
        self.assertEqual(route_for("algorithm", off), ["codebuddy", "dsh"])
        on = cfg_with(mode="balanced", allow_codex=True, max_codex_calls=2, require_codex_approval=False)
        on["budget"] = dict(on["budget"], max_codex_calls=2, max_codex_tokens=20000)
        self.assertEqual(route_for("algorithm", on), ["codex"])
        self.assertEqual(route_for("feature_crud", on), ["codebuddy", "dsh", "codex"])

    def test_require_codex_approval_withholds_codex(self):
        cfg = cfg_with(mode="balanced", allow_codex=True, max_codex_calls=2, require_codex_approval=True)
        cfg["budget"] = dict(cfg["budget"], max_codex_calls=2, max_codex_tokens=20000)
        self.assertNotIn("codex", route_for("algorithm", cfg))
        self.assertEqual(route_for("algorithm", cfg), ["codebuddy", "dsh"])  # downgrade while not approved
        self.assertEqual(route_for("algorithm", cfg, approved_codex=True), ["codex"])

    def test_focus_moves_codex_first_only_when_allowed(self):
        on = cfg_with(mode="focus", allow_codex=True, max_codex_calls=2, require_codex_approval=False)
        on["budget"] = dict(on["budget"], max_codex_calls=2, max_codex_tokens=20000)
        self.assertEqual(route_for("feature_crud", on), ["codex", "codebuddy", "dsh"])
        off = cfg_with(mode="focus", allow_codex=False, max_codex_calls=0)
        self.assertNotIn("codex", route_for("feature_crud", off))

    def test_override_cannot_bypass_codex_guard(self):
        cfg = BASE
        self.assertEqual(route_for("feature_crud", cfg, override="codex"), ["codebuddy", "dsh"])
        self.assertEqual(route_for("algorithm", cfg, override="codex"), ["codebuddy", "dsh"])
        self.assertEqual(route_for("feature_crud", cfg, override="codebuddy"), ["codebuddy", "dsh"])
        self.assertEqual(route_for("feature_crud", cfg, override="codex", mode="balanced"), ["codebuddy", "dsh"])

    def test_no_candidate_returns_empty_and_does_not_mutate(self):
        cfg = copy.deepcopy(BASE)
        cfg["downgrade"] = {}
        before = copy.deepcopy(cfg)
        self.assertEqual(route_for("algorithm", cfg), [])
        self.assertEqual(cfg, before)

    def test_allow_automatic_fallback_false_truncates(self):
        cfg = cfg_with(mode="save", allow_automatic_fallback=False)
        self.assertEqual(route_for("algorithm", cfg), ["codebuddy"])
        self.assertEqual(route_for("qa_test", cfg), ["dsh"])

    def test_invalid_arguments(self):
        with self.assertRaises(ValueError):
            route_for("algorithm", BASE, mode="strict")
        with self.assertRaises(ValueError):
            route_for("unknown-role", BASE)
        with self.assertRaises(ValueError):
            route_for("feature_crud", BASE, override="local")
        bad = copy.deepcopy(BASE)
        bad["routes"]["feature_crud"] = ["dsh", "dsh"]
        with self.assertRaises(ValueError):
            route_for("feature_crud", bad)

    def test_modes_tuple(self):
        self.assertEqual(MODES, ("save", "balanced", "focus"))


if __name__ == "__main__":
    unittest.main()
