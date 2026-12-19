"""Offline workflow checks, including simulated launch and locked review."""
from contextlib import redirect_stdout
import io
import json
import os
from subprocess import CompletedProcess
import unittest
from unittest.mock import patch

from tribody import cockpit, review, startup, validation, verify, workflow
from tribody.__main__ import main
from tribody.executor import dispatch_to_executor
from tribody.server import _public_task


class Workflow(unittest.TestCase):
    def setUp(self):
        try:
            from .test_review import Review
        except ImportError:
            from test_review import Review
        self.f = Review()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()  # temporary fake root, fake CLI, subprocess and network blocked
        self.store = self.f.store
        self.ws = self.f.ws
        self.id = self.store.create_task("demo", project="alpha", acceptance_level="L2")["task_id"]
        self.f.task = self.id

    def row(self):
        return next(t for t in self.store.get_tasks() if t["task_id"] == self.id)

    def cli(self, *args, ok=True, version=None, client="Codex"):
        control = ["--client", client, "--expected-version", str(version or self.row()["version"])] if args else []
        with redirect_stdout(io.StringIO()) as out:
            code = main(["--data-dir", str(self.store.data_dir), "workflow", self.id, *control, *args])
        self.assertEqual(code, 0 if ok else 1, out.getvalue())
        return json.loads(out.getvalue())

    def launch(self, result="done_unverified", **kw):
        v = self.row()["version"]
        run = f"RUN-{v:08d}"
        self.store._start_run(self.id, v, run, self.ws, client="Codex",
                              execution=dict(role="executor", complexity="expert"), **kw)
        self.store._finish_run(self.id, run, result)
        return run

    def send(self, **kw):
        with patch("tribody.memory.background", return_value=("", {})):
            return dispatch_to_executor(self.store, "codex", "implement", self.ws, task_id=self.id,
                                        client="Codex", expected_version=self.row()["version"],
                                        complexity="expert", **kw)

    def test_discussion(self):
        self.assertNotIn("briefs", self.cli("--multiple"))
        self.assertNotIn("briefs", self.cli("--impact"))
        self.assertNotIn("briefs", self.cli("--direct", "--discuss", "--multiple", "--impact"))
        out = self.cli("--request", "teach distance", "--multiple", "--impact")
        self.assertEqual(set(out["briefs"]), {"A", "B"})
        for side in ("A", "B"):
            out = self.cli("--proposal", side, "--origin", "author " + side, "--original",
                           "idea " + side, "--reason", "fast")
            self.assertNotIn("idea", str(out["briefs"]))
        self.cli("--difference", "timing", "--recommend", "idea B", "--status", "suggested",
                 "--source", "Hub", "--basis", "easy", "--decision", "idea A")
        self.assertEqual(workflow.direction(self.row()), "")
        self.assertEqual(self.send()["state"], "workflow_decision_required")
        out = self.cli("--status", "delegated", "--scope", "one level", "--decision", "pause",
                       "--basis", "user delegated", "--source", "Gemini")
        self.assertFalse(out["workflow"]["paused"])
        self.assertNotIn("briefs", self.cli("--multiple", "--impact"))
        prompt = str(self.send()["argv"])
        self.assertIn("pause", prompt)
        self.assertIn("one level", prompt)
        for private in ("idea", "teach distance", "timing", "user delegated"):
            self.assertNotIn(private, prompt)
        self.assertIn("briefs", self.cli("--discuss"))

    def test_access_and_projection(self):
        self.cli("--request", "first", client="Gemini", ok=False)
        self.cli("--request", "first")
        self.cli("--request", "stale", version=1, ok=False)
        self.cli("--entry", "https://example.org", ok=False)
        self.cli("--decision", "plan", "--status", "confirmed", ok=False)
        with patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="1"):
            self.cli("--direct", ok=False)
        out = self.cli("--request", "second", "--sample")
        self.assertEqual(out["version"], 3)
        task = self.row()
        self.assertEqual(startup._scoped(self.store, "alpha", self.id)[3]["workflow"], out["workflow"])
        card = _public_task(task, card=True)
        self.assertNotIn("first", str(card))
        self.assertEqual(card["workflow"], out["workflow"])
        snap = dict(config={}, orbit={}, tasks=[card])
        cockpit.remote_summary(snap)
        self.assertNotIn("second", str(snap))
        self.assertIn("小样", workflow.direction(task))
        run = self.launch()
        self.assertTrue(self.cli()["workflow"]["paused"])
        self.assertEqual(self.send(creative="another")["state"], "workflow_decision_required")
        with self.assertRaisesRegex(ValueError, "decision_required"):
            self.launch()
        self.assertTrue(self.f.run_phase()["ok"])
        self.assertEqual(self.row()["run_id"], run)
        out = self.cli("--run-id", run, "--entry", "demo.html", "--how", "play", "--verified", "start")
        self.assertIn("result", out["workflow"])
        self.cli("--run-id", run, "--status", "confirmed", "--decision", "pause",
                 "--source", "user", "--basis", "picked A")
        self.launch(creative="next level")
        self.assertNotIn("result", self.cli()["workflow"])
        self.cli("--run-id", run, "--entry", "old", "--how", "play", "--verified", "start", ok=False)
        self.assertEqual(self.row()["rework_count"], 0)

    def test_sample_survives_direction_changes_until_delivery(self):
        confirm = ("--status", "confirmed", "--decision", "A", "--basis", "picked", "--source", "user")
        self.cli("--sample", *confirm)
        self.assertNotIn("decision", self.cli("--request", "revised")["workflow"])
        for args in (("--direct",), ("--pending", "choose"), ("--discuss",), confirm):
            self.assertTrue(self.cli(*args)["workflow"]["sample"])
        self.store.update_task(self.id, title="updated")
        self.assertNotIn("decision", self.cli()["workflow"])
        self.cli("--direct")
        self.launch("failed")
        self.assertIn("小样", workflow.direction(self.row()))
        self.launch()
        flow = self.cli()["workflow"]
        self.assertTrue(flow["paused"])
        self.assertNotIn("sample", flow)

    def test_resume_requires_current_run(self):
        self.cli("--direct")
        run = self.launch()
        for flag in ("--direct", "--sample"):
            self.cli("--pending", "choose")
            self.assertEqual(self.cli(flag, ok=False)["error"], "specify_current_run")
            self.assertEqual(self.cli(flag, "--run-id", "old", ok=False)["error"], "stale_workflow_run")
            self.assertTrue(self.cli()["workflow"]["paused"])
            self.assertFalse(self.cli(flag, "--run-id", run)["workflow"]["paused"])

    def test_issue_limits_and_resolution(self):
        self.launch("failed")
        self.launch()
        self.launch("timeout", issue="pause")
        self.assertEqual(self.row()["rework_count"], 0)
        self.launch(issue="pause")
        self.launch(auto_rework=True)
        self.launch()
        self.assertEqual(self.row()["rework_count"], 3)
        self.assertEqual(self.row()["auto_rework_count"], 1)
        self.assertEqual(self.send()["state"], "rework_review_required")
        with self.assertRaisesRegex(ValueError, "rework_review_required"):
            self.launch(auto_rework=True)
        for i in range(4):
            self.launch(creative="variation " + str(i))
        self.launch(issue="reset")
        self.assertEqual(self.send(issue="PAUSE")["state"], "rework_review_required")
        self.cli("--resolve", "pause", "--basis", "repeat passed")
        self.launch(issue="pause", auto_rework=True)
        self.assertEqual(self.row()["issue_counts"], dict(pause=1, reset=1))
        self.assertEqual(self.send(auto_rework=True)["state"], "automatic_retry_limit")
        with self.assertRaises(ValueError):
            self.store.update_task(self.id, rework_count=0)

    def test_plan_and_actual_policy(self):
        self.launch()
        self.assertEqual(self.send()["review_policy"]["required_blind"], 0)
        self.assertTrue(self.send(high_risk=True)["review_policy"]["required_compare"])
        plan = self.send(prepare_plan=True, issue="drive", blind_review=True)
        self.assertEqual(plan["review_policy"]["required_blind"], 1)
        options = dict(execute=True, plan_id=plan["plan_id"], expect_provider="Codex")
        with patch("subprocess.run", return_value=CompletedProcess([], 0, "", "")) as fake:
            for change in (dict(issue="other", blind_review=True), dict(issue="drive"),
                           dict(creative="new", blind_review=True)):
                self.assertEqual(self.send(**options, **change)["state"], "plan_mismatch")
            self.assertEqual(self.row()["rework_count"], 0)
            self.assertTrue(self.send(**options, issue="drive", blind_review=True)["ok"])
            self.assertFalse(self.send(**options, issue="drive", blind_review=True)["ok"])
            self.assertEqual(fake.call_count, 1)
        task = self.row()
        self.assertEqual(task["rework_count"], 1)
        self.assertEqual(review.policy(validation.current(task)), plan["review_policy"])
        self.assertEqual(_public_task(task, card=True)["review_progress"]["required_blind"], 1)

    def test_change_and_stale_plan(self):
        self.cli("--status", "confirmed", "--decision", "old", "--basis", "selected", "--source", "user")
        plan = self.send(prepare_plan=True)
        self.store.update_task(self.id, title="updated")
        self.assertNotIn("old", str(self.cli()["workflow"]))
        self.cli("--request", "revised")
        self.assertEqual(self.send()["state"], "workflow_decision_required")
        self.cli("--direct")
        self.assertEqual(self.send(execute=True, plan_id=plan["plan_id"], expect_provider="Codex")["state"],
                         "plan_mismatch")
        self.assertEqual(self.row()["rework_count"], 0)

    def pass_receipt(self):
        row = self.row()
        items = {key: dict(status="PASS", evidence="checked") for key in row["acceptance_plan"]["required_checks"]}
        path = self.f.root / (row["run_id"] + ".json")
        verify.create_receipt(self.ws, self.id, [], output_path=path, store=self.store, evidence=dict(items=items))
        self.assertEqual(verify.verify_receipt(path, store=self.store)["verdict"], "PASS")
        return path

    def assert_waiting(self):
        before = self.row()
        with self.assertRaisesRegex(ValueError, "小样待用户反馈.*" + before["run_id"]):
            self.store.update_task(self.id, status="done")
        self.assertEqual(self.row(), before)

    def test_sample_pass_needs_current_feedback(self):
        confirm = ("--status", "confirmed", "--decision", "accept", "--basis", "approved", "--source", "user")
        self.cli("--sample", "--pending", "custom", *confirm)
        run = self.launch()
        path = self.pass_receipt()
        before = path.read_bytes()
        self.assert_waiting()
        for args in (("--entry", "demo", "--how", "play", "--verified", "start"),
                     ("--direct",), ("--request", "rewrite"), ("--recommend", "A"),
                     ("--status", "suggested", "--decision", "A", "--source", "Hub", "--basis", "easy")):
            self.cli("--run-id", run, *args)
            self.assert_waiting()
        self.cli(*confirm, ok=False)
        self.cli("--run-id", run, *confirm)
        self.store.update_task(self.id, status="done")
        self.assertEqual(before, path.read_bytes())

    def test_resample_rejects_previous_feedback(self):
        self.cli("--sample")
        first = self.launch()
        self.pass_receipt()
        confirm = ("--status", "confirmed", "--decision", "A", "--basis", "picked", "--source", "user")
        self.cli("--run-id", first, "--sample", *confirm)
        self.assert_waiting()
        second = self.launch(creative="variant")
        self.assertEqual(self.cli("--run-id", first, *confirm, ok=False)["error"], "stale_workflow_run")
        self.assert_waiting()
        self.cli("--run-id", second, *confirm)
        with self.assertRaisesRegex(ValueError, "verify"):
            self.store.update_task(self.id, status="done")
        self.pass_receipt()
        self.store.update_task(self.id, status="done")

    def test_third_can_close(self):
        for _ in range(4):
            self.launch()
        self.assertEqual(self.row()["rework_count"], 3)
        path = self.pass_receipt()
        before = path.read_bytes()
        self.cli("--pending", "try it")
        self.store.update_task(self.id, status="done")
        self.assertEqual(before, path.read_bytes())
