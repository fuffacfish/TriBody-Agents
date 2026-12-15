import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tribody import memory
from tribody.__main__ import main
from tribody.config import update_config
from tribody.executor import dispatch_to_executor
from tribody.providers import plan
from tribody.store import TriBodyStore, utc_now


class Lessons(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.a = self.root / "projects" / "alpha"
        self.b = self.a.with_name("alpha2")
        self.a.mkdir(parents=True)
        self.b.mkdir()
        home = self.root / "data"
        update_config(home, {"hub_switch": {"gemini_model": "Gemini 4 Neon"}})
        self.store = TriBodyStore(home)
        self.path = memory.journal(self.store)
        for stub in (patch.object(memory, "ROOT", self.root),
                     patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="0")):
            stub.start()
            self.addCleanup(stub.stop)

    def cli(self, *args):
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["--data-dir", str(self.store.data_dir), "memory", *args, "--json"])
        result = json.loads(output.getvalue())
        self.assertEqual(result["ok"], code == 0)
        return result

    def add(self, text, scope="alpha", **kwargs):
        return memory.write(self.store, "user", scope=scope, text=text, pin=True, **kwargs)["event"]

    def test_cli_preferences_and_child(self):
        prefs = self.store.data_dir / "user_prefs.md"
        prefs.write_text("X" + "偏" * 500, encoding="utf-8")
        with patch.object(Path, "cwd", return_value=self.a):
            row = self.cli("add", "--source", "user", "--pin", "hello")["event"]
            result = self.cli("context")
            self.assertEqual(len(result["preferences"].encode()), 1198)
            self.assertIn("hello", result["text"])
            self.assertIn(row["id"], self.cli("search", "HELLO")["text"])
            with patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="1"):
                self.assertNotIn("preferences", self.cli("context"))
                self.assertFalse(self.cli("retire", row["id"], "--source", "user")["ok"])
                self.assertFalse(self.cli("add", "--source", "user", "bad")["ok"])
            self.assertTrue(self.cli("retire", row["id"], "--source", "user")["ok"])
            self.assertEqual(self.cli("context")["text"], "")

    def test_sources(self):
        task = self.store.create_task("t", project="projects/alpha")["task_id"]
        with self.assertRaises(ValueError):
            memory.write(self.store, task, text="early")
        self.store.update_task(task, stage="review")
        self.assertEqual(memory.write(self.store, task, text="ok")["event"]["scope"], "alpha")
        event = self.store.record_dispatch("executor", "hub", "failed", "receipt", "failed", task)
        ev = event["event_id"]
        result = memory.write(self.store, ev, text="lesson", pin=True)
        self.assertEqual(result["event"]["receipt_status"], "failed")
        self.assertFalse(result["event"]["pinned"])
        other = self.store.record_dispatch("hub", "executor", "brief")["event_id"]
        bare = self.store.record_dispatch("executor", "hub", "ok", "receipt", "verified")["event_id"]
        for source, scope in ((task, "alpha2"), (ev, "global"), (other, "alpha"),
                              ("EV-missing", "alpha"), ("T-missing", "alpha"), (bare, None)):
            with self.assertRaises(ValueError):
                memory.write(self.store, source, text="bad", scope=scope)
        self.assertTrue(memory.write(self.store, bare, scope="global", text="ok", pin=True)["event"]["pinned"])

    def test_atomic_history(self):
        first = self.add("old")["id"]
        with self.assertRaises(ValueError):
            self.add("other", "alpha2", supersedes=first)
        second = self.add("new", supersedes=first)["id"]
        self.assertEqual(list(memory.read(self.store)), [second])
        memory.write(self.store, "user", retire=True, supersedes=second)
        for target in (first, second):
            with self.assertRaises(ValueError):
                memory.write(self.store, "user", retire=True, supersedes=target)
        self.assertEqual(len(self.path.read_bytes().splitlines()), 3)
        self.assertFalse(memory.read(self.store))

    def test_budget(self):
        big = "字" * 200
        with self.assertRaises(ValueError):
            self.add(big + "x")
        small = self.add("tiny")["id"]
        for _ in range(3):
            self.assertTrue(self.add(big)["pinned"])
        self.assertFalse(self.add(big, "global")["pinned"])
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            self.add(big, supersedes=small)
        self.assertEqual(self.path.read_bytes(), before)
        for i in range(6):
            memory.write(self.store, "user", scope="alpha", text=f"item{i}")
        active = memory.read(self.store)
        self.assertLessEqual(len(memory.render(active, "alpha")[0].encode()), 2400)
        self.assertEqual(memory.render(active, "alpha", "item")[0].count("item"), 5)
        output, omitted = memory.render(active, "alpha", "字")
        self.assertTrue(omitted)
        self.assertIn("省略", output)
        self.assertLessEqual(len(output.encode()), 1500)
        self.assertEqual(output.count("字") % 200, 0)

    def test_lock_across_processes(self):
        script = ("from tribody.memory import write_lock, Path; import sys\n"
                  "with write_lock(Path(sys.argv[1]), timeout=.1): print('unexpected')")
        with memory.write_lock(self.path):
            proc = subprocess.run([sys.executable, "-c", script, str(self.path)],
                                  capture_output=True, timeout=10)
        self.assertIn(b"memory write lock timeout", proc.stderr)
        self.assertTrue(self.add("released"))

    def test_workspace_boundary(self):
        self.add("private")
        self.add("common", "global")
        self.add("root-only", self.root.name)
        for project, path in (("alpha", self.b), ("alpha2", self.a), ("../alpha", self.a),
                              ("alpha", self.b / ".." / "alpha"), ("alpha", self.root),
                              ("alpha", self.a / "nested"), ("default", self.a)):
            card, _ = memory.background(self.store, {"project": project}, path)
            self.assertIn("common", card)
            self.assertNotIn("private", card)
            self.assertNotIn("root-only", card)
        self.assertIn("root-only", memory.background(self.store, {"project": self.root.name}, self.root)[0])
        self.assertIn("private", memory.background(self.store, {"project": "projects/alpha"}, self.a)[0])

    def test_corruption(self):
        self.add("valid", "global")
        raw = self.path.read_bytes()
        for broken in (raw[:-1], raw + raw, raw + b"{}\n", raw + b"{", raw + b"\xff\n"):
            self.path.write_bytes(broken)
            with self.assertRaisesRegex(ValueError, "line"):
                self.add("bad")
            self.assertEqual(self.path.read_bytes(), broken)
            self.assertIn("memory_warning", memory.background(self.store, None, self.a)[1])

    def test_cli_process_and_echo(self):
        base = [sys.executable, "-m", "tribody", "--data-dir", str(self.store.data_dir),
                "memory", "--json"]
        env = dict(os.environ, PYTHONUTF8="1")
        for args in (["add", "--source", "user", "--scope", "global", "--pin", "跨项目"],
                     ["context", "--scope", "global"]):
            proc = subprocess.run(base + args, env=env, capture_output=True, timeout=10)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            result = json.loads(proc.stdout)
            self.assertTrue(result["ok"])
        card = result["text"]
        self.assertIn("跨项目", card)
        for echo in (card, json.dumps(card), json.dumps(card, ensure_ascii=False)):
            cleaned = memory.redact_echo(echo, card)
            self.assertNotIn("跨项目", cleaned)
            self.assertIn("[memory redacted]", cleaned)

    def test_dispatch_both_modes(self):
        usage = dict(remaining_pct=80, window_label="5h", synced_at=utc_now())
        (self.store.data_dir / "user_prefs.md").write_text("HUBONLY")
        with patch("tribody.executor.pools", return_value={"Codex": usage, "Gemini": usage}), \
             patch("tribody.quota_policy.refresh_for_dispatch", return_value=False), \
             patch("tribody.executor.shutil.which", return_value="stub"), \
             patch("tribody.executor.agy_path", return_value="stub"), \
             patch("tribody.providers.agy_path", return_value="stub"), \
             patch("tribody.executor.plan", wraps=plan) as planner, \
             patch("tribody.executor.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run:
            for provider in ("Codex", "Gemini"):
                task = self.store.create_task("test", project="alpha", executor_mode=provider)

                def dispatch(execute=False):
                    return dispatch_to_executor(self.store, "configured", "work", self.a,
                                                execute=execute, task_id=task["task_id"], expect_provider=provider)

                empty = dispatch()
                self.assertNotIn("memory_sha256", empty)
                lesson = self.add("PRIVATE architecture redesign")
                preview = dispatch()
                self.assertNotIn("PRIVATE", str(preview))
                self.assertEqual(empty["selection"]["complexity"], preview["selection"]["complexity"])
                brief = planner.call_args.args[3]
                actual = dispatch(True)
                self.assertEqual(actual["memory_sha256"], preview["memory_sha256"])
                self.assertEqual(brief, planner.call_args.args[3])
                self.assertIn("PRIVATE", brief)
                argv = str(run.call_args.args[0])
                self.assertIn("PRIVATE", argv)
                self.assertNotIn("HUBONLY", argv)
                self.assertNotIn("PRIVATE", str(self.store.scheduler_history()))
                self.assertIn(actual["memory_sha256"], str(self.store.scheduler_history()))
                dispatch()
                memory.write(self.store, "user", retire=True, supersedes=lesson["id"])
                self.assertTrue(dispatch(True)["ok"])
                self.assertNotIn("PRIVATE", str(run.call_args.args[0]))
                self.assertNotIn("PRIVATE", planner.call_args.args[3])
            self.path.write_bytes(b"{")
            result = dispatch(True)
            self.assertTrue(result["ok"])
            self.assertIn("memory_warning", result)
