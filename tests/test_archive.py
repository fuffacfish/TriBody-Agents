import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tribody import handover, orbit, startup
from tribody.__main__ import main
from tribody.store import TriBodyStore


class Archive(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = TriBodyStore(Path(tmp.name), initialize=False)
        env = patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="0")
        env.start()
        self.addCleanup(env.stop)
        common = dict(project="alpha", hub_provider="Gemini", version=4)
        self.old = dict(common, task_id="T-OLD", status="blocked", stage="execute", progress=40,
                        run_result="failed", run_id="RUN-A", receipt_verified=False,
                        handover=[dict(action="confirm", to="Codex")], events=[dict(detail="failure")])
        self.new = dict(common, task_id="T-NEW", status="done", receipt_verified=True)
        self.options = dict(client="Codex", expected_version=4, successor="T-NEW", reason=" replaced ")

    def seed(self, *rows):
        with self.store._task_write() as data:
            data[:] = rows

    def review_pair(self):
        from tribody import review
        root = self.store.data_dir / "alpha"
        root.mkdir()
        runs = self.store.data_dir / "runs"
        runs.mkdir(exist_ok=True)
        binding = dict(target="T-BASE", run="RUN-00000001", version="e"*64, run_version=1,
                       files={"a": "a"*64}, brief="b"*64, snapshot_hash="sha256:" + "c"*64)
        reports = {}
        for n, phase in enumerate(("blind", "compare"), 1):
            run = f"RUN-{n+1:08X}"
            (runs / (run + ".review")).write_text(phase, encoding="utf8")
            reports[phase] = dict(run_id=run, sha256=review.digest(phase), run_version=n,
                                  binding_hash=review.digest(binding))
        new = dict(self.new, status="review", stage="review", progress=88, receipt_verified=None,
                   run_id=run, run_version=2, run_result="done_unverified", workspace=str(root.resolve()),
                   reviews=reports, review_binding=binding, executor_mode="Codex",
                   created_at="2026-01-02T00:00:00Z", handover=self.old["handover"])
        old = dict(self.old, review_binding=dict(binding, snapshot_hash="sha256:" + "d"*64), executor_mode="Codex",
                   created_at="2026-01-01T00:00:00Z", run_id="RUN-00000004",
                   review_failure=review.diagnostic("RUN-00000004", "blind", "launch_failed"))
        return old, new

    def accept(self, new):
        from tribody import verify
        path = Path(tempfile.mkdtemp(dir=self.store.data_dir)) / "receipt.json"
        verify.create_receipt(Path(new["workspace"]), "T-NEW", [], output_path=path,
                              store=self.store, client="Codex", expected_version=4)
        verify.verify_receipt(path, store=self.store, client="Codex", expected_version=5)
        return next(t["version"] for t in self.store.get_tasks() if t["task_id"] == "T-NEW")

    def test_review_close_archives_only_matching_failures(self):
        old, new = self.review_pair()
        stalled = dict(old, task_id="T-STUCK", status="in_progress", run_result="timeout",
                       reviews={"blind": dict(run_id="RUN-00000006", sha256="f"*64)},
                       review_failure=dict(old["review_failure"], phase="compare", reason="timeout"))
        excluded = [dict(old, task_id=f"T-X{i}", **change) for i, change in enumerate([
            dict(project="other"), dict(project_id="other"), dict(active_run_id="RUN-A"),
            dict(handover=[]), dict(handover=[dict(action="prepare", version=4)]),
            dict(review_failure={}), dict(review_failure=["dirty"]), dict(version="4"),
            dict(run_result="timeout"), dict(created_at="2026-01-03T00:00:00Z"),
            dict(status="archived"), dict(review_binding=None), dict(review_binding={}),
            *(dict(review_binding=dict(old["review_binding"], **delta)) for delta in [
                dict(target="T-X"), dict(run="RUN-X"), dict(version=4), dict(run_version=2),
                dict(version="f"*64), dict(snapshot_hash="d"*64),
                dict(snapshot_hash="sha256:" + "g"*64), dict(snapshot_hash="sha256:" + "d"*63),
                dict(brief="a"*64), dict(files={"a": "b"*64})])])]
        self.seed(old, new, *excluded, stalled)
        with self.assertRaises(ValueError):
            self.store.update_task("T-NEW", client="Codex", expected_version=4, status="done")
        version = self.accept(new)
        self.assertEqual(self.store._task_rows()[0], old)
        with self.assertRaisesRegex(ValueError, "stale_task_version"):
            self.store.update_task("T-NEW", client="Codex", expected_version=4, status="done")
        out = self.store.update_task("T-NEW", client="Codex", expected_version=version, status="done")
        self.assertEqual(out["auto_archived_reviews"], ["T-OLD", "T-STUCK"])
        first, closed, *rest = self.store._task_rows()
        self.assertNotIn("auto_archived_reviews", closed)
        self.assertEqual(rest[:-1], excluded)
        for row, original in [(first, old), (rest[-1], stalled)]:
            self.assertEqual(row["archive"]["successor"], "T-NEW")
            self.assertEqual(row, dict(original, status="archived", version=5,
                                       archive=row["archive"], updated_at=row["archive"]["at"]))

    def test_matching_invalid_versions_do_not_archive(self):
        from tribody import review
        old, new = self.review_pair()
        for value in (True, 0, -1, "3", "a"*63, "A"*64, "g"*64, 3):
            with self.subTest(value=value):
                for row in (old, new):
                    row["review_binding"]["version"] = value
                for entry in new["reviews"].values():
                    entry["binding_hash"] = review.digest(new["review_binding"])
                self.seed(new, old)
                version = self.accept(new)
                out = self.store.update_task("T-NEW", client="Codex", expected_version=version, status="done")
                self.assertEqual(out["auto_archived_reviews"], ["T-OLD"] if value == 3 else [])

    def test_legacy_review_report_integrity_and_atomic_close(self):
        old, new = self.review_pair()
        for row in (old, new):
            del row["review_binding"]["snapshot_hash"], row["review_binding"]["run_version"]
        for entry in new["reviews"].values():
            del entry["binding_hash"], entry["run_version"]
        self.seed(new, old)
        version = self.accept(new)
        out = self.store.update_task("T-NEW", client="Codex", expected_version=version, status="done")
        self.assertEqual(out["auto_archived_reviews"], [])
        for row in (old, new):
            row["review_binding"]["version"] = 3
        self.seed(new, old)
        version = self.accept(new)
        before = self.store._task_rows()
        options = dict(client="Codex", expected_version=version, status="done")
        with patch("tribody.store._atomic_write_json", side_effect=OSError), self.assertRaises(OSError):
            self.store.update_task("T-NEW", **options)
        self.assertEqual(self.store._task_rows(), before)
        result = self.store.update_task("T-NEW", **options)
        self.assertEqual(result["auto_archived_reviews"], ["T-OLD"])

        self.seed(*before)
        (self.store.data_dir / "runs" / "RUN-00000002.review").write_text("changed", encoding="utf8")
        result = self.store.update_task("T-NEW", **options)
        self.assertEqual(result["auto_archived_reviews"], [])
        self.assertEqual(self.store._task_rows()[1], old)

    def test_retry_chain_and_incomplete_reports(self):
        old, new = self.review_pair()
        old["review_binding"] = new["review_binding"]
        retry = dict(old, task_id="T-R", review_retry_of="T-OLD", run_result="interrupted",
                     review_failure=dict(old["review_failure"], reason="interrupted"))
        new["review_retry_of"] = "T-R"
        for reports in ({"blind": new["reviews"]["blind"]},
                        dict(new["reviews"], compare=dict(new["reviews"]["compare"], run_id="RUN-00000009")),
                        new["reviews"]):
            self.seed(dict(new, reviews=reports), retry, old)
            version = self.accept(new)
            out = self.store.update_task("T-NEW", client="Codex", expected_version=version, status="done")
            self.assertEqual(out["auto_archived_reviews"], ["T-R", "T-OLD"] if reports == new["reviews"] else [])

    def test_failed_review_cannot_be_relabelled(self):
        self.seed(dict(self.old, review_failure={"run_id": "RUN-A"}))
        for status in ("in_progress", "review"):
            with self.assertRaisesRegex(ValueError, "review-show"):
                self.store.update_task("T-OLD", client="Codex", expected_version=4, status=status)
        self.assertEqual(self.store.get_tasks()[0]["status"], "blocked")

    def test_close_keeps_historical_reviews_without_second_closure(self):
        child = dict(self.new, status="review", stage="review", progress=88, receipt_verified=None,
                     review_binding=dict(target="T-OLD", run="RUN-A"))
        self.seed(dict(self.old, status="review", stage="review", run_result="done_unverified"),
                  child, dict(child, task_id="T-OTHER", review_binding=dict(target="T-OLD", run="RUN-B")))
        with patch("tribody.verify.require_verified") as gate:
            result = self.store.update_task("T-OLD", client="Codex", expected_version=4, status="done")
        gate.assert_called_once()
        self.assertNotIn("pending_reviews", result)
        self.assertNotIn("pending_reviews", self.store.get_tasks()[0])
        self.assertEqual(self.store.get_tasks()[1], child)

    def test_cli_and_terminal_state(self):
        self.seed(self.old, self.new)
        with redirect_stdout(io.StringIO()) as output:
            rc = main(["--data-dir", str(self.store.data_dir), "task", "archive", "T-OLD",
                       "--expected-version", "4", "--client", "Codex", "--successor", "T-NEW",
                       "--reason", "replaced"])
        self.assertEqual(rc, 0, output.getvalue())
        record = json.loads(output.getvalue())["archive"]
        self.assertTrue(record.pop("at"))
        self.assertEqual(record, dict(from_status="blocked", client="Codex", reason="replaced", successor="T-NEW"))
        old, new = self.store.get_tasks()
        self.assertEqual(new["version"], 4)
        self.assertEqual(old, dict(self.old, status="archived", version=5, updated_at=old["updated_at"],
                                   archive=old["archive"]))
        for status in ("in_progress", "done", "blocked"):
            with self.assertRaisesRegex(ValueError, "task_archived"):
                self.store.update_task("T-OLD", client="Codex", expected_version=5, status=status)
        with self.assertRaisesRegex(ValueError, "task_archived"):
            self.store._start_run("T-OLD", 5, "RUN-B", self.store.data_dir, client="Codex")
        with self.assertRaisesRegex(ValueError, "task_archived"):
            self.store.record_dispatch("hub", "executor", "retry", task_id="T-OLD")
        with self.assertRaisesRegex(ValueError, "task_archived"):
            handover.execute(self.store, SimpleNamespace(action="cancel", default=False, task_id="T-OLD",
                                                        client="Codex", expected_version=5))
        self.assertEqual(self.store.get_tasks()[0], old)
        with self.assertRaisesRegex(ValueError, "unknown_or_duplicate_task"):
            startup._scoped(self.store, "alpha", "T-OLD")
        view = orbit.project_orbit(dict(tasks=[old], is_demo=True,
            sessions=[dict(task_id="T-OLD", role="executor", status="running", session_id="RUN-A")],
            dispatches=[dict(task_id="T-OLD", source="hub", target="executor", status="active")]))
        self.assertNotIn("T-OLD", json.dumps(view))

    def test_rejections_leave_ledger_intact(self):
        cases = [(dict(self.old, **change), self.new, {}) for change in (
            dict(status="review"), dict(active_run_id="RUN-A"), dict(run_result="running"))]
        cases += [(self.old, dict(self.new, **change), {}) for change in (
            dict(project="beta"), dict(project_id="different"), dict(status="review"),
            dict(receipt_verified=False), dict(receipt_verified=1), dict(active_run_id="RUN-B"))]
        cases += [(self.old, self.new, change) for change in (
            dict(expected_version=3), dict(client="Gemini"), dict(reason=" "), dict(successor="T-OLD"),
            dict(successor="missing"), dict(client=None), dict(expected_version=None))]
        for old, new, change in cases:
            self.seed(old, new)
            with self.subTest(old=old, new=new, change=change), self.assertRaises(ValueError):
                self.store.archive_task("T-OLD", **dict(self.options, **change))
            self.assertEqual(self.store._task_rows(), [old, new])
        with self.assertRaises(ValueError):
            self.store.update_task("T-OLD", client="Codex", expected_version=4, status="archived")

    def test_child_and_duplicate_successor(self):
        self.seed(self.old, self.new)
        with patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="1"), self.assertRaises(ValueError):
            self.store.archive_task("T-OLD", **self.options)
        self.seed(self.old, self.new, self.new)
        with self.assertRaisesRegex(ValueError, "invalid_successor"):
            self.store.archive_task("T-OLD", **self.options)

    def test_review_binding(self):
        binding = dict(target="T-WORK", run="RUN-C", run_version=1)
        self.old.update(review_binding=binding, reviews=dict(blind=dict(sha256="abc")))
        for other in (None, dict(binding, target="T-X"), dict(binding, run="RUN-X"), dict(binding, run_version=2)):
            self.seed(self.old, dict(self.new, review_binding=other))
            with self.assertRaisesRegex(ValueError, "review_successor_mismatch"):
                self.store.archive_task("T-OLD", **self.options)
        self.seed(self.old, dict(self.new, review_binding=binding))
        archived = self.store.archive_task("T-OLD", **self.options)
        self.assertEqual(archived["reviews"], self.old["reviews"])
