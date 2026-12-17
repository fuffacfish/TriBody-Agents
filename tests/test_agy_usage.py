"""Isolated Antigravity quota tests. No installed CLI or account is required."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tribody.agy_usage import _find_agy, fetch_agy_usage, parse_agy_usage


def usage(*groups):
    return {"status": "SUCCESS", "command": {"data": {"groups": list(groups)}}, "response": "private"}


class AgyUsageTests(unittest.TestCase):
    def test_tightest_window_per_pool_and_zero_remaining(self):
        payload = usage(
            {"name": "Gemini Models", "buckets": [
                {"id": "gemini-5h", "remaining_fraction": 0.95},
                {"id": "gemini-weekly", "remaining_fraction": 0.317, "reset_time": "2030-02-03T10:00:00+08:00"},
            ]},
            {"name": "Claude and GPT models", "buckets": [
                {"id": "3p-weekly", "remaining_fraction": 1},
                {"id": "3p-5h", "remaining_fraction": 0, "reset_time": "private"},
            ]},
        )
        result = parse_agy_usage(payload)
        self.assertEqual(result["status"], "ok")
        gemini, claude = (result["quotas"][key] for key in ("gemini", "claude"))
        self.assertEqual((gemini["window_label"], gemini["remaining_pct"]), ("7d", 31.7))
        self.assertEqual(gemini["resets_at"], "2030-02-03T02:00:00Z")
        self.assertEqual(gemini["windows"], {
            "300": {"remaining_pct": 95.0, "resets_at": None},
            "10080": {"remaining_pct": 31.7, "resets_at": "2030-02-03T02:00:00Z"},
        })
        self.assertEqual((claude["window_label"], claude["remaining_pct"]), ("5h", 0.0))
        self.assertEqual(claude["windows"], {
            "300": {"remaining_pct": 0.0, "resets_at": None},
            "10080": {"remaining_pct": 100.0, "resets_at": None},
        })
        self.assertEqual(claude["pool"], "claude_gpt")
        self.assertEqual(claude["source"], "agy_usage")
        self.assertTrue(claude["synced_at"].endswith("Z"))
        self.assertIsNone(claude["resets_at"])
        self.assertNotIn("private", json.dumps(result))

    def test_compare_before_rounding_and_prefer_short_window_on_tie(self):
        result = parse_agy_usage(usage(
            {"buckets": [
                {"id": "gemini-5h", "remaining_fraction": 0.4003},
                {"id": "gemini-weekly", "remaining_fraction": 0.4001},
                {"id": "3p-weekly", "remaining_fraction": 1},
                {"id": "3p-5h", "remaining_fraction": 1},
            ]},
        ))
        self.assertEqual(result["quotas"]["gemini"]["window_label"], "7d")
        self.assertEqual(result["quotas"]["claude"]["window_label"], "5h")

    def test_partial_missing_fields_and_invalid_numbers(self):
        for value in (None, True, "1", 2, -0.5, float("nan"), float("inf")):
            with self.subTest(value=value):
                result = parse_agy_usage(usage(
                    {"buckets": [{"id": "gemini-5h", "remaining_fraction": value}]},
                    {"buckets": [{"id": "3p-weekly", "remaining_fraction": 0.2}]},
                ))
                self.assertEqual(result["status"], "partial")
                self.assertEqual(list(result["quotas"]), ["claude"])

    def test_malformed_or_unrecognized_data(self):
        for payload in (None, {"status": "SUCCESS", "command": []}, usage(), usage(None),
                        usage({"buckets": [{"id": "unknown-5h", "remaining_fraction": 1}]})):
            self.assertEqual(parse_agy_usage(payload), {"status": "invalid_response", "quotas": {}})

    def test_lookup_no_implicit_cwd_and_explicit_override(self):
        name = "agy.exe" if os.name == "nt" else "agy"
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ):
            directory = Path(tmp).resolve()
            binary = directory / name
            binary.touch(mode=0o700)
            os.environ.pop("TRIBODY_AGY_BIN", None)
            os.environ["PATH"] = os.pathsep.join(["", ".", "bin", str(directory)])
            self.assertEqual(_find_agy(), binary)
            with patch("tribody.agy_usage.Path.cwd", return_value=directory):
                self.assertIsNone(_find_agy())
            os.environ["TRIBODY_AGY_BIN"] = "./" + name
            self.assertEqual(fetch_agy_usage(), {"status": "missing_cli", "quotas": {}})
            os.environ["TRIBODY_AGY_BIN"] = str(binary)
            self.assertEqual(_find_agy(), binary)

    @patch("tribody.agy_usage._find_agy", return_value=Path("fake agy.exe"))
    @patch("tribody.agy_usage.subprocess.run")
    def test_fixed_argv_filtered_environment_and_failures(self, run, _find):
        payload = usage({"name": "Gemini", "buckets": [{"window": "5h", "remaining_fraction": 0.25}]})
        run.return_value = subprocess.CompletedProcess([], 0, json.dumps(payload).encode())
        with patch.dict(os.environ, {"GEMINI_API_KEY": "private", "ANTIGRAVITY_CONVERSATION_ID": "private"}):
            self.assertEqual(fetch_agy_usage()["quotas"]["gemini"]["remaining_pct"], 25)
        self.assertEqual(run.call_args.args[0], ["fake agy.exe", "usage", "--json"])
        kwargs = run.call_args.kwargs
        self.assertFalse(kwargs["shell"])
        self.assertNotIn("GEMINI_API_KEY", kwargs["env"])
        self.assertNotIn("ANTIGRAVITY_CONVERSATION_ID", kwargs["env"])
        self.assertEqual(kwargs["env"]["AGY_CLI_DISABLE_AUTO_UPDATE"], "true")
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertGreater(kwargs["timeout"], 0)
        run.side_effect = [
            subprocess.CompletedProcess([], 0, b"private"),
            subprocess.CompletedProcess([], 1, b"private"),
            OSError("private"),
            subprocess.TimeoutExpired("private", 15),
        ]
        for status in ("invalid_response", "cli_error", "cli_error", "timeout"):
            self.assertEqual(fetch_agy_usage(), {"status": status, "quotas": {}})
