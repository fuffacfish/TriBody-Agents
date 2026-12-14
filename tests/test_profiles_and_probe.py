"""Exercise onboarding without real accounts, workspace files or provider calls."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tribody.config import DEFAULT_CONFIG, EXECUTOR_PROFILES, repo_root
from tribody.probe import probe_environment, recommend_executor_profile
from tribody.routing import evaluate_routing


class ProfileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.data = self.home / "workspace"
        self.config = self.data / "config.json"

    def cli(self, *args, code=0):
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                   TRIBODY_HOME=str(self.data), TRIBODY_AGY_BIN=str(self.home / "absent"))
        result = subprocess.run(
            [sys.executable, "-m", "tribody", *args, "--json"], env=env, cwd=repo_root(),
            capture_output=True, encoding="utf-8", timeout=15,
        )
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertNotIn(self.home.name, result.stdout)
        return json.loads(result.stdout)

    def test_probe_allowlist(self):
        folder = self.home / ".codex"
        folder.mkdir()
        auth = folder / "auth.json"
        auth.touch()
        config = folder / "config.toml"
        config.write_text('model = "gpt-6.3" # default\n[other]\nmodel = "nested"', encoding="utf-8")
        usage = {"status": "partial", "quotas": {"gemini": {"remaining_pct": 0.0}}, "extra": "private"}
        original = Path.open
        with patch("tribody.probe.fetch_agy_usage", return_value=usage), \
             patch("tribody.probe.shutil.which", return_value="private"), \
             patch.object(Path, "home", return_value=self.home), \
             patch.object(Path, "open", autospec=True, side_effect=original) as opened:
            result = probe_environment()
            self.assertEqual([call.args[0] for call in opened.call_args_list], [config])
        self.assertEqual(result, {
            "gemini": {"cli_found": True, "signed_in": True, "remaining_pct": 0.0},
            "codex": {"cli_found": True, "signed_in_hint": True, "configured_model": "gpt-6.3"},
            "detected_tier_guess": {"ask_user_plus_or_pro": True},
        })

    def test_probe_read_only(self):
        folder = self.home / ".codex"
        folder.mkdir()
        for body in ('[profile]\nmodel = "nested"', 'model = "private/path"', 'note = """\nmodel = "nested"\n"""'):
            (folder / "config.toml").write_text(body, encoding="utf-8")
            result = self.cli("probe")
            self.assertIsNone(result["codex"]["configured_model"])
            self.assertEqual(result["gemini"], {"cli_found": False, "signed_in": False, "remaining_pct": None})
        self.assertFalse(self.data.exists())

    def test_recommendations(self):
        pro = recommend_executor_profile("pro", "plus", "sol")
        self.assertTrue(pro["auto_selected"])
        self.assertFalse(pro["needs_choice"])
        self.assertEqual(pro["executor_profile"], "astra63")
        unknown = recommend_executor_profile("unknown")
        self.assertTrue(unknown["needs_choice"])
        self.assertEqual(unknown["executor_profile"], "astra63")
        self.assertIn("sol", unknown["choices"])
        for profile in EXECUTOR_PROFILES:
            choice = recommend_executor_profile("plus", preferred=profile)
            self.assertFalse(choice["needs_choice"])
            self.assertEqual(choice["executor_profile"], profile)

    def test_plus_requires_choice_before_write(self):
        result = self.cli("configure", "--codex-tier", "plus", code=2)
        self.assertTrue(result["needs_choice"])
        self.assertEqual(result["choices"], ["sol", "astra63"])
        self.assertFalse(self.data.exists())

    def test_configure_merge_and_switch(self):
        self.data.mkdir()
        self.config.write_text('{"routing":{"must_consult_projects":["example"]}}', encoding="utf-8")
        result = self.cli("configure", "--codex-tier", "plus", "--gemini-tier", "pro",
                          "--executor-profile", "sol", "--enable-antigravity")
        self.assertEqual(len(result["tips"]), 3)
        cfg = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(cfg["routing"]["executor_profile"], "sol")
        self.assertEqual(cfg["roles"]["executor"]["model"], "GPT-6.2 Sol")
        self.assertEqual(cfg["workflow_profile"]["subscriptions"], {"codex": "plus", "gemini": "pro"})
        self.assertTrue(cfg["workflow_profile"]["interview_completed"])
        self.assertTrue(cfg["collectors"]["antigravity"]["enabled"])
        self.assertEqual(self.cli("status")["executor_profile"], "sol")
        self.cli("configure", "--codex-tier", "pro", "--executor-profile", "sol")
        cfg = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(cfg["routing"]["must_consult_projects"], ["example"])
        self.assertEqual(cfg["routing"]["executor_profile"], "astra63")
        self.assertEqual(cfg["roles"], DEFAULT_CONFIG["roles"])
        self.assertTrue(cfg["collectors"]["antigravity"]["enabled"])

    def test_corrupt_config_preserved(self):
        self.data.mkdir()
        self.config.write_bytes(b"{")
        self.assertFalse(self.cli("configure", "--codex-tier", "pro", code=1)["ok"])
        self.assertEqual(self.config.read_bytes(), b"{")

    def test_defaults_and_routing(self):
        example = repo_root() / "templates" / "config.example.json"
        self.assertEqual(json.loads(example.read_text(encoding="utf-8")), DEFAULT_CONFIG)
        baseline = evaluate_routing({}, [], {})
        for value in ("sol", "astra63", "invalid", None, []):
            result = evaluate_routing({}, [], {"routing": {"executor_profile": value}})
            expected = "sol" if value == "sol" else "astra63"
            self.assertEqual(result["executor_profile"], expected)
            for lang in ("en", "zh"):
                key = "summary_" + lang
                self.assertEqual(result[key], baseline[key])
                self.assertEqual(result["profile_" + key], EXECUTOR_PROFILES[expected][key])
