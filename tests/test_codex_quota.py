"""Codex App Server protocol, limit selection, and live quota integration."""

import json
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from tribody.codex_quota import CACHE, MAX_AGE_SECONDS, QuotaError, _read_rate_limits, fetch_codex_quota
from tribody.config import _atomic_write_json
from tribody.server import TriBodyApp, TriBodyHTTPServer, make_handler


def window(minutes, used, reset=None):
    return {"windowDurationMins": minutes, "usedPercent": used, "resetsAt": reset}


def sample(now, five=40, weekly=17):
    return {"status": "ok", "checked_at": now, "windows": {
        "300": {"remaining_pct": five, "resets_at": now + 3600},
        "10080": {"remaining_pct": weekly, "resets_at": now + 86400},
    }}


class CodexQuotaTests(unittest.TestCase):
    def setUp(self):
        storage = tempfile.TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.home = Path(storage.name)
        self.app = TriBodyApp(self.home)
        self.addCleanup(self.app.close)

    def test_stdio_handshake_only_requests_account_rate_limits(self):
        script = """
import json, sys
def receive():
    return json.loads(sys.stdin.readline())
def send(value):
    print(json.dumps(value), flush=True)
init = receive()
assert init["method"] == "initialize"
send({"id": 998, "result": {"ignored": True}})
send({"id": init["id"], "result": {}})
assert receive() == {"method": "initialized", "params": {}}
request = receive()
assert request == {"id": 2, "method": "account/rateLimits/read"}
send({"method": "account/rateLimits/updated", "params": {"ignored": True}})
send({"id": request["id"], "method": "auth/request", "params": {}})
send({"id": request["id"], "result": {"rateLimits": {}}})
assert sys.stdin.read() == ""
"""
        self.assertEqual(_read_rate_limits([sys.executable, "-u", "-c", script], 3), {"rateLimits": {}})

    def test_stdio_has_a_deadline_even_when_server_never_replies(self):
        command = [sys.executable, "-c", "import time; time.sleep(30)"]
        with self.assertRaises(queue.Empty):
            _read_rate_limits(command, 0.1)

    def test_cancel_reaps_hung_child_and_reader(self):
        child_started = threading.Event()
        cancel = threading.Event()
        children = []

        # Save the real constructor before patching the shared subprocess module.
        original = subprocess.Popen

        def tracked(*args, **kwargs):
            child = original(*args, **kwargs)
            children.append(child)
            child_started.set()
            return child

        def stop():
            child_started.wait(2)
            cancel.set()

        canceller = threading.Thread(target=stop)
        canceller.start()
        try:
            with patch("tribody.codex_quota.subprocess.Popen", side_effect=tracked), self.assertRaisesRegex(QuotaError, "^cancelled$"):
                _read_rate_limits([sys.executable, "-c", "import time; time.sleep(30)"], 5, cancel)
        finally:
            canceller.join()
        self.assertIsNotNone(children[0].poll())
        self.assertFalse(any(t.name == "codex-quota-stdio" for t in threading.enumerate()))

    def test_rpc_errors_are_classified_without_leaking_diagnostics(self):
        for message, status in (("Not logged in private-data", "auth_required"),
                                ("error sending request private-data", "network_error"),
                                ("internal private-data", "unavailable")):
            with self.subTest(status=status):
                script = f"""
import json,sys
print(json.dumps({{"id": json.loads(sys.stdin.readline())["id"], "result": {{}}}}), flush=True)
sys.stdin.readline()
request = json.loads(sys.stdin.readline())
print(json.dumps({{"id": request["id"], "error": {{"code": -32603, "message": {message!r}}}}}), flush=True)
"""
                with self.assertRaisesRegex(QuotaError, f"^{status}$"):
                    _read_rate_limits([sys.executable, "-u", "-c", script], 3)

    def test_parses_optional_windows_and_uses_only_codex_bucket(self):
        other = {"limitId": "other", "primary": window(300, 100)}
        codex = {"limitId": "codex", "primary": window(10080, 31), "secondary": window(300, 57),
                 "planType": "plus", "credits": {"unused": "private"}}
        payload = {"rateLimits": other, "rateLimitsByLimitId": {"other": other, "codex": codex}}
        with patch("tribody.codex_quota.shutil.which", return_value="codex"), patch(
            "tribody.codex_quota._read_rate_limits", return_value=payload,
        ) as read:
            result = fetch_codex_quota()
            self.assertEqual(result["plan_type"], "plus")
            self.assertNotIn("private", json.dumps(result))
            self.assertEqual(result["windows"], {
                "10080": {"remaining_pct": 69, "used_pct": 31, "resets_at": None, "window_minutes": 10080},
                "300": {"remaining_pct": 43, "used_pct": 57, "resets_at": None, "window_minutes": 300},
            })
            read.return_value = {"rateLimits": {"primary": window(300, 100)}}
            self.assertEqual(fetch_codex_quota()["windows"]["300"]["remaining_pct"], 0)
            read.return_value = {"rateLimits": other}
            self.assertEqual(fetch_codex_quota()["status"], "invalid_response")
            read.return_value = {"rateLimits": {"primary": window(300, -1)}}
            self.assertEqual(fetch_codex_quota()["status"], "invalid_response")
            read.side_effect = queue.Empty
            self.assertEqual(fetch_codex_quota(), {"status": "timeout"})

    def test_snapshot_uses_limiting_window_for_orbit_and_routing(self):
        now = int(time.time())
        for five, weekly, label in ((40, 17, "7d"), (12, 94, "5h")):
            with self.subTest(label=label):
                _atomic_write_json(self.home / CACHE, sample(now, five, weekly))
                live = self.app.snapshot()
                quota = live["quotas"]["executor"]
                orbit = next(node for node in live["orbit"]["nodes"] if node["id"] == "executor")
                self.assertEqual(quota["remaining_pct"], min(five, weekly))
                self.assertEqual(quota["window_label"], label)
                self.assertEqual(quota["resets_at"], quota["windows"]["300" if label == "5h" else "10080"]["resets_at"])
                self.assertEqual(orbit["remaining_pct"], quota["remaining_pct"])
                self.assertEqual(orbit["resets_at"], quota["resets_at"])
                self.assertEqual(orbit["quota_windows"], quota["windows"])
                self.assertEqual(orbit["pressure"], "critical")
                self.assertEqual(live["routing"]["tier"], "executor_recovery")
                self.assertEqual(self.app.store.get_quotas()["executor"], quota)
                self.assertEqual(self.app.snapshot(force_demo=True)["orbit"]["nodes"][1]["reliability"], "demo")

    def test_failure_staleness_and_elapsed_reset_hide_manual_numbers(self):
        self.app.store.set_quota("executor", 99)
        now = int(time.time())
        expired = sample(now)
        expired["windows"]["300"]["resets_at"] = now - 1
        _atomic_write_json(self.home / CACHE, expired)
        partial = self.app.store.get_quotas()["executor"]
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["remaining_pct"], 17)
        self.assertIsNone(partial["windows"]["300"]["remaining_pct"])
        expired["windows"]["10080"]["resets_at"] = now - 1
        for data in ({"status": "timeout"}, sample(now - MAX_AGE_SECONDS - 1), expired):
            _atomic_write_json(self.home / CACHE, data)
            quota = self.app.store.get_quotas()["executor"]
            self.assertIsNone(quota["remaining_pct"])
            self.assertIsNone(quota["resets_at"])
        self.assertEqual(json.loads(self.app.store.quotas_path.read_text(encoding="utf-8"))["executor"]["remaining_pct"], 99)

    def test_live_only_background_polling_refreshes_and_preserves_on_failure(self):
        first = threading.Event()
        now = int(time.time())

        def fetch(**kwargs):
            first.set()
            return sample(now) if read.call_count == 1 else {"status": "unavailable"}

        with patch("tribody.codex_quota.fetch_codex_quota", side_effect=fetch) as read, patch(
            "tribody.codex_quota.POLL_SECONDS", 1,
        ):
            try:
                self.app.configure(demo=True)
                read.assert_not_called()
                self.app.configure(demo=False)
                self.assertTrue(first.wait(2))
                self.app.configure()
                cache = self.home / CACHE
                for status in ("ok", "unavailable"):
                    deadline = time.monotonic() + 3
                    while time.monotonic() < deadline:
                        if cache.exists() and json.loads(cache.read_text(encoding="utf-8"))["status"] == status:
                            break
                        time.sleep(0.01)
                    else:
                        self.fail(f"Codex poll did not reach {status}")
                self.assertEqual(read.call_count, 2)
                cached = self.app.store.get_quotas()["executor"]
                self.assertEqual(cached["status"],"cached")
                self.assertIsNotNone(cached["remaining_pct"])
            finally:
                self.app.close()

    def test_local_controls_restore_manual_and_refresh_after_failure(self):
        now = int(time.time())
        handler = make_handler(self.app)
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        local = {"X-TriBody-Local": "1"}

        def call(path, payload=None, headers=None):
            req = urllib.request.Request(base + path, None if payload is None else json.dumps(payload).encode(),
                                         headers=headers or {})
            try:
                with opener.open(req, timeout=3) as response:
                    return response.status, json.load(response)
            except urllib.error.HTTPError as exc:
                with exc:
                    return exc.code, json.load(exc)

        def await_status(status):
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                state = call("/api/state")[1]
                if state["codex_quota"]["status"] == status:
                    return state
                time.sleep(0.02)
            self.fail(f"expected quota status {status}")

        url = "/api/codex-quota"
        self.app.store.set_quota("executor", 87)
        with patch("tribody.codex_quota.fetch_codex_quota", side_effect=[
            {"status": "network_error"}, sample(now, 20, 50), sample(now, 40, 50),
        ]) as fetch:
            try:
                self.assertEqual(call(url, {"enabled": False})[0], 403)
                self.assertEqual(call(url, {"enabled": False}, {**local, "Origin": "https://example.invalid"})[0], 403)
                self.assertEqual(call(url + "/refresh", {}, {**local, "Host": "example.invalid"})[0], 403)
                with patch.object(handler, "_is_loopback", return_value=False):
                    self.assertEqual(call(url + "/refresh", {}, local)[0], 403)
                self.assertEqual(call(url, {"enabled": "false"}, local)[0], 400)
                self.assertEqual(call(url, {"enabled": True}, local)[0], 200)
                failed = await_status("network_error")
                self.assertIsNone(failed["quotas"]["executor"]["remaining_pct"])
                self.assertEqual(call(url + "/refresh", {}, local)[0], 202)
                live = await_status("ok")
                self.assertEqual(live["orbit"]["nodes"][1]["pressure"], "warning")
                self.assertNotEqual(live["routing"]["tier"], "executor_recovery")
                worker = self.app.codex_quota._thread
                for _ in range(3):
                    self.app.configure()
                self.assertIs(self.app.codex_quota._thread, worker)
                self.assertEqual(fetch.call_count, 2)
                self.assertEqual(call(url, {"enabled": False}, local)[0], 200)
                self.assertEqual(await_status("off")["quotas"]["executor"]["remaining_pct"], 87)
                self.assertEqual(call(url + "/refresh", {}, local)[0], 409)
                self.assertEqual(call("/api/config", {"collectors": {"codex_quota": {"enabled": True}}}, local)[0], 200)
                self.assertEqual(await_status("off")["quotas"]["executor"]["remaining_pct"], 87)
                self.assertEqual(call(url, {"enabled": True}, local)[0], 200)
                await_status("ok")
                self.assertIs(self.app.codex_quota._thread, worker)
                self.app.configure(demo=True)
                self.assertNotIn("codex_quota", call("/api/state")[1])
                self.assertEqual(call(url + "/refresh", {}, local)[0], 403)
            finally:
                self.app.close()
        self.assertFalse(worker.is_alive())

    def test_duplicate_listener_cannot_start_a_second_collector(self):
        handler = make_handler(self.app)
        with TriBodyHTTPServer(("127.0.0.1", 0), handler) as existing:
            with self.assertRaises(OSError):
                TriBodyHTTPServer(existing.server_address, handler)
        self.assertIsNone(self.app.codex_quota._thread)
