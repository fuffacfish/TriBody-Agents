"""Regression coverage for work lanes, quick-fix checks, and the release hook."""

from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from scripts.pre_push_check import CHECKS, install_hook, run_checks
from scripts.verify_setup import check_rules_sync, check_toolchain
from tribody.__main__ import main
from tribody.config import repo_root, update_config
from tribody.lane import (
    LEDGER, _numstat, _quick_result, _status_paths, find_git, quick_ratio_stats, run_quick_check,
)
from tribody.server import TriBodyApp, TriBodyHTTPServer, make_handler
from tribody.store import TriBodyStore


def cli(*args):
    output = io.StringIO()
    with redirect_stdout(output):
        status = main(list(args))
    return status, json.loads(output.getvalue())


def audit_sample():
    return "quick.sample" + "@" + "gmail" + ".com"


class LaneTests(unittest.TestCase):
    def setUp(self):
        storage = tempfile.TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.home = Path(storage.name)

    def test_rules_sync_ignores_frontmatter_and_line_endings(self):
        (self.home / "AGENTS.md").write_bytes(b"# Hub\nRead the runbook.\n")
        desktop = self.home / ".agents/rules/desktop.md"
        desktop.parent.mkdir(parents=True)
        desktop.write_bytes(b"---\r\ntrigger: always_on\r\n---\r\n# Hub\r\nRead the runbook.\r\n")
        check_rules_sync(self.home)

        desktop.write_bytes(b"---\r\ntrigger: always_on\r\n---\r\n# Hub\r\nDifferent rule.\r\n")
        with self.assertRaisesRegex(ValueError, r"Sync.*AGENTS\.md.*desktop\.md"):
            check_rules_sync(self.home)

    def test_toolchain_reports_available_and_missing_tools_as_booleans(self):
        with patch("scripts.verify_setup.find_git", return_value="git") as git, \
             patch("scripts.verify_setup.shutil.which", return_value=None) as which:
            toolchain = check_toolchain()
        git.assert_called_once_with()
        which.assert_called_once_with("node")
        self.assertEqual(set(toolchain), {"git", "node"})
        self.assertIs(toolchain["git"], True)
        self.assertIs(toolchain["node"], False)

    def test_machine_output_at_both_limits(self):
        status = _status_paths("MM a.py\x00 M folder/b with space.py\x00")
        result = _quick_result(status, [
            ("14\t1\ta.py\x00", "+small change\n"),
            ("14\t1\tfolder/b with space.py\x00", ""),
        ])
        self.assertTrue(result["ok"])
        self.assertTrue(result["allowed"])
        self.assertEqual(result["violations"], [])
        self.assertEqual(result["stats"], {
            "files": ["a.py", "folder/b with space.py"], "file_count": 2,
            "added_lines": 28, "deleted_lines": 2, "total_lines": 30, "new_files": [],
            "dependency_files": [], "protected_files": [], "privacy_findings": [],
        })
        self.assertEqual(_numstat("1\t0\tfile\twith tab.txt\x00")[0], {"file\twith tab.txt"})

    def test_each_hard_limit(self):
        cases = [
            ("count", " M a\x00 M b\x00 M c\x00", "", "", "file count"),
            ("lines", " M a\x00", "30\t1\ta\x00", "", "line count"),
            ("untracked", "?? a\x00", "", "", "New files"),
            ("staged addition", "AM a\x00", "1\t0\ta\x00", "", "New files"),
            ("dependency", " M nested/requirements-dev.txt\x00", "", "", "Dependency"),
            ("protected", " M lib/Authentication.py\x00", "", "", "Protected"),
            ("privacy", " M a\x00", "", "+" + audit_sample(), "privacy"),
        ]
        for name, raw_status, numbers, diff, violation in cases:
            with self.subTest(name=name):
                result = _quick_result(_status_paths(raw_status), [(numbers, diff)])
                self.assertTrue(result["ok"])
                self.assertFalse(result["allowed"])
                self.assertEqual(result["recommendation"], "task")
                self.assertEqual(len(result["violations"]), 1)
                self.assertIn(violation, result["violations"][0])
                self.assertNotIn(audit_sample(), json.dumps(result))

    def test_protected_paths_and_binary_fail_closed(self):
        protected = [
            "AGENTS.md", ".agents/rules/desktop.md", "config.json", "tribody/config.py",
            "tribody/server.py", "auth.py", "some/privacy/readme.md", "data/local.json", "scripts/check.py",
        ]
        result = _quick_result(dict.fromkeys(protected, " M"), [("-\t-\ta.bin\x00", "")])
        self.assertEqual(result["stats"]["protected_files"], sorted(protected))
        self.assertIn("Binary", result["violations"][-1])
        named = _quick_result({audit_sample(): " M"}, [])
        self.assertFalse(named["allowed"])
        self.assertNotIn(audit_sample(), json.dumps(named))

    def test_git_lookup_order_and_windows_fallback(self):
        fallback = self.home / "Git" / "cmd" / "git.exe"
        fallback.parent.mkdir(parents=True)
        fallback.touch()
        windows = SimpleNamespace(name="nt", environ={"ProgramFiles": str(self.home)})
        with patch("tribody.lane.os", windows), patch("tribody.lane.shutil.which") as which:
            which.return_value = "explicit-git"
            self.assertEqual(find_git("custom-git"), "explicit-git")
            which.assert_called_once_with("custom-git")
            which.return_value = "path-git"
            self.assertEqual(find_git(), "path-git")
            which.return_value = None
            self.assertEqual(find_git(), str(fallback))
            self.assertIsNone(find_git("missing-override"))

    def test_cli_records_only_passing_checks(self):
        args = ("--data-dir", str(self.home), "quick-check", "--workspace", str(self.home),
                "--record", "--tests", "python -m unittest tests_module", "UI smoke", "--note", "Small fix")
        passed = _quick_result({"sample.py": " M"}, [("2\t1\tsample.py\x00", "")])
        rejected = _quick_result({"new.py": "??"}, [])
        with patch("tribody.__main__.run_quick_check", side_effect=[rejected, passed]):
            self.assertEqual(cli(*args)[0], 1)
            self.assertFalse((self.home / LEDGER).exists())
            self.assertEqual(cli(*args)[0], 0)
        entries = (self.home / LEDGER).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(entries), 1)
        self.assertEqual(json.loads(entries[0]), {
            "at": json.loads(entries[0])["at"],
            "workspace": str(self.home.resolve()), "files": ["sample.py"], "added_lines": 2,
            "deleted_lines": 1, "total_lines": 3, "tests": ["python -m unittest tests_module", "UI smoke"],
            "note": "Small fix",
        })

    def test_ratio_uses_the_entire_window_and_only_dispatch_events(self):
        store = TriBodyStore(self.home)
        self.assertEqual(quick_ratio_stats(store)["total"], 0)
        now = datetime.now(timezone.utc)
        recent = {"at": (now - timedelta(days=6)).isoformat()}
        old = {"at": (now - timedelta(days=8)).isoformat()}
        future = {"at": (now + timedelta(days=1)).isoformat()}
        live_dispatch = dict(recent, kind="dispatch")
        dispatches = [dict(old, kind="dispatch"), dict(future, kind="dispatch"),
                      dict(recent, kind="consult"), dict(recent, kind="receipt"), *[live_dispatch] * 26]

        def write_rows(path, rows):
            path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

        write_rows(store.dispatches_path, dispatches)
        write_rows(self.home / LEDGER, [old, future, {"at": "invalid"}, *[recent] * 39])
        self.assertEqual(quick_ratio_stats(store), {
            "window_days": 7, "quick_count": 39, "task_count": 26, "total": 65,
            "quick_ratio_pct": 60.0, "warning": False,
        })
        write_rows(store.dispatches_path, dispatches[:-1])
        self.assertTrue(quick_ratio_stats(store)["warning"])

    def test_lane_cli_and_status(self):
        args = ("--data-dir", str(self.home))
        self.assertEqual(cli(*args, "lane"), (0, {"ok": True, "lane": "auto"}))
        self.assertEqual(cli(*args, "lane", "set", "release"), (0, {"ok": True, "lane": "release"}))
        self.assertEqual(cli(*args, "lane", "show")[1]["lane"], "release")
        code, status = cli(*args, "status", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(status["lane"], "release")
        self.assertEqual(status["executor_mode"], "Codex")
        self.assertEqual(status["lane_stats"]["total"], 0)
        self.assertEqual(status["lane_policy"]["lanes"], ["auto", "quick", "task", "release"])
        self.assertEqual(set(status["lane_policy"]["verification_tiers"]), {"C0", "C1", "C2"})
        for key, names in (("instruction_zh", ("快修检查", "定向检查", "封版检查")),
                           ("instruction_en", ("quick-fix checks", "targeted checks", "release checks"))):
            instruction = status["lane_policy"][key]
            self.assertNotRegex(instruction, r"[LC][012]")
            for name in names:
                self.assertIn(name, instruction)
        self.assertIn("quick-check", status["dispatch_policy"]["hub_instruction"])

    def test_pre_push_install_and_preserve_existing_hook(self):
        command = [sys.executable, str(repo_root() / "scripts/pre_push_check.py"),
                   "--install", "--workspace", str(self.home)]
        self.assertNotEqual(subprocess.run(command, capture_output=True).returncode, 0)
        (self.home / ".git").mkdir()
        result = subprocess.run(command, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        hook = self.home / ".git" / "hooks" / "pre-push"
        contents = hook.read_bytes()
        self.assertTrue(contents.startswith(b"#!/bin/sh\n"))
        self.assertIn(b"pre_push_check.py", contents)
        if os.name != "nt":
            self.assertTrue(os.access(hook, os.X_OK))
        self.assertEqual(install_hook(self.home), hook)
        hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.assertNotEqual(subprocess.run(command, capture_output=True).returncode, 0)
        self.assertEqual(hook.read_text(encoding="utf-8"), "#!/bin/sh\nexit 0\n")

    def test_pre_push_checks_run_in_order_and_stop_on_failure(self):
        with redirect_stdout(io.StringIO()), patch("scripts.pre_push_check.subprocess.run") as run:
            run.return_value.returncode = 0
            self.assertEqual(run_checks(self.home), 0)
            self.assertEqual([tuple(call.args[0][1:]) for call in run.call_args_list], list(CHECKS))
            self.assertTrue(all(call.kwargs["cwd"] == self.home for call in run.call_args_list))
            run.reset_mock()
            run.side_effect = [SimpleNamespace(returncode=0), SimpleNamespace(returncode=7)]
            self.assertEqual(run_checks(self.home), 7)
            self.assertEqual(run.call_count, 2)

    def test_git_integration_staged_unstaged_and_untracked(self):
        git = find_git()
        if not git:
            self.skipTest("Git not installed or available on PATH")

        def call_git(*args):
            result = subprocess.run([git, "-C", str(self.home), *args], capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)

        call_git("init", "-q")
        source = self.home / "sample.py"
        source.write_text("value = 0\n", encoding="utf-8")
        untracked = run_quick_check(self.home, git)
        self.assertEqual(untracked["stats"]["new_files"], ["sample.py"])
        self.assertFalse(untracked["allowed"])
        call_git("add", "--", "sample.py")
        staged_new = run_quick_check(self.home, git)
        self.assertEqual(staged_new["stats"]["new_files"], ["sample.py"])
        self.assertFalse(staged_new["allowed"])
        call_git("-c", "user.name=Lane Test", "-c", "user.email=lane@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "Fixture")
        source.write_text("value = 1\n", encoding="utf-8")
        call_git("add", "--", "sample.py")
        source.write_text("value = 2\n", encoding="utf-8")
        passed = run_quick_check(self.home)
        self.assertTrue(passed["allowed"], passed["violations"])
        self.assertEqual(passed["stats"]["file_count"], 1)
        self.assertEqual(passed["stats"]["total_lines"], 4)
        source.write_text("# " + audit_sample() + "\n", encoding="utf-8")
        call_git("add", "--", "sample.py")
        source.write_text("value = 0\n", encoding="utf-8")
        rejected = run_quick_check(self.home)
        self.assertFalse(rejected["allowed"])
        self.assertEqual(rejected["stats"]["privacy_findings"], ["private_email"])


class LaneHTTPTests(unittest.TestCase):
    def setUp(self):
        storage = tempfile.TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.home = Path(storage.name)
        update_config(self.home, {
            "hub_switch": {"gemini_model": "Gemini 4 Neon"},
            "collectors": {"codex_quota": {"enabled": False}},
        })
        self.app = TriBodyApp(self.home, read_only_lan=True)
        self.addCleanup(self.app.close)
        self.handler = make_handler(self.app)
        server = TriBodyHTTPServer(("127.0.0.1", 0), self.handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"
        self.opener = build_opener(ProxyHandler({}))
        self.local = {"X-TriBody-Local": "1", "Origin": self.url}

    def request(self, path, payload=None, headers=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = Request(self.url + path, data=data, headers=headers or {})
        try:
            with self.opener.open(request, timeout=5) as response:
                return response.status, json.load(response)
        except HTTPError as response:
            with response:
                return response.code, json.load(response)

    def test_lane_permission_validation_persistence_and_demo(self):
        payload = {"lane": "quick"}
        self.assertEqual(self.request("/api/lane", payload)[0], 403)
        for headers in (dict(self.local, Origin="http://external.invalid"),
                        dict(self.local, Host="external.invalid")):
            self.assertEqual(self.request("/api/lane", payload, headers)[0], 403)
        self.assertEqual(self.request("/api/lane", {"lane": "urgent"}, self.local)[0], 400)
        with patch.object(self.handler, "_is_loopback", return_value=False):
            self.assertEqual(self.request("/api/lane", payload, self.local)[0], 403)
            lan_state = self.request("/api/state")[1]
            self.assertFalse(lan_state["can_switch_lane"])
            self.assertTrue(lan_state["read_only_client"])
        self.assertEqual(self.request("/api/lane", payload, self.local), (200, {"ok": True, **payload}))
        self.assertEqual(json.loads((self.home / "config.json").read_text(encoding="utf-8"))["lane"], "quick")
        (self.home / LEDGER).write_text(json.dumps({"at": datetime.now(timezone.utc).isoformat()}) + "\n",
                                        encoding="utf-8")
        state = self.request("/api/state")[1]
        self.assertEqual(state["lane"], "quick")
        self.assertTrue(state["lane_stats"]["warning"])
        self.assertEqual(state["can_switch_lane"], state["can_switch_hub"])
        self.assertEqual(self.request("/api/config", {"lane": "release"})[1]["config"]["lane"], "quick")
        demo = self.request("/api/state?demo=1")[1]
        self.assertFalse(demo["can_switch_lane"])
        self.assertEqual(demo["lane_stats"]["total"], 0)
        self.app.configure(demo=True)
        self.assertEqual(self.request("/api/lane", {"lane": "release"}, self.local)[0], 403)


if __name__ == "__main__":
    unittest.main()
