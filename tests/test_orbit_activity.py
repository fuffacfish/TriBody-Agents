import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from tribody.server import TriBodyApp
from tribody.orbit import project_orbit


class OrbitActivity(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "repo_%"
        self.app = TriBodyApp(self.root / "data")
        self.config = self.app.store.get_config()
        self.config["roles"]["hub"]["provider"] = "Codex"
        self.option = self.config.setdefault("collectors", {}).setdefault("codex_hub", {})
        for ctx in (patch.dict(os.environ, CODEX_HOME=temp.name),
                    patch.object(self.app.store, "get_config", return_value=self.config)):
            ctx.start()
            self.addCleanup(ctx.stop)

    def node(self, role):
        return next(n for n in self.app.snapshot()["orbit"]["nodes"] if n["id"] == role)

    def thread(self, name, cwd=None, source="vscode", archived=0, updated=999, extended=False):
        path = self.root.parent / "sessions" / name
        path.parent.mkdir(exist_ok=True)
        with closing(sqlite3.connect(self.root.parent / "state_5.sqlite")) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS threads(
                cwd,source,originator,thread_source,archived,updated_at,rollout_path)""")
            db.execute("INSERT INTO threads VALUES(?,?,'Codex Desktop','user',?,?,?)",
                       (cwd or str(self.root), source, archived, updated,
                        ("\\\\?\\" if extended else "") + str(path)))
            db.commit()
        return path

    @staticmethod
    def event(tag, ordinal=""):
        return ('{"timestamp":"1970-01-01T00:16:39.000Z",' + ordinal +
                '"type": "event_msg", "payload": {"type": "' + tag + '"}}\n').encode()

    def count(self):
        return self.node("hub")["active_conversation_count"]

    def test_desktop_scope_expiry_and_opt_in(self):
        with patch("tribody.collectors.sqlite3.connect") as connect:
            for value in (False, 1, "true"):
                self.option["enabled"] = value
                self.assertIsNone(self.node("hub")["active_conversation_count"])
            self.option["enabled"] = True
            self.app.snapshot(force_demo=True)
            self.config["roles"]["hub"]["provider"] = "Gemini"
            self.assertNotIn("active_conversation_count", self.node("hub"))
            connect.assert_not_called()
        self.config["roles"]["hub"]["provider"] = "Codex"
        path = self.root.parent / "state_5.sqlite"
        self.assertIsNone(self.node("hub")["active_conversation_count"])
        self.assertFalse(path.exists())
        root = str(self.root)
        for i, kwargs in enumerate([
                {}, dict(cwd="\\\\?\\" + root + "\\projects\\sub", updated=700, extended=True),
                dict(cwd=root + "2"), dict(cwd=root + "/projects-old/sub"),
                dict(source="exec"), dict(archived=1), dict(updated=699)]):
            self.thread(f"{i}.jsonl", **kwargs).write_bytes(self.event("task_started"))
        task = dict(task_id="old", owner="hub", status="in_progress")
        with patch.object(self.app.store, "get_tasks", return_value=[task]), \
                patch("tribody.collectors.time.time", return_value=1000) as clock:
            hub = self.node("hub")
            self.assertEqual(hub["active_conversation_count"], 2)
            self.assertEqual(len(hub["satellites"]), 2)
            self.assertNotIn(root, str(hub))
            clock.return_value = 1300
            self.assertFalse(self.node("hub")["active"])

    @patch("tribody.collectors.time.time", return_value=1000)
    def test_latest_desktop_turn(self, clock):
        self.option["enabled"] = True
        path = self.thread("turn.jsonl")
        start = self.event("task_started", '"ordinal":123,')
        noise = (start.replace(b"event_msg", b"response_item") +
                 b'{"nested":' + start.strip() + b'}\n' + self.event("exec_command_end"))
        path.write_bytes(noise)
        self.assertEqual(self.count(), 0)
        for tag in ("task_complete", "turn_aborted", "task_cancelled", "turn_interrupted",
                    "task_failed", "error"):
            with self.subTest(tag=tag):
                path.write_bytes(start + self.event(tag) + noise)
                self.assertEqual(self.count(), 0)
        path.write_bytes(path.read_bytes() + start + b'{"timestamp":"1970-')
        self.assertEqual(self.count(), 1)
        path.write_bytes(self.event("task_complete") + start[:-2])
        self.assertEqual(self.count(), 0)

    @patch("tribody.collectors.time.time", return_value=1000)
    def test_event_header_split_across_blocks(self, clock):
        self.option["enabled"] = True
        path = self.thread("boundary.jsonl")
        start = self.event("task_started")
        for tag, expected in (("task_started", 1), ("task_complete", 0)):
            marker = self.event(tag)
            tail = b'{"body":"' + b"x" * (65536 - len(marker) + 35) + b'"}\n'
            previous = self.event("turn_aborted") if expected else start
            path.write_bytes(previous + marker + tail)
            self.assertEqual(self.count(), expected)

    @patch("tribody.collectors.time.time", return_value=1000)
    def test_long_turn_and_mixed_rollouts(self, clock):
        self.option["enabled"] = True
        start = self.event("task_started")
        path = self.thread("long.jsonl")
        path.write_bytes(start.replace(b"16:39", b"00:01") +
                         b'{"body":"' + b"x" * (4 * 1024 * 1024) + b'"}\n' +
                         self.event("token_count"))
        self.thread("done.jsonl").write_bytes(start + self.event("task_complete"))
        self.thread("missing.jsonl")
        self.thread("bad.jsonl").write_bytes(b"\xff\n")
        self.thread("wrong.txt").write_bytes(start)
        self.thread("../outside.jsonl").write_bytes(start)
        try:
            self.thread("link.jsonl").symlink_to(self.root.parent / "outside.jsonl")
        except OSError:
            pass  # Windows may require Developer Mode to create symlinks.
        self.assertEqual(self.count(), 1)
        clock.return_value = 1300
        self.assertEqual(self.count(), 0)

    def test_tracked_executor_uses_store_runs(self):
        snap = dict(antigravity={"roles": ["executor"]}, sessions=[
            dict(role="executor", status="running", session_id="monitor", source="antigravity"),
            dict(role="executor", status="running", session_id="RUN-A", task_id="A"),
            dict(role="executor", status="idle", session_id="RUN-B", task_id="B"),
        ], tasks=[dict(task_id=t, status="in_progress", owner="executor") for t in "AB"])
        for effort in ("xhigh", "max", "unknown", None):
            rows = [dict(run_id="RUN-B", phase="before", effort="low")]
            if effort:
                rows.append(dict(run_id="RUN-A", phase="before", effort=effort))
            nodes = project_orbit(snap, history=rows)["nodes"]
            node = next(n for n in nodes if n["id"] == "executor")
            self.assertEqual([s["id"] for s in node["satellites"]], ["monitor"])
            self.assertEqual(node["active_session_count"], 1)
            self.assertEqual(node["executing_task_count"], 1)
            self.assertEqual(node["active_efforts"], [None if effort == "unknown" else effort])

    def test_running_efforts_outside_recent(self):
        sessions = [dict(session_id=str(i), role="executor", task_id=tid, status="running")
                    for i, tid in enumerate(("A", "A", "B"))]
        sessions.append(dict(session_id="4", role="executor", status="idle"))
        tasks = [dict(task_id="A", status="in_progress"), dict(task_id="B", status="review")]
        rows = [dict(run_id=str(i), phase="before", effort=e)
                for i, e in enumerate(["high", "low", None] + ["medium"] * 6)]
        with patch.object(self.app.store, "scheduler_history", return_value=rows) as history, \
                patch.object(self.app.store, "get_tasks", return_value=tasks), \
                patch.object(self.app.store, "get_sessions", return_value=sessions):
            snap = self.app.snapshot()
            history.assert_called_once()
        self.assertEqual(len(snap["scheduler_recent"]), 5)
        node = next(n for n in snap["orbit"]["nodes"] if n["id"] == "executor")
        self.assertEqual(node["active_efforts"], ["low", "high", None])
        self.assertEqual(node["active_session_count"], 3)
        self.assertEqual(node["executing_task_count"], 1)
