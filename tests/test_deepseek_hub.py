"""Exercise the actual HTTP handlers without sockets or live collectors."""
from contextlib import redirect_stdout
from io import BytesIO, StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from tribody.__main__ import main
from tribody.config import update_config
from tribody.server import TriBodyApp, make_handler
from tribody.store import utc_now


class DeepSeekHubTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        update_config(self.home, {"hub_switch": {"gemini_model": "Gemini 4 Neon"}, "lane": "task"})

        def stub(name, result=None):
            p = patch("tribody." + name, return_value=result)
            self.addCleanup(p.stop)
            return p.start()

        stub("server.collect_local_sessions_metadata")
        stub("server.CodexQuotaMonitor").return_value = Mock(**{"refreshing.return_value": False})
        stub("server.AntigravityMonitor").return_value = Mock(**{"sessions.return_value": []})
        stub("server.DeepSeekBalanceMonitor").return_value = Mock()
        stub("providers.agy_path", "agy")
        stub("providers.shutil.which", "codex")
        stub("deepseek.dsh_path", None)
        self.configured = stub("deepseek.api_key_present", False)
        self.fetch = stub("deepseek.fetch_deepseek_balance")
        self.app = TriBodyApp(self.home)
        self.addCleanup(self.app.close)
        self.handler = make_handler(self.app)

    def request(self, path, payload=None, origin="http://localhost:8765", client="127.0.0.1",
                host="localhost:8765"):
        req = Mock()
        body = json.dumps(payload) if payload is not None else ""
        method = "POST" if body else "GET"
        raw = (f"{method} {path} HTTP/1.0\r\nHost: {host}\r\nOrigin: {origin}\r\n"
               f"X-TriBody-Local: 1\r\nContent-Length: {len(body)}\r\n\r\n{body}")
        req.makefile.return_value = BytesIO(raw.encode())
        out = BytesIO()
        req.sendall.side_effect = out.write
        self.handler(req, (client, 1234), Mock(server_address=("127.0.0.1", 8765)))
        head, data = out.getvalue().split(b"\r\n\r\n", 1)
        return int(head.split()[1]), json.loads(data)

    def test_permissions_persistence_and_status(self):
        hub = {"provider": "DeepSeek"}
        for bad in ("Auto", "deepseek", "DeepSeek ", "Claude", None, ["DeepSeek"]):
            self.assertEqual(self.request("/api/hub", {"provider": bad})[0], 400)
        self.assertEqual(self.request("/api/hub", hub, origin="https://other.invalid")[0], 403)
        remote = {"client": "192.0.2.1", "host": "cockpit.example:8765",
                  "origin": "https://cockpit.example:8765"}
        self.app.read_only_lan = True
        self.assertEqual(self.request("/api/hub", hub, **remote),
                         (403, {"ok": False, "error": "read_only_lan_supervision"}))
        self.app.read_only_lan = False
        self.app.demo_mode = True
        self.assertEqual(self.request("/api/hub", hub)[0], 403)
        self.app.demo_mode = False
        store = self.app.store
        store.create_task("before")
        before = store.tasks_path.read_bytes()
        self.assertEqual(self.request("/api/hub", hub, **remote)[0], 200)
        self.assertEqual(store.tasks_path.read_bytes(), before)
        self.assertEqual(self.request("/api/config", {"roles": {"hub": {"provider": "Codex",
                                                                        "model": "override"}}})[0], 200)
        self.assertEqual(store.create_task("after")["hub_provider"], "DeepSeek")
        out = StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["--data-dir", str(self.home), "status", "--json"]), 0)
        status = json.loads(out.getvalue())
        self.assertEqual((status["hub_provider"], status["executor_mode"], status["lane"]),
                         ("DeepSeek", "Codex", "task"))
        self.assertEqual(status["hub_api_balance"]["status"], "missing_key")
        snap = self.request("/api/state")[1]
        self.assertEqual(snap["hub_providers"], ["Codex", "Gemini", "DeepSeek"])
        self.assertIsNone(snap["orbit"]["nodes"][0]["remaining_pct"])
        self.assertEqual(snap["orbit"]["nodes"][0]["model"], "DeepSeek Harness Desktop")
        demo = self.request("/api/state?demo=1")[1]
        self.assertFalse(demo["can_switch_hub"])
        self.assertIsNone(demo["orbit"]["nodes"][0]["remaining_pct"])
        self.assertNotIn("deepseek_balance", demo)
        self.fetch.assert_not_called()

    def test_snapshot_and_manual_refresh(self):
        self.configured.return_value = True
        self.app.switch_hub("DeepSeek")
        self.assertEqual(self.app.snapshot()["quotas"]["hub"]["status"], "pending")
        self.fetch.assert_not_called()
        self.fetch.return_value = dict(source="deepseek_api", status="ok", is_available=True,
                                       total_balance="28.50", currency="CNY", synced_at=utc_now())
        self.assertEqual(self.request("/api/deepseek-balance/refresh", {})[0], 200)
        for mode in ("Codex", "Gemini", "Auto", "DeepSeek"):
            with self.subTest(mode=mode):
                self.app.switch_executor(mode)
                snap = self.request("/api/state")[1]
                hub, executor = snap["orbit"]["nodes"][:2]
                self.assertEqual((hub["source"], hub["balance_display"], hub["remaining_pct"]),
                                 ("deepseek_api", "¥28.50", None))
                self.assertEqual(executor["shared_with"], "hub" if mode == "DeepSeek" else None)
                self.assertEqual(snap["routing"]["hub_provider"], "DeepSeek")
                self.assertTrue(snap["deepseek_balance"]["can_configure"])
                if mode == "Auto":
                    self.assertEqual(set(snap["routing"]["executor_preview"]["candidates"]), {"Gemini", "Codex"})
                else:
                    self.assertEqual(executor["provider"], mode)
        for provider in ("Gemini", "Codex"):
            self.app.switch_hub(provider)
            hub, executor = self.app.snapshot()["orbit"]["nodes"][:2]
            self.assertNotEqual(hub["source"], "deepseek_api")
            self.assertIsNone(executor["shared_with"])
        self.fetch.assert_called_once()
