import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tribody import acceptance, memory, validation, verify
from tribody.cockpit import project_view
from tribody.store import TriBodyStore


class Phase4Joint(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.ws = self.root / "projects" / "alpha"
        self.ws.mkdir(parents=True)
        root = patch.object(memory, "ROOT", self.root)
        root.start()
        self.addCleanup(root.stop)
        self.store = TriBodyStore(self.root / "state", initialize=False)
        self.src = self.ws / "output.txt"

    def prepare(self, title, complexity, level, check, *, legacy=False):
        task = self.store.create_task(title, project="alpha", complexity=complexity, budget_minutes=1)
        self.tid = task["task_id"]
        plan = task["acceptance_plan"]
        if legacy:
            with self.store._task_write() as rows:
                rows[0]["acceptance_plan"].pop("review_version")
                rows[0]["acceptance_plan"].pop("blind_review")
        self.assertEqual((plan["level"], plan["budget_seconds"]), (level, 60))
        self.assertIn(check, plan["required_checks"])
        self.items = {k: dict(status="PASS", evidence="离线样例") for k in plan["required_checks"]}
        run = "RUN-12345678"
        self.store._start_run(self.tid, task["version"], run, self.ws,
                              execution=dict(role="executor", provider="Codex", complexity=complexity))
        self.src.write_text("初稿", encoding="utf-8")
        self.store._finish_run(self.tid, run, "done_unverified")
        view = self.view()
        self.assertTrue(view["eligible"])
        for key, value in view["plan"].items():
            self.assertEqual(value, plan[key])

    def view(self):
        before = self.store.get_tasks()
        data = project_view(self.store, dict(view="receipt", id=self.tid))
        self.assertEqual(before, self.store.get_tasks())
        return data

    def check(self, seconds, verdict, remaining=(), delivery=None):
        path = self.root / f"receipt-{seconds}.json"
        verify.create_receipt(self.ws, self.tid, [], output_path=path, store=self.store,
                              evidence=dict(items=self.items, remaining=list(remaining)), delivery=delivery)
        receipt = json.loads(path.read_text(encoding="utf-8"))
        if delivery is not None:
            self.assertEqual(receipt["delivery"], delivery)
        with patch("time.monotonic", side_effect=[100, 100 + seconds]):
            result = verify.verify_receipt(path, store=self.store)
        self.assertEqual(result["verdict"], verdict)
        view = self.view()
        row = view["rows"][0]
        self.assertEqual(row["plan"], view["plan"])
        self.assertIs(row["delivery"], bool(delivery))
        self.assertEqual(row["version"], receipt["task_version"])
        self.assertTrue(row["current"])
        self.assertEqual((row["result"], row["elapsed"], row["over"], row["remaining"]),
                         (verdict, seconds, seconds >= 60, len(remaining)))
        return row

    def test_mechanical_draft_needs_review_even_with_complete_items(self):
        self.prepare("复杂机械初版", "complex", "L0", "核对尺寸和装配干涉", legacy=True)
        row = self.check(20, "PENDING")
        self.assertEqual(row["reviews"], 0)
        self.assertIn("待主控判断", acceptance.progress(row["plan"], row["elapsed"], row["remaining"]))
        with self.assertRaisesRegex(ValueError, "^Run verify create and verify check before closing$"):
            self.store.update_task(self.tid, status="done")

    def test_new_mechanical_draft_optional_review(self):
        self.prepare("复杂机械初版", "expert", "L0", "核对尺寸和装配干涉")
        self.check(20, "PASS")
        self.store.update_task(self.tid, status="done")

    def frontend_pass(self):
        self.prepare("简单网站前端精修", "simple", "L2", "浏览器实际操作验证")
        version = self.store.get_tasks()[0]["version"]
        entry = validation.deliver(self.store, self.tid, version, [self.src.name], [])
        copy = validation.location(self.store, entry["id"]) / self.src.name
        self.assertEqual(copy.read_bytes(), self.src.read_bytes())
        early = self.check(59, "PENDING", ["补查窄屏布局"], entry["id"])
        self.assertEqual(acceptance.progress(early["plan"], early["elapsed"], early["remaining"]), "继续验收")
        row = self.check(60, "PENDING", ["补查窄屏布局"], entry["id"])
        self.assertEqual(acceptance.progress(row["plan"], row["elapsed"], row["remaining"]), "待补验")
        with self.assertRaisesRegex(ValueError, "^Run verify create and verify check before closing$"):
            self.store.update_task(self.tid, status="done")
        passed = self.check(61, "PASS", delivery=entry["id"])
        self.assertFalse(self.view()["eligible"])
        return copy, [passed, row, early]

    def test_frontend_pass_allows_closure(self):
        self.frontend_pass()
        self.store.update_task(self.tid, status="done")
        self.assertEqual(self.store.get_tasks()[0]["status"], "done")

    def test_frontend_delivery_budget_and_history(self):
        copy, expected = self.frontend_pass()
        self.assertEqual(len({r["version"] for r in expected}), 3)

        def history():
            rows = self.view()["rows"]
            self.assertEqual([r["elapsed"] for r in rows], [61, 60, 59])
            for key in ("version", "result", "snapshot"):
                self.assertEqual([r[key] for r in rows], [r[key] for r in expected])
            return rows

        before = history()
        self.assertEqual([r["current"] for r in before], [True, False, False])
        self.assertFalse(any(r["stale"] for r in before))
        self.src.write_text("改稿", encoding="utf-8")
        self.assertEqual(copy.read_text(encoding="utf-8"), "初稿")
        rows = history()
        self.assertTrue(all(r["stale"] and not r["current"] for r in rows))
        with self.assertRaisesRegex(ValueError, "^Workspace changed after verification$"):
            self.store.update_task(self.tid, status="done")
