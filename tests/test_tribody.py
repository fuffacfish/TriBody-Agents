"""Unit tests for TriBody routing, gate ledger, inbox collector, orbit projection, verification, and server API."""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
import subprocess
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock, patch
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from tribody.collectors import InboxCollector, collect_local_sessions_metadata
from tribody.config import load_config
from tribody.demo import build_demo_snapshot, build_demo_tokens
from tribody.executor import dispatch_to_executor, extract_tokens_used
from tribody.lane import LEDGER
from tribody.orbit import project_orbit
from tribody.routing import evaluate_routing, reserve_advisor_gate
from tribody.server import TriBodyApp, make_handler
from tribody.store import TriBodyStore, _append_jsonl, utc_now
from tribody.verify import create_receipt, verify_receipt


class TriBodyCoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self._tmp.name)
        self.data_dir = self.workspace / "state"
        self.store = TriBodyStore(self.data_dir)
        self.config = load_config(self.data_dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_dynamic_routing_tiers(self) -> None:
        now = dt.datetime.now(dt.timezone.utc)
        iso = now.isoformat().replace("+00:00", "Z")

        q = {
            "hub": {"remaining_pct": 80.0, "synced_at": iso},
            "executor": {"remaining_pct": 70.0, "synced_at": iso},
            "advisor": {"remaining_pct": 60.0, "synced_at": iso},
        }
        r = evaluate_routing(q, [], self.config, now=now)
        self.assertEqual(r["tier"], "standard_3track")
        self.assertIsNone(r["gate_budget"]["limit"])

        q["executor"]["remaining_pct"] = 12.0
        r2 = evaluate_routing(q, [], self.config, now=now)
        self.assertEqual(r2["tier"], "executor_recovery")

        q["executor"]["remaining_pct"] = 65.0
        q["hub"]["remaining_pct"] = 18.0
        r3 = evaluate_routing(q, [], self.config, now=now)
        self.assertEqual(r3["tier"], "advisor_thin_hub")

        q["advisor"]["remaining_pct"] = 22.0
        r4 = evaluate_routing(q, [], self.config, now=now)
        self.assertEqual(r4["tier"], r3["tier"])
        self.assertEqual(r4["summary_en"], r3["summary_en"])
        self.assertEqual(r4["summary_zh"], r3["summary_zh"])

    def test_advisor_gate_unlimited_at_all_quota_levels(self) -> None:
        recorded = []
        for count, pct in enumerate((85, 85, 85, 10, None), start=1):
            with self.subTest(count=count, pct=pct):
                self.store.set_quota("advisor", remaining_pct=pct)
                result = reserve_advisor_gate(self.store, f"ev-{count}", "visual_or_tone")
                self.assertTrue(result["allowed"])
                self.assertEqual(result["code"], "reserved")
                recorded.append(result["record"])
                self.assertEqual(result["budget"], {
                    "mode": "unlimited", "limit": None, "remaining": None,
                    "used": count, "window_hours": 5.0, "recent": recorded[::-1],
                })
        self.assertEqual(self.store.get_gates(), recorded)

    def test_advisor_gate_validates_input_and_deduplicates_full_ledger(self) -> None:
        for count in range(201):
            self.store.append_gate({"event_id": f"ev-{count}"})
        for event_id, gate, code in (
            ("new", "invalid", "invalid_gate"),
            ("   ", "visual_or_tone", "missing_event_id"),
            (" ev-0 ", "major_plan_fork", "duplicate_event_id"),
        ):
            with self.subTest(code=code):
                result = reserve_advisor_gate(self.store, event_id, gate, override=True)
                self.assertFalse(result["allowed"])
                self.assertEqual(result["code"], code)
        self.assertEqual(len(self.store.get_gates(limit=None)), 201)

    def test_orbit_projection_includes_satellites_links_and_resets(self) -> None:
        snap = build_demo_snapshot(self.config)
        orbit = project_orbit(snap)
        self.assertTrue(orbit["is_demo"])
        self.assertEqual(len(orbit["nodes"]), 3)
        by_id = {n["id"]: n for n in orbit["nodes"]}
        self.assertGreaterEqual(by_id["executor"]["concurrent"], 2)
        self.assertIsNotNone(by_id["hub"]["resets_at"])
        self.assertTrue(any(l["source"] == "hub" and l["target"] == "executor" and l["active"] for l in orbit["links"]))

        tokens = build_demo_tokens(14)
        self.assertEqual(len(tokens["series"]), 14)
        self.assertAlmostEqual(sum(tokens["shares"].values()), 1.0, places=5)

    def test_zero_permission_inbox_collector(self) -> None:
        inbox = InboxCollector(self.store)
        event_file = self.data_dir / "inbox" / "01-batch.json"
        event_file.write_text(json.dumps([
            {"type": "quota", "role": "executor", "remaining_pct": 55.5, "burn_rate_pct_per_h": 6.1},
            {"type": "session", "session_id": "S-INBOX", "role": "executor", "label": "Inbox worker", "status": "running"},
            {"type": "dispatch", "source": "hub", "target": "executor", "summary": "Inbox dispatch", "status": "active"},
            {"type": "task", "title": "Inbox tracked task", "owner": "executor", "stage": "execute", "progress": 72},
        ]), encoding="utf-8")

        applied = inbox.poll(min_interval_sec=0)
        self.assertEqual(applied, 4)
        self.assertFalse(event_file.exists())
        saved_quotas = json.loads(self.store.quotas_path.read_text(encoding="utf-8"))
        self.assertEqual(saved_quotas["executor"]["remaining_pct"], 55.5)
        self.assertEqual(len(self.store.get_tasks()), 1)
        self.assertEqual(self.store.get_tasks()[0]["progress"], 72)

    def test_deterministic_receipt_verification(self) -> None:
        ws = self.data_dir / "sample_repo"
        ws.mkdir()
        (ws / "test_ok.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n def test_a(self): self.assertEqual(2+2, 4)\n",
            encoding="utf-8",
        )
        receipt_path = self.data_dir / "receipt.json"
        create_receipt(
            workspace=ws,
            task_id="T-VERIFY",
            commands=["python3 -m unittest discover -s ."],
            output_path=receipt_path,
        )
        verdict = verify_receipt(receipt_path)
        self.assertEqual(verdict["verdict"], "PASS")
        self.assertTrue(verdict["hash_matches_before"])
        self.assertTrue(verdict["clean_tree_after"])

        (ws / "test_ok.py").write_text("# modified\n", encoding="utf-8")
        verdict2 = verify_receipt(receipt_path)
        self.assertEqual(verdict2["verdict"], "FAIL")
        self.assertFalse(verdict2["hash_matches_before"])

    def test_windows_powershell_scripts_array_safety(self) -> None:
        root = Path(__file__).resolve().parent.parent
        for name in ("setup.ps1", "start.ps1"):
            txt = (root / "scripts" / name).read_text(encoding="utf-8")
            self.assertIn('$env:PYTHONUTF8 = "1"', txt)
            self.assertIn("$PyCmd = @(Resolve-Python)", txt)
            self.assertIn("$PyCmd.Count", txt)

    def test_windows_cmd_entry_points(self) -> None:
        root = Path(__file__).resolve().parent.parent
        for name in ("setup.cmd", "start.cmd", "start-demo.cmd"):
            text = (root / "scripts" / name).read_text(encoding="utf-8")
            self.assertIn("chcp 65001", text)
            self.assertIn('set "PYTHONUTF8=1"', text)
            self.assertIn('"%~dp0', text)
            self.assertIn("TRIBODY_NO_PAUSE", text)
            self.assertIn("exit /b %TRIBODY_EXIT%", text)
        self.assertIn('-Demo -Open', (root / "scripts/start-demo.cmd").read_text())
        self.assertIn('if "%~1"==""', (root / "scripts/start.cmd").read_text())

    def test_python_resolver_rejects_empty_stubs(self) -> None:
        import shutil
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if not shell:
            self.skipTest("PowerShell required; exercised on desktop CI")
        root = Path(__file__).resolve().parent.parent
        for name in ("setup.ps1", "start.ps1"):
            text = (root / "scripts" / name).read_text()
            resolver = text[text.index("function Resolve-Python"):text.index("\n\n$PyCmd")]
            # Mock command discovery and executables, but execute the real resolver.
            harness = r"""
$ErrorActionPreference = "Stop"
function Invoke-Good { $global:LASTEXITCODE = 0; "tribody-python-ok" }
function Invoke-Empty { $global:LASTEXITCODE = 0 }
function Invoke-Old { $global:LASTEXITCODE = 0; "too-old" }
function Get-Command {
    param($Name, $ErrorAction)
    if ($script:Available.ContainsKey($Name)) {
        [pscustomobject]@{Source = $script:Available[$Name]}
    }
}
$env:TRIBODY_PYTHON = "preferred"
$script:Available = @{preferred="Invoke-Good"; py="Invoke-Good"}
$result = @(Resolve-Python)
if ($result.Count -ne 1 -or $result[0] -ne "Invoke-Good") { throw "Override not preferred or nested array" }
$script:Available.preferred = "Invoke-Empty"
$result = @(Resolve-Python)
if ($result.Count -ne 2 -or $result[1] -ne "-3") { throw "Empty stub accepted or py prefix lost" }
$script:Available.py = "Invoke-Old"
$script:Available.python = "C:\WindowsApps\python.exe"
$script:Available.python3 = "Invoke-Good"
$result = @(Resolve-Python)
if ($result.Count -ne 1 -or $result[0] -ne "Invoke-Good") { throw "Fallback failed" }
$script:Available.python = "Invoke-Good"
$script:Available.python3 = "Invoke-Empty"
$result = @(Resolve-Python)
if ($result.Count -ne 1 -or $result[0] -ne "Invoke-Good") { throw "python fallback failed" }
$script:Available.python = "Invoke-Empty"
$failed = $false
try { Resolve-Python } catch { $failed = $true }
if (-not $failed) { throw "Empty stubs must fail" }
"""
            proc = subprocess.run([shell, "-NoProfile", "-Command", resolver + "\n" + harness],
                                  capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, name + proc.stdout + proc.stderr)

    def test_privacy_audit_windows_paths_in_batch_files(self) -> None:
        import importlib.util
        root = Path(__file__).resolve().parent.parent
        spec = importlib.util.spec_from_file_location("privacy_audit", root / "scripts/privacy_audit.py")
        audit = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(audit)
        pattern = dict(audit.FORBIDDEN_PATTERNS)["personal_windows_home_path"]
        prefix = "C:" + chr(92) + "Users" + chr(92)
        for user in ("<user>", "YourName", "runneradmin", "Default", "Public"):
            self.assertIsNone(pattern.search(prefix + user + chr(92)))
        for user in ("Jane Doe", "someone", "Public-person"):
            self.assertIsNotNone(pattern.search(prefix + user + chr(92)))
        self.assertTrue({".cmd", ".bat"} <= audit.TEXT_SUFFIXES)
        with tempfile.TemporaryDirectory() as tmp:
            for suffix in (".cmd", ".bat"):
                Path(tmp, "leak" + suffix).write_text(prefix + "someone" + chr(92), encoding="utf-8")
            with patch.object(audit, "ROOT", Path(tmp)), patch("builtins.print"):
                self.assertEqual(audit.main(), 1)

    def test_critical_priority_override_does_not_affect_normal_tasks(self) -> None:
        now = dt.datetime.now(dt.timezone.utc)
        iso = now.isoformat().replace("+00:00", "Z")
        q = {
            "hub": {"remaining_pct": 75.0, "synced_at": iso},
            "executor": {"remaining_pct": 65.0, "synced_at": iso},
            "advisor": {"remaining_pct": 15.0, "synced_at": iso},
        }
        # Normal routing does not request a consultation.
        r_norm = evaluate_routing(q, [], self.config, now=now, priority="normal")
        self.assertFalse(r_norm["must_consult"])
        self.assertFalse(r_norm["override"])
        self.assertIsNone(r_norm["consult_target"])

        # Legacy routing flags the review and still requires user authorization.
        r_crit = evaluate_routing(q, [], self.config, now=now, priority="critical")
        self.assertTrue(r_crit["must_consult"])
        self.assertTrue(r_crit["override"])
        self.assertEqual(r_crit["consult_target"], "advisor")
        self.assertEqual(r_crit["required_gate"], "major_plan_fork")

        self.assertTrue(r_crit["dispatch_policy"]["advisor_requires_user_authorization"])

    @patch.dict(os.environ, {"TRIBODY_EXECUTOR_CHILD": "0"})
    @patch("tribody.executor.pools")
    def test_executor_dry_run_real_fake_codex_and_missing_binary(self, pools) -> None:
        pools.return_value = {"Codex": {"remaining_pct": 80, "synced_at": utc_now()}}
        import os
        import stat
        ws = self.workspace / "ws"
        ws.mkdir()
        (ws / "test_demo.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n def test_ok(self): self.assertTrue(True)\n",
            encoding="utf-8",
        )

        # Dry-run by default: does not execute
        with patch("tribody.executor.shutil.which", return_value="codex"):
            dry = dispatch_to_executor(self.store, "codex", "Say hi", workspace=ws, execute=False)
        self.assertTrue(dry["ok"])
        self.assertTrue(dry["dry_run"])

        # Missing binary returns ok=False with actionable hint
        old_path = os.environ.get("PATH", "")
        try:
            os.environ["PATH"] = str(self.data_dir / "empty_bin")
            miss = dispatch_to_executor(self.store, "codex", "Say hi", workspace=ws, execute=True, wait=True)
            self.assertFalse(miss["ok"])
            self.assertEqual(miss["state"], "binary_not_found")

            # Fake codex executable on PATH -> full state chain + SHA-256 verification PASS
            fake_bin = self.data_dir / "fake_bin"
            fake_bin.mkdir()
            fake_codex = fake_bin / ("codex.cmd" if os.name == "nt" else "codex")
            fake_codex.write_text("@echo off\necho tokens used\necho 133,202\nexit /b 0\n" if os.name == "nt"
                                  else "#!/bin/sh\nprintf 'tokens used\\n133,202\\n'\nexit 0\n", encoding="utf-8")
            fake_codex.chmod(fake_codex.stat().st_mode | stat.S_IEXEC)
            os.environ["PATH"] = f"{fake_bin}{os.pathsep}{old_path}"

            res = dispatch_to_executor(
                self.store,
                "codex",
                "Run smoke task",
                workspace=ws,
                execute=True,
                wait=True,
                verify_commands=["python -m unittest discover -s ."],
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["states"], ["queued", "running", "done_unverified", "verified"])
            self.assertEqual(res["verification"]["verdict"], "PASS")
            self.assertEqual(self.store.get_tasks()[0]["status"], "review")
            self.assertIsNone(self.store.get_tasks()[0]["receipt_verified"])
            self.assertTrue((self.data_dir / res["log_file"]).exists())
            self.assertEqual(self.store.get_tokens()["totals"]["executor"], 133202)
            counted = self.store.add_tokens(dt.date.today().isoformat(), "executor", 133202, event_key=res["run_id"])
            self.assertFalse(counted["recorded"])
            dispatches = self.store.get_dispatches(limit=5)
            self.assertTrue(any(d["kind"] == "dispatch" for d in dispatches))
            self.assertTrue(any(d["kind"] == "receipt" and d["status"] == "verified" for d in dispatches))
        finally:
            os.environ["PATH"] = old_path

    def test_extract_tokens_used(self) -> None:
        for text, expected in (
            ("tokens used\n133,202", 133202),
            ("tokens used\r\n 133,202\r\n", 133202),
            ('{"usage": {"total_tokens": 4200}}', 4200),
            ('{"total_tokens": 0}', None),
            ('{"total_tokens": -10}', None),
            ("tokens used\n133,202\nadditional response", None),
            ("no measured usage", None),
        ):
            with self.subTest(text=text):
                self.assertEqual(extract_tokens_used(text), expected)

    def test_extract_tokens_used_sums_multistep_dsh(self) -> None:
        text = (
            '{"type":"step","usage":{"totalTokens":1200}}\n'
            '{"type":"step","usage":{"totalTokens":800}}\n'
            '{"type":"step","usage":{"totalTokens":0}}\n'
        )
        self.assertEqual(extract_tokens_used(text), 2000)
        self.assertEqual(extract_tokens_used('{"totalTokens":42}'), 42)
        self.assertEqual(extract_tokens_used('tokens used\n900\n--- STDERR ---\n{"totalTokens":50}'), 900)

    def test_extract_tokens_used_dsh_excludes_cache_read_and_counts_cache_write(self) -> None:
        single = (
            '{"type":"step","usage":{"inputTokens":1000,"outputTokens":200,'
            '"cacheReadTokens":5000,"cacheWriteTokens":30,"totalTokens":6230}}\n'
        )
        # Codex baseline: input + output + cache write, excluding cache read.
        self.assertEqual(extract_tokens_used(single), 1230)
        self.assertNotEqual(extract_tokens_used(single), 6230)
        # Nested fields and repeated plain text must not be counted twice.
        duplicated = (
            '{"type":"step","usage":{"inputTokens":1000,"outputTokens":200,'
            '"cacheReadTokens":5000,"cacheWriteTokens":30,"totalTokens":6230,'
            '"details":{"inputTokens":1000,"outputTokens":200,"totalTokens":6230}},'
            '"echo":"usage {\\"inputTokens\\":1000,\\"totalTokens\\":6230}"}\n'
        )
        self.assertEqual(extract_tokens_used(duplicated), 1230)
        multi = (
            '{"type":"step","usage":{"inputTokens":100,"outputTokens":20,'
            '"cacheReadTokens":1000,"cacheWriteTokens":5,"totalTokens":1125}}\n'
            '{"type":"step","usage":{"inputTokens":200,"outputTokens":30,'
            '"cacheReadTokens":3000,"cacheWriteTokens":7,"totalTokens":3237}}\n'
        )
        self.assertEqual(extract_tokens_used(multi), 362)

    def test_extract_tokens_used_total_tokens_fallback_without_breakdown(self) -> None:
        text = (
            '{"type":"step","usage":{"totalTokens":900}}\n'
            '{"type":"step","usage":{"totalTokens":100}}\n'
        )
        self.assertEqual(extract_tokens_used(text), 1000)
        mixed = (
            '{"type":"step","usage":{"inputTokens":10,"outputTokens":5,'
            '"cacheReadTokens":50,"cacheWriteTokens":2,"totalTokens":67}}\n'
            '{"type":"step","usage":{"totalTokens":80}}\n'
        )
        self.assertEqual(extract_tokens_used(mixed), 97)

    def test_extract_tokens_used_generic_json_semantics(self) -> None:
        self.assertEqual(
            extract_tokens_used('{"usage":{"input_tokens":5,"output_tokens":7}}'), 12
        )
        self.assertEqual(
            extract_tokens_used(
                '{"usage":{"input_tokens":100,"cached_input_tokens":60,"output_tokens":20}}'
            ),
            60,
        )
        self.assertEqual(
            extract_tokens_used(
                '{"usage":{"input_tokens":100,"cached_tokens":60,"output_tokens":20}}'
            ),
            60,
        )
        self.assertEqual(
            extract_tokens_used('{"usage":{"total_tokens":100,"cached_input_tokens":30}}'),
            70,
        )
        self.assertEqual(extract_tokens_used('{"usage":{"total_tokens":100}}'), 100)

    def test_token_add_preserves_daily_totals_and_idempotency(self) -> None:
        day = dt.date.today().isoformat()
        self.store.record_token_day(day, 20, 30, 40)
        self.assertEqual(self.store.add_tokens(day, "executor", 10, event_key="RUN-1")["row"]["total"], 100)
        self.assertFalse(self.store.add_tokens(day, "advisor", 120, event_key="RUN-1")["recorded"])
        self.store.add_tokens(day, "advisor", 5)
        self.assertEqual(self.store.get_tokens()["totals"], {"hub": 20, "executor": 40, "advisor": 45, "total": 105})
        self.store.record_token_day(day, 20, 40, 45)
        self.assertFalse(self.store.add_tokens(day, "executor", 10, event_key="RUN-1")["recorded"])
        for role, count in (("invalid", 10), ("hub", 0), ("hub", -1)):
            with self.subTest(role=role, count=count), self.assertRaises(ValueError):
                self.store.add_tokens(day, role, count)

    def test_token_backfill_cli_is_idempotent(self) -> None:
        runs = self.data_dir / "runs"
        runs.mkdir()
        log = runs / "RUN-1.log"
        log.write_text("tokens used\n133,202\n", encoding="utf-8")
        (runs / "RUN-2.log").write_text('{"total_tokens": 4200}', encoding="utf-8")
        (runs / "RUN-3.log").write_text("no measured usage", encoding="utf-8")
        (runs / "unrelated.log").write_text("tokens used\n900\n", encoding="utf-8")
        yesterday = dt.datetime.now().replace(hour=12, minute=0) - dt.timedelta(days=1)
        os.utime(log, (yesterday.timestamp(), yesterday.timestamp()))
        command = [sys.executable, "-m", "tribody", "--data-dir", str(self.data_dir), "tokens", "backfill"]
        def backfill() -> dict:
            return json.loads(subprocess.check_output(command, encoding="utf-8"))

        self.assertEqual(backfill(), dict(scanned=3, recorded=2, skipped=1, total_tokens=137402))
        self.assertEqual(backfill(), dict(scanned=3, recorded=0, skipped=3, total_tokens=0))
        self.assertEqual(self.store.get_tokens()["series"][0]["date"], yesterday.date().isoformat())
        self.assertEqual(self.store.get_tokens(1)["totals"]["executor"], 4200)

    def test_build_argv_windows_quotes_and_python_launchers(self) -> None:
        from tribody.verify import _build_argv
        cases = [
            ('py -3 -m unittest', [sys.executable, '-m', 'unittest']),
            ('python3.12.exe "a b.py"', [sys.executable, 'a b.py']),
            ('"C:\\Program Files\\Python\\python.exe" "C:\\my tests\\test.py"',
             [sys.executable, r'C:\my tests\test.py']),
            ('tool.exe "" "hello world"', ['tool.exe', '', 'hello world']),
        ]
        with patch('tribody.verify.os', SimpleNamespace(name='nt')):
            for command, expected in cases:
                with self.subTest(command=command):
                    self.assertEqual(_build_argv(command), expected)

    def test_py_launcher_receipt_is_allowlisted(self) -> None:
        ws = self.data_dir / 'repo'
        ws.mkdir()
        (ws / 'test_ok.py').write_text('import unittest\nclass T(unittest.TestCase):\n def test_ok(self): pass\n', encoding='utf-8')
        receipt = self.data_dir / 'receipt.json'
        create_receipt(ws, 'T-PY', ['py -3 -m unittest discover'], output_path=receipt)
        self.assertEqual(verify_receipt(receipt)['verdict'], 'PASS')

    @patch.dict(os.environ, {"TRIBODY_EXECUTOR_CHILD": "0"})
    def test_powershell_wrapper_and_batch_launchers(self) -> None:
        from tribody.config import save_config
        for suffix in ('.ps1', '.cmd', '.bat'):
            save_config(self.data_dir, {'executors': {'custom': {'command': ['worker' + suffix, '{prompt}']}}})
            for host in ('pwsh', 'powershell') if suffix == '.ps1' else ('unused',):
                def which(name):
                    return None if name == 'pwsh' and host == 'powershell' else name
                with patch('tribody.executor.shutil.which', side_effect=which), patch(
                    'tribody.executor.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout='ok', stderr='')
                ) as run:
                    result = dispatch_to_executor(self.store, 'custom', '中文 prompt with spaces', self.workspace, execute=True)
                self.assertTrue(result['ok'])
                argv = run.call_args.args[0]
                expected = [host, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File'] if suffix == '.ps1' else []
                self.assertEqual(argv, expected + ['worker' + suffix, '中文 prompt with spaces'])
                self.assertFalse(run.call_args.kwargs.get('shell', False))

    @patch.dict(os.environ, {"TRIBODY_EXECUTOR_CHILD": "0"})
    def test_async_dispatch_closes_parent_log_and_windows_flags(self) -> None:
        from tribody.config import save_config
        save_config(self.data_dir, {"executors": {"codex": {"command": ["worker", "{prompt}"]}}})
        for platform in ('nt', 'posix'):
            captured = []
            def spawn(*args, **kwargs):
                self.assertFalse(kwargs['stdout'].closed)
                captured.append(kwargs['stdout'])
                return SimpleNamespace(pid=123)
            with patch('tribody.executor.os', SimpleNamespace(name=platform, environ=os.environ)), patch(
                'tribody.executor.shutil.which', return_value=sys.executable
            ), patch('tribody.executor.subprocess.CREATE_NO_WINDOW', 0x08000000, create=True), patch(
                'tribody.executor.subprocess.Popen', side_effect=spawn
            ) as popen:
                result = dispatch_to_executor(self.store, 'codex', 'async', self.workspace, execute=True, wait=False)
            self.assertEqual(result['state'], 'running')
            self.assertTrue(captured[0].closed)
            self.assertEqual(popen.call_args.kwargs['creationflags'], 0x08000000 if platform == 'nt' else 0)

    @patch.dict(os.environ, {"TRIBODY_EXECUTOR_CHILD": "0"})
    def test_real_async_dispatch(self) -> None:
        from tribody.config import save_config
        save_config(self.data_dir, {'executors': {'python': {
            'command': [sys.executable, '-c', 'print("async completed")']
        }}})
        children = []
        original = subprocess.Popen
        def spawn(*args, **kwargs):
            child = original(*args, **kwargs)
            children.append(child)
            return child
        try:
            with patch('tribody.executor.subprocess.Popen', side_effect=spawn):
                result = dispatch_to_executor(self.store, 'python', 'async smoke', self.workspace, execute=True, wait=False)
            self.assertEqual(result['state'], 'running')
            self.assertEqual(children[0].wait(timeout=10), 0)
            self.assertIn('async completed', (self.data_dir / result['log_file']).read_text(encoding='utf-8'))
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=10)

    def test_cli_wait_selection(self) -> None:
        from tribody.__main__ import main
        for flags, expected in (([], False), (['--wait'], True), (['--verify-cmd', 'py -3 -m unittest'], True)):
            with patch('tribody.__main__._configure_console_utf8'), patch('builtins.print'), patch(
                'tribody.__main__.dispatch_to_executor', return_value={'ok': True}
            ) as dispatch:
                self.assertEqual(main(['--data-dir', str(self.data_dir), 'dispatch', '--exec', 'codex', '--run', '--task-id', 'T-1', '--client', 'Codex', '--expected-version', '1', '--expect-provider', 'Codex', '--plan-id', 'mock', *flags, 'task']), 0)
            self.assertIs(dispatch.call_args.kwargs['wait'], expected)

    def test_console_utf8(self) -> None:
        from tribody.config import _configure_console_utf8
        stdout, stderr = Mock(), Mock()
        with patch('tribody.config.sys.stdout', stdout), patch('tribody.config.sys.stderr', stderr):
            _configure_console_utf8()
        for stream in (stdout, stderr):
            stream.reconfigure.assert_called_once_with(encoding='utf-8', errors='replace')

    def test_inbox_concurrent_poll_and_archive_collisions(self) -> None:
        inbox = InboxCollector(self.store)
        event = inbox.inbox_dir / 'event.json'
        for batch in range(2):
            event.write_text(json.dumps({'type': 'task', 'title': f'batch {batch}'}), encoding='utf-8')
            with patch('tribody.collectors.time.time', return_value=123), ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(lambda _: inbox.poll(), range(20)))
            self.assertEqual(sum(results), 1)
        self.assertEqual(len(self.store.get_tasks()), 2)
        self.assertEqual(len(list(inbox.processed_dir.glob('*.json'))), 2)

    def test_inbox_archive_retries(self) -> None:
        inbox = InboxCollector(self.store)
        event = inbox.inbox_dir / 'event.json'
        event.write_text('{"type": "task", "title": "retry"}', encoding='utf-8')
        original = Path.replace
        attempts = []
        def replace(source, destination):
            if source == event:
                attempts.append(source)
                if len(attempts) < 3:
                    raise PermissionError('sharing violation')
            return original(source, destination)
        with patch.object(Path, 'replace', replace), patch('tribody.config.time.sleep'):
            self.assertEqual(inbox.poll(), 1)
        self.assertEqual(len(attempts), 3)
        self.assertEqual(inbox.poll(), 0)

    def test_atomic_writes_concurrent_retry_and_cleanup(self) -> None:
        from tribody.config import ensure_initialized, save_config
        from tribody.store import _atomic_write_json
        target = self.data_dir / 'atomic.json'
        original = Path.replace
        barrier = threading.Barrier(20)
        counter_lock = threading.Lock()
        active = peak = 0

        def observed_replace(source, destination):
            nonlocal active, peak
            with counter_lock:
                active += 1
                peak = max(peak, active)
            try:
                # Widen the overlap window so this catches missing writer serialization
                # on non-Windows hosts too, without depending on a sharing violation.
                time.sleep(0.002)
                return original(source, destination)
            finally:
                with counter_lock:
                    active -= 1

        def write(i):
            barrier.wait(timeout=10)
            for _ in range(3):
                save_config(self.data_dir, {'project_name': str(i)})
                ensure_initialized(self.data_dir)
                self.assertIn(load_config(self.data_dir)['project_name'], [str(n) for n in range(20)])
                _atomic_write_json(target, {'value': i})

        with patch.object(Path, 'replace', observed_replace), ThreadPoolExecutor(max_workers=20) as pool:
            list(pool.map(write, range(20)))
        self.assertEqual(peak, 1, 'JSON replacements must not overlap within one process')
        self.assertIn(json.loads(target.read_text())['value'], range(20))
        self.assertIn(load_config(self.data_dir)['project_name'], [str(i) for i in range(20)])
        self.assertEqual(list(self.data_dir.glob('*.tmp')), [])

        # Simulate an external process/antivirus holding the destination beyond
        # the previous five-attempt window. Both public save and store writes retry.
        for write_json in (
            lambda: _atomic_write_json(target, {'value': 'retry'}),
            lambda: save_config(self.data_dir, {'project_name': 'retry'}),
        ):
            attempts = []

            def replace(source, destination):
                attempts.append(source)
                if len(attempts) < 10:
                    raise PermissionError('external sharing violation')
                return original(source, destination)

            with patch.object(Path, 'replace', replace), patch('tribody.config.time.sleep') as sleep, patch(
                'tribody.config.random.uniform', return_value=0.005
            ) as jitter:
                write_json()
            self.assertEqual(len(attempts), 10)
            self.assertEqual(sleep.call_count, 9)
            self.assertEqual(jitter.call_count, 9)
            for attempt, call in enumerate(sleep.call_args_list):
                self.assertAlmostEqual(call.args[0], 0.015 * (1.5 ** attempt) + 0.005)
            self.assertIn(f'.{os.getpid()}.', attempts[0].name)
            self.assertEqual(list(self.data_dir.glob('*.tmp')), [])

        for write_json in (
            lambda: _atomic_write_json(target, {'value': 'fail'}),
            lambda: save_config(self.data_dir, {'project_name': 'fail'}),
        ):
            with patch.object(Path, 'replace', side_effect=PermissionError('locked')) as replace_mock, patch(
                'tribody.config.time.sleep'
            ) as sleep:
                with self.assertRaises(PermissionError):
                    write_json()
            self.assertEqual(replace_mock.call_count, 10)
            self.assertEqual(sleep.call_count, 9)
            self.assertEqual(json.loads(target.read_text())['value'], 'retry')
            self.assertEqual(load_config(self.data_dir)['project_name'], 'retry')
            self.assertEqual(list(self.data_dir.glob('*.tmp')), [])

    def test_lan_excludes_link_local_from_both_sources(self) -> None:
        from tribody.server import discover_lan_ips
        with patch('tribody.server.socket.socket') as socket_mock, patch(
            'tribody.server.socket.getaddrinfo', return_value=[
                (None, None, None, None, (ip, 0)) for ip in ('169.254.2.3', '127.0.0.1', '192.168.1.2', '192.168.1.2')
            ]
        ):
            socket_mock.return_value.__enter__.return_value.getsockname.return_value = ('169.254.1.2', 0)
            self.assertEqual(discover_lan_ips(), ['192.168.1.2'])

    def test_lan_hostname_timeout_returns_udp_snapshot(self) -> None:
        from tribody.server import discover_lan_ips
        release = threading.Event()
        started = threading.Event()
        workers = []

        def slow_getaddrinfo(*args):
            workers.append(threading.current_thread())
            started.set()
            release.wait(timeout=2)
            return [(None, None, None, None, ('192.168.1.3', 0))]

        with patch('tribody.server.socket.socket') as socket_mock, patch(
            'tribody.server.socket.gethostname', return_value='offline.local'
        ), patch('tribody.server.socket.getaddrinfo', side_effect=slow_getaddrinfo):
            socket_mock.return_value.__enter__.return_value.getsockname.return_value = ('192.168.1.2', 0)
            try:
                before = time.monotonic()
                ips = discover_lan_ips()
                elapsed = time.monotonic() - before
                self.assertTrue(started.is_set())
                self.assertGreaterEqual(elapsed, 0.5)
                self.assertLess(elapsed, 1.0)
                self.assertEqual(ips, ['192.168.1.2'])
                self.assertTrue(workers[0].daemon)
            finally:
                release.set()
                for worker in workers:
                    worker.join(timeout=1)
            self.assertEqual(ips, ['192.168.1.2'])

    def test_static_path_cannot_escape_to_sibling_with_shared_prefix(self) -> None:
        app = TriBodyApp(self.data_dir)
        app.web_dir = self.data_dir / 'web'
        app.web_dir.mkdir()
        sibling = self.data_dir / 'web-private'
        sibling.mkdir()
        (sibling / 'secret.txt').write_text('private', encoding='utf-8')
        (app.web_dir / 'public.txt').write_text('public', encoding='utf-8')
        handler = object.__new__(make_handler(app))
        handler._send_file = Mock()
        handler._send_json = Mock()
        handler.path = '/../web-private/secret.txt'
        handler.do_GET()
        handler._send_file.assert_not_called()
        self.assertEqual(handler._send_json.call_args.args[1], 404)
        handler.path = '/public.txt'
        handler.do_GET()
        handler._send_file.assert_called_once_with((app.web_dir / 'public.txt').resolve())

    def test_metadata_collector_opt_in_and_zero_home_path_leak(self) -> None:
        sample_dir = self.data_dir / "fake_sessions"
        sample_dir.mkdir()
        (sample_dir / "rollout-a.jsonl").write_text('{"secret_text": "NEVER_READ_THIS"}\n', encoding="utf-8")
        (sample_dir / "rollout-b.jsonl").write_text('{"secret_text": "NEVER_READ_THIS"}\n', encoding="utf-8")

        # Disabled by default -> zero reads, zero satellites
        off = collect_local_sessions_metadata(self.store, sessions_dir=sample_dir)
        self.assertFalse(off["enabled"])
        self.assertFalse(off["scanned"])
        self.assertEqual(off["active_count"], 0)

        # Explicitly enabled -> counts metadata only, leaks zero filesystem paths or file contents
        on = collect_local_sessions_metadata(self.store, enabled_override=True, sessions_dir=sample_dir)
        self.assertTrue(on["enabled"])
        self.assertEqual(on["active_count"], 2)
        dumped = json.dumps(on, ensure_ascii=False)
        self.assertNotIn(str(Path.home()), dumped)
        self.assertNotIn("NEVER_READ_THIS", dumped)
        self.assertNotIn("rollout-a", dumped)

    def test_metadata_collector_timestamp_tolerance(self) -> None:
        sample_dir = self.data_dir / "timestamp_sessions"
        sample_dir.mkdir()
        session_file = sample_dir / "rollout.jsonl"
        session_file.write_text("{}\n", encoding="utf-8")
        mtime = session_file.stat().st_mtime
        active_window = self.config["collectors"]["codex_sessions"]["active_window_seconds"]
        for age, expected in ((-0.5, 1), (-5.0, 1), (-5.5, 0), (-60.0, 0),
                              (active_window, 1), (active_window + 1, 0)):
            with self.subTest(age=age):
                result = collect_local_sessions_metadata(
                    self.store, enabled_override=True, sessions_dir=sample_dir,
                    now_ts=mtime + age,
                )
                self.assertEqual(result["active_count"], expected)
                self.assertEqual(len(result["satellites"]), expected)

    def test_read_only_lan_blocks_non_loopback_post(self) -> None:
        app = TriBodyApp(self.data_dir, demo_mode=False, listen_host="0.0.0.0", listen_port=8765, read_only_lan=True)
        handler_cls = make_handler(app)
        # Simulate non-loopback client check directly
        dummy = object.__new__(handler_cls)
        dummy.client_address = ("192.168.1.50", 54321)
        self.assertFalse(dummy._is_loopback())
        dummy.client_address = ("127.0.0.1", 54321)
        self.assertTrue(dummy._is_loopback())

    def test_recent_runs_limit_and_latest_window(self) -> None:
        now = dt.datetime.now(dt.timezone.utc)
        for index in range(14):
            at = (now - dt.timedelta(minutes=index)).isoformat()
            self.store.record_scheduler(dict(run_id=f"RUN-{index}", phase="after", at=at,
                                             window=300, observed_change_pct=index))
        self.store.record_scheduler(dict(run_id="RUN-0", phase="after", at=at,
                                         window="300", observed_change_pct=99))
        self.store.record_scheduler(dict(run_id="RUN-0", phase="after", at=at,
                                         window="10080", observed_change_pct=1))
        app = TriBodyApp(self.data_dir)
        runs = app.tokens()["activity"]["recent_runs"]
        self.assertEqual([r["run_id"] for r in runs], [f"RUN-{i}" for i in range(12)])
        self.assertEqual(runs[0]["windows"], {"300": 0, "10080": 1})
        self.assertEqual(runs[1]["windows"], {"300": 1, "10080": None})
        self.assertEqual(runs[0]["at"], now.isoformat())

    def test_tokens_activity_syncs_task_status_and_backfills_logs(self) -> None:
        ws = self.data_dir / "work"
        ws.mkdir()
        def verified_task(title):
            task = self.store.create_task(title=title, owner="executor", status="review")
            path = self.data_dir / (task["task_id"] + ".json")
            run_id = "RUN-" + task["task_id"]
            self.store._start_run(task["task_id"], task["version"], run_id, ws)
            self.store._finish_run(task["task_id"], run_id, "done_unverified")
            create_receipt(ws, task["task_id"], [], output_path=path, store=self.store)
            self.assertEqual(verify_receipt(path, store=self.store)["verdict"], "PASS")
            return self.store.update_task(task["task_id"], status="done")

        done_task = verified_task("Done task")
        failed_task = verified_task("Failed task")
        review_task = self.store.create_task(title="Review task", owner="executor")
        now = utc_now()
        common = {"phase": "after", "provider": "Codex", "model": "gpt-6.2-sol",
                  "complexity": "normal", "effort": "medium", "window": "300", "at": now}
        self.store.record_scheduler(dict(common, run_id="RUN-DONE", task_id=done_task["task_id"],
                                         observed_change_pct=1.0, result="done_unverified"))
        self.store.record_scheduler(dict(common, run_id="RUN-FAIL", task_id=failed_task["task_id"],
                                         observed_change_pct=2.0, result="failed"))
        self.store.record_scheduler(dict(common, run_id="RUN-DIRECT", task_id=review_task["task_id"],
                                         observed_change_pct=3.0, result="done_unverified",
                                         tokens=1234, cost_amount="0.11", currency="CNY"))
        runs_dir = self.data_dir / "runs"
        runs_dir.mkdir()
        (runs_dir / "RUN-DONE.log").write_text(
            '{"type":"step","usage":{"totalTokens":4200}}\n'
            '{"type":"step","usage":{"totalTokens":800}}\n',
            encoding="utf-8",
        )
        app = TriBodyApp(self.data_dir)
        runs = {run["run_id"]: run for run in app.tokens()["activity"]["recent_runs"]}
        self.assertEqual(runs["RUN-DONE"]["result"], "done")
        self.assertEqual(runs["RUN-FAIL"]["result"], "failed")
        self.assertEqual(runs["RUN-DONE"]["tokens"], 5000)
        self.assertNotIn("tokens", runs["RUN-FAIL"])
        self.assertEqual(runs["RUN-DIRECT"]["result"], "done_unverified")
        self.assertEqual(runs["RUN-DIRECT"]["tokens"], 1234)
        self.assertEqual(runs["RUN-DIRECT"]["cost_amount"], "0.11")
        self.assertEqual(runs["RUN-DIRECT"]["currency"], "CNY")

    def test_local_task_descriptions(self) -> None:
        app = Mock(store=self.store, demo_mode=False, read_only_lan=True)
        handler = make_handler(app)
        request = Mock(path="/api/state")
        request._control_settings_error.return_value = "disabled"
        request._is_loopback.return_value = False
        path = self.data_dir / "task-descriptions.json"
        created = utc_now()

        def read(local=True, demo=False):
            request._local_settings.return_value = local
            request._local_settings_error.return_value = None if local else "hub_local_only"
            app.snapshot.return_value = dict(config={}, orbit={}, is_demo=demo,
                tasks=[dict(task_id="T-A", created_at=created, notes="original")])
            handler.do_GET(request)
            return request._send_json.call_args.args[0]["tasks"][0].get("local_description")

        self.assertIsNone(read())
        for raw in (b"{", b"\xff", b"[]", b" " * 524289):
            path.write_bytes(raw)
            self.assertIsNone(read())
        for timestamp, value in [("old", "summary"), (created, "x" * 201),
                                 (created, []), (created, "a\nb"), (created, "检查接口")]:
            path.write_text(json.dumps({"T-A": dict(created_at=timestamp, description=value)}), encoding="utf-8")
            self.assertEqual(read(), "检查接口" if value == "检查接口" else None)
        self.assertIsNone(read(local=False))
        self.assertIsNone(read(demo=True))
        original = Path.lstat
        for mode, links in [(0o120777, 1), (0o100644, 2)]:
            info = SimpleNamespace(st_mode=mode, st_nlink=links)
            with patch.object(Path, "lstat", lambda p: info if p == path else original(p)):
                self.assertIsNone(read())

    def test_http_server_endpoints_and_pwa_assets(self) -> None:
        past = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=8)).isoformat()
        now = utc_now()
        self.store.record_dispatch("hub", "executor", "PRIVATE BRIEF")
        self.store.record_dispatch("hub", "advisor", "PRIVATE BRIEF", kind="consult")
        _append_jsonl(self.store.dispatches_path, {"at": past, "kind": "dispatch"})
        _append_jsonl(self.data_dir / LEDGER, {"at": now, "note": "PRIVATE QUICK FIX"})
        _append_jsonl(self.data_dir / LEDGER, {"at": past})
        self.store.append_gate({"at": now, "reason": "PRIVATE REASON"})
        self.store.append_gate({"at": past})
        run = dict(run_id="RUN-1", provider="Codex", model="gpt-6.2-sol", complexity="normal",
                   effort="medium", result="done_unverified", at=now)
        self.store.record_scheduler(dict(run, phase="after", window="300", observed_change_pct=1.2,
                                         brief="PRIVATE SCHEDULER BRIEF"))
        self.store.record_scheduler(dict(run, phase="after", window="10080", observed_change_pct=0.3))
        self.store.record_scheduler(dict(run, phase="before", run_id="RUN-2"))
        app = TriBodyApp(self.data_dir, demo_mode=False, listen_host="0.0.0.0", listen_port=8765, read_only_lan=True)
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        base = f"http://127.0.0.1:{port}"
        try:
            with urllib.request.urlopen(f"{base}/api/health", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.read().decode())
                self.assertTrue(body["ok"])
                self.assertFalse(body["read_only_client"])
                self.assertFalse(body["stale_code"])

            with urllib.request.urlopen(f"{base}/api/tokens?days=7", timeout=5) as resp:
                usage = json.load(resp)
                self.assertFalse(usage["is_demo"])
                self.assertEqual(usage["totals"]["total"], 0)
                self.assertEqual(usage["activity"], {
                    "dispatches": 1, "quick_fixes": 1, "consults": 1,
                    "recent_runs": [dict(run, windows={"300": 1.2, "10080": 0.3})],
                })
            with urllib.request.urlopen(f"{base}/api/tokens?days=7&demo=1", timeout=5) as resp:
                usage = json.load(resp)
                self.assertTrue(usage["is_demo"])
                self.assertNotIn("activity", usage)

            with urllib.request.urlopen(f"{base}/api/remote-info", timeout=5) as resp:
                info = json.loads(resp.read().decode())
                self.assertTrue(info["lan_enabled"])
                self.assertTrue(info["read_only_lan"])

            with urllib.request.urlopen(f"{base}/manifest.webmanifest", timeout=5) as resp:
                manifest = json.loads(resp.read().decode())
                self.assertEqual(manifest["display"], "standalone")

            with urllib.request.urlopen(f"{base}/icon-512.png", timeout=5) as resp:
                self.assertGreater(len(resp.read()), 10_000)

            req = urllib.request.Request(
                f"{base}/api/decisions",
                data=json.dumps({"question": "Pick theme?", "options": ["Dark", "Light"], "recommended": "Dark"}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                dec = json.loads(resp.read().decode())["decision"]
                self.assertEqual(dec["status"], "pending")

            req2 = urllib.request.Request(
                f"{base}/api/decisions/resolve",
                data=json.dumps({"decision_id": dec["decision_id"], "chosen": "Dark"}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req2, timeout=5) as resp:
                resolved = json.loads(resp.read().decode())["decision"]
                self.assertEqual(resolved["status"], "resolved")
                self.assertEqual(resolved["chosen"], "Dark")
        finally:
            server.shutdown()
            server.server_close()

    def test_orbit_renderer_power_and_gpu_guardrails(self) -> None:
        import re

        root = Path(__file__).resolve().parent.parent
        orbit_js = (root / "web" / "orbit.js").read_text(encoding="utf-8")
        orbit_code = re.sub(r"/\*[\s\S]*?\*/|//[^\n]*", "", orbit_js)
        styles_css = (root / "web" / "styles.css").read_text(encoding="utf-8")
        cockpit_js = (root / "web" / "cockpit.js").read_text(encoding="utf-8")
        orbit_html = (root / "web" / "orbit.html").read_text(encoding="utf-8")
        widget_js = (root / "web" / "widget.js").read_text(encoding="utf-8")

        # Never regress to per-segment evenodd stencil clipping or per-frame layout reads
        self.assertNotIn("clip('evenodd')", orbit_code)
        self.assertNotIn('clip("evenodd")', orbit_code)
        self.assertIn("IntersectionObserver", orbit_code)
        self.assertIn("targetFrameMs", orbit_code)
        self.assertIn("measureNodeSizes", orbit_code)

        # Avoid live backdrop-filter blur on moving planet labels over the animated canvas
        node_btn_start = styles_css.index(".orbit-nodes button {")
        node_btn_block = styles_css[node_btn_start:styles_css.index("}", node_btn_start)]
        self.assertNotIn("backdrop-filter", node_btn_block)

        # Pause background polling while tab is hidden
        for src in (cockpit_js, orbit_html, widget_js):
            self.assertIn("visibilitychange", src)
            self.assertIn("document.hidden", src)


if __name__ == "__main__":
    unittest.main()
