"""Offline task integrity, scheduling and cross-process regressions."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tribody import memory
from tribody.__main__ import main
from tribody.collectors import InboxCollector
from tribody.config import update_config
from tribody.executor import dispatch_to_executor
from tribody.lane import _quick_result, _status_paths
from tribody.server import make_handler
from tribody.store import TriBodyStore, utc_now
from tribody.verify import create_receipt, snapshot_hash, verify_receipt


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "data"
        self.ws = self.root / "projects" / "alpha"
        self.ws.mkdir(parents=True)
        self.store = TriBodyStore(self.home)
        self.path = self.home / "test.json"
        self.source = self.ws / "source.txt"
        self.source.write_text("first")
        for p in (patch.object(memory, "ROOT", self.root),
                  patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="0")):
            p.start()
            self.addCleanup(p.stop)

    def cli(self, *args, success=True):
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["--data-dir", str(self.home), *args])
        self.assertEqual(code == 0, success, output.getvalue())
        return json.loads(output.getvalue())

    def api(self, body, update=False):
        # Exercise the actual request handler without sockets or collector threads.
        handler = make_handler(SimpleNamespace(store=self.store, read_only_lan=False))
        replies = []
        fake = SimpleNamespace(path="/api/tasks/update" if update else "/api/tasks",
                               _read_json_body=lambda: body,
                               _send_json=lambda data, *args: replies.append(data))
        handler.do_POST(fake)
        return replies[0]


class Integrity(Fixture):
    def test_hub_references(self):
        from scripts.verify_setup import ROOT, check_hub_references
        check_hub_references(ROOT)
        (self.root / "AGENTS.md").write_text("`docs/hub-runbook.md`")
        (self.root / "docs").mkdir()
        (self.root / "docs/hub-runbook.md").touch()
        templates = self.root / "templates"
        templates.mkdir()
        path = templates / "AGENTS_SNIPPET.template.md"
        valid = "{{HUB_MODEL}} hub_provider [manual](../docs/hub-runbook.md)"
        path.write_text(valid)
        check_hub_references(self.root)
        for bad in (valid.replace("../", ""), valid + " The Hub (Gemini)"):
            path.write_text(bad)
            with self.assertRaises(ValueError):
                check_hub_references(self.root)

    def test_sensitive_paths_remain_excluded(self):
        before = snapshot_hash(self.ws)
        for name in ("data/.agents/x", ".agents/.git/config", ".agents/data/key",
                     "lib/.agents/.env", "lib/.agents/node_modules/dep"):
            path = self.ws / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("excluded")
        self.assertEqual(snapshot_hash(self.ws), before)

    def test_all_writers_reject_self_report(self):
        task = self.api({"title": "test"})["task"]
        ident = task["task_id"]
        inbox = InboxCollector(self.store)
        before = self.store.tasks_path.read_bytes()
        for changes in (dict(stage="done"), dict(status="done"), dict(progress=100),
                        dict(receipt_verified=True), dict(progress=-1), dict(stage="fake"),
                        dict(status="pending"), dict(progress=True)):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    self.store.create_task("test", **changes)
                with self.assertRaises(ValueError):
                    self.store.update_task(ident, **changes)
                with self.assertRaises(ValueError):
                    inbox._apply_event(dict(type="task", task_id=ident, **changes))
                self.assertFalse(self.api(dict(title="test", **changes))["ok"])
                self.assertFalse(self.api(dict(task_id=ident, **changes), True)["ok"])
        self.cli("task", "create", "bad", "--stage", "done", success=False)
        self.cli("task", "update", ident, "--status", "done", success=False)
        self.assertEqual(self.store.tasks_path.read_bytes(), before)

    def test_legacy_no_backfill_or_trust(self):
        old = dict(task_id="T-OLD", title="old", project="alpha", status="review", receipt_verified=True)
        self.store.tasks_path.write_text(json.dumps([old]))
        self.store.create_task("new")
        self.assertEqual(json.loads(self.store.tasks_path.read_text())[-1], old)
        with self.assertRaises(ValueError):
            self.store.update_task("T-OLD", status="done")
        self.assertEqual(self.store.update_task("T-OLD", expected_version=0, notes="now")["version"], 1)

    def test_api_and_cli_stale_version(self):
        task = self.store.create_task("test")
        ident = task["task_id"]
        body = dict(task_id=ident, expected_version=task["version"], notes="one")
        self.assertTrue(self.api(body, True)["ok"])
        self.assertFalse(self.api(dict(body, notes="two"), True)["ok"])
        self.cli("task", "update", ident, "--expected-version", "1", "--notes", "old", success=False)
        self.assertEqual(self.store.get_tasks()[0]["notes"], "one")

    def succeed(self, ident):
        self.store._start_run(ident, 1, "RUN-1", self.ws)
        self.store._finish_run(ident, "RUN-1", "done_unverified")

    def test_recovery_requires_explicit_match(self):
        ident = self.store.create_task("test")["task_id"]
        self.store._start_run(ident, 1, "RUN-1", self.ws)
        for version, run, reason, confirmed in [(1,"RUN-1","exit",True), (2,"RUN-2","exit",True),
                                                (2,"RUN-1"," ",True), (2,"RUN-1","exit",False)]:
            with self.assertRaises(ValueError):
                self.store.recover_run(ident, version, run, reason, confirmed_stopped=confirmed)
        result = self.cli("task","recover",ident,"--expected-version","2","--run-id","RUN-1",
                          "--reason","exit","--confirm-stopped")
        self.assertEqual((result["status"], result["run_result"]), ("blocked","interrupted"))
        self.assertIn("exit", result["events"][-1]["detail"])
        with self.assertRaises(ValueError):
            self.store._finish_run(ident, "RUN-1", "done_unverified")
        self.store.update_task(ident, status="review")
        with self.assertRaises(ValueError):
            create_receipt(self.ws, ident, [], output_path=self.path, store=self.store)
        self.store._start_run(ident, 4, "RUN-2", self.ws)
        self.store._finish_run(ident, "RUN-2", "done_unverified")
        self.assertEqual(self.store.get_tasks()[0]["run_version"], 2)

    def test_cli_bound_pass_after_run(self):
        task = self.store.create_task("test", project="alpha", status="review")
        ident = task["task_id"]
        create = ("verify", "create", "--workspace", str(self.ws), "--task-id", ident, "--out", str(self.path))
        close = ("task", "update", ident, "--status", "done", "--stage", "done", "--progress", "100")
        self.cli(*create, success=False)
        self.assertFalse(self.path.exists())
        self.succeed(ident)
        self.cli(*create, "--expected-version", "1", success=False)
        issued = self.cli(*create, "--expected-version", "3")
        self.cli("verify", "check", str(self.path), "--expected-version", "3", success=False)
        self.assertEqual(self.store.get_tasks()[0]["version"], 4)
        original = self.path.read_bytes()
        self.cli(*create, success=False)
        self.assertEqual(self.path.read_bytes(), original)
        self.cli(*close, success=False)
        self.path.write_text(json.dumps(dict(issued, summary="changed")))
        self.cli("verify", "check", str(self.path), success=False)
        self.cli(*close, success=False)
        self.path = self.home / "second.json"
        self.cli(*create[:-1], str(self.path))
        self.assertEqual(self.cli("verify", "check", str(self.path))["verdict"], "PASS")
        self.source.write_text("changed")
        self.cli(*close, success=False)
        self.path = self.home / "third.json"
        self.cli(*create[:-1], str(self.path))
        self.cli("verify", "check", str(self.path))
        done = self.cli(*close)
        self.assertEqual((done["status"], done["stage"], done["progress"], done["receipt_verified"]),
                         ("done", "done", 100, True))

    def test_forged_receipt_wrong_workspace_run_and_revision(self):
        ident = self.store.create_task("test", project="alpha")["task_id"]
        self.store._start_run(ident, 1, "RUN-1", self.ws)
        self.store._finish_run(ident, "RUN-1", "done_unverified")
        def issue(path=self.ws):
            return create_receipt(path, ident, [], output_path=self.path, store=self.store)
        with self.assertRaises(ValueError):
            issue(self.root)
        receipt = issue()
        self.assertEqual(receipt["run_id"], "RUN-1")
        other = self.store.create_task("other", status="review")["task_id"]
        for change in [dict(schema_version=1), dict(task_id=other), dict(workspace=str(self.root)), dict(run_version=2),
                       dict(run_id="RUN-2"), dict(snapshot_hash="wrong"), dict(commands=["pytest"])]:
            self.path.write_text(json.dumps(dict(receipt, **change)))
            with self.assertRaises(ValueError):
                verify_receipt(self.path, store=self.store)
        self.path.write_text(json.dumps(receipt))
        self.store.update_task(ident, notes="changed")
        with self.assertRaises(ValueError):
            verify_receipt(self.path, store=self.store)
        self.path = self.home / "second.json"
        issue()
        verify_receipt(self.path, store=self.store)
        task = next(t for t in self.store.get_tasks() if t["task_id"] == ident)
        self.store._start_run(ident, task["version"], "RUN-2", self.ws)
        self.store._finish_run(ident, "RUN-2", "done_unverified")
        with self.assertRaises(ValueError):
            self.store.update_task(ident, status="done")
        with self.assertRaises(ValueError):
            verify_receipt(self.path, store=self.store)
        self.path = self.home / "third.json"
        self.assertEqual(issue()["run_version"], 2)
        self.assertEqual(verify_receipt(self.path, store=self.store)["verdict"], "PASS")
        self.assertTrue(self.api(dict(task_id=ident, status="done"), True)["ok"])

    def test_failed_check_and_old_schema_cannot_close(self):
        ident = self.store.create_task("test", status="review")["task_id"]
        self.succeed(ident)
        create_receipt(self.ws, ident, ["unlisted"], output_path=self.path, store=self.store)
        self.assertEqual(verify_receipt(self.path, store=self.store)["verdict"], "FAIL")
        old = dict(workspace=str(self.ws), schema_version=1, task_id=ident,
                   snapshot_hash=snapshot_hash(self.ws, schema_version=1)[0], commands=[])
        self.path = self.home / "legacy.json"
        self.path.write_text(json.dumps(old))
        for name in (".agents/skills/setup/SKILL.md", ".agents/rules/desktop.md", ".agents/other", "lib/pkg/.agents/rules/x.md"):
            path = self.ws / name
            path.parent.mkdir(exist_ok=True, parents=True)
            before = snapshot_hash(self.ws)
            path.write_text("protected")
            self.assertNotEqual(snapshot_hash(self.ws), before)
            self.assertEqual(verify_receipt(self.path, store=self.store)["verdict"], "PASS")
            quick = _quick_result(_status_paths(" M " + name + "\x00"), [("1\t0\t" + name + "\x00", "+ok")])
            self.assertFalse(quick["allowed"])
        with self.assertRaises(ValueError):
            self.store.update_task(ident, status="done")

    def test_independent_processes_do_not_lose_updates(self):
        task = self.store.create_task("contended")
        script = """
import sys
from pathlib import Path
from tribody.store import TriBodyStore
store = TriBodyStore(Path(sys.argv[1]), initialize=False)
for i in range(6):
    store.create_task(sys.argv[2] + str(i))
try:
    store.update_task(sys.argv[3], notes=sys.argv[2], expected_version=1)
except ValueError as error:
    assert str(error) == 'stale_task_version'
    print('stale')
else:
    print('won')
"""
        procs = [subprocess.Popen([sys.executable, "-c", script, str(self.home), str(i), task["task_id"]],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for i in range(4)]
        results = [p.communicate(timeout=30) for p in procs]
        self.assertEqual([p.returncode for p in procs], [0] * len(procs), results)
        self.assertCountEqual([out.strip() for out, _ in results], ["won"] + ["stale"] * 3)
        self.assertEqual(len(self.store.get_tasks()), 25)


class Native(Fixture):
    def setUp(self):
        super().setUp()
        self.readings = {"Codex": dict(remaining_pct=80, synced_at=utc_now()),
                         "Gemini": dict(remaining_pct=45, synced_at=utc_now()),
                         "DeepSeek": dict(dsh_found=True, key_configured=True, status="ok")}
        for name, result in (("tribody.executor.pools", self.readings),
                             ("tribody.executor.deepseek.dsh_path", "dsh"),
                             ("tribody.executor.agy_path", "agy"), ("tribody.providers.agy_path", "agy"),
                             ("tribody.executor.shutil.which", "stub"),
                             ("tribody.quota_policy.refresh_for_dispatch", False)):
            p = patch(name, return_value=result)
            p.start()
            self.addCleanup(p.stop)

    def dispatch(self, name="configured", **kwargs):
        return dispatch_to_executor(self.store, name, "work", self.ws, **kwargs)

    def test_upgrade_preserves_selected_hub(self):
        hub = {"provider": "Codex", "model": "Codex Desktop"}
        update_config(self.home, {"roles": {"hub": hub}, "executor_mode": "Gemini",
                                  "hub_switch": {"gemini_model": "Gemini 4 Neon"}})
        self.cli("configure", "--codex-tier", "pro", "--json")
        cfg = self.store.get_config()
        self.assertEqual(cfg["roles"]["hub"]["model"], hub["model"])
        self.assertEqual(self.dispatch()["selection"]["mode"], "Gemini")
        self.assertEqual(self.store.create_task("test")["hub_provider"], "Codex")

    def test_no_hub_switch_and_upgrade(self):
        for switch in ({}, {"hub_switch": {"gemini_model": "Gemini 4 Neon"}}):
            for name, binary in (("Codex", "codex"), ("Gemini", "agy"), ("DeepSeek", "dsh"), ("Auto", "codex")):
                update_config(self.home, dict(switch, executor_mode=name))
                for requested in ("configured", name, name.lower()):
                    preview = self.dispatch(requested)
                    self.assertTrue(preview["ok"], preview)
                    self.assertEqual(preview["argv"][0], binary)
                    self.assertEqual(preview["selection"]["mode"], name)
                    self.assertTrue(preview["selection"]["allowed"])
                    self.assertIn("estimate_pct", preview["selection"])
                    if name == "Auto":
                        self.assertEqual(set(preview["selection"]["candidates"]), {"Codex", "Gemini"})
        self.assertFalse(self.store.tasks_path.exists())
        self.assertFalse(self.store.scheduler_path.exists())

    def test_fail_closed(self):
        for name in ("configured", "unknown", "auto", "deepseek", "gemini", "codex"):
            self.assertEqual(self.dispatch(name, task_id="absent")["state"], "unknown_task")
        self.assertFalse(self.dispatch("unknown")["ok"])
        with patch("tribody.executor.shutil.which", return_value=None), patch(
                "tribody.providers.agy_path", return_value=None):
            self.readings["DeepSeek"]["dsh_found"] = False
            for name in ("configured", "auto", "deepseek", "gemini", "codex"):
                result = self.dispatch(name, confirm_low_quota=True)
                self.assertEqual(result["state"], "binary_not_found")
                self.assertFalse(result["selection"]["allowed"])
        self.readings["Codex"] = {}
        self.assertEqual(self.dispatch(execute=True)["state"], "quota_confirmation_required")
        self.assertEqual(self.dispatch("auto", execute=True, expect_provider="Codex")["state"], "provider_changed")
        with patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="1"), self.assertRaises(ValueError):
            self.dispatch(execute=True)
        self.assertFalse(self.store.tasks_path.exists())

    def test_canonical_project_and_default(self):
        memory.write(self.store, "user", text="PRIVATE", scope="alpha", pin=True)
        for real in (self.ws, self.root):
            copy = self.root / "copy" / real.name
            copy.mkdir(parents=True)
            task = self.store.create_task("test", project=real.name)
            ident = task["task_id"]
            with self.assertRaises(ValueError):
                self.store._start_run(ident, 1, "RUN-1", copy)
            result = dispatch_to_executor(self.store, "configured", "work", copy, task_id=ident)
            self.assertEqual(result["state"], "task_workspace_mismatch")
            self.assertFalse(dispatch_to_executor(self.store, "configured", "work", copy)["ok"])
            self.assertFalse(dispatch_to_executor(self.store, "configured", "work",
                                                  real / ".." / real.name, task_id=ident)["ok"])
        task = self.store.create_task("default")
        self.assertNotIn("memory_sha256", self.dispatch(task_id=task["task_id"]))
        self.store._start_run(task["task_id"], 1, "RUN-D", self.ws)
        self.store._finish_run(task["task_id"], "RUN-D", "done_unverified")
        with self.assertRaises(ValueError):
            self.store._start_run(task["task_id"], 3, "RUN-X", self.root)

    def test_external_workspace_pinned_and_receipt_copy_rejected(self):
        folder = self.root / "external"
        folder.mkdir()
        other = self.root / "another" / folder.name
        other.mkdir(parents=True)
        ident = self.store.create_task("external", project=folder.name)["task_id"]
        self.store._start_run(ident, 1, "RUN-A", folder)
        self.store._finish_run(ident, "RUN-A", "done_unverified")
        with self.assertRaises(ValueError):
            self.store._start_run(ident, 3, "RUN-B", other)
        create_receipt(folder, ident, [], output_path=self.path, store=self.store)
        copy = self.home / "copy.json"
        copy.write_bytes(self.path.read_bytes())
        with self.assertRaises(ValueError):
            verify_receipt(copy, store=self.store)
        self.assertEqual(verify_receipt(self.path, store=self.store)["verdict"], "PASS")
        self.path.write_text("{}")
        with self.assertRaises(ValueError):
            self.store.update_task(ident, status="done")

    def test_created_background_rechecked(self):
        with patch.object(memory, "background", side_effect=[("", {}), ("changed", {})]) as bg, patch(
                "tribody.executor._launch") as launch:
            result = self.dispatch(execute=True)
            self.assertEqual(result["state"], "background_changed")
            self.assertEqual(bg.call_args.args[1]["task_id"], result["task_id"])
            launch.assert_not_called()

    def test_no_id_memory_and_workspace(self):
        memory.write(self.store, "user", text="PRIVATE", scope="alpha", pin=True)
        preview = self.dispatch()
        self.assertNotIn("PRIVATE", str(preview))
        self.assertFalse(self.store.tasks_path.exists())
        with patch("tribody.executor.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run:
            result = self.dispatch(execute=True, expect_provider="Codex", verify_commands=["python -m unittest"])
            self.assertTrue(result["ok"], result)
            self.assertIn("PRIVATE", str(run.call_args_list[0].args[0]))
            self.assertEqual(preview["memory_sha256"], result["memory_sha256"])
            task = self.store.get_tasks()[0]
            self.assertEqual(task["project"], "alpha")
            self.assertEqual(task["status"], "review")
            self.assertEqual(task["run_id"], result["run_id"])
            with self.assertRaises(ValueError):
                self.store.update_task(task["task_id"], status="done")
            ident = self.store.create_task("other", project="beta")["task_id"]
            self.assertEqual(self.dispatch(execute=True, task_id=ident)["state"], "task_workspace_mismatch")
            self.assertEqual(run.call_count, 2)

    def test_plan_process_cas(self):
        task = self.store.create_task("work", project="alpha")
        opts = dict(task_id=task["task_id"], expected_version=task["version"], client=task["hub_provider"])
        token = self.dispatch(prepare_plan=True, **opts)["plan_id"]
        script = """
import sys
from pathlib import Path
from unittest.mock import patch
from tribody import memory
from tribody.executor import dispatch_to_executor
from tribody.store import TriBodyStore, utc_now
root = Path(sys.argv[1])
memory.ROOT = root
store = TriBodyStore(root / 'data', initialize=False)
quota = dict(remaining_pct=80, synced_at=utc_now())
with (patch('tribody.executor.pools', return_value={'Codex': quota}),
      patch('tribody.quota_policy.refresh_for_dispatch', return_value=False),
      patch('shutil.which', return_value='stub'),
      patch('subprocess.Popen', side_effect=AssertionError),
      patch('tribody.executor._launch', return_value=dict(ok=True, run_result='done_unverified')) as launch):
    result = dispatch_to_executor(store, 'configured', 'work', root / 'projects/alpha',
        execute=True, task_id=sys.argv[2], client=sys.argv[3], expected_version=int(sys.argv[4]),
        plan_id=sys.argv[5], expect_provider='Codex')
    print('won' if launch.called else result['state'])
"""
        args = [sys.executable, "-B", "-c", script, str(self.root), opts["task_id"], opts["client"],
                str(opts["expected_version"]), token]
        workers = [subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                   for _ in range(2)]
        results = [worker.communicate(timeout=20) for worker in workers]
        self.assertEqual([worker.returncode for worker in workers], [0, 0], results)
        states = [out.strip() for out, _ in results]
        self.assertEqual(states.count("won"), 1, results)
        self.assertIn(next(s for s in states if s != "won"), ("task_running", "stale_task_version"))

    def test_duplicate_run_and_retry_after_failure(self):
        ident = self.store.create_task("test", project="alpha")["task_id"]
        def run_once():
            task = next(t for t in self.store.get_tasks() if t["task_id"] == ident)
            opts = dict(task_id=ident, client=task.get("hub_provider", "Gemini"), expected_version=task["version"])
            plan = self.dispatch(**opts, prepare_plan=True)
            return self.dispatch(**opts, execute=True, expect_provider=plan["selection"]["provider"],
                                 plan_id=plan["plan_id"])

        def overlap(*args, **kwargs):
            self.assertEqual(self.dispatch(execute=True, task_id=ident)["state"], "task_running")
            with self.assertRaises(ValueError):
                self.store.update_task(ident, status="review")
            raise OSError("launch failed")
        with patch("tribody.executor.subprocess.run", side_effect=overlap) as run:
            self.assertFalse(run_once()["ok"])
            run.assert_called_once()
        self.assertEqual(self.dispatch(task_id=ident, expected_version=1)["state"], "stale_task_version")
        with patch("tribody.executor.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")):
            self.assertTrue(run_once()["ok"])
        self.assertEqual(self.store.get_tasks()[0]["run_version"], 2)
