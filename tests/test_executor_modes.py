"""No CLI calls: policy, quota estimation and routing regression tests."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from tribody.providers import describe, plan
from tribody.config import update_config
from tribody.routing import evaluate_routing
from tribody.store import TriBodyStore, utc_now
from tribody.executor import dispatch_to_executor


def usage(pct):
    return {"remaining_pct":pct, "window_label":"5h", "synced_at":utc_now()}


class Modes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name)
        self.home = self.ws / "state"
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
            "simple": ("gpt-6.2-sol", "medium", "low"),
            "normal": ("gpt-6.3-astra", "low", "medium"),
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

    @patch("tribody.executor.pools", return_value={"Codex": usage(80)})
    @patch("tribody.providers.pools", return_value={"Codex": usage(80)})
    def test_codex_policy_matches_preview_and_command(self, readings, pools):
        cfg = update_config(self.home, {"executor_mode": "Codex"})
        routing = evaluate_routing({}, [], cfg)
        policy = routing["dispatch_policy"]
        original = policy["hub_instruction"]
        describe(self.store, cfg, {}, routing)
        for hint in (original, policy["hub_instruction"]):
            for flag in ("--prepare-plan", "--plan-id", "--expected-version", "--task-id",
                         "--client", "--expect-provider", "--wait", "--run"):
                self.assertIn(flag, hint)
        preview = routing["executor_preview"]
        self.assertEqual((preview["complexity"], preview["model"], preview["effort"]),
                         ("normal", policy["default_model"], "low"))
        for level in ("simple", "normal", "complex", "expert"):
            result = dispatch_to_executor(self.store, "configured", "probe", self.ws, complexity=level)
            argv = result["argv"]
            model, effort = policy["codex_models"][level], policy["efforts"][level]
            self.assertEqual(argv[argv.index("-m") + 1], model)
            self.assertIn("model_reasoning_effort=" + effort, argv)
            for lang in ("en", "zh"):
                self.assertIn(f"{level} {model} {effort}", routing["summary_" + lang])

    @patch("tribody.executor.pools", return_value={"Codex": usage(80)})
    def test_default_template_and_legacy_codex(self, pools):
        cfg = TriBodyStore(self.ws / "defaults").get_config()
        with patch.object(self.store, "get_config", return_value=cfg):
            result = dispatch_to_executor(self.store, "configured", "实现功能", self.ws)
            self.assertIn("model_reasoning_effort=low", result["argv"])
            task = self.store.create_task("old", executor_mode="Codex")
            task.pop("policy_version", None)
            with patch.object(self.store, "get_tasks", return_value=[task]):
                old = dispatch_to_executor(self.store, "configured", "fix", self.ws, task_id=task["task_id"])
                self.assertIn("gpt-6-sol", old["argv"])
                self.assertIn("model_reasoning_effort=high", old["argv"])
                override = dispatch_to_executor(self.store, "configured", "fix", self.ws,
                                                task_id=task["task_id"], complexity="normal",
                                                model="gpt-6.2-sol", effort="high")
                self.assertIn("gpt-6.2-sol", override["argv"])
                self.assertIn("model_reasoning_effort=high", override["argv"])
            cfg["executors"]["codex"]["command"] = ["wrapper", "{prompt}"]
            legacy = dispatch_to_executor(self.store, "configured", "fix", self.ws, complexity="normal")
            self.assertIsNone(legacy.get("selection"))
            self.assertEqual(legacy["argv"], ["wrapper", "fix"])

    def test_estimates_exclude_shared_and_gate_projected_balance(self):
        row = dict(phase="after", window="5h", complexity="simple", model="gpt-6.2-sol",
                   effort="medium", cost_pct=8, attribution="isolated")
        self.assertEqual(self.choice(20,20,[dict(row,run_id=str(i)) for i in range(5)])["provider"], "Gemini")
        row["attribution"] = "shared_account"
        self.assertEqual(self.choice(20,20,[dict(row,run_id=str(i)) for i in range(5)])["provider"], "Codex")

    @patch.dict(os.environ, {"TRIBODY_EXECUTOR_CHILD": "0"})
    def test_changed_provider_aborts_before_any_work(self):
        with patch("tribody.executor.pools",return_value={"Codex":usage(80),"Gemini":usage(10)}), \
             patch("tribody.executor.subprocess.run") as call:
            result = dispatch_to_executor(self.store,"configured","test", self.ws,execute=True,expect_provider="Gemini")
            self.assertEqual(result["state"],"provider_changed")
            call.assert_not_called()
            self.assertFalse(self.store.get_tasks())

    def test_explicit_conflict_rejected_and_configured_obeys_frozen_mode(self):
        task = self.store.create_task("old",executor_mode="Gemini")
        with patch("tribody.executor.pools",return_value={"Codex":usage(80),"Gemini":usage(55)}):
            result = dispatch_to_executor(self.store,"codex","test", self.ws,task_id=task["task_id"])
            self.assertFalse(result["ok"])
            self.assertEqual(result["state"], "task_executor_mismatch")
            result = dispatch_to_executor(self.store,"configured","test", self.ws,task_id=task["task_id"])
            self.assertEqual(result["executor"], "gemini")
            self.assertIn("--sandbox",result["argv"])
            output_index = result["argv"].index("--output-format")
            self.assertEqual(result["argv"][output_index + 1], "json")
            self.assertNotIn("--dangerously-skip-permissions",result["argv"])
            result = dispatch_to_executor(self.store,"codex","test", self.ws,complexity="normal")
            self.assertIn("gpt-6.3-astra",result["argv"])

    def test_auto_policy_matches_mixed_selection(self):
        self.assertEqual(self.cfg["roles"]["hub"]["provider"], "Gemini")
        readings = {"Codex": usage(64), "Gemini": usage(72)}
        routing = evaluate_routing({}, [], self.cfg)
        with patch("tribody.providers.pools", return_value=readings) as pools, \
             patch.object(self.store, "scheduler_history", return_value=[]) as history, \
             patch("tribody.providers.plan", wraps=plan) as preview:
            describe(self.store, self.cfg, {}, routing)
        pools.assert_called_once()
        history.assert_called_once()
        self.assertEqual(preview.call_count, 4)
        picks = {level: plan(self.cfg, readings, [], "probe", "Auto", level)
                 for level in ("simple", "normal", "complex", "expert")}
        self.assertEqual(picks["normal"]["provider"], "Gemini")
        self.assertEqual(picks["expert"]["provider"], "Codex")
        self.assertEqual(routing["executor_provider"], "Gemini")
        self.assertEqual(routing["executor_preview"], picks["normal"])
        policy = routing["dispatch_policy"]
        self.assertEqual(policy["default_model"], picks["normal"]["model"])
        self.assertEqual(policy["attack_model"], picks["expert"]["model"])
        for field, key in (("auto_providers", "provider"), ("auto_models", "model"), ("efforts", "effort")):
            self.assertEqual(policy[field], {level: p[key] for level, p in picks.items()})

    def test_gemini_policy_matches_selection(self):
        readings = {"Codex": usage(2), "Gemini": usage(80)}
        expected = {"simple": "low", "normal": "medium", "complex": "high", "expert": "xhigh"}
        for mode in ("Gemini", "Auto"):
            with self.subTest(mode=mode), patch("tribody.providers.pools", return_value=readings):
                cfg = dict(self.cfg, executor_mode=mode)
                routing = evaluate_routing({}, [], cfg)
                describe(self.store, cfg, {}, routing)
                self.assertEqual(routing["executor_provider"], "Gemini")
                policy = routing["dispatch_policy"]
                self.assertEqual(policy["efforts"], expected)
                for level, effort in expected.items():
                    pick = plan(cfg, readings, [], "probe", mode, level)
                    self.assertEqual((pick["provider"], pick["effort"], pick["model"]),
                                     ("Gemini", effort, policy["gemini_models"][effort]))

    def test_unknown_deepseek_balance_guidance(self):
        cfg = dict(self.cfg, executor_mode="DeepSeek")
        routing = evaluate_routing({}, [], cfg)
        original = routing["dispatch_policy"]["hub_instruction"]
        readings = {"DeepSeek": {"dsh_found": True, "key_configured": True, "status": "unknown"}}
        with patch("tribody.providers.pools", return_value=readings):
            describe(self.store, cfg, {}, routing)
        for hint in (original, routing["dispatch_policy"]["hub_instruction"]):
            self.assertIn("Codex 和 Gemini", hint)
            self.assertIn("DeepSeek 执行器仅手动选择，按量计费", hint)
            self.assertIn("余额未知时须人工核实", hint)
        self.assertTrue(routing["executor_preview"]["allowed"])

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
