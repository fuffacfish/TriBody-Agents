"""Local server integration using synthetic responses, no provider account."""

import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from tribody.antigravity import CACHE, POLL_SECONDS, AntigravityMonitor
from tribody import quota_policy
from tribody.config import _atomic_write_json, update_config
from tribody.routing import reserve_advisor_gate
from tribody.server import TriBodyApp, make_handler
from tribody.store import utc_now

ON = {"collectors": {"antigravity": {"enabled": True}}}
OFF = {"collectors": {"antigravity": {"enabled": False}}}
IDLE = {"sessions": [], "status": "ok", "unattributed": 0}


def usage():
    def quota(pct, pool):
        return {"remaining_pct": pct, "source": "agy_usage", "window_label": "5h",
                "pool": pool, "synced_at": utc_now(), "resets_at": None}

    return {"status": "ok", "quotas": {"gemini": quota(42, "gemini"), "claude": quota(0, "claude_gpt")}}


class AutoSyncTests(unittest.TestCase):
    def setUp(self):
        storage = tempfile.TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.home = Path(storage.name)
        update_config(self.home, {"roles": {"executor": {"provider": "Manual"}}})
        self.app = TriBodyApp(self.home)
        self.addCleanup(self.app.close)
        for name, value in (("fetch_agy_usage", usage()), ("collect_activity", IDLE)):
            stub = patch("tribody.antigravity." + name, return_value=value)
            setattr(self, name, stub.start())
            self.addCleanup(stub.stop)
        self.cache = self.home / CACHE

    def test_recent_legacy_cache_refreshes_immediately(self):
        update_config(self.home, ON)
        monitor = AntigravityMonitor(self.home)
        for outcome in ("upgraded", "partial", "timeout"):
            with self.subTest(outcome=outcome):
                legacy = dict(usage(), attempt_at=time.time())
                legacy["quotas"]["claude"]["windows"] = {}
                _atomic_write_json(self.cache, legacy)
                self.assertGreater(quota_policy.delay(self.cache, POLL_SECONDS), POLL_SECONDS - 5)
                result = usage()
                if outcome == "upgraded":
                    for row in result["quotas"].values():
                        row["windows"] = {
                            key: {"remaining_pct": row["remaining_pct"], "resets_at": None}
                            for key in ("300", "10080")
                        }
                else:
                    result["status"] = outcome
                self.fetch_agy_usage.reset_mock()
                self.fetch_agy_usage.return_value = result
                stop = Mock(wraps=threading.Event())
                # Allow the short post-refresh wait, then stop on the next wait.
                stop.wait.side_effect = lambda _: stop.set() if stop.wait.call_count == 2 else None
                monitor._poll(stop)
                self.fetch_agy_usage.assert_called_once_with()
                self.assertEqual([call.args for call in stop.wait.call_args_list], [(0.2,), (5,)])
                saved = json.loads(self.cache.read_text(encoding="utf-8"))
                self.assertEqual(saved["status"], "ok" if outcome == "upgraded" else outcome)
                if outcome == "upgraded":
                    self.assertEqual(set(saved["quotas"]["gemini"]["windows"]), {"300", "10080"})

    def test_disabled_demo_and_unmapped_do_not_probe(self):
        self.app.configure()
        self.assertFalse(self.app.snapshot()["antigravity"]["enabled"])
        self.app.configure(patch=ON, demo=True)
        self.assertTrue(self.app.snapshot()["is_demo"])
        self.assertNotIn("antigravity", self.app.snapshot())
        self.app.snapshot(force_demo=False)
        self.app.configure(patch={"roles": {"hub": {"provider": "Other"}, "advisor": {"provider": "Claude Code"}}},
                           demo=False)
        self.assertEqual(self.app.snapshot()["antigravity"]["quota_status"], "unmapped")
        self.fetch_agy_usage.assert_not_called()
        self.collect_activity.assert_not_called()
        self.assertFalse(self.cache.exists())

    def test_slow_cli_cannot_block_views_or_write_after_opt_out(self):
        started, finish, returned = threading.Event(), threading.Event(), threading.Event()

        def slow():
            started.set()
            finish.wait(4)
            returned.set()
            return usage()

        self.fetch_agy_usage.side_effect = slow
        self.app.configure(patch=ON)
        self.assertTrue(started.wait(2))
        try:
            for _ in range(5):
                self.assertEqual(self.app.snapshot()["antigravity"]["quota_status"], "pending")
            self.fetch_agy_usage.assert_called_once()
            self.app.configure(patch=OFF)
        finally:
            finish.set()
        self.assertTrue(returned.wait(2))
        self.assertFalse(self.cache.exists())

    def test_overlay_reports_quota_without_blocking_gate_or_overwriting_manual_quota(self):
        self.app.store.set_quota("hub", 88)
        self.app.store.set_quota("advisor", 75)
        update_config(self.home, ON)
        _atomic_write_json(self.cache, usage())
        self.app.store.set_quota("executor", 60)
        snap = self.app.snapshot()
        self.assertEqual([n["remaining_pct"] for n in snap["orbit"]["nodes"]], [42, 60, 0])
        self.assertEqual(snap["routing"]["gate_budget"]["mode"], "unlimited")
        result = reserve_advisor_gate(self.app.store, "event", "major_plan_fork")
        self.assertTrue(result["allowed"])
        self.assertEqual(self.app.store.get_gates(), [result["record"]])
        update_config(self.home, OFF)
        self.assertEqual([n["remaining_pct"] for n in self.app.snapshot()["orbit"]["nodes"]], [88, 60, 75])

    def test_unavailable_expired_partial_and_stale_are_never_manual_or_full(self):
        self.app.store.set_quota("advisor", 100)
        update_config(self.home, ON)
        for field in ("synced_at", "resets_at"):
            values = usage()
            values["quotas"]["claude"][field] = "2000-01-01T00:00:00Z"
            _atomic_write_json(self.cache, values)
            snap = self.app.snapshot()
            self.assertEqual(snap["antigravity"]["quota_status"], "partial")
            self.assertIsNone(snap["quotas"]["advisor"]["remaining_pct"])
            self.assertEqual(snap["routing"]["gate_budget"]["mode"], "unlimited")
        _atomic_write_json(self.cache, {"status": "cli_error", "quotas": {}})
        self.assertIsNone(self.app.store.get_quotas()["advisor"]["remaining_pct"])

    def test_running_to_idle_transient_provider_mapping_without_fake_dispatch(self):
        config = {"roles": {"hub": {"provider": "Claude Opus"}, "advisor": {"provider": "Gemini"}}}
        update_config(self.home, {**ON, **config})
        _atomic_write_json(self.cache, usage())
        running = dict(IDLE, sessions=[dict(role="claude", session_id="COL-AG-CLAUDE-01",
                                           label="Antigravity", status="running")])
        self.collect_activity.side_effect = [running, IDLE, dict(IDLE, status="partial", unattributed=1)]
        for expected in ("running", "idle", "unknown"):
            self.app.monitor._next_scan = 0
            snap = self.app.snapshot()
            hub = snap["orbit"]["nodes"][0]
            self.assertEqual(hub["activity"], expected)
            self.assertEqual(hub["pool"], "claude_gpt")
            self.assertEqual(hub["active"], expected == "running")
            self.assertEqual(snap["orbit"]["links"], [])
            self.assertFalse(self.app.store.sessions_path.exists())

    def test_open_task_or_old_manual_session_cannot_keep_tracked_planet_busy(self):
        self.app.store.create_task("Open task", owner="advisor")
        self.app.store.upsert_session("old", "advisor", "Manual session")
        update_config(self.home, ON)
        snap = self.app.snapshot()
        self.assertEqual(len(snap["tasks"]), 1)
        self.assertEqual(len(snap["sessions"]), 1)
        self.assertFalse(snap["orbit"]["nodes"][2]["active"])
        self.assertEqual(snap["orbit"]["nodes"][2]["activity"], "idle")
        update_config(self.home, OFF)
        self.assertTrue(self.app.snapshot()["orbit"]["nodes"][2]["active"])

    def test_local_live_switch_guard_and_persistence(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.app))
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def post(path, body, **headers):
            req = urllib.request.Request(base + path, json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json", **headers})
            try:
                with opener.open(req, timeout=4) as response:
                    return response.status
            except urllib.error.HTTPError as exc:
                exc.close()
                return exc.code

        url = "/api/antigravity"
        local = {"X-TriBody-Local": "1"}
        for headers in ({}, {**local, "Origin": "https://example.invalid"}, {**local, "Host": "example.invalid"}):
            self.assertEqual(post(url, {"enabled": True}, **headers), 403)
        self.assertEqual(post(url, {"enabled": "false"}, **local), 400)
        self.assertEqual(post("/api/config", ON), 200)
        self.assertFalse(self.app.snapshot()["antigravity"]["enabled"])
        self.fetch_agy_usage.assert_not_called()
        self.assertEqual(post(url, {"enabled": True}, **local), 200)
        self.assertEqual(post("/api/config", {"roles": {"hub": {"name": "New Hub"}}}), 200)
        deadline = time.monotonic() + 3
        while not self.cache.is_file() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.app.snapshot()["antigravity"]["quota_status"], "ok")
        self.fetch_agy_usage.assert_called_once()
        self.app.close()
        restarted = TriBodyApp(self.home)
        self.addCleanup(restarted.close)
        self.assertTrue(restarted.snapshot()["antigravity"]["enabled"])
        self.app.configure(demo=True)
        self.assertEqual(post(url, {"enabled": True}, **local), 403)
