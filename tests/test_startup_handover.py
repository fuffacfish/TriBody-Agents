"""Local fixtures only. No live executors, monitors, sockets or account probes."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tribody import handover, memory, projects, startup
from tribody.__main__ import main
from tribody.collectors import InboxCollector
from tribody.config import update_config
from tribody.server import _public_task, make_handler
from tribody.store import TriBodyStore


class HubFlow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "state"
        self.workspace = self.root / "projects" / "alpha"
        self.workspace.mkdir(parents=True)
        (self.workspace.parent / "beta").mkdir()
        self.store = TriBodyStore(self.home, initialize=False)
        for p in (patch.object(memory, "ROOT", self.root),
                  patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="0", TRIBODY_HOME=str(self.home))):
            p.start()
            self.addCleanup(p.stop)
        self.file = self.root / "sheet.json"
        self.sheet = {key: "核对 " + key for key in handover.FIELDS}
        self.file.write_text(json.dumps(self.sheet))

    def cli(self, *args, fails=False):
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["--data-dir", str(self.home), *map(str, args)])
        self.assertEqual(code, int(fails), output.getvalue())
        return json.loads(output.getvalue())

    def new(self):
        self.ident = self.store.create_task("example", project="alpha", notes="hidden notes")["task_id"]
        self.select = ["--task-id", self.ident]

    def draft(self, version=1, fails=False):
        return self.cli("handover", "prepare", *self.select, "--expected-version", version,
                        "--client", "Gemini", "--to", "Codex", "--file", self.file, fails=fails)

    def finish(self, draft, action="confirm", to="Codex"):
        return ["handover", action, *self.select, "--expected-version", str(draft["version"]),
                "--client", "Gemini", "--to", to, "--digest", draft["digest"]]

    def test_read_only_startup(self):
        with patch("subprocess.Popen", side_effect=AssertionError):
            out = self.cli("startup", "--json")
            self.assertTrue(out["read_only"])
            self.assertIsNone(out["client"])
            self.assertFalse(self.home.exists())
            self.assertEqual(len(out["rules_sha256"]), 64)
            for client in handover.HUB_PROVIDERS:
                update_config(self.home, {"roles": {"hub": {"provider": client}}, "lane": "task"})
                out = self.cli("startup", "--client", client, "--json")
                self.assertTrue(out["ok"], out["summary"])
                self.assertEqual((client, "task"), (out["hub_provider"], out["lane"]))
                self.assertIn("index", out["loaded"])
                self.assertFalse(out["authenticated"])
            self.assertTrue(startup.snapshot(self.store, "Gemini")["read_only"])
            with patch.object(startup, "DOCS", self.root):
                self.assertTrue(startup.snapshot(self.store, "DeepSeek")["read_only"])
            (self.home / "config.json").write_bytes(b"{")
            self.assertTrue(startup.snapshot(self.store, "Gemini")["read_only"])

    def test_scope_and_degradation(self):
        self.new()
        projects.change(self.store, "register", "alpha", goal="offline")
        pid = projects.resolve(self.store, "alpha")["project_id"]
        self.store.create_task("foreign title", project="beta")
        memory.write(self.store, "user", scope="alpha", text="shown here", pin=True)
        memory.write(self.store, "user", scope="beta", text="foreign lesson", pin=True)
        (self.home / "user_prefs.md").write_text("short\n" + str(self.workspace), encoding="utf-8")
        out = startup.snapshot(self.store, "Gemini", pid)
        self.assertEqual(out["profile"]["goal"], "offline")
        self.assertIn("short", out["preferences"])
        self.assertIn("shown here", out["memory"]["text"])
        for hidden in ("foreign", "hidden notes", str(self.root)):
            self.assertNotIn(hidden, str(out))
        self.assertFalse(startup.snapshot(self.store, "Gemini", "global")["tasks"])
        self.assertTrue(startup.snapshot(self.store, "Gemini", "beta", self.ident)["read_only"])
        memory.journal(self.store).write_bytes(b"{")
        (self.home / "user_prefs.md").write_bytes(b"\xff")
        degraded = startup.snapshot(self.store, "Gemini", task_id=self.ident)
        self.assertTrue(degraded["ok"])
        self.assertEqual(len(degraded["warnings"]), 2)
        projects._path(self.store).write_bytes(b"{")
        self.assertTrue(startup.snapshot(self.store, "Gemini", "global")["ok"])
        self.assertTrue(startup.snapshot(self.store, "Gemini", "alpha")["read_only"])
        with patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="1"):
            self.assertFalse(self.cli("startup", "--json", *self.select)["loaded"])
            self.cli("handover", "preview", *self.select, fails=True)
            self.draft(fails=True)

    def test_correction_cancel_and_running(self):
        self.new()
        draft = self.draft()
        self.assertEqual(self.cli("handover", "preview", *self.select)["pending"]["work"], self.sheet)
        self.file.write_text(json.dumps(dict(self.sheet, goal="changed")))
        corrected = self.draft(2)
        before = self.store.tasks_path.read_bytes()
        self.cli(*self.finish(draft), fails=True)
        self.cli(*self.finish(corrected, to="DeepSeek"), fails=True)
        self.cli(*self.finish(dict(corrected, digest="invalid")), fails=True)
        self.assertEqual(before, self.store.tasks_path.read_bytes())
        self.cli(*self.finish(corrected, "cancel"))
        self.cli(*self.finish(corrected), fails=True)
        self.assertEqual(len(self.cli("handover", "history", *self.select)["history"]), 3)
        self.store._start_run(self.ident, 4, "RUN-example", self.workspace)
        self.draft(5, fails=True)

    def test_retransfer_and_stale_recovery(self):
        self.new()
        self.cli(*self.finish(self.draft()))
        self.store._start_run(self.ident, 3, "RUN-fake", self.workspace, client="Codex")
        recover = ["task", "recover", self.ident, "--run-id", "RUN-fake", "--confirm-stopped",
                   "--reason", "offline", "--expected-version", 4]
        self.cli(*recover, "--client", "Gemini", fails=True)
        with patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="1"):
            self.cli(*recover, "--client", "Codex", fails=True)
        self.cli(*recover, "--client", "Codex")
        change = [*self.select, "--to", "DeepSeek", "--client", "Codex"]
        draft = self.cli("handover", "prepare", *change, "--expected-version", 5, "--file", self.file)
        self.cli("handover", "confirm", *change, "--expected-version", 6, "--digest", draft["digest"])
        self.assertEqual(startup.snapshot(self.store, "DeepSeek", task_id=self.ident)["access"], "task")
        self.cli("task", "update", self.ident, "--client", "Codex", "--expected-version", 7, fails=True)
        with patch.object(startup, "DOCS", self.root):
            self.cli("task", "update", self.ident, "--client", "DeepSeek", "--expected-version", 7, fails=True)

    def test_private_or_incomplete_sheet_rejected(self):
        self.new()
        before = self.store.tasks_path.read_bytes()
        for sheet in ({}, dict(self.sheet, evidence=str(self.workspace)), dict(self.sheet, next=" ")):
            self.file.write_text(json.dumps(sheet))
            self.draft(fails=True)
        self.assertEqual(before, self.store.tasks_path.read_bytes())

    def concurrent(self, args):
        procs = [subprocess.Popen([sys.executable, "-m", "tribody", "--data-dir", str(self.home), *args],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)]
        responses = [p.communicate(timeout=20) for p in procs]
        self.assertEqual(sorted(p.returncode for p in procs), [0, 1], responses)

    def test_local_card_handover_flag(self):
        from tribody.cockpit import remote_summary
        self.new()

        def card(confirmed):
            task = self.store.get_tasks()[0]
            self.assertNotIn("handover_confirmed", _public_task(task))
            public = _public_task(task, card=True)
            self.assertIs(public["handover_confirmed"], confirmed)
            self.assertNotIn("handover", public)
            self.assertNotIn(self.sheet["goal"], str(public))
            snap = dict(config={}, tasks=[public], orbit={})
            remote_summary(snap)
            self.assertNotIn("handover_confirmed", snap["tasks"][0])

        card(False)
        draft = self.draft()
        card(False)
        self.cli(*self.finish(draft))
        card(True)
        before = self.store.tasks_path.read_bytes()
        for status in ("review", "in_progress", "done"):
            body = dict(task_id=self.ident, client="Codex", expected_version=3, status=status)
            replies = []
            handler = make_handler(SimpleNamespace(store=self.store, read_only_lan=False))
            handler.do_POST(SimpleNamespace(path="/api/tasks/update", _read_json_body=lambda: body,
                                            _send_json=lambda data, *args: replies.append(data)))
            self.assertEqual(replies[0]["error"], "handover_requires_client_and_version")
        self.assertEqual(before, self.store.tasks_path.read_bytes())

    def test_concurrent_temporary_and_old_interfaces(self):
        self.new()
        args = self.finish(self.draft())
        self.concurrent(args)
        task = self.store.get_tasks()[0]
        self.assertEqual(task["version"], 3)
        self.assertNotIn("handover", _public_task(task))
        self.assertEqual(task["hub_provider"], "Gemini")
        self.assertEqual(startup.snapshot(self.store, "Codex", task_id=self.ident)["access"], "task")
        self.assertTrue(startup.snapshot(self.store, "Gemini", task_id=self.ident)["read_only"])
        self.assertTrue(startup.snapshot(self.store, "Codex")["read_only"])
        before = self.store.tasks_path.read_bytes()
        self.cli(*args, fails=True)
        for extra in ([], ["--client", "Codex"], ["--expected-version", 3],
                      ["--client", "Gemini", "--expected-version", 3],
                      ["--client", "Codex", "--expected-version", 2]):
            self.cli("task", "update", self.ident, "--status", "blocked", *extra, fails=True)
            self.cli("dispatch", "--exec", "configured", *self.select, "--workspace", self.workspace,
                     *extra, fails=True)
        for kind, path in [("task", "/api/tasks/update"), ("dispatch", "/api/dispatches")]:
            body = dict(type=kind, task_id=self.ident, status="blocked", expected_version=3, client="Codex")
            with self.assertRaises(ValueError):
                InboxCollector(self.store)._apply_event(body)
            replies = []
            handler = make_handler(SimpleNamespace(store=self.store, read_only_lan=False))
            handler.do_POST(SimpleNamespace(path=path, _read_json_body=lambda: body,
                                            _send_json=lambda data, *args: replies.append(data)))
            self.assertFalse(replies[0]["ok"])
        self.assertEqual(before, self.store.tasks_path.read_bytes())

    def test_new_hub_cli_receipt(self):
        self.new()
        self.cli(*self.finish(self.draft()))
        update_config(self.home, {"executors": {"codex": {"command": ["mock", "{prompt}"]}}})
        control = ["--client", "Codex", "--expected-version"]
        out = self.cli("dispatch", "--exec", "configured", *self.select, "--workspace", self.workspace,
                       *control, 3, "offline")
        self.assertTrue(out["dry_run"])
        with patch("tribody.executor.shutil.which", return_value="mock"), patch(
                "tribody.executor._launch", return_value=dict(ok=True, run_result="done_unverified")
        ) as launch, patch("subprocess.Popen", side_effect=AssertionError):
            args = ["dispatch", "--exec", "configured", *self.select, "--workspace", self.workspace,
                    *control, 3, "--wait", "offline"]
            plan = self.cli(*args, "--prepare-plan")
            self.cli(*args, "--run", "--plan-id", plan["plan_id"], "--expect-provider", "Codex")
            launch.assert_called_once()
        receipt = self.home / "receipt.json"
        create = ["verify", "create", "--workspace", self.workspace, *self.select, "--out", receipt]
        self.cli(*create, fails=True)
        task = self.store.get_tasks()[0]
        self.assertEqual((handover.controller(task), task["version"]), ("Codex", 5))
        self.assertEqual(list(self.workspace.iterdir()), [])
        evidence = self.home / "evidence.json"
        observations = {
            "核对文件": "alpha 工作区为空，本次交接未产生交付文件",
            "排查明显错误": "派单后任务由 Codex 控制，版本为 5",
            "列明未验项": "未连接真实执行器，仅验证离线交接流程",
            "实际运行主功能": "交接后 Codex 完成预演和计划派单，模拟启动一次",
            "核对关键输入和输出": "Codex 以版本 3 派单，任务版本推进至 5",
        }
        evidence.write_text(json.dumps({"items": {
            key: {"status": "PASS", "evidence": observations[key]}
            for key in task["acceptance_plan"]["required_checks"]
        }}, ensure_ascii=False), encoding="utf8")
        self.cli(*create, *control, 5, "--evidence", evidence)
        self.cli("verify", "check", receipt, fails=True)
        checked = self.cli("verify", "check", receipt, *control, 6)
        self.assertEqual(checked["verdict"], "PASS")
        close = ["task", "update", self.ident, "--status", "done", "--stage", "done", "--progress", 100]
        self.cli(*close, "--client", "Gemini", "--expected-version", 8, fails=True)
        self.assertEqual(self.cli(*close, *control, 8)["status"], "done")

    def test_permanent_cas_and_unrelated_settings(self):
        self.new()
        update_config(self.home, {"hub_switch": {"gemini_model": "Neon"}, "executor_mode": "Auto"})
        self.select = ["--default"]
        prep = ["handover", "prepare", "--default", "--client", "Gemini", "--to", "Codex", "--expected-version"]
        first = self.cli(*prep, 0)
        update_config(self.home, {"lane": "task"})
        self.cli(*self.finish(first), fails=True)
        self.concurrent(self.finish(self.cli(*prep, 2)))
        cfg = self.store.get_config()
        self.assertNotIn("_handover", cfg)
        self.assertEqual((cfg["executor_mode"], cfg["lane"]), ("Auto", "task"))
        self.assertEqual(self.store.get_tasks()[0]["hub_provider"], "Gemini")
        self.assertEqual(self.store.create_task("new")["hub_provider"], "Codex")
        self.assertEqual(len(self.cli("handover", "history", "--default")["history"]), 3)
