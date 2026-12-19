import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from tribody import acceptance as a
from tribody.__main__ import main
from tribody.server import make_handler
from tribody.store import TriBodyStore


class AcceptanceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = TriBodyStore(self.root)

    def test_semantics(self):
        for i, titles in enumerate((("初版我自己改", "复杂机械初版"), ("先跑起来就行",),
                                    ("前端精修", "网站小改", "正式课件"), ("正式发布", "封版", "关键升级"))):
            for title in titles:
                self.assertEqual(a.plan(self.store, title)["level"], f"L{i}")
        self.assertIn("按需", a.plan(self.store, "复杂机械初版", complexity="normal")["review_hint"])
        self.assertIn("浏览器实际操作验证", a.plan(self.store, "网站初版")["required_checks"])

    def test_review_policy(self):
        for complexity in ("simple", "normal", "complex", "expert"):
            self.assertEqual(a.review_policy("L1", complexity), dict(required_blind=0, required_compare=False))
            self.assertEqual(a.review_policy("L1", complexity, blind_review=True),
                             dict(required_blind=1, required_compare=False))
            self.assertEqual(a.review_policy("L1", complexity, version=1),
                             dict(required_blind=int(complexity in ("complex", "expert")), required_compare=False))
            for level, explicit in (("L3", False), ("L1", True)):
                self.assertEqual(a.review_policy(level, complexity, explicit),
                                 dict(required_blind=1, required_compare=True))

    def test_intent(self):
        for title, level in (("不要正式发布，只做初版", "L0"), ("页面布局", "L2"), ("机械装配", "L2"),
                             ("不要正式发布，但要修复安全漏洞", "L3"), ("发布正式版", "L3")):
            self.assertEqual(a.plan(self.store, title)["level"], level)
        self.assertEqual(a.plan(self.store, "初版", delivery_type="release", acceptance_level="L0")["level"], "L3")

    def test_preferences(self):
        s = self.store
        a.preference(s, delivery="网站", action="set", level="L0")
        self.assertEqual(a.plan(s, "网站")["level"], "L0")
        a.preference(s, project="foo", action="set", level="L1")
        self.assertEqual(a.plan(s, "网站", "foo")["level"], "L1")
        self.assertEqual(a.plan(s, "网站", "foo", acceptance_level="L2")["level"], "L2")
        self.assertEqual(a.plan(s, "正式发布", "foo", acceptance_level="L0")["level"], "L3")
        with patch.object(a, "bind_task", return_value={"project_id": "one"}):
            self.assertIsNone(a.preference(s, project="foo"))
            a.preference(s, project="foo", action="set", level="L3")
            self.assertEqual(a.preference(s, project="renamed"), "L3")
        a.preference(s, project="foo", action="clear")
        self.assertIsNone(a.preference(s, project="foo"))

    def test_budget(self):
        for bad in (True, 0, 61, 1.5, "1"):
            with self.assertRaises(ValueError):
                a.plan(self.store, "x", budget_minutes=bad)
        for minutes in (1, 60):
            plan = a.plan(self.store, "封版", budget_minutes=minutes)
            self.assertEqual(a.progress(plan, minutes * 60, 1), "待补验")
            self.assertIn("已完成", a.progress(plan, minutes * 60, 0))
        self.assertEqual(a.progress(a.plan(self.store, "封版"), 99999, 1), "继续验收")

    def test_cli(self):
        path = self.root / "new"
        for cmd in ("preview", "create"):
            with redirect_stdout(io.StringIO()) as output:
                main(["--data-dir", str(path), "task", cmd, "网站", "--budget-minutes", "2"])
            row = json.loads(output.getvalue())
            if cmd == "preview":
                self.assertFalse(path.exists())
                preview = row
            else:
                self.assertEqual(preview, row["acceptance_plan"])
                self.assertEqual(preview["budget_seconds"], 120)

        before = {p: p.stat().st_mtime_ns for p in path.rglob("*")}
        with redirect_stdout(io.StringIO()) as output:
            main(["--data-dir", str(path), "task", "progress", "--task-id", row["task_id"],
                  "--elapsed-seconds", "120", "--remaining", "1"])
        self.assertEqual(json.loads(output.getvalue())["progress"], "待补验")
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in path.rglob("*")})

    def test_api(self):
        handler = make_handler(Mock(store=self.store, read_only_lan=False))
        req = Mock(path="/api/tasks")
        req._read_json_body.return_value = dict(title="网站", acceptance_level="L1", budget_minutes=4)
        handler.do_POST(req)
        plan = req._send_json.call_args.args[0]["task"]["acceptance_plan"]
        self.assertEqual((plan["level"], plan["budget_seconds"]), ("L1", 240))

    @patch("tribody.verify.project_matches", return_value=True)
    def test_limits(self, _):
        s = self.store
        for limit in range(4):
            tid = s.create_task("x", acceptance_level=f"L{limit}")["task_id"]
            def run(version, auto, result="done_unverified"):
                rid = str(version)
                # Independent issues isolate the automatic cap from the per-issue stop.
                s._start_run(tid, version, rid, self.root, auto_rework=auto,
                             issue=rid if version > 1 else None)
                s._finish_run(tid, rid, result)
            run(1, False)
            version = 3
            if limit:
                for failure in ("timeout", "failed", "communication_error", "quota_error"):
                    run(version, True, failure)
                    self.assertEqual(s.get_tasks()[0].get("auto_rework_count", 0), 0)
                    with self.assertRaisesRegex(ValueError, "requires_delivery"):
                        run(version + 2, True)
                    run(version + 2, False)
                    version += 4
            for i in range(limit):
                run(version, True)
                version += 2
            with self.assertRaisesRegex(ValueError, "automatic_retry_limit"):
                run(version, True)
            with self.assertRaises(ValueError):
                s.update_task(tid, auto_rework_count=0)
            run(version, False)
            self.assertEqual(s.get_tasks()[0].get("auto_rework_count", 0), limit)

    def test_legacy(self):
        s = self.store
        tid = s.create_task("old")["task_id"]
        with s._task_write() as rows:
            del rows[0]["acceptance_plan"]
        s.create_task("new")
        self.assertNotIn("acceptance_plan", s.update_task(tid, rework_count=3))
        with self.assertRaises(ValueError):
            s.update_task(tid, rework_count=0)

    @patch("tribody.verify.project_matches", return_value=True)
    def test_dispatch_preflight(self, _):
        from tribody.executor import dispatch_to_executor
        s = self.store
        tid = s.create_task("初版")["task_id"]
        s._start_run(tid, 1, "R", self.root)
        s._finish_run(tid, "R", "failed")

        def preview(version, auto=True):
            return dispatch_to_executor(s, "codex", "fix", self.root, execute=False,
                                        task_id=tid, auto_rework=auto, expected_version=version)["state"]

        self.assertEqual(preview(2), "stale_task_version")
        self.assertEqual(preview(3), "automatic_retry_limit")
        s.update_task(tid, rework_count=3)
        self.assertEqual(preview(4, False), "rework_review_required")

    def test_floor(self):
        for text in ("将网站上线到生产环境", "修复身份认证绕过", "正式部署", "调整访问控制",
                     "修改用户权限", "跳过安全检查", "Deploy website to production",
                     "fix authentication bypass", "access control", "change permissions"):
            self.assertEqual(a.plan(self.store, text, acceptance_level="L0")["level"], "L3", text)
        self.assertFalse(a.requires_full("不要正式发布，只做初版。禁止公开发布/禁止联网/禁止改配置和权限"))

    def test_release_targets(self):
        for title in ("将新版本部署到正式环境", "把应用发布至线上环境", "推送到生产服务器",
                      "部署至生产", "上线正式服", "deploy to production"):
            self.assertEqual(a.plan(self.store, title, acceptance_level="L0")["level"], "L3", title)
            prefix = "do not " if title.isascii() else "不要"
            self.assertFalse(a.requires_full(prefix + title), title)

    def test_delivery_topic(self):
        s = self.store
        a.preference(s, delivery="课件", action="set", level="L0")
        a.preference(s, delivery="网站", action="set", level="L1")
        title = "制作介绍网站建设的PPT"
        for p in (a.plan(s, title), a.plan(s, "网站机械", delivery_type="课件")):
            self.assertEqual((p["delivery_type"], p["level"]), ("课件", "L0"))
            self.assertEqual(p["required_checks"], a.LEVELS["L0"][3])
        self.assertIn("浏览器实际操作验证", a.plan(s, title, delivery_type="网站")["required_checks"])
        self.assertIn("浏览器实际操作验证", a.plan(s, "制作介绍PPT的网站")["required_checks"])
        self.assertIn("核对尺寸和装配干涉", a.plan(s, "机械装配")["required_checks"])

    def test_frozen_preferences(self):
        s = self.store
        a.preference(s, project="foo", action="set", level="L0")
        task = s.create_task("网站", project="foo")
        tid = task["task_id"]
        a.preference(s, project="foo", action="set", level="L3")
        with patch.object(a, "preference", side_effect=AssertionError):
            for changes in (dict(notes="修改文案"), dict(project="foo")):
                self.assertEqual(s.update_task(tid, **changes)["acceptance_plan"], task["acceptance_plan"])
        a.preference(s, project="bar", action="set", level="L2")
        self.assertEqual(s.update_task(tid, project="bar")["acceptance_plan"]["level"], "L2")
        task = s.create_task("网站", project="foo", delivery_type="课件", acceptance_level="L1", budget_minutes=2)
        tid = task["task_id"]
        self.assertEqual(s.update_task(tid, project="bar")["acceptance_plan"], task["acceptance_plan"])
        p = s.update_task(tid, notes="部署至生产")["acceptance_plan"]
        self.assertEqual((p["delivery_type"], p["level"], p["budget_seconds"]), ("课件", "L3", 120))
        self.assertIn("安全检查", p["required_checks"])
        self.assertNotIn("浏览器实际操作验证", p["required_checks"])

    def test_strengthen(self):
        s = self.store
        tid = s.create_task("网站初版", budget_minutes=1)["task_id"]
        with s._task_write() as rows:
            rows[0]["auto_rework_count"] = 1
        row = s.update_task(tid, title="正式发布")
        self.assertEqual(row["acceptance_plan"]["level"], "L3")
        row = s.update_task(tid, title="初版", notes="机械装配")
        current = row["acceptance_plan"]
        self.assertEqual((current["level"], current["budget_seconds"], row["auto_rework_count"]), ("L3", 60, 1))
        self.assertIn("浏览器实际操作验证", current["required_checks"])
        self.assertIn("核对尺寸和装配干涉", current["required_checks"])
        tid = s.create_task("初版")["task_id"]
        a.preference(s, project="foo", action="set", level="L2")
        self.assertEqual(s.update_task(tid, project="foo")["acceptance_plan"]["level"], "L2")
        self.assertEqual(s.update_task(tid, notes="身份认证")["acceptance_plan"]["level"], "L3")

    @patch("tribody.executor.project_matches", return_value=True)
    def test_raw_brief(self, _):
        from tribody.executor import dispatch_to_executor
        tid = self.store.create_task("初版")["task_id"]
        def preview(text):
            return dispatch_to_executor(self.store, "invalid", text, self.root, task_id=tid)["state"]
        for text in ("正式发布", "上线生产", "修复身份认证绕过"):
            self.assertEqual(preview(text), "acceptance_upgrade_required")
        self.assertEqual(preview("修改文案，禁止公开发布/禁止联网/禁止改配置和权限"), "unsupported_executor")
        self.store.update_task(tid, title="正式发布")
        self.assertEqual(preview("正式发布"), "unsupported_executor")
