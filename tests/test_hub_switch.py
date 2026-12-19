"""Exercise Hub permissions, persistence and quota mapping over local HTTP."""

from datetime import datetime, timezone
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from tribody.antigravity import CACHE as AGY_CACHE
from tribody.codex_quota import CACHE as CODEX_CACHE
from tribody.config import _atomic_write_json, update_config
from tribody.orbit import project_orbit
from tribody.server import HUB_SWITCH_VERSION, TriBodyApp, TriBodyHTTPServer, make_handler
from tribody.store import utc_now


CONTROL_WRITES = (
    ("/api/hub", {"provider": "Gemini"}),
    ("/api/executor", {"provider": "Auto"}),
    ("/api/lane", {"lane": "task"}),
)
LAN_HOST = "192.168.1.20:8765"
LAN_HEADERS = {"Host": LAN_HOST, "Origin": f"http://{LAN_HOST}", "X-TriBody-Local": "1"}


class HubSwitchTests(unittest.TestCase):
    def setUp(self):
        activity_stub = patch(
            "tribody.antigravity.collect_activity",
            return_value={"status": "ok", "unattributed": 0, "sessions": []},
        )
        activity_stub.start()
        self.addCleanup(activity_stub.stop)
        storage = tempfile.TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.home = Path(storage.name)
        update_config(self.home, {
            "roles": {"hub": {"provider": "Codex"}},
            "hub_switch": {"gemini_model": "Gemini 4 Neon"},
            "collectors": {"antigravity": {"enabled": True}},
        })
        now = int(time.time())
        _atomic_write_json(self.home / CODEX_CACHE, {
            "status": "ok", "checked_at": now,
            "windows": {"300": {"remaining_pct": 32, "resets_at": now + 3600}},
        })
        _atomic_write_json(self.home / AGY_CACHE, {
            "status": "ok", "quotas": {"gemini": {
                "remaining_pct": 40, "source": "agy_usage", "synced_at": utc_now(),
                "window_label": "5h", "resets_at": "2000-01-01T00:00:00Z",
                "windows": {
                    "300": {"remaining_pct": 40, "resets_at": "2000-01-01T00:00:00Z"},
                    "10080": {"remaining_pct": 72, "resets_at": None},
                },
            }},
        })
        self.app = TriBodyApp(self.home)
        self.addCleanup(self.app.close)
        for monitor in (self.app.monitor, self.app.codex_quota, self.app.deepseek_balance):
            stub = patch.object(monitor, "configure")
            stub.start()
            self.addCleanup(stub.stop)
        self.handler = make_handler(self.app)
        self.server = TriBodyHTTPServer(("127.0.0.1", 0), self.handler)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(self, path, *, payload=None, headers=None, host="127.0.0.1"):
        data = json.dumps(payload).encode() if payload is not None else None
        url = f"http://{host}:{self.server.server_port}{path}"
        req = urllib.request.Request(url, data=data, headers=headers or {})
        try:
            with self.opener.open(req, timeout=5) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            with error:
                return error.code, json.load(error)

    def switch(self, provider, host="127.0.0.1"):
        headers = {"X-TriBody-Local": "1", "Origin": f"http://{host}:{self.server.server_port}"}
        return self.request("/api/hub", payload={"provider": provider}, headers=headers, host=host)

    @patch("tribody.deepseek.api_key_present", return_value=True)
    @patch("tribody.deepseek.dsh_path", return_value="dsh")
    @patch("tribody.deepseek.fetch_deepseek_balance")
    def test_deepseek_local_only(self, fetch, launcher, configured):
        headers = {"X-TriBody-Local": "1", "Origin": f"http://127.0.0.1:{self.server.server_port}"}
        path = "/api/deepseek-balance/refresh"
        self.assertEqual(self.request(path, payload={})[0], 403)
        self.assertEqual(self.request("/api/executor", payload={"provider": "DeepSeek"}, headers=headers)[0], 200)
        self.assertEqual(self.request("/api/state")[1]["executor_provider"], "DeepSeek")
        fetch.assert_not_called()
        fetch.return_value = dict(source="deepseek_api", status="ok", is_available=True,
                                  total_balance="28.50", balance_display="¥28.50", currency="CNY", synced_at=utc_now())
        self.assertEqual(self.request(path, payload={}, headers=headers), (200, fetch.return_value))
        snap = self.request("/api/state")[1]
        self.assertTrue(snap["deepseek_balance"]["can_configure"])
        self.assertEqual(snap["config"]["roles"]["executor"]["provider"], "DeepSeek")
        self.assertNotIn("shared_with", snap["quotas"]["hub"])
        node = next(n for n in snap["orbit"]["nodes"] if n["id"] == "executor")
        self.assertEqual((node["model"], node["balance_display"]), ("DeepSeek-V4.1-Flash", "¥28.50"))
        self.app.demo_mode = True
        self.assertEqual(self.request(path, payload={}, headers=headers)[0], 403)
        fetch.assert_called_once()

    def test_health_reports_startup_and_stale_code(self):
        status, health = self.request("/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(health["started_at"], self.app.started_at)
        started_at = datetime.fromisoformat(health["started_at"].replace("Z", "+00:00"))
        self.assertEqual(started_at.utcoffset(), timezone.utc.utcoffset(None))
        self.assertEqual(health["code_mtime"], self.app.code_mtime)
        self.assertGreater(health["code_mtime"], 0)
        self.assertIs(health["stale_code"], False)

        with patch("tribody.server._latest_package_mtime", return_value=self.app.code_mtime + 1):
            status, stale_health = self.request("/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(stale_health["started_at"], health["started_at"])
        self.assertEqual(stale_health["code_mtime"], health["code_mtime"])
        self.assertIs(stale_health["stale_code"], True)

    def test_executor_switch_validation_and_existing_tasks(self):
        headers = {"X-TriBody-Local": "1", "Origin": f"http://127.0.0.1:{self.server.server_port}"}
        def switch(mode, h=headers):
            return self.request("/api/executor",payload={"provider":mode},headers=h)[0]
        self.assertEqual(switch("Gemini",{}),403)
        self.assertEqual(switch("Gemini",dict(headers, Origin="https://other.invalid")),403)
        self.assertEqual(switch("Claude"),400)
        old = self.app.store.create_task("old")
        self.assertEqual(switch("Gemini"),200)
        self.assertEqual(self.app.snapshot()["executor_provider"],"Gemini")
        self.assertEqual(self.app.snapshot()["quotas"]["executor"]["remaining_pct"],72)
        self.assertEqual(self.app.snapshot()["quotas"]["hub"]["remaining_pct"],32)
        self.assertEqual(self.switch("Gemini")[0],200)
        self.assertEqual(self.app.snapshot()["quotas"]["executor"]["shared_with"],"hub")
        new = self.app.store.create_task("new")
        self.assertEqual(switch("Auto"),200)
        self.assertEqual(self.app.snapshot()["executor_mode"],"Auto")
        self.assertEqual([t["executor_mode"] for t in self.app.store.get_tasks()],["Gemini","Codex"])
        self.assertEqual(switch("Codex"),200)
        self.app.demo_mode = True
        self.assertEqual(switch("Auto"),403)

    def test_both_modes_preserve_executor_tasks_and_quota_sources(self):
        self.app.store.create_task("Already running")
        tasks_before = self.app.store.tasks_path.read_bytes()
        config_before = self.app.store.get_config()
        self.assertEqual(self.request("/api/health")[1]["hub_switch_version"], HUB_SWITCH_VERSION)
        for provider, host in (("Gemini", "localhost"), ("Codex", "127.0.0.1"), ("Gemini", "localhost")):
            self.assertEqual(self.switch(provider, host), (200, {"ok": True, "provider": provider}))
            state = self.request("/api/state", host=host)[1]
            self.assertEqual(state["hub_provider"], provider)
            self.assertTrue(state["can_switch_hub"])
            self.assertIsNone(state["hub_switch_reason"])
            self.assertEqual(state["config"]["roles"]["executor"], config_before["roles"]["executor"])
            self.assertEqual(state["config"]["executors"], config_before["executors"])
            self.assertEqual(state["config"]["collectors"], config_before["collectors"])
            self.assertEqual(state["quotas"]["executor"]["remaining_pct"], 32)
            self.assertEqual(state["orbit"]["nodes"][0]["provider"], provider)
            hub = state["quotas"]["hub"]
            if provider == "Codex":
                self.assertEqual(hub, dict(state["quotas"]["executor"], shared_with="executor"))
            else:
                self.assertEqual((hub["source"], hub["remaining_pct"]), ("agy_usage", 72))
        self.assertEqual(self.app.store.tasks_path.read_bytes(), tasks_before)
        restarted = TriBodyApp(self.home)
        self.addCleanup(restarted.close)
        self.assertEqual(restarted.snapshot()["hub_provider"], "Gemini")

    def test_orbit_provider_and_shared_quota_for_all_combinations(self):
        origin = f"http://127.0.0.1:{self.server.server_port}"
        headers = {"X-TriBody-Local": "1", "Origin": origin}
        combinations = (
            ("Gemini", "Gemini", None, "hub"),
            ("Gemini", "Codex", None, None),
            ("Codex", "Codex", "executor", None),
            ("Codex", "Gemini", None, None),
        )
        for hub, executor, hub_shared, executor_shared in combinations:
            with self.subTest(hub=hub, executor=executor):
                self.assertEqual(self.switch(hub)[0], 200)
                self.assertEqual(self.request("/api/executor", payload={"provider": executor},
                                              headers=headers)[0], 200)
                nodes = {node["id"]: node for node in self.app.snapshot()["orbit"]["nodes"]}
                self.assertEqual((nodes["hub"]["provider"], nodes["hub"]["shared_with"]),
                                 (hub, hub_shared))
                self.assertEqual((nodes["executor"]["provider"], nodes["executor"]["shared_with"]),
                                 (executor, executor_shared))
                for role, provider in (("hub", hub), ("executor", executor)):
                    node = nodes[role]
                    self.assertTrue(node["model"])
                    if provider == "Gemini":
                        self.assertEqual(node["source"], "agy_usage")
                        self.assertEqual(node["model"], "Gemini 4 Neon" if role == "hub" else "gemini-4-neon-medium")
                        self.assertEqual(node["quota_windows"], {"10080": {"remaining_pct": 72, "resets_at": None}})
                        self.assertEqual((node["remaining_pct"], node["window"]), (72, "7d"))

    def test_orbit_uses_active_models_before_config_and_executor_preview(self):
        state = {
            "config": {"roles": {"hub": {"model": "Gemini 4 Neon"}, "advisor": {"model": "Claude Opus"}}},
            "routing": {"executor_preview": {"model": "gpt-6.2-sol"}},
            "antigravity": {"roles": {"hub": "gemini", "advisor": "claude"}},
            "sessions": [
                {"role": "hub", "status": "running", "source": "antigravity", "model": "gemini-4-neon-high"},
                {"role": "advisor", "status": "idle", "source": "antigravity", "model": "claude-sonnet"},
                {"role": "executor", "status": "running", "session_id": "RUN-A"},
            ],
            "scheduler_recent": [
                {"run_id": "RUN-B", "phase": "after", "model": "gpt-6-sol"},
                {"run_id": "RUN-A", "phase": "before", "model": "gpt-6.3-astra"},
            ],
        }
        models = {node["id"]: node["model"] for node in project_orbit(state)["nodes"]}
        self.assertEqual(models, {"hub": "gemini-4-neon-high", "executor": "gpt-6.3-astra", "advisor": "Claude Opus"})
        state["sessions"][-1]["status"] = "idle"
        self.assertEqual(project_orbit(state)["nodes"][1]["model"], "gpt-6.2-sol")

    def test_orbit_does_not_hardcode_codex_shared_quota_label(self):
        script = Path(__file__).resolve().parents[1] / "web" / "orbit.js"
        self.assertNotRegex(script.read_text(encoding="utf-8"), r"Codex\s*·\s*(?:共享额度|shared)")

    def test_denials_are_explicit_and_leave_config_untouched(self):
        config_before = self.app.store.data_dir.joinpath("config.json").read_bytes()
        marker = {"X-TriBody-Local": "1"}
        probes = [
            ({"Origin": "null", **marker}, "hub_invalid_origin"),
            ({"Origin": f"http://localhost:{self.server.server_port}", **marker}, "hub_invalid_origin"),
            ({"Host": "example.invalid", **marker}, "hub_invalid_host"),
            ({}, "hub_request_header"),
        ]
        loopback_url = f"http://127.0.0.1:{self.server.server_port}/"
        for headers, reason in probes:
            self.assertEqual(self.request("/api/hub", payload={"provider": "Gemini"}, headers=headers),
                             (403, {"error": reason}))
            if reason != "hub_request_header":
                state = self.request("/api/state", headers=headers)[1]
                self.assertFalse(state["can_switch_hub"])
                self.assertEqual(state["hub_switch_reason"], reason)
                self.assertEqual(state["hub_local_url"], loopback_url)
        self.assertEqual(self.switch("Other"), (400, {"error": "hub_invalid_provider"}))
        self.app.configure(demo=True)
        self.assertEqual(self.request("/api/state?demo=0")[1]["hub_switch_reason"], "hub_demo_mode")
        self.assertEqual(self.switch("Gemini"), (403, {"error": "hub_demo_mode"}))
        self.assertEqual((self.home / "config.json").read_bytes(), config_before)

    def test_remote_switches_persist_with_http_and_https_origins(self):
        with patch.object(self.handler, "_is_loopback", return_value=False):
            for scheme in ("http", "https"):
                with self.subTest(scheme=scheme):
                    headers = dict(LAN_HEADERS, Origin=f"{scheme}://{LAN_HOST}")
                    _, state = self.request("/api/state", headers=headers)
                    self.assertTrue(state["can_switch_hub"])
                    self.assertTrue(state["can_switch_lane"])
                    self.assertFalse(state["read_only_client"])
                    self.assertIsNone(state["hub_switch_reason"])
                    self.assertNotIn("hub_local_url", state)
                    for path, payload in CONTROL_WRITES:
                        self.assertEqual(self.request(path, headers=headers, payload=payload),
                                         (200, {"ok": True, **payload}))
                    config = json.loads((self.home / "config.json").read_text(encoding="utf-8"))
                    self.assertEqual(config["roles"]["hub"]["provider"], "Gemini")
                    self.assertEqual(config["executor_mode"], "Auto")
                    self.assertEqual(config["lane"], "task")
                    # Restore distinct values so each scheme independently proves persistence.
                    self.app.switch_hub("Codex")
                    self.app.switch_executor("Codex")
                    self.app.switch_lane("auto")

    def test_remote_origin_and_host_rejections(self):
        probes = [
            (dict(LAN_HEADERS, Origin="https://other.invalid"), "hub_invalid_origin"),
            (dict(LAN_HEADERS, Origin="null"), "hub_invalid_origin"),
            ({**LAN_HEADERS, "Sec-Fetch-Site": "cross-site"}, "hub_invalid_origin"),
            ({"Host": LAN_HOST, "Sec-Fetch-Site": "cross-site"}, "hub_invalid_origin"),
            ({"Host": LAN_HOST}, "hub_request_header"),
        ]
        probes += [(dict(LAN_HEADERS, Host=host), "hub_invalid_host") for host in (
            "", "bad host", "bad_host", "https://cockpit", "cockpit/path", "user@cockpit",
            "cockpit:", "cockpit:-1", "cockpit:0", "cockpit:65536", "cockpit:http",
            "[bad::ip]:8765", "cockpit\\path", "cockpit#item", "cockpit?item",
        )]
        config_before = (self.home / "config.json").read_bytes()
        with patch.object(self.handler, "_is_loopback", return_value=False):
            for headers, reason in probes:
                with self.subTest(headers=headers):
                    for path, payload in CONTROL_WRITES:
                        self.assertEqual(self.request(path, headers=headers, payload=payload),
                                         (403, {"error": reason}))
            self.assertTrue(self.request("/api/state", headers={"Host": LAN_HOST})[1]["can_switch_hub"])
        self.assertEqual((self.home / "config.json").read_bytes(), config_before)

    def test_remote_edge_origin_requires_full_same_scheme_referrer(self):
        with patch.object(self.handler, "_is_loopback", return_value=False):
            for name in ("cockpit", "node.example.ts.net", "[fd7a:115c:a1e0::1]"):
                host = f"{name}:8765"
                headers = {**LAN_HEADERS, "Host": host, "Origin": f"https://{name}",
                           "Sec-Fetch-Site": "same-origin", "Referer": f"https://{host}/"}
                with self.subTest(host=host):
                    self.assertTrue(self.request("/api/state", headers=headers)[1]["can_switch_hub"])
                    for override in ({"Referer": f"https://{name}/"}, {"Referer": f"http://{host}/"},
                                     {"Referer": ""}, {"Sec-Fetch-Site": "same-site"}):
                        state = self.request("/api/state", headers={**headers, **override})[1]
                        self.assertEqual(state["hub_switch_reason"], "hub_invalid_origin")

    @patch("tribody.deepseek.dsh_path", return_value="dsh")
    def test_remote_collectors_and_read_only_supervision(self, launcher):
        self.app.switch_executor("DeepSeek")
        with patch.object(self.handler, "_is_loopback", return_value=False):
            _, state = self.request("/api/state", headers=LAN_HEADERS)
            self.assertFalse(state["can_configure_antigravity"])
            self.assertFalse(state["deepseek_balance"]["can_configure"])
            self.assertFalse(state["codex_quota"]["can_configure"])
            for path in ("/api/antigravity", "/api/codex-quota", "/api/codex-quota/refresh",
                         "/api/deepseek-balance/refresh"):
                with self.subTest(path=path):
                    self.assertEqual(self.request(path, headers=LAN_HEADERS, payload={"enabled": False})[0], 403)
            self.app.read_only_lan = True
            _, state = self.request("/api/state", headers=LAN_HEADERS)
            self.assertFalse(state["can_switch_hub"])
            self.assertFalse(state["can_switch_lane"])
            self.assertTrue(state["read_only_client"])
            self.assertNotIn("hub_local_url", state)
            self.assertEqual(state["hub_switch_reason"], "read_only_lan_supervision")
            for path, payload in CONTROL_WRITES:
                status, result = self.request(path, headers=LAN_HEADERS, payload=payload)
                self.assertEqual((status, result["error"]), (403, "read_only_lan_supervision"))

    def test_remote_switch_unavailable_in_demo_or_without_configuration(self):
        with patch.object(self.handler, "_is_loopback", return_value=False):
            self.app.demo_mode = True
            for status, reason in ((403, "hub_demo_mode"), (409, "hub_not_configured")):
                with self.subTest(reason=reason):
                    _, state = self.request("/api/state?demo=0", headers=LAN_HEADERS)
                    self.assertFalse(state["can_switch_hub"])
                    self.assertFalse(state["can_switch_lane"])
                    self.assertEqual(state["hub_switch_reason"], reason)
                    for path, payload in CONTROL_WRITES:
                        self.assertEqual(self.request(path, headers=LAN_HEADERS, payload=payload),
                                         (status, {"error": reason}))
                self.app.demo_mode = False
                self.app.configure(patch={"hub_switch": None})

    def test_edge_state_task_details(self):
        task = self.app.store.create_task("Private title", notes="Private notes")
        tid = task["task_id"]
        _atomic_write_json(self.home / "task-descriptions.json", {
            tid: dict(created_at=task["created_at"], description="Local detail")
        })
        origin = "http://127.0.0.1"
        full = f"{origin}:{self.server.server_port}"
        headers = {"Origin": origin, "Referer": full + "/", "Sec-Fetch-Site": "same-origin"}
        for source in (origin, full):
            state = self.request("/api/state", headers=dict(headers, Origin=source))[1]
            self.assertEqual(state["can_configure_antigravity"], source == full)
            self.assertFalse(state.get("task_details_hidden"))
            card = state["tasks"][0]
            self.assertEqual((card["title"], card["notes"], card["local_description"]),
                             ("Private title", "Private notes", "Local detail"))

        def check_summary(request_headers):
            state = self.request("/api/state", headers=request_headers)[1]
            self.assertTrue(state["task_details_hidden"])
            card = state["tasks"][0]
            self.assertEqual(card["title"], tid)
            self.assertNotIn("notes", card)
            self.assertNotIn("local_description", card)

        for key in ("Referer", "Sec-Fetch-Site"):
            check_summary({k: v for k, v in headers.items() if k != key})
        for override in ({"Origin": origin + ":1"}, {"Referer": origin + "/"},
                         {"Origin": "https://example.org"}, {"Host": LAN_HOST}):
            check_summary({**headers, **override})
        with patch.object(self.handler, "_is_loopback", return_value=False):
            check_summary(headers)

    def test_portless_edge_origin_needs_same_origin_and_exact_referrer(self):
        for host in ("127.0.0.1", "localhost"):
            origin = f"http://{host}"
            headers = {
                "Origin": origin, "Referer": f"{origin}:{self.server.server_port}/",
                "Sec-Fetch-Site": "same-origin", "X-TriBody-Local": "1",
            }
            with self.subTest(host=host):
                state = self.request("/api/state", host=host, headers=headers)[1]
                self.assertTrue(state["can_switch_hub"])
                self.assertFalse(state["can_configure_antigravity"])
                self.assertEqual(self.request("/api/hub", host=host, headers=headers,
                                              payload={"provider": "Gemini"})[0], 200)
                self.assertEqual(self.request("/api/state", host=host)[1]["hub_provider"], "Gemini")
                for override in (
                    {"Referer": f"{origin}/"}, {"Referer": ""},
                    {"Sec-Fetch-Site": "same-site"}, {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": ""},
                    {"Origin": "null"}, {"Origin": "http://example.invalid"},
                ):
                    status, response = self.request("/api/hub", host=host, headers={**headers, **override},
                                                    payload={"provider": "Codex"})
                    self.assertEqual((status, response["error"]), (403, "hub_invalid_origin"))
                self.assertEqual(self.request("/api/state", host=host)[1]["hub_provider"], "Gemini")
                self.assertEqual(self.switch("Codex", host=host)[0], 200)
