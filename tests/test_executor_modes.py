"""No CLI calls: policy, quota estimation and routing regression tests."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from tribody.providers import describe, plan
from tribody.config import update_config
from tribody.store import TriBodyStore, utc_now
from tribody.executor import dispatch_to_executor


def usage(pct):
    return {"remaining_pct":pct, "window_label":"5h", "synced_at":utc_now()}


class Modes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.cfg = update_config(self.home, {"hub_switch":{"gemini_model":"Gemini 4 Neon"},
                                            "executor_mode":"Auto"})
        self.store = TriBodyStore(self.home)
        for target in ("tribody.providers.agy_path", "tribody.providers.shutil.which"):
            stub = patch(target,return_value="stub")
            stub.start()
            self.addCleanup(stub.stop)

    def choice(self, c, g, rows=(), level="simple"):
        return plan(self.cfg, {"Codex":usage(c), "Gemini":usage(g)}, rows, "probe", "Auto", level)

    def test_excludes_unknown_or_low(self):
        self.assertEqual(self.choice(12, 53)["provider"], "Gemini")
        self.assertEqual(self.choice(50, None)["provider"], "Codex")
        self.assertTrue(self.choice(10, 11)["allowed"])
        self.assertFalse(self.choice(4, 3)["allowed"])
        self.assertFalse(self.choice(None, None)["allowed"])
        expert = self.choice(64, 72, level="expert")
        self.assertEqual((expert["model"], expert["effort"]), ("gpt-6.3-astra", "high"))

    def test_auto_candidates_by_complexity(self):
        expected = {
            "simple": ("gpt-6.2-sol", "low", "low"),
            "normal": ("gpt-6.2-sol", "medium", "medium"),
            "complex": ("gpt-6.3-astra", "medium", "high"),
            "expert": ("gpt-6.3-astra", "high", "xhigh"),
        }
        for level, (codex_model, codex_effort, gemini_effort) in expected.items():
            with self.subTest(level=level):
                candidates = self.choice(64, 72, level=level)["candidates"]
                codex = candidates["Codex"]
                gemini = candidates["Gemini"]
                self.assertEqual((codex["model"], codex["effort"]), (codex_model, codex_effort))
                self.assertEqual((gemini["model"], gemini["effort"]),
                                 (f"gemini-4-neon-{gemini_effort}", gemini_effort))

    def test_estimates_exclude_shared_and_gate_projected_balance(self):
        row = dict(phase="after", window="5h", complexity="simple", model="gpt-6.2-sol",
                   effort="low", cost_pct=8, attribution="isolated")
        self.assertEqual(self.choice(20,20,[dict(row,run_id=str(i)) for i in range(5)])["provider"], "Gemini")
        row["attribution"] = "shared_account"
        self.assertEqual(self.choice(20,20,[dict(row,run_id=str(i)) for i in range(5)])["provider"], "Codex")

    @patch.dict(os.environ, {"TRIBODY_EXECUTOR_CHILD": "0"})
    def test_changed_provider_aborts_before_any_work(self):
        with patch("tribody.executor.pools",return_value={"Codex":usage(80),"Gemini":usage(10)}), \
             patch("tribody.executor.subprocess.run") as call:
            result = dispatch_to_executor(self.store,"configured","test", self.home,execute=True,expect_provider="Gemini")
            self.assertEqual(result["state"],"provider_changed")
            call.assert_not_called()
            self.assertFalse(self.store.get_tasks())

    def test_legacy_hub_command_obeys_frozen_mode(self):
        task = self.store.create_task("old",executor_mode="Gemini")
        with patch("tribody.executor.pools",return_value={"Codex":usage(80),"Gemini":usage(55)}):
            result = dispatch_to_executor(self.store,"codex","test", self.home,task_id=task["task_id"])
            self.assertEqual(result["executor"], "gemini")
            self.assertIn("--sandbox",result["argv"])
            output_index = result["argv"].index("--output-format")
            self.assertEqual(result["argv"][output_index + 1], "json")
            self.assertNotIn("--dangerously-skip-permissions",result["argv"])
            result = dispatch_to_executor(self.store,"codex","test", self.home,complexity="normal")
            self.assertIn("gpt-6.2-sol",result["argv"])

    def test_describe_preserves_hub_thin_for_non_codex_modes(self):
        for mode in ("Gemini", "Auto"):
            cfg = update_config(self.home, {"executor_mode": mode})
            routing = {"tier": "hub_thin", "dispatch_policy": {}}
            with patch("tribody.providers.pools", return_value={"Codex": usage(80), "Gemini": usage(25)}):
                describe(self.store, cfg, {}, routing)
            self.assertEqual(routing["tier"], "hub_thin")
        routing = {"tier": "hub_thin", "dispatch_policy": {}}
        with patch("tribody.providers.pools", return_value={"Codex": usage(2), "Gemini": usage(2)}):
            describe(self.store, self.cfg, {}, routing)
        self.assertEqual(routing["tier"], "quota_confirmation")
        routing = {"tier": "standard_3track", "dispatch_policy": {}}
        with patch("tribody.providers.pools", return_value={"Codex": usage(80), "Gemini": usage(80)}):
            describe(self.store, self.cfg, {}, routing)
        self.assertEqual(routing["tier"], "adaptive")
