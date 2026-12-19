import os
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from unittest.mock import patch

from tribody import memory, review
from tribody.executor import dispatch_to_executor
from tribody.preflight import Requirements
from tribody.store import TriBodyStore, utc_now


class Review(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.ws = self.root / "projects" / "alpha"
        self.ws.mkdir(parents=True)
        self.src = self.ws / "calc.py"
        self.src.write_text("def positive(x): return x >= 0")
        self.store = TriBodyStore(self.root / "state", initialize=False)
        binary = self.root / "codex.exe"
        binary.touch()
        cfg = self.store.get_config()
        cfg["roles"]["hub"]["provider"] = "Codex"
        cfg["executors"]["codex"]["command"] = [str(binary), "-c", "windows.sandbox=mxc",
                                                "exec", "-s", "workspace-write", "{prompt}"]
        self.cfg = cfg
        for fixture in (
            patch.object(memory, "ROOT", self.root),
            patch.object(self.store, "get_config", return_value=cfg),
            patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="0", PRIVATE="hidden"),
            patch("subprocess.Popen", side_effect=AssertionError),
            patch("urllib.request.urlopen", side_effect=AssertionError),
            patch("tribody.executor.pools", return_value={"Codex": dict(remaining_pct=70, synced_at=utc_now())}),
            patch("tribody.quota_policy.refresh_for_dispatch", return_value=False),
            patch("tribody.memory.background", side_effect=AssertionError),
            patch("subprocess.run", side_effect=self.child),
        ):
            self.mock = fixture.start()
            self.addCleanup(fixture.stop)
        target = self.store.create_task("hidden", project="alpha")
        self.target = target["task_id"]
        self.client = target["hub_provider"]
        self.store._start_run(self.target, 1, "RUN-12345678", self.ws, client=self.client,
                              execution=dict(role="executor", complexity="normal"))
        self.store._finish_run(self.target, "RUN-12345678", "done_unverified")
        self.task = self.target
        self.answer = True
        self.brief = "positive iff strictly above zero"

    def child(self, cmd, cwd, env, input, **kw):
        self.assertNotIn("hidden", input)
        self.assertNotIn(str(self.root), input)
        self.assertNotIn("PRIVATE", env)
        self.assertEqual(env["TRIBODY_EXECUTOR_CHILD"], "1")
        for arg in ("--skip-git-repo-check", "--sandbox", "workspace-write", "windows.sandbox=mxc",
                    "--ignore-user-config", "--output-last-message", "never"):
            self.assertIn(arg, cmd)
        work = Path(cwd)
        self.assertNotEqual(work, self.ws)
        self.assertEqual(list(work.iterdir()), [work / "calc.py"])
        copy = work / "calc.py"
        self.assertIn(">= 0", copy.read_text())
        copy.write_text("scratch")
        if self.answer:
            Path(cmd[-2]).write_text("boundary zero defect" if "selftest" not in input else "confirmed")
        return CompletedProcess(cmd, 0, "private stdout", "")

    def send(self, phase="blind", version=None, **kwargs):
        if version is None:
            version = next(t["version"] for t in self.store.get_tasks() if t["task_id"] == self.task)
        return dispatch_to_executor(self.store, "codex", self.brief, self.ws,
            task_id=self.task, expected_version=version, client=self.client,
            review_phase=phase, review_files=["calc.py"], requirements=Requirements(role="reviewer"),
            review_evidence="selftest" if phase == "compare" else None, **kwargs)

    def run_phase(self, phase="blind", version=None):
        plan = self.send(phase, version, prepare_plan=True)
        self.assertTrue(plan["ok"], plan)
        return self.send(phase, version, execute=True, plan_id=plan["plan_id"], expect_provider="Codex")

    def test_compare(self):
        self.assertFalse(self.send("compare")["ok"])
        out = self.run_phase()
        self.assertTrue(out["ok"], out)
        self.assertNotIn("selftest", self.mock.call_args.kwargs["input"])
        self.assertIn(">= 0", self.src.read_text())
        self.assertFalse(self.send(version=5)["ok"])
        self.assertTrue(self.run_phase("compare", 5)["ok"])
        self.assertIn("boundary zero defect", self.mock.call_args.kwargs["input"])
        self.assertFalse(self.send("compare", 7)["ok"])
        rows = {t["task_id"]: t for t in self.store.get_tasks()}
        self.assertEqual(rows[self.target]["run_id"], "RUN-12345678")
        self.assertEqual(rows[self.target]["version"], 7)
        self.assertEqual(review.report(self.store, review.attempts(rows[self.task])[-1]), "confirmed")

    def test_duplicate_issues_retry_same_phase(self):
        def duplicate(cmd, **kwargs):
            Path(cmd[-2]).write_text("R1: first\nR2: second\n R1：third", encoding="utf-8")
            return CompletedProcess(cmd, 0, "", "")

        for phase in ("blind", "compare"):
            self.mock.side_effect = duplicate
            failed = self.run_phase(phase)
            self.assertFalse(failed["ok"])
            view = self.cli("review-show", self.task)
            self.assertEqual(view["failure"], dict(phase=phase, reason="report_unsafe", run_id=failed["run_id"]))
            self.assertNotIn(phase, view["reports"])
            self.mock.side_effect = self.child
            self.assertTrue(self.run_phase(phase)["ok"])
            self.assertEqual(self.cli("review-show", self.task)["reports"][phase]["issues"], ["R1"])
        self.assertEqual(len(self.store.get_tasks()), 1)

    def test_missing(self):
        self.answer = False
        self.assertFalse(self.run_phase()["ok"])
        self.assertFalse(self.send("compare", 5)["ok"])

    def test_changes(self):
        plan = self.send(prepare_plan=True)
        self.src.write_text("changed")
        self.assertFalse(self.send(execute=True, plan_id=plan["plan_id"], expect_provider="Codex")["ok"])
        self.src.write_text("api_key=hidden")
        self.assertFalse(self.send()["ok"])
        self.src.write_text("clean")
        self.cfg["executors"]["codex"]["command"].extend(["--add-dir", "."])
        self.assertFalse(self.send()["ok"])
        self.mock.assert_not_called()

    def test_replay_and_tamper(self):
        plan = self.send(prepare_plan=True)
        opts = dict(execute=True, plan_id=plan["plan_id"], expect_provider="Codex")
        out = self.send(**opts)
        self.assertTrue(out["ok"])
        self.assertFalse(self.send(**opts)["ok"])
        (self.store.data_dir / "runs" / (out["run_id"] + ".review")).write_text("changed")
        self.assertFalse(self.send("compare", 5)["ok"])
        self.assertEqual(self.mock.call_count, 1)

    def test_stale_and_cross_project(self):
        with self.store._task_write() as rows:
            next(t for t in rows if t["task_id"] == self.target)["project"] = "other"
        self.assertFalse(self.send()["ok"])
        with self.store._task_write() as rows:
            next(t for t in rows if t["task_id"] == self.target)["project"] = "alpha"
        self.assertTrue(self.run_phase()["ok"])
        with self.store._task_write() as rows:
            next(t for t in rows if t["task_id"] == self.target)["version"] += 1
        self.assertFalse(self.send("compare", 5)["ok"])

    def test_links(self):
        original = Path.lstat
        def linked(path):
            info = original(path)
            if path == self.src:
                from types import SimpleNamespace
                return SimpleNamespace(st_mode=info.st_mode, st_nlink=2)
            return info
        with patch.object(Path, "lstat", linked):
            self.assertFalse(self.send()["ok"])
        self.mock.assert_not_called()

    def test_cli(self):
        import io
        import json
        from contextlib import redirect_stdout
        from tribody.__main__ import main
        with patch("tribody.__main__.TriBodyStore", return_value=self.store):
            def invoke(*argv):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    code = main(["--data-dir", str(self.store.data_dir), *argv])
                self.assertEqual(code, 0, buf.getvalue())
                return json.loads(buf.getvalue())
            args = ["dispatch", "--exec", "codex", "--role", "reviewer",
                    "--task-id", self.task, "--client", self.client, "--workspace", str(self.ws),
                    "--expected-version", "3", "--review-file", "calc.py", "--review-phase", "blind",
                    "strictly positive"]
            invoke(*args)
            plan = invoke(*args, "--prepare-plan")
            invoke(*args, "--run", "--expect-provider", "Codex", "--plan-id", plan["plan_id"])
            self.assertIn("boundary zero defect", invoke("review-show", self.task)["reports"]["blind"]["body"])

    def test_source_changed_during_review(self):
        def changed(*args, **kwargs):
            result = self.child(*args, **kwargs)
            self.src.write_text("concurrent edit")
            return result
        self.mock.side_effect = changed
        self.assertFalse(self.run_phase()["ok"])
        row = next(t for t in self.store.get_tasks() if t["task_id"] == self.task)
        self.assertEqual(review.attempts(row)[-1]["failure"]["reason"], "binding_changed")
        self.assertEqual(row["run_result"], "done_unverified")
        self.assertEqual(review.attempts(row)[-1]["result"], "failed")
        self.assertNotIn("reviews", row)

    def assert_failed_completion(self, out):
        self.assertFalse(out["ok"])
        self.assertEqual(out["run_result"], "failed")
        row = next(t for t in self.store.get_tasks() if t["task_id"] == self.task)
        self.assertEqual(row["run_result"], "done_unverified")
        self.assertEqual(review.attempts(row)[-1]["result"], "failed")
        self.assertNotIn("active_run_id", row)
        self.assertNotIn("reviews", row)
        self.assertFalse((self.store.data_dir / "runs" / (out["run_id"] + ".review")).exists())
        after = [r for r in self.store.scheduler_history() if r["phase"] == "after"]
        self.assertTrue(after)
        self.assertTrue(all(r["result"] == "failed" for r in after))

    def test_target_changed_before_child_returns(self):
        def changed(*args, **kwargs):
            result = self.child(*args, **kwargs)
            with self.store._task_write() as rows:
                next(t for t in rows if t["task_id"] == self.target)["version"] += 1
            return result
        self.mock.side_effect = changed
        with patch.object(self.store, "_record_event", wraps=self.store._record_event) as events:
            self.assert_failed_completion(self.run_phase())
        self.assertEqual(events.call_args.kwargs["status"], "failed")

    def test_source_changed_at_completion(self):
        finish = self.store._finish_run
        def changed(*args, **kwargs):
            self.src.write_text("late edit")
            return finish(*args, **kwargs)
        with patch.object(self.store, "_finish_run", side_effect=changed):
            self.assert_failed_completion(self.run_phase())

    def test_windows_environment(self):
        with patch.dict(os.environ, {"SystemDrive": "C:", "ComSpec": "cmd.exe", "PRIVATE": "hidden"}):
            env = review.environment(self.root)
        env = {k.upper(): v for k, v in env.items()}
        self.assertEqual(env["SYSTEMDRIVE"], "C:")
        self.assertEqual(env["COMSPEC"], "cmd.exe")
        self.assertNotIn("PRIVATE", env)
        self.assertEqual(env["TEMP"], str(self.root))

    def cli(self, *args, code=0):
        import io
        import json
        from contextlib import redirect_stdout
        from tribody.__main__ import main
        buf = io.StringIO()
        with patch("tribody.__main__.TriBodyStore", return_value=self.store), redirect_stdout(buf):
            status = main(["--data-dir", str(self.store.data_dir), *args])
        self.assertEqual(status, code, buf.getvalue())
        return json.loads(buf.getvalue())

    def test_failure_privacy(self):
        def answer(value):
            def child(cmd, **kwargs):
                Path(cmd[-2]).write_text(value)
                return CompletedProcess(cmd, 0, "private", "")
            return child
        for reason, effect in [
            ("launch_failed", OSError("private")),
            ("timeout", TimeoutExpired("private", 1, output=b"private")),
            ("nonzero_exit", lambda cmd, **kw: CompletedProcess(cmd, 17, "private", "private")),
            ("report_empty", answer("  ")),
            ("report_unsafe", answer("password=private")),
        ]:
            with self.subTest(reason=reason):
                self.mock.side_effect = effect
                out = self.run_phase()
                self.assertFalse(out["ok"])
                view = self.cli("review-show", self.task)
                expected = dict(run_id=out["run_id"], phase="blind", reason=reason)
                if reason == "nonzero_exit":
                    expected["exit_code"] = 17
                self.assertEqual(view["failure"], expected)
                self.assertTrue(view["advice"])
                self.assertNotIn("private", str(view))
                log = self.store.data_dir / "runs" / (out["run_id"] + ".log")
                self.assertEqual(log.read_text(), "Independent review")

    def test_save_failure(self):
        original = Path.open
        def fail(path, *args, **kwargs):
            if ".review." in path.name and path.suffix == ".tmp":
                raise OSError("private")
            return original(path, *args, **kwargs)
        with patch.object(Path, "open", fail):
            self.assert_failed_completion(self.run_phase())
        self.assertEqual(self.cli("review-show", self.task)["failure"]["reason"], "save_failed")

    def check_report_failure(self, fault):
        original = Path.open
        paths = []

        class BrokenReport:
            def __enter__(self):
                return self

            def write(self, body):
                if fault == "write":
                    self.file.write(body[:8])
                    raise OSError("private")
                return self.file.write(body)

            def __exit__(self, *args):
                self.file.close()
                if fault == "close":
                    raise OSError("private")

        def broken(path, *args, **kwargs):
            stream = original(path, *args, **kwargs)
            if ".review" not in path.name or path.parent != self.store.data_dir / "runs":
                return stream
            paths.append(path)
            wrapper = BrokenReport()
            wrapper.file = stream
            return wrapper

        with patch.object(Path, "open", broken):
            out = self.run_phase()
        self.assert_failed_completion(out)
        self.assertEqual(len(paths), 1)
        self.assertFalse(paths[0].exists())
        self.assertEqual(self.cli("review-show", self.task)["failure"]["reason"], "save_failed")

    def test_report_ledger_commit_failure(self):
        from tribody.store import _atomic_write_json

        def fail(path, rows):
            if path == self.store.tasks_path and any(review.references(review.attempts(row)) for row in rows):
                raise OSError("private")
            return _atomic_write_json(path, rows)

        with patch("tribody.store._atomic_write_json", side_effect=fail):
            out = self.run_phase()
        self.assertFalse(out["ok"])
        self.assertEqual(out["state"], "review_failed")
        row = next(t for t in self.store.get_tasks() if t["task_id"] == self.task)
        self.assertEqual(review.attempts(row)[-1]["failure"]["reason"], "save_failed")
        self.assertNotIn("reviews", row)
        self.assertFalse((self.store.data_dir / "runs" / (out["run_id"] + ".review")).exists())

    def reject_completion(self, version=5, *, committed=False, before_error=None, reject_close=False):
        from tribody.store import _atomic_write_json

        def write(path, rows):
            if reject_close and path == self.store.sessions_path and rows[0]["status"] == "done":
                raise OSError("private session details")
            if path == self.store.tasks_path:
                row, = [r for r in rows if r["task_id"] == self.task]
                if row["version"] >= version:
                    if committed:
                        _atomic_write_json(path, rows)
                    if before_error:
                        before_error(row)
                    raise OSError("private storage details")
            return _atomic_write_json(path, rows)
        return patch("tribody.store._atomic_write_json", side_effect=write)

    def recover(self, out, client="Codex", code=0):
        args = ["task", "recover", self.task, "--run-id", out["run_id"], "--confirm-stopped",
                "--reason", "private notes", "--expected-version", str(out["version"])]
        if client:
            args.extend(["--client", client])
        return self.cli(*args, code=code)

    def reject_start(self, version=4, *, persistent=False, change=None):
        from tribody.store import _atomic_write_json

        def write(path, rows):
            if path == self.store.tasks_path:
                row, = [r for r in rows if r["task_id"] == self.task]
                if row["version"] == version:
                    if change:
                        row = dict(row, **change)
                        rows = [row if r["task_id"] == self.task else r for r in rows]
                    _atomic_write_json(path, rows)
                    raise OSError("private start")
                if persistent and row["version"] > version:
                    raise OSError("private storage")
            return _atomic_write_json(path, rows)
        return patch("tribody.store._atomic_write_json", side_effect=write)

    def test_start_committed_then_error(self):
        with self.reject_start():
            out = self.run_phase()
        self.mock.assert_not_called()
        self.assertEqual((out["state"], out["version"]), ("review_failed", 5))
        row = self.store.get_tasks()[0]
        self.assertNotIn("active_run_id", row)
        self.assertEqual(review.attempts(row)[-1]["failure"], dict(run_id=out["run_id"], phase="blind", reason="launch_failed"))
        self.assertTrue(self.run_phase()["ok"])

    def test_start_committed_then_unwritable(self):
        with self.reject_start(persistent=True):
            out = self.run_phase()
        self.mock.assert_not_called()
        self.assertEqual((out["state"], out["version"]), ("recovery_required", 4))
        self.assertNotIn("private", str(out))
        self.assertIn("task recover", out["hint"])
        self.assertEqual(self.store.get_tasks()[0]["active_run_id"], out["run_id"])
        self.assertEqual(review.attempts(self.recover(out))[-1]["result"], "interrupted")

    def test_start_uncommitted(self):
        before = self.store.get_tasks()
        with self.reject_completion(4):
            self.assertEqual(self.run_phase()["state"], "plan_unavailable")
        self.assertEqual(self.store.get_tasks(), before)
        self.mock.assert_not_called()

    def test_start_changed_run(self):
        with self.reject_start(change=dict(active_run_id="RUN-87654321", run_id="RUN-87654321")):
            out = self.run_phase()
        self.assertEqual(out["state"], "recovery_required")
        self.assertNotEqual(out["run_id"], "RUN-87654321")
        self.assertEqual(self.store.get_tasks()[0]["active_run_id"], "RUN-87654321")
        self.mock.assert_not_called()

    def test_start_changed_binding(self):
        with self.reject_start(change=dict(review_binding={"changed": True})):
            out = self.run_phase()
        self.assertEqual(out["state"], "recovery_required")
        row = self.store.get_tasks()[0]
        self.assertEqual((row["version"], row["active_run_id"]), (4, out["run_id"]))
        self.assertNotIn("review_failure", row)
        self.mock.assert_not_called()

    def test_start_both_writes_committed_then_error(self):
        with self.reject_completion(4, committed=True):
            out = self.run_phase()
        self.assertEqual((out["state"], out["version"]), ("review_failed", 5))
        self.mock.assert_not_called()

    def test_start_plan_read_failure(self):
        before = self.store.get_tasks()
        plan = self.send(prepare_plan=True)
        start = self.store._start_run

        def fail_locked_validation(*args, **kwargs):
            with patch("tribody.dispatch_plan.validate", side_effect=OSError("private plan")):
                return start(*args, **kwargs)

        with patch.object(self.store, "_start_run", side_effect=fail_locked_validation):
            out = self.send(execute=True, plan_id=plan["plan_id"], expect_provider="Codex")
        self.assertEqual(out["state"], "plan_unavailable")
        self.assertEqual(self.store.get_tasks(), before)
        self.mock.assert_not_called()

    def test_compare_start_committed_then_error(self):
        self.assertTrue(self.run_phase()["ok"])
        blind = review.attempts(self.store.get_tasks()[0])[0]
        with self.reject_start(6):
            out = self.run_phase("compare", 5)
        self.assertEqual(self.mock.call_count, 1)
        self.assertEqual((out["state"], out["version"]), ("review_failed", 7))
        row = self.store.get_tasks()[0]
        self.assertEqual(review.attempts(row)[0], blind)
        self.assertEqual(review.attempts(row)[-1]["failure"], dict(run_id=out["run_id"], phase="compare", reason="launch_failed"))
        self.assertTrue(self.run_phase("compare")["ok"])

    def test_persistent_failure_and_manual_recovery(self):
        attempts = []
        args = ["dispatch", "--exec", "codex", "--role", "reviewer",
                "--task-id", self.task, "--client", self.client, "--workspace", str(self.ws),
                "--expected-version", "3", "--review-file", "calc.py", "--review-phase", "blind",
                "positive iff strictly above zero"]
        plan = self.cli(*args, "--prepare-plan")
        with self.reject_completion(before_error=lambda row: attempts.append(review.attempts(row)[-1]["result"])):
            out = self.cli(*args, "--run", "--expect-provider", "Codex", "--plan-id", plan["plan_id"], code=1)
            self.assertEqual(attempts, ["done_unverified", "failed"])
            self.assertFalse(out["ok"])
            self.assertEqual((out["state"], out["task_id"], out["version"]), ("recovery_required", self.task, 4))
            self.assertIn("task recover", out["hint"])
            self.assertNotIn("private", str(out))
            self.assertFalse((self.store.data_dir / "runs" / (out["run_id"] + ".review")).exists())
            self.assertEqual(self.recover(out, code=1), out)
        self.assertEqual(self.store.get_tasks()[0]["active_run_id"], out["run_id"])
        self.assert_session(out, "done")
        with self.assertRaises(ValueError):
            self.store.recover_run(self.task, 2, out["run_id"], "stopped", client="Codex")
        self.recover(out, None, 1)
        self.recover(out, "Gemini", 1)
        self.recover(dict(out, version=1), code=1)
        self.recover(dict(out, run_id="RUN-wrong"), code=1)
        with patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="1"):
            self.recover(out, code=1)
        old = self.recover(out)
        self.assertNotIn("private", str(old))
        self.assertEqual(old["run_result"], "done_unverified")
        self.assertEqual(review.attempts(old)[-1]["failure"],
                         dict(run_id=out["run_id"], reason="interrupted", phase="blind"))
        self.assertEqual(self.mock.call_count, 1)
        self.assertTrue(self.run_phase()["ok"])
        self.assertEqual(len(self.store.get_tasks()), 1)

    def test_compare_interruption(self):
        self.assertTrue(self.run_phase()["ok"])
        blind = self.cli("review-show", self.task)["reports"]
        with self.reject_completion(7):
            out = self.run_phase("compare", 5)
        self.assertEqual((out["state"], out["version"]), ("recovery_required", 6))
        self.assert_session(out, "done")
        self.assertFalse((self.store.data_dir / "runs" / (out["run_id"] + ".review")).exists())
        with self.reject_completion(7, committed=True):
            self.assertEqual(review.attempts(self.recover(out))[-1]["result"], "interrupted")
        view = self.cli("review-show", self.task)
        self.assertEqual(view["reports"], blind)
        self.assertEqual(view["failure"]["phase"], "compare")
        self.assertTrue(self.run_phase("compare")["ok"])

    def assert_session(self, out, status):
        row, = [s for s in self.store.get_sessions() if s["session_id"] == out["run_id"]
                and s["task_id"] == self.task and s["role"] == "executor"]
        self.assertEqual(row["status"], status)

    def test_recover_retries_session_close(self):
        from tribody.store import _atomic_write_json
        with self.reject_completion(reject_close=True):
            out = self.run_phase()
        self.assertEqual(out["state"], "recovery_required")
        self.assertIn("session_warning", out)
        self.assertNotIn("private", str(out))
        self.assert_session(out, "running")
        row, = self.store.get_sessions()
        others = [dict(row, task_id="T-OTHER"), dict(row, role="hub"),
                  dict(row, session_id="RUN-other"), dict(row, status="done")]
        _atomic_write_json(self.store.sessions_path, others + [row])
        self.recover(out, "Gemini", 1)
        self.assertEqual(self.store.get_sessions(), others + [row])
        with self.reject_completion(committed=True):
            self.assertEqual(review.attempts(self.recover(out))[-1]["result"], "interrupted")
        rows = self.store.get_sessions()
        self.assertEqual(rows[:-1], others)
        self.assertEqual(rows[-1]["status"], "done")

    def test_session_write_error_preserves_success(self):
        with self.reject_completion(99, reject_close=True):
            out = self.run_phase()
        self.assertTrue(out["ok"])
        self.assertIn("session_warning", out)
        self.assertNotIn("private", str(out))
        self.assertEqual(self.store.get_tasks()[0]["run_result"], "done_unverified")

    def test_unreadable_sessions_preserved(self):
        self.store.sessions_path.write_bytes(b"[invalid")
        out = self.run_phase()
        self.assertTrue(out["ok"])
        self.assertIn("session_warning", out)
        self.assertEqual(self.store.sessions_path.read_bytes(), b"[invalid")

    def test_missing_session_not_recreated(self):
        with self.reject_start(persistent=True):
            out = self.run_phase()
        self.assertEqual(review.attempts(self.recover(out))[-1]["result"], "interrupted")
        self.assertFalse(self.store.sessions_path.exists())

    def test_completion_committed_before_error(self):
        with self.reject_completion(committed=True):
            out = self.run_phase()
        self.assertTrue(out["ok"], out)
        self.assert_session(out, "done")
        self.assertEqual(self.cli("review-show", self.task)["reports"]["blind"]["run_id"], out["run_id"])

    def test_replaced_report_survives(self):
        def replace(row):
            if review.references(review.attempts(row)):
                path = self.store.data_dir / "runs" / (review.attempts(row)[-1]["run_id"] + ".review")
                other = self.root / "other"
                other.write_text("replacement")
                other.replace(path)
        with self.reject_completion(before_error=replace):
            out = self.run_phase()
        self.assertEqual((self.store.data_dir / "runs" / (out["run_id"] + ".review")).read_text(), "replacement")

    def test_unreadable_ledger_preserves_report(self):
        with patch.object(self.store, "_task_rows", wraps=self.store._task_rows) as read:
            def unreadable(row):
                read.side_effect = OSError("private")
            with self.reject_completion(before_error=unreadable):
                out = self.run_phase()
        self.assertEqual(out["state"], "recovery_required")
        path = self.store.data_dir / "runs" / (out["run_id"] + ".review")
        self.assertTrue(path.exists())
        self.recover(out)
        self.assertTrue(path.exists())

    def test_nonzero_review_ignores_json_usage(self):
        self.mock.side_effect = [CompletedProcess([], 1, '{"total_tokens":12345}', "")]
        with patch.object(self.store, "add_tokens") as usage:
            self.assert_failed_completion(self.run_phase())
        usage.assert_not_called()
        for row in self.store.scheduler_history():
            self.assertIsNone(row.get("tokens"))

    def test_review_counts_only_final_cli_summary(self):
        self.mock.side_effect = [CompletedProcess([], 1, "tokens used\n999",
                                                  '{"total_tokens":12345}\ntokens used\r\n1,234\r\n')]
        with patch.object(self.store, "add_tokens") as usage:
            self.assert_failed_completion(self.run_phase())
        usage.assert_called_once()
        self.assertEqual(usage.call_args.args[2], 1234)
        for row in self.store.scheduler_history():
            if row["phase"] == "after":
                self.assertEqual(row["tokens"], 1234)

    def test_report_partial_write(self):
        self.check_report_failure("write")

    def test_report_close_failure(self):
        self.check_report_failure("close")

    def test_report_collision(self):
        from tribody.executor import _publish_review
        path = self.root / "existing.review"
        path.write_text("original")
        with self.assertRaises(FileExistsError):
            _publish_review(path, "replacement")
        self.assertEqual(path.read_text(), "original")
        self.assertFalse(list(self.root.glob(".existing.review.*.tmp")))

    def test_log_failure_after_completion(self):
        original = Path.write_text
        def fail(path, *args, **kwargs):
            if path.suffix == ".log":
                raise OSError("private")
            return original(path, *args, **kwargs)

        with patch.object(Path, "write_text", fail), patch.object(
                self.store, "_finish_run", wraps=self.store._finish_run) as finish:
            out = self.run_phase()
        finish.assert_called_once()
        self.assertTrue(out["ok"], out)
        self.assertTrue(out["log_warning"])
        self.assertNotIn("private", str(out))
        row = next(t for t in self.store.get_tasks() if t["task_id"] == self.task)
        self.assertEqual(out["state"], row["run_result"])
        self.assertEqual(out["run_result"], "done_unverified")
        self.assertEqual(review.report(self.store, review.attempts(row)[0]), "boundary zero defect")
        self.assertTrue(any(r["phase"] == "after" for r in self.store.scheduler_history()))

    def test_receipt_event_failure_after_completion(self):
        original = self.store._record_event
        def fail(*args, **kwargs):
            if kwargs.get("kind") == "receipt":
                raise RuntimeError("private")
            return original(*args, **kwargs)

        with patch.object(self.store, "_record_event", side_effect=fail), patch.object(
                self.store, "_finish_run", wraps=self.store._finish_run) as finish:
            out = self.run_phase()
        finish.assert_called_once()
        self.assertTrue(out["ok"], out)
        self.assertTrue(out["review_warning"])
        self.assert_session(out, "done")
        self.assertNotIn("private", str(out))
        row = next(t for t in self.store.get_tasks() if t["task_id"] == self.task)
        self.assertEqual(out["run_result"], row["run_result"])
        self.assertEqual(out["state"], "done_unverified")

    def test_retry_compare(self):
        self.assertTrue(self.run_phase()["ok"])
        self.answer = False
        self.assertFalse(self.run_phase("compare")["ok"])
        view = self.cli("review-show", self.task)
        self.assertEqual(view["failure"]["phase"], "compare")
        self.assertEqual(view["failure"]["reason"], "report_missing")
        self.assertFalse(self.send("compare", 5)["ok"])
        self.src.write_text("changed")
        self.assertFalse(self.send("compare")["ok"])
        self.src.write_text("def positive(x): return x >= 0")
        self.answer = True
        self.assertTrue(self.run_phase("compare")["ok"])
        row, = self.store.get_tasks()
        self.assertEqual([a["result"] for a in review.attempts(row)],
                         ["done_unverified", "failed", "done_unverified"])

    def test_retry_by_controller(self):
        for client, other in (("Codex", "Gemini"), ("Gemini", "DeepSeek"), ("DeepSeek", "Codex")):
            with self.subTest(client=client):
                with self.store._task_write() as rows:
                    rows[0]["handover"] = [dict(action="confirm", to=client)]
                self.client = other
                self.assertFalse(self.send()["ok"])
                self.client = client
                self.answer = False
                self.assertFalse(self.run_phase()["ok"])
                with patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="1"):
                    self.assertFalse(self.send(prepare_plan=True)["ok"])
        self.answer = True
        self.assertTrue(self.run_phase()["ok"])
        self.assertEqual(len(self.store.get_tasks()), 1)

    def test_busy_and_replay(self):
        from tribody import verify
        from tribody.cockpit import project_view
        def busy(*args, **kw):
            row, = self.store.get_tasks()
            self.assertEqual(row["status"], "review")
            self.assertEqual(row["run_result"], "done_unverified")
            self.assertTrue(project_view(self.store, dict(view="receipt", id=self.task))["review"]["running"])
            for updates in (dict(notes="change"), dict(status="done")):
                with self.assertRaisesRegex(ValueError, "task_running"):
                    self.store.update_task(self.task, **updates)
            with self.assertRaises(ValueError):
                verify.create_receipt(self.ws, self.task, [], output_path=self.root/"receipt", store=self.store)
            self.assertEqual(self.send()["state"], "task_running")
            return self.child(*args, **kw)
        self.mock.side_effect = busy
        self.answer = False
        self.assertFalse(self.run_phase()["ok"])
        self.answer = True
        plan = self.send(prepare_plan=True)
        def attempt(_):
            return self.send(version=5, execute=True, plan_id=plan["plan_id"], expect_provider="Codex")
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(attempt, range(2)))
        self.assertEqual(sum(r["ok"] for r in results), 1)
        row, = self.store.get_tasks()
        self.assertEqual(len(review.attempts(row)), 2)

    def test_cli_high_risk_to_single_close(self):
        import json
        from tribody.cockpit import project_view, remote_summary
        from tribody.server import _public_task

        original, = self.store.get_tasks()
        def answer(cmd, **kwargs):
            result = self.child(cmd, **kwargs)
            if self.answer:
                Path(cmd[-2]).write_text("R1: inspect boundary\nR2: inspect negatives", encoding="utf8")
            return result
        self.mock.side_effect = answer
        def dispatch(phase, *opts, code=0, reject=False):
            version = self.cli("review-show", self.task)["version"]
            args = ["dispatch", "--exec", "configured", "--role", "reviewer", "--task-id", self.task,
                    "--client", self.client, "--expected-version", str(version), "--workspace", str(self.ws),
                    "--review-file", "calc.py", "--review-phase", phase, "strictly positive", *opts]
            if reject:
                return self.cli(*args, code=1)
            self.cli(*args)
            ticket = self.cli(*args, "--prepare-plan")
            self.assertEqual(ticket["review_policy"], dict(required_blind=1, required_compare=True))
            return self.cli(*args, "--plan-id", ticket["plan_id"], "--expect-provider", "Codex", "--run", code=code)
        self.answer = False
        dispatch("blind", "--high-risk", code=1)
        self.answer = True
        dispatch("blind")
        dispatch("blind", reject=True)
        dispatch("compare", "--review-evidence", "selftest")
        view = self.cli("review-show", self.task)
        self.assertEqual(len(view["attempts"]), 3)
        self.assertEqual(set(view["reports"]), {"blind", "compare"})
        row, = self.store.get_tasks()
        for key in ("run_id", "run_version", "run_result", "status", "stage", "acceptance_plan"):
            self.assertEqual(row[key], original[key])
        data = project_view(self.store, dict(view="receipt", id=self.task))
        self.assertEqual(data["review"]["blind"], 1)
        self.assertTrue(data["review"]["compare"])
        for record in self.store.scheduler_history():
            self.assertEqual(record["role"], "reviewer")
            self.assertEqual(record["execution_run"], original["run_id"])
        evidence = self.root / "evidence.json"
        items = {key: dict(status="PASS", evidence="observed") for key in row["acceptance_plan"]["required_checks"]}
        responses = {r["run_id"]: dict(sha256=r["sha256"], items={"R1": "accepted", "R2": "tested negatives"})
                     for r in view["reports"].values()}
        first = next(iter(responses.values()))
        def control():
            return ["--client", self.client, "--expected-version", str(self.store.get_tasks()[0]["version"])]
        for i in range(3):
            receipt = str(self.root / f"receipt-{i}.json")
            first["items"]["R2"] = " " if i == 0 else "tested negatives"
            payload = json.dumps(dict(items=items, responses=responses))
            if i == 1:
                payload = payload.replace(first["sha256"], "wrong")
            evidence.write_text(payload, encoding="utf8")
            self.cli("verify", "create", "--workspace", str(self.ws), "--task-id", self.task,
                     "--out", receipt, "--evidence", str(evidence), *control())
            result = self.cli("verify", "check", receipt, *control(), code=int(i < 2))
            self.assertEqual(result["verdict"], "PENDING" if i < 2 else "PASS")
        self.cli("task", "update", self.task, "--status", "done", *control())
        row, = self.store.get_tasks()
        self.assertEqual(row["status"], "done")
        local = project_view(self.store, dict(view="receipt", id=self.task))
        self.assertEqual(local["rows"][0]["reviews"], 2)
        snap = dict(tasks=[_public_task(row, card=True)], orbit={}, config={})
        self.assertEqual(snap["tasks"][0]["review_progress"]["blind"], 1)
        for secret in ("tested negatives", "calc.py", "inspect boundary", first["sha256"]):
            self.assertNotIn(secret, str(local))
            self.assertNotIn(secret, str(snap))
        remote_summary(snap)
        self.assertNotIn("validation", snap["tasks"][0])
        self.assertNotIn("review_progress", snap["tasks"][0])

    def test_changed_material_restarts_blind_and_retains_history(self):
        first = self.run_phase()
        self.assertTrue(first["ok"])
        extra = self.ws / "notes.txt"
        extra.write_text("changed snapshot")
        self.assertFalse(self.send("compare")["ok"])
        self.assertEqual(self.cli("review-show", self.task)["applicability"], "STALE")
        self.assertTrue(self.run_phase()["ok"])
        view = self.cli("review-show", self.task, "--attempt-id", first["run_id"])
        self.assertEqual(view["attempt"]["body"], "boundary zero defect")
        self.assertNotEqual(view["attempt"]["run_id"], view["reports"]["blind"]["run_id"])
        self.assertEqual(len(view["attempts"]), 2)
        self.assertEqual(view["applicability"], "CURRENT")
        self.assertEqual(len(self.store.get_tasks()), 1)

    def test_review_quota_and_plan_binding(self):
        with patch("tribody.executor.pools", return_value={"Codex": {}}):
            self.assertEqual(self.send(prepare_plan=True)["state"], "quota_confirmation_required")
        plan = self.send(prepare_plan=True)
        self.assertFalse(self.send(execute=True, plan_id=plan["plan_id"],
                                   expect_provider="Codex", high_risk=True)["ok"])
        self.mock.assert_not_called()
        self.assertEqual(self.store.get_tasks()[0]["version"], 3)
