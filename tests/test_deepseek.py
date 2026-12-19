"""Offline regression tests for the manual-only DeepSeek executor."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from tribody import deepseek as ds
from tribody import quota_policy as policy
from tribody.config import _atomic_write_json, update_config
from tribody.executor import dispatch_to_executor, extract_tokens_used
from tribody.providers import plan
from tribody.store import TriBodyStore, utc_now


class DeepSeekTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name)
        self.home = self.ws / "state"
        self.cfg = update_config(self.home, {"hub_switch": {"gemini_model": "Gemini 4 Neon"}})
        self.store = TriBodyStore(self.home)
        self.marker = "private-test-marker"
        self.bin = self.home / "dsh.cmd"
        self.bin.touch()
        env = patch.dict(os.environ, {ds.KEY: self.marker, "TRIBODY_DSH_BIN": str(self.bin),
                                      "TRIBODY_EXECUTOR_CHILD": "0"})
        env.start()
        self.addCleanup(env.stop)
        network = patch("urllib.request.urlopen")
        self.http = network.start()
        self.addCleanup(network.stop)
        self.body = self.http.return_value.__enter__.return_value.read
        self.body.return_value = json.dumps({"is_available": True, "balance_infos": [
            {"currency": "USD", "total_balance": "10"},
            {"currency": "CNY", "total_balance": "28.50", "extra": self.marker}]})

    def test_discovery(self):
        other = self.home / "other.cmd"
        other.touch()
        cfg = {"executors": {"deepseek": {"command": [str(other)]}}}
        with patch("shutil.which", return_value="on-path"):
            self.assertEqual(ds.dsh_path(cfg), str(self.bin))
            del os.environ["TRIBODY_DSH_BIN"]
            self.assertEqual(ds.dsh_path(cfg), str(other))
            self.assertEqual(ds.dsh_path(), "on-path")
        self.assertNotIn(str(Path.home()), Path(ds.__file__).read_text(encoding="utf8"))

    def test_cache(self):
        self.assertEqual(ds.balance_snapshot(self.home)["status"], "pending")
        self.http.assert_not_called()
        self.assertEqual(ds.balance_snapshot(self.home, refresh=True)["balance_display"], "¥28.50")
        request = self.http.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer " + self.marker)
        self.assertEqual(request.get_method(), "GET")
        ds.balance_snapshot(self.home, refresh=True)
        self.http.assert_called_once()
        self.assertNotIn(self.marker, (self.home / ds.CACHE).read_text(encoding="utf8"))
        self.body.return_value = '{"is_available":false,"balance_infos":[{"currency":"USD","total_balance":"10"}]}'
        with patch.object(ds.time, "time", return_value=4102444800):
            self.assertEqual(ds.balance_snapshot(self.home, refresh=True)["balance_display"], "$10.00")

    def test_failures(self):
        with patch.object(ds, "read_api_key", return_value=None):
            self.assertEqual(ds.fetch_deepseek_balance()["status"], "missing_key")
        self.http.assert_not_called()
        self.body.return_value = "broken"
        self.assertEqual(ds.refresh_balance(self.home)["status"], "invalid_response")
        for error, status in [(HTTPError("", 401, self.marker, {}, None), "auth_required"),
                              (HTTPError("", 403, self.marker, {}, None), "auth_required"),
                              (URLError(self.marker), "network_error"), (TimeoutError(), "timeout")]:
            self.http.side_effect = error
            result = ds.refresh_balance(self.home)
            self.assertEqual(result["status"], status)
            self.assertNotIn(self.marker, str(result))
            self.assertNotIn(self.marker, (self.home / ds.CACHE).read_text(encoding="utf8"))

    def test_snapshot_refresh_intervals(self):
        self.assertEqual(ds.POLL_SECONDS, policy.IDLE)
        now = int(ds.time.time())
        path = self.home / ds.CACHE
        for status, interval in (("done", 180), ("running", 60)):
            with self.subTest(status=status):
                self.store.upsert_session("RUN-DSEEK", "executor", "test", status)
                initial = ds.refresh_balance(self.home)
                initial["synced_at"] = datetime.fromtimestamp(now, timezone.utc).isoformat()
                _atomic_write_json(path, dict(initial, attempt_at=now))
                self.http.reset_mock()
                with patch("time.time", return_value=now + interval - 1):
                    self.assertEqual(ds.balance_snapshot(self.home, refresh=True)["status"], "ok")
                    self.http.assert_not_called()
                with patch("time.time", return_value=now + interval):
                    ds.balance_snapshot(self.home, refresh=True)
                    self.http.assert_called_once()
                self.assertEqual(json.loads(path.read_text(encoding="utf8"))["attempt_at"], now + interval)

    def test_monitor_lifecycle(self):
        monitor = ds.DeepSeekBalanceMonitor(self.home)
        self.addCleanup(monitor.close)
        path = self.home / ds.CACHE
        inactive = {"roles": {"hub": {"provider": "Gemini"}}, "executor_mode": "Codex"}
        query_complete = threading.Event()
        delay_checked = threading.Event()
        delay = policy.delay
        refresh = policy.refresh

        def observe_delay(*args, **kwargs):
            remaining = delay(*args, **kwargs)
            delay_checked.set()
            return remaining

        def observe_refresh(*args, **kwargs):
            refresh(*args, **kwargs)
            query_complete.set()

        with patch.object(policy, "delay", side_effect=observe_delay), patch.object(
            policy, "refresh", side_effect=observe_refresh,
        ):
            for selection in ({"roles": {"hub": {"provider": "DeepSeek"}}}, {"executor_mode": "DeepSeek"}):
                with self.subTest(selection=selection):
                    update_config(self.home, inactive)
                    config = update_config(self.home, selection)
                    with patch.object(ds, "api_key_present", return_value=False):
                        monitor.configure(config)
                        self.assertIsNone(monitor._thread)
                    monitor.configure(config, demo=True)
                    self.assertIsNone(monitor._thread)

                    delay_checked.clear()
                    _atomic_write_json(path, {"attempt_at": ds.time.time()})
                    self.http.reset_mock()
                    monitor.configure(config)
                    self.assertTrue(delay_checked.wait(3))
                    thread = monitor._thread
                    monitor.configure(config)
                    self.assertIs(monitor._thread, thread)
                    monitor.configure(config, demo=True)
                    self.assertFalse(thread.is_alive())
                    self.http.assert_not_called()

                    query_complete.clear()
                    _atomic_write_json(path, {"attempt_at": ds.time.time() - policy.IDLE})
                    monitor.configure(config)
                    self.assertTrue(query_complete.wait(3))
                    thread = monitor._thread
                    self.assertTrue(thread.daemon)
                    monitor.configure(update_config(self.home, inactive))
                    self.assertFalse(thread.is_alive())
                    self.http.assert_called_once()
                    raw = path.read_text(encoding="utf8")
                    self.assertNotIn(self.marker, raw)
                    self.assertNotIn(self.marker, str(ds.balance_snapshot(self.home)))
                    self.assertEqual(json.loads(raw)["status"], "ok")

    def test_manual_only(self):
        low = dict(remaining_pct=2, synced_at=utc_now(), window_label="5h")
        q = dict(key_configured=True, dsh_found=True, status="ok", is_available=True)
        pools = dict(Codex=low, Gemini=low, DeepSeek=q)
        pick = plan(self.cfg, pools, [], "", "Auto")
        self.assertEqual(set(pick["candidates"]), {"Codex", "Gemini"})
        self.assertNotEqual(pick["provider"], "DeepSeek")
        for level, effort in {"simple": "low", "normal": "high", "complex": "max", "expert": "max"}.items():
            pick = plan(self.cfg, pools, [], "", "DeepSeek", level)
            self.assertTrue(pick["allowed"])
            self.assertEqual(pick["model"], "DeepSeek-V4.1-Flash")
            self.assertEqual(pick["effort"], effort)
        for model, normalized in (("deepseek-flash", "DeepSeek-V4.1-Flash"),
                                  ("DeepSeek-V4-Pro", "DeepSeek-V4-Pro"),
                                  ("deepseek-v4-pro", "DeepSeek-V4-Pro")):
            self.assertEqual(plan(self.cfg, pools, [], "", "DeepSeek", "normal", model=model)["model"], normalized)
        with self.assertRaises(ValueError):
            plan(self.cfg, pools, [], "", "DeepSeek", "normal", effort="medium")
        with self.assertRaises(ValueError):
            plan(self.cfg, pools, [], "", "DeepSeek", "normal", model="unsupported-model")
        for field in ("key_configured", "dsh_found", "is_available"):
            q[field] = False
            self.assertFalse(plan(self.cfg, pools, [], "", "DeepSeek")["allowed"])
            self.assertEqual(plan(self.cfg, pools, [], "", "DeepSeek", confirm=True)["allowed"], field == "is_available")
            q[field] = True

    @patch("tribody.executor.subprocess.run")
    def test_dispatch(self, run):
        args = (self.store, "deepseek", "简报", self.ws)
        preview = dispatch_to_executor(*args)
        self.http.assert_not_called()
        self.assertNotIn(self.marker, str(preview))
        self.assertEqual(preview["selection"]["model"], "DeepSeek-V4.1-Flash")
        self.assertNotIn("--patch", preview["argv"])
        seen = {}

        def fake_run(argv, **kwargs):
            self.assertEqual(argv[argv.index("--profile") + 1], "headless")
            self.assertEqual(argv[argv.index("--profile") + 2], "--patch")
            patch_path = Path(argv[argv.index("--profile") + 3])
            self.assertTrue(patch_path.is_file())
            body = patch_path.read_text(encoding="utf-8")
            for line in ("provider: deepseek-official", "model: deepseek-flash", "reasoningEffort: high"):
                self.assertIn(line, body)
            self.assertNotIn(self.marker, body)
            seen["patch"] = patch_path
            return subprocess.CompletedProcess([], 0, '{"usage":{"input_tokens":5,"output_tokens":7}}', self.marker)

        run.side_effect = fake_run
        result = dispatch_to_executor(*args, execute=True, complexity="normal", expect_provider="DeepSeek")
        self.assertTrue(result["ok"], result)
        argv = run.call_args.args[0]
        self.assertEqual(argv[argv.index("--profile") + 1], "headless")
        self.assertEqual(argv[argv.index("--profile") + 2], "--patch")
        self.assertEqual(argv[argv.index("--patch") + 2], "--permission-mode")
        self.assertFalse(seen["patch"].exists())
        self.assertIn("简报", run.call_args.kwargs["input"])
        self.assertEqual(run.call_args.kwargs["env"][ds.KEY], self.marker)
        self.assertNotIn(self.marker, str((argv, result)))
        self.assertNotIn(self.marker, (self.home / result["log_file"]).read_text(encoding="utf8"))
        self.assertEqual(self.store.get_tokens()["totals"]["executor"], 12)
        self.assertEqual(extract_tokens_used('{"totalTokens":42}'), 42)

    @patch("tribody.executor.subprocess.run")
    def test_dispatch_records_cost_delta_and_tokens(self, run):
        self.body.side_effect = [
            json.dumps({"is_available": True, "balance_infos": [
                {"currency": "USD", "total_balance": "10"},
                {"currency": "CNY", "total_balance": "28.50", "extra": self.marker}]}),
            json.dumps({"is_available": True, "balance_infos": [
                {"currency": "USD", "total_balance": "10"},
                {"currency": "CNY", "total_balance": "28.39", "extra": self.marker}]}),
        ]
        run.return_value = subprocess.CompletedProcess(
            [], 0, '{"usage":{"input_tokens":5,"output_tokens":7}}', '')
        result = dispatch_to_executor(
            self.store, "deepseek", "简报", self.ws,
            execute=True, complexity="normal", expect_provider="DeepSeek",
        )
        self.assertTrue(result["ok"], result)
        after = [row for row in self.store.scheduler_history() if row.get("phase") == "after"]
        self.assertTrue(after)
        for row in after:
            self.assertEqual(row.get("tokens"), 12)
            self.assertEqual(row.get("cost_amount"), "0.11")
            self.assertEqual(row.get("currency"), "CNY")
            self.assertNotIn(self.marker, json.dumps(row, ensure_ascii=False))
        self.assertNotIn(self.marker, (self.home / "scheduler.jsonl").read_text(encoding="utf-8"))
        self.assertNotIn(self.marker, json.dumps(result, ensure_ascii=False))
