"""Offline scheduler and CLI argument tests; never starts a model."""

import datetime as dt
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

from tribody.executor import dispatch_to_executor, resolve_executor_argv
from tribody.scheduler import choose, estimate, pending_cost, quota_windows, window_cost
from tribody.store import TriBodyStore


def sample(pct=80, reset_hours=5):
    now = dt.datetime.now(dt.timezone.utc)
    return {"synced_at": now.isoformat(), "windows": {
        "300": {"remaining_pct": pct, "resets_at": (now + dt.timedelta(hours=reset_hours)).isoformat()},
        "10080": {"remaining_pct": 65, "resets_at": (now + dt.timedelta(days=6)).isoformat()}}}


class SchedulerTests(unittest.TestCase):
    def test_codex_defaults_by_complexity(self):
        expected = {
            "simple": ("gpt-6.2-sol", "medium"),
            "normal": ("gpt-6.3-astra", "low"),
            "complex": ("gpt-6.3-astra", "medium"),
            "expert": ("gpt-6.3-astra", "high"),
        }
        prompts = dict(simple="fix", normal="实现功能", complex="跨模块", expert="架构重构")
        for level, pair in expected.items():
            with self.subTest(level=level):
                pick = choose("probe", sample(20), complexity=level)
                self.assertEqual((pick["model"], pick["effort"]), pair)
                inferred = choose(prompts[level], sample())
                self.assertEqual((inferred["complexity"], inferred["model"], inferred["effort"]), (level, *pair))

    def test_thresholds_and_overrides(self):
        self.assertEqual(choose("minor fix", sample(80))["model"], "gpt-6.2-sol")
        self.assertEqual(choose("minor fix", sample(50), model="gpt-6.3-astra")["allowed"], True)
        self.assertTrue(choose("minor fix", sample(10))["allowed"])
        self.assertTrue(choose("minor fix", sample(10), confirmed_low_quota=True)["allowed"])
        self.assertFalse(choose("minor fix", {})["allowed"])
        self.assertEqual(choose("minor fix", sample(80), model="custom", effort="high")["effort"], "high")

    def test_window_filter_and_median(self):
        quota = sample(70, -1)
        self.assertNotIn("300", quota_windows(quota))
        choice = choose("fix", sample())
        rows = [{"phase": "after", "window": "300", "complexity": choice["complexity"],
                 "model": choice["model"], "effort": choice["effort"], "attribution": "isolated", "cost_pct": n}
                for n in (2, 4, 100)]
        self.assertIsNone(estimate(rows, choice)["300"])
        rows = [dict(rows[0], run_id=str(i), cost_pct=v) for i, v in enumerate([2, 3, 4, 5, 100])]
        rows[0]["window"] = "5h"
        self.assertEqual(estimate(rows, choice)["300"], 4)
        self.assertIsNone(estimate(rows, choice)["10080"])
        self.assertIsNone(window_cost({"remaining_pct": 80, "resets_at": "a"},
                                      {"remaining_pct": 70, "resets_at": "b"}))

    def test_legacy_agy_window_keys_preserve_pending_cost(self):
        quota = {"source": "agy_usage", "window_label": "7d", "remaining_pct": 25,
                 "synced_at": dt.datetime.now(dt.timezone.utc).isoformat(), "cache_state": "estimate"}
        row = {"phase": "before", "run_id": "RUN-1", "provider": "Gemini", "window": "7d", "estimate_pct": 4,
               "at": (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=1)).isoformat()}
        rows = [row, dict(row, window="10080")]
        self.assertEqual(pending_cost(rows, "Gemini", quota, quota_windows(quota)), {"7d": 4})
        self.assertEqual(pending_cost(rows, "Gemini", quota, {"10080": None}), {"10080": 4})

    @patch("tribody.providers.deepseek.balance_snapshot", return_value={})
    def test_argv_and_dry_run_no_write(self, balance):
        config = {"executors": {"codex": {"command": ["C:/codex.exe", "-c", "windows.sandbox=mxc",
            "exec", "-m", "gpt-6-sol", "-s", "workspace-write", "{prompt}"]}}}
        argv = resolve_executor_argv(config, "codex", "hello", "gpt-6.2-sol", "medium")
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-6.2-sol")
        self.assertIn("model_reasoning_effort=medium", argv)
        self.assertIn("windows.sandbox=mxc", argv)
        with tempfile.TemporaryDirectory() as tmp:
            store = TriBodyStore(Path(tmp) / "state")
            config["hub_switch"] = True
            with patch.dict(os.environ, {"TRIBODY_EXECUTOR_CHILD": "0"}), patch.object(store, "get_config", return_value=config), patch.object(
                store, "get_quotas", return_value={"executor": sample()}
            ):
                before = set(Path(tmp).iterdir())
                result = dispatch_to_executor(store, "codex", "hello", Path(tmp))
                self.assertEqual(before, set(Path(tmp).iterdir()))
                self.assertEqual(result["selection"]["policy_version"], 2)
                self.assertIsNone(result["selection"]["estimate_pct"]["300"])
                self.assertFalse(store.scheduler_path.exists())

    def test_unknown_confirmation_and_expert_inference(self):
        self.assertEqual(choose('架构重构', sample(52))['model'], 'gpt-6.3-astra')
        self.assertTrue(choose('fix', {}, confirmed_low_quota=True)['allowed'])
        self.assertFalse(choose('fix', {}, model='gpt-6.3-astra')['allowed'])
        self.assertTrue(choose('fix', {}, model='gpt-6.3-astra', confirmed_low_quota=True)['allowed'])

    def test_custom_command_untouched(self):
        config = {"executors": {"custom": {"command": ["tool", "--text", "{prompt}"]}}}
        self.assertEqual(resolve_executor_argv(config, "custom", "hello"), ["tool", "--text", "hello"])

    @patch("tribody.providers.deepseek.balance_snapshot", return_value={})
    def test_run_ledger_and_versioned_task(self, balance):
        with tempfile.TemporaryDirectory() as tmp:
            store = TriBodyStore(Path(tmp) / "state")
            config = store.get_config()
            config["hub_switch"] = True
            config["executors"]["codex"]["command"] = ["C:/codex.exe", "exec", "-m", "old", "{prompt}"]
            before = sample(80)
            after = json.loads(json.dumps(before))
            after["synced_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
            after["windows"]["300"]["remaining_pct"] = 77
            with patch.dict(os.environ, {"TRIBODY_EXECUTOR_CHILD": "0"}), patch.object(store, "get_config", return_value=config), patch.object(
                store, "get_quotas", side_effect=[{"executor": before}, {"executor": after}]
            ), patch("tribody.executor.shutil.which", return_value="C:/codex.exe"), patch(
                "tribody.executor.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="ok", stderr="")
            ) as launched:
                result = dispatch_to_executor(store, "codex", "fix", Path(tmp), execute=True)
            self.assertTrue(result["ok"])
            self.assertIn("gpt-6.2-sol", launched.call_args.args[0])
            self.assertEqual(store.get_tasks()[0]["policy_version"], 2)
            rows = store.scheduler_history()
            self.assertEqual(len(rows), 4)
            self.assertEqual(next(row for row in rows if row["phase"] == "after" and row["window"] == "300")["cost_pct"], 3)


if __name__ == "__main__":
    unittest.main()
