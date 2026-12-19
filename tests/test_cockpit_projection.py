import json
from copy import deepcopy
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tribody import memory, verify
from tribody.cockpit import project_view, remote_summary
from tribody.server import make_handler
from tribody.store import TriBodyStore


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.ws = self.root / "projects" / "alpha"
        self.ws.mkdir(parents=True)
        root = patch.object(memory, "ROOT", self.root)
        root.start()
        self.addCleanup(root.stop)
        self.store = TriBodyStore(self.root / "state", initialize=False)
        self.task = self.store.create_task("项目", project="alpha")
        self.tid = self.task["task_id"]

    def test_history(self):
        src = self.ws / "secret.py"
        src.write_text("before", encoding="utf8")
        run = "RUN-12345678"
        self.store._start_run(self.tid, 1, run, self.ws,
                              execution=dict(role="executor", provider="Codex", complexity="normal"))
        req = dict(view="receipt", id=self.tid)
        self.assertFalse(project_view(self.store, req)["eligible"])
        src.write_text("after", encoding="utf8")
        self.store._finish_run(self.tid, run, "done_unverified")
        self.assertTrue(project_view(self.store, req)["eligible"])
        path = self.root / "receipt"
        items = {k: dict(status="PASS", evidence="secret")
                 for k in self.task["acceptance_plan"]["required_checks"]}
        verify.create_receipt(self.ws, self.tid, [], output_path=path,
                              store=self.store, evidence=dict(items=items))
        verify.verify_receipt(path, store=self.store)
        data = project_view(self.store, req)
        self.assertFalse(data["eligible"])
        self.assertEqual(data["rows"][0]["automatic"], 0)
        row = data["rows"][0]
        self.assertEqual((row["result"], row["current"], row["provider"]), ("PASS", True, "Codex"))
        self.assertNotIn("secret", json.dumps(data))
        from tribody import validation
        runs = validation.history(self.store, self.tid)
        old = deepcopy(runs[run])
        old["history"][0]["receipt"].update(task_version=2, applicability="STALE")
        runs[run]["history"][0]["receipt"]["task_version"] = 10
        with patch.object(validation, "history", return_value={"RUN-00000000": old, **runs}):
            ordered = project_view(self.store, req)["rows"]
            self.assertEqual([(r["version"], r["current"]) for r in ordered], [(10, True), (2, False)])
        with patch.object(validation, "history", return_value={**runs, "RUN-FFFFFFFF": old}):
            self.assertEqual([r["version"] for r in project_view(self.store, req)["rows"]], [10, 2])
        self.store.update_task(self.tid, status="done")
        self.assertTrue(project_view(self.store, req)["rows"][0]["current"])
        src.write_text("edited", encoding="utf8")
        stale = project_view(self.store, req)
        self.assertFalse(stale["eligible"])
        row = stale["rows"][0]
        self.assertEqual((row["result"], row["current"], row["stale"]), ("PASS", False, True))

    def test_legacy_and_preview(self):
        with self.store._task_write() as rows:
            rows[0].pop("acceptance_plan")
        self.assertEqual(project_view(self.store, dict(view="receipt", id=self.tid)),
                         dict(eligible=False, plan=None, rows=[], execution=None, dev=None, retries=0, review=None))
        before = self.store.get_tasks()
        p = project_view(self.store, dict(view="preview", title="网站", budget_minutes=4))["plan"]
        self.assertEqual((p["level"], p["budget_seconds"]), ("L2", 240))
        with self.assertRaises(ValueError):
            project_view(self.store, dict(view="preview", title="test", budget_minutes=61))
        self.assertEqual(before, self.store.get_tasks())

    def test_drawers_hide_private_text(self):
        self.store.create_decision("secret", ["secret"])
        with self.store._task_write() as rows:
            rows[0]["handover"] = [dict(action="prepare", version=1, work="secret")]
        (self.store.data_dir / "advisor.json").write_text(json.dumps({
            "consultations": {"A": {"task_id": self.tid, "authorization": "secret"}}
        }), encoding="utf8")
        views = {name: project_view(self.store, dict(view=name))
                 for name in ("memory", "permissions", "center", "handover")}
        self.assertNotIn("secret", json.dumps(views))
        self.assertTrue(views["handover"]["rows"][0]["pending"])
        self.assertTrue(views["permissions"]["consults"][0]["recorded"])
        self.assertEqual(views["permissions"]["rows"][0]["options"], 1)
        self.assertTrue(views["permissions"]["rows"][0]["pending"])

    def test_archive_metadata(self):
        pid = "P-" + "a" * 32
        records = {pid: dict(profile=dict(name="alpha", goal="secret"), scope="alpha")}
        entry = dict(project_id=pid, scope="alpha", type="decision", pinned=True, text="secret")
        with patch("tribody.cockpit.projects.load", return_value=records), \
                patch("tribody.cockpit.projects.status", return_value="linked"), \
                patch.object(memory, "read", return_value={"M": entry}):
            data = project_view(self.store, dict(view="memory"))
        self.assertEqual(data["rows"], [dict(name="alpha", archive=pid, link="linked",
                                             pins=1, decisions=1, total=1)])

    @patch.object(memory, "load_preferences", side_effect=AssertionError)
    def test_memory_detail_isolation(self, preferences):
        a, b = ("P-" + c * 32 for c in "ab")
        profile = dict(name="same", goal="private")
        records = {pid: dict(project_id=pid, scope=name, profile=profile, identity=[i, 2, 3],
                             legacy_scope=name, history=[])
                   for i, (pid, name) in enumerate([(a, "alpha"), (b, "beta")])}
        path = memory.journal(self.store)
        path.parent.mkdir(exist_ok=True)
        (path.parent / "projects.json").write_text(json.dumps(records), encoding="utf8")
        events = []

        def event(scope, text, **kw):
            mid = f"M-{len(events):032x}"
            events.append(dict(id=mid, date="2026-01-01", scope=scope, source="user",
                               type="lesson", text=text, reason="private", pinned=bool(text),
                               status="active" if text else "retired", **kw))
            return mid

        old = event("alpha", "secret-old")
        new = event("alpha", "secret-<img>", supersedes=old, project_id=a)
        other = event("beta", "secret-other", project_id=b)
        event("beta", "", project_id=b, supersedes=other)
        event("global", "secret-global")
        event("legacy", "secret-legacy")
        raw = b"".join(json.dumps(e).encode() + b"\n" for e in events)
        path.write_bytes(raw)
        overview = project_view(self.store, dict(view="memory", project=a))
        self.assertNotIn("secret", json.dumps(overview))
        self.assertEqual(next(r for r in overview["rows"] if r.get("archive") == b)["archived"], 1)

        def detail(key):
            return project_view(self.store, dict(view="memory_detail", project=key))["rows"]

        self.assertEqual({r["id"]: r["status"] for r in detail(a)}, {old: "superseded", new: "active"})
        self.assertEqual({r["text"] for r in detail(a)}, {"secret-old", "secret-<img>"})
        self.assertNotIn("private", json.dumps(detail(a)))
        self.assertEqual([(r["text"], r["status"]) for r in detail(b)], [("secret-other", "retired")])
        for key in ("global", "legacy"):
            self.assertEqual([r["text"] for r in detail(key)], ["secret-" + key])
        for key in ("alpha", "same", "GLOBAL", a.upper(), "", None, []):
            with self.assertRaises(ValueError):
                detail(key)
        self.assertEqual(path.read_bytes(), raw)
        event("beta", "invalid", project_id=a)
        path.write_bytes(raw + json.dumps(events[-1]).encode() + b"\n")
        with self.assertRaisesRegex(ValueError, "corrupt"):
            detail(a)

    def test_remote_summary(self):
        snap = dict(config=dict(workflow_profile="secret"), decisions=["secret"],
                    tasks=[dict(task_id="T-1", title="secret", project="secret",
                                notes="secret", events=["secret"], acceptance_plan=dict(goal="secret"))],
                    sessions=[dict(task_title="secret", project_name="secret")],
                    scheduler_recent=[dict(project="secret")],
                    dispatches=[dict(summary="secret")], gates=[dict(reason="secret")],
                    orbit=dict(events=[dict(summary="secret")],
                               nodes=[dict(satellites=[dict(id="S", label="secret")])]))
        original = snap["tasks"][0]
        remote_summary(snap)
        self.assertEqual(original["title"], "secret")
        self.assertEqual(snap["tasks"][0]["title"], "T-1")
        self.assertNotIn("secret", json.dumps(snap))

    def test_demo_write_guard(self):
        app = Mock(demo_mode=True, read_only_lan=True)
        req = object.__new__(make_handler(app))
        req.client_address = ("127.0.0.1", 9000)
        req._read_json_body = Mock(return_value={})
        req._send_json = Mock()
        for route in ("config", "quotas", "tasks", "tasks/update", "decisions",
                      "decisions/resolve", "sessions", "dispatches", "gates/reserve", "tokens"):
            with self.subTest(route=route):
                req.path = "/api/" + route
                req._send_json.reset_mock()
                req.do_POST()
                req._send_json.assert_called_once_with({"ok": False, "error": "hub_demo_mode"}, 403)
        self.assertEqual(app.mock_calls, [])
        req.path = "/api/demo/toggle"
        req.do_POST()
        app.configure.assert_called_once_with(demo=False)

    def test_only_explicit_true_blocks_writes(self):
        for app in (SimpleNamespace(read_only_lan=False, store=Mock()), Mock(read_only_lan=False)):
            req = object.__new__(make_handler(app))
            req._send_json = Mock()
            req._read_json_body = Mock(return_value={"question": "Q"})
            req.path = "/api/decisions"
            req.do_POST()
            app.store.create_decision.assert_called_once()

    def test_task_writes_demo_and_lan(self):
        app = Mock(store=self.store, demo_mode=True, read_only_lan=True)
        req = object.__new__(make_handler(app))
        req._send_json = Mock()
        before = self.store.get_tasks()
        for path, payload in [
            ("/api/tasks", dict(title="new")),
            ("/api/tasks/update", dict(task_id=self.tid, notes="edited")),
        ]:
            req.path = path
            req._read_json_body = Mock(return_value=payload)
            for addr, demo in [("127.0.0.1", True), ("192.0.2.1", False)]:
                req.client_address = (addr, 9000)
                app.demo_mode = demo
                req._send_json.reset_mock()
                req.do_POST()
                self.assertEqual(req._send_json.call_args.args[1], 403)
                self.assertEqual(self.store.get_tasks(), before)
        req.client_address = ("127.0.0.1", 9000)
        req.do_POST()
        self.assertEqual(self.store.get_tasks()[0]["notes"], "edited")
        req.path = "/api/tasks"
        req._read_json_body = Mock(return_value=dict(title="new"))
        req.do_POST()
        self.assertEqual(len(self.store.get_tasks()), 2)

    def test_local_only(self):
        for request in (dict(view="center", demo=False),
                        dict(view="memory_detail", project="global", demo=False)):
            with self.subTest(view=request["view"]):
                self.check_local_view(request)

    def check_local_view(self, request):
        app = Mock(store=self.store, demo_mode=False, read_only_lan=True)
        cls = make_handler(app)
        req = object.__new__(cls)
        req.path = "/api/cockpit"
        req.server = Mock(server_address=("127.0.0.1", 8000))
        req.headers = Message()
        req.headers["Host"] = "localhost:8000"
        req.headers["X-TriBody-Local"] = "1"
        req._read_json_body = Mock(return_value=request)
        req._send_json = Mock()
        req.client_address = ("127.0.0.1", 9000)
        req.do_POST()
        result = req._send_json.call_args.args[0]
        if request["view"] == "center":
            self.assertEqual(result["rows"][0]["id"], self.tid)
        else:
            self.assertEqual(result, dict(project="global", rows=[]))
        for flag in (True, None, 0):
            req._read_json_body.return_value["demo"] = flag
            req.do_POST()
            self.assertEqual(req._send_json.call_args.args[1], 403)
        req._read_json_body.return_value["demo"] = False
        for addr, readonly, demo in [("192.0.2.1", True, False), ("192.0.2.1", False, False),
                                     ("127.0.0.1", False, True)]:
            req.client_address = (addr, 9000)
            app.read_only_lan, app.demo_mode = readonly, demo
            req.do_POST()
            self.assertEqual(req._send_json.call_args.args[1], 403)
        app.demo_mode = False
        req.headers["Origin"] = "http://example.invalid"
        req.do_POST()
        self.assertEqual(req._send_json.call_args.args[1], 403)

        req.headers.replace_header("Origin", "http://localhost")
        req.headers["Sec-Fetch-Site"] = "same-origin"
        req.headers["Referer"] = "http://localhost:8000/"
        self.assertFalse(req._local_settings())
        req.do_POST()
        self.assertEqual(req._send_json.call_args.args[0], result)
        for header, value in [
            ("Sec-Fetch-Site", "cross-site"), ("Sec-Fetch-Site", None),
            ("Referer", None), ("Referer", "http://localhost:8001/"),
            ("Origin", "http://localhost:8001"), ("X-TriBody-Local", None),
        ]:
            with self.subTest(header=header, value=value):
                original = req.headers[header]
                del req.headers[header]
                if value is not None:
                    req.headers[header] = value
                req._send_json.reset_mock()
                req.do_POST()
                self.assertEqual(req._send_json.call_args.args[1], 403)
                del req.headers[header]
                req.headers[header] = original
