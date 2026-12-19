import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from subprocess import CompletedProcess, TimeoutExpired

from tribody import memory, review, validation, verify
from tribody.store import TriBodyStore


class Acceptance(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.ws = self.root / "projects" / "alpha"
        self.ws.mkdir(parents=True)
        self.src = self.ws / "calc.py"
        self.src.write_text("old", encoding="utf8")
        self.store = TriBodyStore(self.root / "state", initialize=False)
        p = patch.object(memory, "ROOT", self.root)
        p.start()
        self.addCleanup(p.stop)
        task = self.store.create_task("test", project="alpha")
        self.id = task["task_id"]
        self.good = dict(items={k: dict(status="PASS", evidence="observed 3")
                                for k in task["acceptance_plan"]["required_checks"]})
        self.n = 0

    def test_store_snapshot_filters_only_runtime_paths(self):
        for root in (self.store.data_dir, self.root):
            with self.subTest(root=root):
                folder = self.store.data_dir
                lock = folder / "custom.lock"
                lock.write_text("one", encoding="utf8")
                (folder / "source.py").write_text("pass", encoding="utf8")
                manifest = {}
                digest, count = verify.snapshot_hash(root, store=self.store, manifest=manifest)
                self.assertEqual(count, len(manifest))
                self.assertIn(lock.relative_to(root).as_posix(), manifest)
                self.assertIn((folder / "source.py").relative_to(root).as_posix(), manifest)
                for name in ("tasks.lock", "tasks.json"):
                    self.assertNotIn((folder / name).relative_to(root).as_posix(), manifest)
                lock.write_text("two", encoding="utf8")
                self.assertNotEqual(digest, verify.snapshot_hash(root, store=self.store)[0])

    def run_task(self, complexity="normal"):
        execution = dict(role="executor", complexity=complexity) if complexity else None
        self.store._start_run(self.id, 1, "RUN-12345678", self.ws, execution=execution)
        self.src.write_text("new", encoding="utf8")
        self.store._finish_run(self.id, "RUN-12345678", "done_unverified")

    def current(self):
        return next(t for t in self.store.get_tasks() if t["task_id"] == self.id)

    def control(self):
        row = self.current()
        if review.attempts(row):
            return dict(client=row["hub_provider"], expected_version=row["version"])
        return {}

    def check(self, evidence=None, commands=None, **kw):
        self.n += 1
        self.path = self.root / str(self.n)
        verify.create_receipt(self.ws, self.id, commands or [], output_path=self.path,
                              store=self.store, evidence=evidence, **kw, **self.control())
        return verify.verify_receipt(self.path, store=self.store, **self.control())

    def close(self):
        self.store.update_task(self.id, status="done", **self.control())

    def test_legacy(self):
        self.run_task(None)
        self.assertEqual(self.check()["verdict"], "PASS")
        self.close()

    def test_concurrent_change(self):
        self.run_task()
        def change(argv, **kw):
            self.store.update_task(self.id, notes="new request")
            return CompletedProcess(argv, 0, "", "")
        with patch("subprocess.run", side_effect=change), self.assertRaises(ValueError):
            self.check(self.good, ["python -m unittest"])
        with self.assertRaises(ValueError):
            self.close()

    def test_receipt_replacement(self):
        self.run_task()
        self.check(self.good)
        old = self.path.read_bytes()
        self.check()
        self.path.write_bytes(old)
        with self.assertRaises(ValueError):
            verify.verify_receipt(self.path, store=self.store)
        with self.assertRaises(ValueError):
            self.close()

    def test_copy_tamper(self):
        self.run_task()
        entry = validation.deliver(self.store, self.id, 3, ["calc.py"], [])
        self.check(self.good, delivery=entry["id"])
        copy = validation.location(self.store, entry["id"]) / "calc.py"
        copy.chmod(0o600)
        copy.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.close()

    def test_history(self):
        self.run_task()
        self.assertEqual(self.check()["verdict"], "PENDING")
        with self.assertRaises(ValueError):
            self.close()
        with self.assertRaises(ValueError):
            validation.deliver(self.store, self.id, 3, ["calc.py"], [])
        issue = self.check(dict(self.good, major=["bug"]))
        self.assertEqual(issue["verdict"], "FAIL")
        self.assertEqual(self.check(self.good)["verdict"], "PENDING")
        self.assertEqual(verify.verify_receipt(self.path, store=self.store)["verdict"], "PENDING")
        with self.assertRaises(ValueError):
            self.close()
        fix = dict(receipt_id=issue["receipt_id"], index=0, action="fixed", evidence="calc regression passed")
        corrected = dict(self.good, major_resolutions=[fix])
        with patch("subprocess.run", side_effect=TimeoutExpired("test", 1)):
            self.assertEqual(self.check(corrected, ["python -m unittest"])["verdict"], "PENDING")
        self.assertEqual(self.check(self.good)["verdict"], "PENDING")
        self.assertEqual(self.check(corrected)["verdict"], "PASS")
        self.src.write_text("edited", encoding="utf8")
        with self.assertRaises(ValueError):
            self.close()
        history = validation.history(self.store, self.id)["RUN-12345678"]["history"]
        self.assertEqual(len(history), 6)
        self.assertEqual(history[-1]["receipt"]["major_resolutions"], [fix])
        self.assertEqual(history[-1]["receipt"]["applicability"], "STALE")
        self.assertEqual(history[-1]["checks"][0]["verdict"], "PASS")
        self.check(self.good)
        self.close()

    def test_major_across_runs(self):
        self.run_task()
        delivery = validation.deliver(self.store, self.id, 3, ["calc.py"], [])
        first = self.check(dict(self.good, major=["bug", "bug"]), delivery=delivery["id"])
        version = self.store.get_tasks()[0]["version"]
        run = "RUN-00000001"
        self.store._start_run(self.id, version, run, self.ws, execution=dict(role="executor", complexity="normal"))
        self.src.write_text("fixed", encoding="utf8")
        self.store._finish_run(self.id, run, "done_unverified")
        fix = dict(receipt_id=first["receipt_id"], index=0, action="fixed", evidence="calc test passed")
        ruling = dict(fix, index=1, action="adjudicated", evidence="duplicate of first finding")
        for rows in ([], [fix], [fix, dict(ruling, evidence=" ")], [fix, dict(ruling, action="FAIL")],
                     [fix, dict(ruling, receipt_id="unknown")]):
            self.assertEqual(self.check(dict(self.good, major_resolutions=rows))["verdict"], "PENDING")
        corrected = dict(self.good, major_resolutions=[fix, ruling])
        with patch("subprocess.run", return_value=CompletedProcess([], 1, "", "failed")):
            self.assertEqual(self.check(corrected, ["python -m unittest"])["verdict"], "FAIL")
        self.assertEqual(self.check(self.good)["verdict"], "PENDING")
        with self.assertRaises(ValueError):
            self.close()
        self.assertEqual(self.check(corrected)["verdict"], "PASS")
        with patch.object(validation.uuid, "uuid4") as uid:
            uid.return_value.hex = "a" * 32
            again = dict(fix, receipt_id=uid.return_value.hex)
            self.assertEqual(self.check(dict(self.good, major=["bug"], major_resolutions=[again]))["verdict"], "FAIL")
        self.assertEqual(self.check(corrected)["verdict"], "PENDING")
        self.assertEqual(self.check(dict(self.good, major_resolutions=[again]))["verdict"], "PASS")
        self.close()

    def test_copy(self):
        self.run_task()
        for name in ("../calc.py", "data/x", "config.json"):
            with self.assertRaises(ValueError):
                validation.deliver(self.store, self.id, 3, [name], [])
        entry = validation.deliver(self.store, self.id, 3, ["calc.py"], [])
        self.src.write_text("user", encoding="utf8")

        def command(argv, cwd, **kw):
            self.assertEqual((Path(cwd)/"calc.py").read_text(), "new")
            return CompletedProcess(argv, 0, "", "")

        with patch("subprocess.run", side_effect=command):
            out = self.check(self.good, ["python -m unittest"], delivery=entry["id"])
        self.assertEqual((out["verdict"], out["applicability"]), ("PASS","STALE"))
        self.assertEqual(self.src.read_text(), "user")
        with self.assertRaises(ValueError):
            self.close()

    def test_waivers(self):
        self.run_task()
        waiver = dict(status="WAIVED", safety=False, reason="accepted by user")
        items = self.good["items"]
        items["optional:polish"] = waiver
        with self.assertRaises(ValueError):
            self.check(self.good)
        self.assertEqual(self.check(self.good, authorize=True)["verdict"], "PASS")
        items[next(iter(items))] = waiver
        with self.assertRaises(ValueError):
            self.check(self.good, authorize=True)

    def fixture(self):
        try:
            from .test_review import Review
        except ImportError:
            from test_review import Review
        fixture = Review()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.store, self.ws, self.src = fixture.store, fixture.ws, fixture.src
        return fixture

    def test_dispatch(self):
        from tribody.executor import dispatch_to_executor
        from tribody.server import _public_task
        fixture = self.fixture()
        fixture.task = self.store.create_task("edit", project="alpha")["task_id"]
        def send(**kw):
            return dispatch_to_executor(self.store, "codex", "edit calc", self.ws,
                task_id=fixture.task, expected_version=1, client=fixture.client,
                complexity="normal", **kw)
        with patch("tribody.memory.background", return_value=("", {})), patch(
                "subprocess.run", return_value=CompletedProcess([], 0, "", "")):
            plan = send(prepare_plan=True)
            self.assertTrue(plan["ok"], plan)
            out = send(execute=True, plan_id=plan["plan_id"], expect_provider="Codex")
            self.assertTrue(out["ok"], out)
        row = next(t for t in self.store.get_tasks() if t["task_id"] == fixture.task)
        self.assertNotIn("validation", _public_task(row))
        state = validation.current(row)
        self.assertIn("calc.py", state["before"])
        self.assertEqual(state["complexity"], "normal")
        self.assertGreaterEqual(state["development_seconds"], 0)

    def respond(self):
        self.good["responses"] = {
            e["run_id"]: dict(sha256=e["sha256"], items={"R1": "verified boundary"})
            for e in review.references(review.batch(review.attempts(self.current())))}

    def review_fixture(self, complexity, title="test"):
        fixture = self.fixture()
        self.id = fixture.task = self.store.create_task(title, project="alpha")["task_id"]
        # Exercise upgrade compatibility with an unversioned plan throughout these review tests.
        with self.store._task_write() as rows:
            rows[0]["acceptance_plan"].pop("review_version")
            rows[0]["acceptance_plan"].pop("blind_review")
        self.good["items"] = {k: dict(status="PASS", evidence="checked")
                              for k in self.current()["acceptance_plan"]["required_checks"]}
        self.run_task(complexity)
        self.src.write_bytes(b"def positive(x): return x >= 0")
        return fixture

    def test_normal_review_progress(self):
        f = self.review_fixture("normal", "复杂")
        with self.store._task_write() as rows:
            row = rows[0]
            for plan in (row["acceptance_plan"], validation.current(row)["plan"]):
                plan["review_hint"] = "建议独立快速复核"
            validation.current(row)["plan_version"] = verify._digest(row["acceptance_plan"])
        self.assertEqual(self.check(self.good)["verdict"], "PASS")
        self.assertTrue(f.run_phase()["ok"])
        self.assertIsNone(self.current()["receipt_verified"])
        with self.assertRaises(ValueError):
            self.close()
        self.assertEqual(self.check(self.good)["verdict"], "PENDING")
        self.store.update_task(self.id, progress=80, **self.control())
        self.assertTrue(f.run_phase("compare")["ok"])
        self.respond()
        self.src.write_text("changed")
        self.assertEqual(self.check(self.good)["verdict"], "PENDING")
        self.src.write_bytes(b"def positive(x): return x >= 0")
        self.assertEqual(self.check(self.good)["verdict"], "PASS")
        with self.assertRaisesRegex(ValueError, "review_requires_client"):
            self.store.update_task(self.id, status="done")
        self.close()

    def test_complex_review_progress(self):
        f = self.review_fixture("complex")
        self.assertEqual(self.check(self.good)["verdict"], "PENDING")
        self.assertTrue(f.run_phase()["ok"])
        self.respond()
        self.assertEqual(self.check(self.good)["verdict"], "PASS")
        self.close()
        self.assertEqual(self.current()["status"], "done")

    def test_review_requirements_changed(self):
        f = self.review_fixture("complex")
        for field in ("title", "notes"):
            self.assertTrue(f.run_phase()["ok"])
            self.respond()
            self.assertEqual(self.check(self.good)["verdict"], "PASS")
            self.store.update_task(self.id, **{field: "hidden " + field}, **self.control())
            view = f.cli("review-show", self.id)
            self.assertEqual(view["applicability"], "STALE")
            self.assertFalse(f.send("compare")["ok"])
            self.assertEqual(self.check(self.good)["verdict"], "PENDING")
        self.assertTrue(f.run_phase()["ok"])
        self.assertNotIn("hidden", str(review.attempts(self.current())))

    def test_corrupt_report_restart_with_reason(self):
        f = self.review_fixture("simple", "正式发布")
        first = f.run_phase()
        self.assertTrue(first["ok"])
        path = self.store.data_dir / "runs" / (first["run_id"] + ".review")
        path.write_bytes(b"changed")
        for phase in ("blind", "compare"):
            self.assertFalse(f.send(phase, prepare_plan=True)["ok"])
        f.brief += " Re-review because the previous report failed integrity verification."
        self.assertFalse(f.send("compare")["ok"])
        blind = f.run_phase()
        self.assertTrue(blind["ok"])
        self.respond()
        self.assertEqual(self.check(self.good)["verdict"], "PENDING")
        compare = f.run_phase("compare")
        self.assertTrue(compare["ok"])
        self.respond()
        self.assertEqual(set(self.good["responses"]), {blind["run_id"], compare["run_id"]})
        self.assertEqual(self.check(self.good)["verdict"], "PASS")
        view = f.cli("review-show", self.id)
        self.assertEqual(view["execution_run"], "RUN-12345678")
        self.assertEqual([e["run_id"] for e in view["attempts"]],
                         [first["run_id"], blind["run_id"], compare["run_id"]])
        self.assertEqual(path.read_bytes(), b"changed")
        with self.assertRaises(ValueError):
            review.completed(self.store, view["attempts"][0])

    def test_legacy_review_progress(self):
        f = self.review_fixture("complex")
        task = self.current()
        binding, _ = review.material(self.store, self.ws, task, ["calc.py"], review.digest("brief"))
        binding["version"] = 3
        binding.pop("requirements_hash")
        legacy = self.store.create_task("legacy", project="alpha")
        directory = self.store.data_dir / "runs"
        directory.mkdir(exist_ok=True)
        reports = {}
        for i, phase in enumerate(("blind", "compare"), 1):
            run = f"RUN-1000000{i}"
            (directory / (run + ".review")).write_text(phase)
            reports[phase] = dict(run_id=run, run_version=i, binding_hash=review.digest(binding),
                                  sha256=review.digest(phase))
        with self.store._task_write() as rows:
            rows[0].update(review_binding=binding, reviews=reports, run_id=run,
                           run_version=2, status="review", stage="review", run_result="done_unverified")
        self.assertEqual(f.cli("review-show", legacy["task_id"])["reports"]["blind"]["body"], "blind")
        self.good.update(review_task=legacy["task_id"], responses={})
        self.assertEqual(self.check(self.good)["verdict"], "PENDING")
        self.good["responses"] = {e["sha256"]: "addressed" for e in reports.values()}
        self.assertEqual(self.check(self.good)["verdict"], "PASS")
        self.close()
        self.assertEqual(self.store.get_tasks()[0]["status"], "review")

    def test_review(self):
        f = self.review_fixture("expert")
        self.assertEqual(self.check(self.good)["verdict"], "PENDING")
        self.assertTrue(f.run_phase()["ok"])
        self.assertTrue(f.run_phase("compare")["ok"])
        self.respond()
        self.assertEqual(self.check(self.good)["verdict"], "PASS")
        run = review.attempts(self.current())[-1]["run_id"]
        (self.store.data_dir / "runs" / (run + ".review")).write_text("changed")
        with self.assertRaises(ValueError):
            self.close()

    def test_cli_delivery(self):
        import io
        import json
        from contextlib import redirect_stdout
        from tribody.__main__ import main

        def cli(*args, code=0):
            output = io.StringIO()
            with redirect_stdout(output):
                rc = main(["--data-dir", str(self.store.data_dir), "verify", *args])
            self.assertEqual(rc, code, output.getvalue())
            return json.loads(output.getvalue())

        self.run_task()
        dep = self.ws / "test_demo.py"
        dep.write_bytes(b"pass")
        evidence = self.root / "items.json"
        evidence.write_text(json.dumps(self.good), encoding="utf8")
        receipt = str(self.root / "receipt.json")
        client = self.store.get_tasks()[0]["hub_provider"]
        entry = cli("deliver", "--task-id", self.id, "--expected-version", "3", "--client", client,
                    "--file", "calc.py", "--dependency", dep.name)
        cli("create", "--workspace", str(self.ws), "--task-id", self.id, "--expected-version", "4",
            "--delivery", entry["id"], "--out", receipt, "--evidence", str(evidence), "--client", client)
        self.assertEqual(cli("check", receipt, "--client", client)["verdict"], "PASS")
        (self.ws / "other.py").write_bytes(b"pass")
        with self.assertRaises(ValueError):
            self.close()
        result = cli("check", receipt, "--client", client, code=1)
        self.assertEqual((result["verdict"], result["applicability"]), ("PASS", "STALE"))
        for expected in ("CURRENT", "STALE"):
            run = cli("history", "--task-id", self.id)["RUN-12345678"]
            for item in (run["deliveries"][entry["id"]], run["history"][0]["receipt"]):
                self.assertEqual(item["scope_applicability"], expected)
                self.assertEqual(item["applicability"], "STALE")
            dep.write_bytes(b"changed")

    def test_strengthened_plan(self):
        self.run_task()
        self.check(self.good)
        self.store.update_task(self.id, notes="production release")
        with self.assertRaisesRegex(ValueError, "redispatch"):
            self.close()
        with self.assertRaisesRegex(ValueError, "redispatch"):
            self.check(self.good)

    def test_command_failure_and_stale(self):
        self.run_task()
        with patch("subprocess.run", return_value=CompletedProcess([], 1, "", "")):
            result = self.check(self.good, ["python -m unittest"])
        self.assertEqual((result["verdict"], result["error"]), ("FAIL", "verification_command_failed"))
        self.src.write_bytes(b"changed")
        with patch("subprocess.run", side_effect=AssertionError):
            result = verify.verify_receipt(self.path, store=self.store)
        self.assertEqual((result["verdict"], result["error"]), ("PENDING", "snapshot_stale"))

    def test_replacement_review(self):
        f = self.review_fixture("complex")
        self.assertTrue(f.run_phase()["ok"])
        self.respond()
        self.assertEqual(self.check(self.good)["verdict"], "PASS")
        run = "RUN-77777777"
        self.store._start_run(self.id, self.current()["version"], run, self.ws, client=f.client,
                              execution=dict(role="executor", complexity="complex"))
        self.store._finish_run(self.id, run, "done_unverified")
        old = f.cli("review-show", self.id, "--run-id", "RUN-12345678")
        self.assertFalse(old["current_run"])
        self.assertEqual(old["reports"]["blind"]["body"], "boundary zero defect")
        self.assertEqual(self.check(self.good)["verdict"], "PENDING")
        self.assertTrue(f.run_phase()["ok"])
        self.assertEqual(self.check(self.good)["verdict"], "PENDING")
        self.respond()
        self.assertEqual(self.check(self.good)["verdict"], "PASS")

    def test_high_risk(self):
        f = self.review_fixture("simple", "正式发布")
        from tribody.server import _public_task
        self.assertEqual(self.current()["acceptance_plan"]["level"], "L3")
        progress = _public_task(self.current(), card=True)["review_progress"]
        self.assertEqual((progress["blind"], progress["required_blind"], progress["required_compare"]),
                         (0, 1, True))
        self.assertTrue(f.run_phase()["ok"])
        self.respond()
        self.assertEqual(self.check(self.good)["verdict"], "PENDING")
        self.assertFalse(f.send("blind")["ok"])
        self.assertTrue(f.run_phase("compare")["ok"])
        self.assertNotEqual(*(c.kwargs["cwd"] for c in f.mock.call_args_list))
        self.assertEqual(f.mock.call_args.kwargs["input"].count("boundary zero defect"), 1)
        self.assertEqual(self.check(self.good)["verdict"], "PENDING")
        self.respond()
        self.assertEqual(self.check(self.good)["verdict"], "PASS")
        self.close()
        self.assertEqual(self.current()["status"], "done")

    def test_tampered_comparison_reference(self):
        f = self.review_fixture("simple", "正式发布")
        self.assertTrue(f.run_phase()["ok"])
        self.assertTrue(f.run_phase("compare")["ok"])
        self.respond()
        self.assertEqual(self.check(self.good)["verdict"], "PASS")
        with self.store._task_write() as rows:
            blind, compare = review.attempts(rows[0])
            self.assertEqual(compare["blind_refs"], review.references([blind]))
            compare["blind_refs"][0]["run_id"] = "RUN-00000000"
            compare["proof"] = review.digest({k: v for k, v in compare.items() if k != "proof"})
        with self.assertRaises(ValueError):
            self.close()
        self.assertEqual(self.check(self.good)["verdict"], "PENDING")
