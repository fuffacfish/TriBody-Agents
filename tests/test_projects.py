"""Offline project identity, scope isolation and card regressions."""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tribody import memory, projects
from tribody.__main__ import main
from tribody.config import save_config
from tribody.executor import dispatch_to_executor
from tribody.store import TriBodyStore
from tribody.verify import create_receipt, verify_receipt, project_matches


class Projects(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.folder = self.root / "projects" / "alpha"
        self.folder.mkdir(parents=True)
        self.home = self.root / "home"
        self.store = TriBodyStore(self.home, initialize=False)
        for p in (patch.object(memory, "ROOT", self.root), patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="0")):
            p.start()
            self.addCleanup(p.stop)

    def cli(self, *args, ok=True):
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["--data-dir", str(self.home), *args, "--json"])
        result = json.loads(output.getvalue())
        self.assertEqual(code == 0, ok, result)
        self.assertEqual(result["ok"], ok, result)
        return result

    def register(self, name="alpha"):
        return self.cli("project", "register", name, "--goal", "goal-one")["project"]["project_id"]

    def test_preview_readonly_orphans_and_conflict(self):
        self.assertEqual(len(self.cli("project", "preview")["directories"]), 2)
        self.assertFalse(self.home.exists())
        self.store.create_task("old", project="beta")
        lesson = memory.write(self.store, "user", scope="alpha", text="lost")["event"]
        self.folder.rename(self.folder.with_name("beta"))
        preview = self.cli("project", "preview")
        self.assertEqual(preview["lost_lessons"][0]["id"], lesson["id"])
        self.assertEqual(preview["legacy_or_unresolved_tasks"][0]["project"], "beta")
        self.assertFalse(projects._path(self.store).exists())
        self.folder.mkdir()
        pid = self.register()
        self.folder.with_name("beta").rmdir()
        self.folder.rename(self.folder.with_name("beta"))
        self.cli("project", "move", pid, "beta", "--confirm", ok=False)

    def test_history_survives_reuse(self):
        task = self.store.create_task("legacy", project="projects/alpha", stage="review")
        legacy = memory.write(self.store, task["task_id"], text="legacy", pin=True)["event"]["id"]
        before = memory.journal(self.store).read_bytes()
        pid = self.register()
        task2 = self.store.create_task("new", project=pid, stage="review")
        self.assertEqual(task2["project_id"], pid)
        snapshot = self.store.tasks_path.read_bytes()
        current = memory.write(self.store, task2["task_id"], text="current1", pin=True)["event"]
        self.assertEqual(current["project_id"], pid)
        beta = self.folder.rename(self.folder.with_name("beta"))
        self.assertIn(pid, str(self.cli("project", "preview")["directories"]))
        self.cli("project", "register", "beta", ok=False)
        self.cli("memory", "context", "--scope", "beta", ok=False)
        self.cli("memory", "context", "--scope", pid, ok=False)
        self.cli("project", "move", pid, "beta", "--confirm")
        self.assertEqual(snapshot, self.store.tasks_path.read_bytes())
        self.assertTrue(memory.journal(self.store).read_bytes().startswith(before))
        self.folder.mkdir()
        self.cli("memory", "context", "--scope", "alpha", ok=False)
        second = self.register()
        self.assertNotEqual(pid, second)
        self.assertNotIn("legacy", memory.context(self.store, second)["text"])
        new = self.store.create_task("reuse", project="alpha")
        self.assertEqual(new["project_id"], second)
        for t in task, task2:
            self.assertFalse(project_matches(t, self.folder, self.store))
            self.assertTrue(project_matches(t, beta, self.store))
            self.assertIn("legacy", memory.background(self.store, t, beta)[0])
            self.assertNotIn("legacy", memory.background(self.store, t, self.folder)[0])
        self.assertTrue(project_matches(new, self.folder, self.store))
        self.assertNotIn("current1", memory.background(self.store, new, self.folder)[0])
        self.assertIn("current1", self.cli("memory", "search", "--scope", pid)["text"])
        self.cli("memory", "retire", legacy, "--source", "user", "--scope", second, ok=False)
        repl = self.cli("memory", "add", "--source", task["task_id"], "--supersedes", legacy,
                        "--scope", "beta", "--pin", "replacement")["event"]
        self.assertEqual(repl["project_id"], pid)
        self.cli("memory", "retire", repl["id"], "--source", task2["task_id"])
        self.assertNotIn("replacement", memory.context(self.store, pid)["text"])
        self.assertNotIn("legacy", memory.context(self.store, pid)["text"])
        self.assertEqual(projects.load(self.store)[second]["legacy_scope"], None)

    def test_default_pins_directory_without_project_memory(self):
        pid = self.register()
        ident = self.store.create_task("unscoped")["task_id"]
        self.store._start_run(ident, 1, "RUN-A", self.folder)
        self.store._finish_run(ident, "RUN-A", "done_unverified")
        out = self.home / "default.json"
        create_receipt(self.folder, ident, [], output_path=out, store=self.store)
        self.assertEqual(verify_receipt(out, store=self.store)["verdict"], "PASS")
        task = self.store.get_tasks()[0]
        self.assertEqual(task["workspace_identity"], projects.identity("alpha"))
        self.assertNotIn("project_id", task)
        self.assertNotIn("goal-one", memory.background(self.store, task, self.folder)[0])
        legacy = task.copy()
        del legacy["workspace_identity"]
        self.assertTrue(project_matches(legacy, self.folder, self.store))
        beta = self.folder.rename(self.folder.with_name("beta"))
        self.cli("project", "move", pid, "beta", "--confirm")
        shutil.copytree(beta, self.folder)
        self.register()
        for old in task, legacy:
            self.assertFalse(project_matches(old, self.folder, self.store))
            self.assertFalse(project_matches(old, beta, self.store))
        with self.assertRaises(ValueError):
            verify_receipt(out, store=self.store)
        with self.assertRaises(ValueError):
            self.store.update_task(ident, status="done")
        with self.assertRaisesRegex(ValueError, "task_workspace_mismatch"):
            self.store._start_run(ident, task["version"], "RUN-B", self.folder)
        fresh = self.store.create_task("fresh")
        self.store._start_run(fresh["task_id"], 1, "RUN-C", self.folder)

    def test_default_rejects_unregistered_replacement(self):
        ident = self.store.create_task("unscoped")["task_id"]
        self.store._start_run(ident, 1, "RUN-A", self.folder)
        self.store._finish_run(ident, "RUN-A", "done_unverified")
        task = self.store.get_tasks()[0]
        original = self.folder.rename(self.folder.with_name("saved"))
        shutil.copytree(original, self.folder)
        self.assertFalse(project_matches(task, self.folder, self.store))
        with self.assertRaisesRegex(ValueError, "task_project_mismatch"):
            create_receipt(self.folder, ident, [], output_path=self.home / "r.json", store=self.store)

    def test_legacy_label_without_memory_scope(self):
        folder = self.folder.with_name("C++")
        folder.mkdir()
        task = self.store.create_task("legacy", project="C++")
        ident = task["task_id"]
        self.assertTrue(project_matches(task, folder, self.store))
        pid = self.register()
        self.assertTrue(project_matches(task, folder, self.store))
        self.assertTrue(project_matches(dict(task, project="projects/C++"), folder, self.store))
        self.assertFalse(project_matches(dict(task, project_id=pid), folder, self.store))
        self.assertFalse(project_matches(task, self.folder, self.store))
        self.assertFalse(project_matches(task, folder / ".." / "C++", self.store))
        self.assertNotIn("goal-one", memory.background(self.store, task, folder)[0])
        save_config(self.home, {"executors": {"custom": {"command": ["worker", "{prompt}"]}}})
        with patch("tribody.executor.shutil.which", return_value="stub"), patch(
                "tribody.executor.subprocess.run") as run:
            preview = dispatch_to_executor(self.store, "custom", "test", folder, task_id=ident)
            self.assertTrue(preview["ok"], preview)
            run.assert_not_called()
        self.store._start_run(ident, 1, "RUN-A", folder)
        self.store._finish_run(ident, "RUN-A", "done_unverified")
        out = self.home / "cpp.json"
        create_receipt(folder, ident, [], output_path=out, store=self.store)
        self.assertEqual(verify_receipt(out, store=self.store)["verdict"], "PASS")
        saved = folder.rename(folder.with_name("saved"))
        self.folder.rename(folder)
        self.assertFalse(project_matches(task, folder, self.store))
        folder.rename(self.folder)
        saved.rename(folder)
        self.assertTrue(project_matches(task, folder, self.store))
        projects._path(self.store).write_bytes(b"{")
        self.assertFalse(project_matches(task, folder, self.store))

    def test_copy_and_receipt(self):
        pid = self.register()
        task = self.store.create_task("one", project="alpha")
        ident = task["task_id"]
        self.store._start_run(ident, 1, "RUN-A", self.folder)
        self.store._finish_run(ident, "RUN-A", "done_unverified")
        out = self.home / "r.json"
        create_receipt(self.folder, ident, [], output_path=out, store=self.store)
        self.assertEqual(verify_receipt(out, store=self.store)["verdict"], "PASS")
        other = self.folder.rename(self.folder.with_name("copy"))
        self.folder.mkdir()
        self.cli("project", "register", "alpha", ok=False)
        self.cli("project", "move", pid, "copy", "--confirm", ok=False)
        self.cli("memory", "context", "--scope", "alpha", ok=False)
        with self.assertRaises(ValueError):
            verify_receipt(out, store=self.store)
        with self.assertRaises(ValueError):
            self.store.update_task(ident, status="done")
        result = dispatch_to_executor(self.store, "configured", "preview", self.folder, task_id=ident)
        self.assertEqual(result["state"], "task_workspace_mismatch")
        self.folder.rmdir()
        fake = other.with_name("fake")
        fake.mkdir()
        self.cli("project", "move", pid, "fake", "--confirm", ok=False)
        self.cli("project", "move", pid, "copy", "--confirm")
        self.store._start_run(ident, self.store.get_tasks()[0]["version"], "RUN-B", other)
        self.assertEqual(self.store.get_tasks()[0]["workspace"], str(other))

    def test_dispatch_preview_current_profile_after_move(self):
        save_config(self.home, {"executors": {"custom": {"command": ["worker", "{prompt}"]}}})
        pid = self.register()
        task = self.store.create_task("work", project=pid)
        self.cli("project", "update", pid, "--current", "private-detail")
        beta = self.folder.rename(self.folder.with_name("beta"))
        self.cli("project", "move", pid, "beta", "--confirm")
        self.folder.mkdir()
        self.register()
        with patch("tribody.executor.shutil.which", return_value="stub"), patch(
                "tribody.executor.subprocess.run") as run:
            for ident in (None, task["task_id"]):
                preview = dispatch_to_executor(self.store, "custom", "test", beta, task_id=ident)
                self.assertTrue(preview["ok"], preview)
                card, meta = memory.background(self.store, task, beta)
                self.assertIn("private-detail", card)
                self.assertEqual(preview["memory_sha256"], meta["memory_sha256"])
                self.assertNotIn("private-detail", str(preview))
            run.assert_not_called()
        self.assertFalse(project_matches(dict(task, project="outside"), beta, self.store))
        self.assertFalse(project_matches(dict(task, project_id="P-" + "0" * 32), beta, self.store))
        self.assertFalse(project_matches(task, beta / ".." / "beta", self.store))
        self.assertNotIn("private-detail", memory.context(self.store, "alpha")["text"])

    def test_root_guards_child_and_corruption(self):
        pid = self.register(self.root.name)
        self.assertEqual(memory.context(self.store, pid)["scope"], self.root.name)
        self.assertEqual(len(self.cli("project", "list")["projects"]), 1)
        for name in ("projects/" + self.root.name, "../alpha", "projects/../alpha", "global",
                     str(self.folder), "projects//alpha", "alpha/sub", "alpha.", self.root.name):
            self.cli("project", "register", name, ok=False)
        self.cli("project", "move", pid, "alpha", "--confirm", ok=False)
        with patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="1"):
            self.cli("project", "register", "alpha", ok=False)
            self.cli("project", "update", pid, "--goal", "bad", ok=False)
        path = projects._path(self.store)
        path.write_bytes(b"{")
        self.cli("project", "register", "alpha", ok=False)
        self.assertEqual(path.read_bytes(), b"{")
        self.assertIn("memory_warning", memory.background(self.store, None, self.folder)[1])

    def test_card_decisions_and_budget(self):
        pid = self.register()
        self.cli("project", "update", pid, "--constraints", "C" * 500, "--current", "context-one")
        for state in ("rejected", "proposed", "deferred", "adopted"):
            self.cli("memory", "add", "--scope", pid, "--source", "user", "--state", state,
                     "--priority", "high", "--pin", "--reason", "why-" + state, "choice-" + state)
        self.cli("memory", "add", "--scope", pid, "--source", "user", "--state", "deferred",
                 "--priority", "required", "invalid", ok=False)
        for _ in range(2):
            dup = self.cli("memory", "add", "--scope", pid, "--source", "user",
                           "--priority", "required", "mandatory")
        self.assertIn("duplicates", dup)
        card = memory.context(self.store, pid, budget=256)
        self.assertTrue(card["over_budget"])
        self.assertIn("mandatory", card["text"])
        self.assertIn("C" * 500, card["text"])
        self.assertIn("profile.current", card["index"])
        full = memory.context(self.store, pid)["text"]
        self.assertIn("why-adopted", full)
        self.assertIn("context-one", full)
        for state in ("deferred", "rejected", "proposed"):
            self.assertNotIn("choice-" + state, full)
            self.assertIn("choice-" + state, memory.context(self.store, pid, keyword="why-" + state)["text"])
        self.cli("memory", "add", "--scope", pid, "--source", "user", "--type", "proposal",
                 "--pin", "unapproved")
        self.assertNotIn("unapproved", memory.context(self.store, pid)["text"])
        self.cli("memory", "add", "--scope", pid, "--source", "user", "--state", "deferred",
                 "--supersedes", dup["event"]["id"], "not active", ok=False)

    def test_atomic_updates(self):
        pid = self.register()
        code = ("import sys, pathlib; from tribody import memory,projects; from tribody.store import TriBodyStore;"
                "memory.ROOT=pathlib.Path(sys.argv[1]); "
                "projects.change(TriBodyStore(memory.ROOT/'home',initialize=False),'update',sys.argv[2],"
                "**{sys.argv[3]:'updated'})")
        fields = ("goal", "architecture", "current")
        procs = [subprocess.Popen([sys.executable, "-c", code, str(self.root), pid, field],
                                  stderr=subprocess.PIPE) for field in fields]
        for proc in procs:
            _, err = proc.communicate(timeout=15)
            self.assertEqual(proc.returncode, 0, err)
        item = self.cli("project", "show", pid)["project"]
        self.assertEqual(len(item["history"]), 3)
        for field in fields:
            self.assertEqual(item["profile"][field], "updated")
