"""Offline startup and relocation checks, with no installed clients."""
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from tribody import deepseek, providers, review, startup
from tribody.executor import dispatch_to_executor
from tribody.store import TriBodyStore
from tribody.deepseek import _windows_launcher


class ClientHealthTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.store = TriBodyStore(self.root / "state", initialize=False)
        self.tools = {}
        for p in (
            patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="0", TRIBODY_DSH_BIN=""),
            patch.object(Path, "home", return_value=self.root),
            patch.dict(os.environ, PATH=str(self.root)),
            patch("shutil.which", side_effect=lambda name, **kw: self.tools.get(name)),
            patch.object(deepseek, "_windows_launcher", return_value=None),
        ):
            p.start()
            self.addCleanup(p.stop)
        for target in ("tribody.deepseek.api_key_present", "tribody.deepseek.read_api_key",
                       "subprocess.Popen", "socket.socket"):
            p = patch(target, side_effect=AssertionError)
            blocked = p.start()
            self.addCleanup(p.stop)
            self.addCleanup(blocked.assert_not_called)

    def test_new_install_and_child(self):
        out = startup.snapshot(self.store, "Gemini")
        self.assertTrue(out["ok"], out["summary"])
        health = out["client_health"]
        for provider in startup.HUB_PROVIDERS:
            self.assertIn("缺客户端", health[provider])
        self.assertIn("未配置", health["hub_switch"])
        self.assertIn("模板不符", health["codex_review"])
        self.assertFalse(self.store.data_dir.exists())
        with patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="1"), patch.object(startup, "client_health") as probe:
            self.assertNotIn("client_health", startup.snapshot(self.store, "Gemini"))
            probe.assert_not_called()

    def test_network_targets_stop_before_lookup(self):
        for path in (r"\\server\share\codex.exe", "//server/share/start.ps1", r"\\?\UNC\server\share\cli"):
            for env in (True, False):
                config = {"executors": {"codex": {"command": [path]},
                                        "deepseek": {"command": ["local" if env else path]}}}
                with patch.dict(os.environ, TRIBODY_DSH_BIN=path if env else ""), \
                        patch.object(Path, "home", return_value=Path("//server/share")), \
                        patch.object(Path, "is_file") as stat, patch.object(Path, "resolve") as resolve, \
                        patch("shutil.which", return_value="local") as which:
                    health = startup.client_health(config)
                    for provider in startup.HUB_PROVIDERS:
                        self.assertIn("跳过网络路径", health[provider])
                    stat.assert_not_called()
                    resolve.assert_not_called()
                    which.assert_not_called()

    def test_filters_path_without_changing_environment(self):
        mixed = os.pathsep.join([r"\\server\share", str(self.root), "//server/bin"])
        with patch.dict(os.environ, PATH=mixed), patch("shutil.which", return_value="local") as which:
            health = startup.client_health({})
            self.assertEqual(os.environ["PATH"], mixed)
            for provider in startup.HUB_PROVIDERS:
                self.assertIn("可发现", health[provider])
                self.assertIn("跳过 PATH", health[provider])
            for call in which.call_args_list:
                self.assertEqual(call.kwargs["path"], str(self.root))

    def test_network_registry_location(self):
        reg = MagicMock()
        reg.QueryInfoKey.return_value = (1,)
        reg.QueryValueEx.side_effect = [("DeepSeek Harness",), (r"\\server\share",)]
        with patch.dict("sys.modules", winreg=reg), patch.object(deepseek, "_windows_launcher", _windows_launcher), \
                patch.object(deepseek, "os", SimpleNamespace(name="nt", getenv=os.getenv)), \
                patch.object(Path, "is_file", autospec=True, return_value=False) as stat:
            health = startup.client_health({})
            self.assertIn("跳过网络路径", health["DeepSeek"])
            stat.assert_called_once_with(self.root / "AppData/Local/agy/bin/agy.exe")

    def test_isolation(self):
        self.tools["dsh"] = str(self.root / "private")
        with patch.object(providers, "agy_path", side_effect=RuntimeError("private")):
            out = startup.snapshot(self.store, "Gemini")
        self.assertTrue(out["ok"])
        health = out["client_health"]
        self.assertIn("发现异常", health["Gemini"])
        self.assertIn("未验证登录", health["DeepSeek"])
        self.assertNotIn("private", str(health))

    def test_configured_and_relocated(self):
        codex = self.root / "codex.exe"
        codex.touch()
        config = {"hub_switch": {"gemini_model": "private"},
                  "executors": {"codex": {"command": [str(codex), "-c", "windows.sandbox=mxc",
                                                       "exec", "-s", "workspace-write", "{prompt}"]}}}
        agy = self.root / "AppData/Local/agy/bin/agy.exe"
        agy.parent.mkdir(parents=True)
        agy.touch()
        dsh = self.root / "dsh.cmd"
        dsh.touch()
        os.environ["TRIBODY_DSH_BIN"] = str(dsh)
        for name in ("agy", "dsh"):
            new = self.root / ("new-" + name + ".exe")
            new.touch()
            self.tools[name] = self.tools[str(new)] = str(new)
        self.assertEqual(providers.agy_path(), str(agy))
        self.assertEqual(deepseek.dsh_path(config), str(dsh))
        agy.unlink()
        dsh.unlink()
        readings = {"Gemini": {}, "DeepSeek": dict(key_configured=True, dsh_found=True)}
        with patch("tribody.executor.pools", return_value=readings), patch(
                "tribody.executor.memory.background", return_value=("", {})):
            for mode, name in (("gemini", "agy"), ("deepseek", "dsh")):
                result = dispatch_to_executor(self.store, mode, "preview", self.root)
                self.assertEqual(result["argv"][0], self.tools[name])
                self.assertIn("--sandbox" if mode == "gemini" else "--permission-mode", result["argv"])
        self.store.data_dir.mkdir()
        path = self.store.data_dir / "config.json"
        raw = json.dumps(config)
        path.write_text(raw, encoding="utf-8")
        with patch.object(review, "os", SimpleNamespace(name="nt")):
            health = startup.snapshot(self.store, "Gemini")["client_health"]
        self.assertEqual(path.read_text(encoding="utf-8"), raw)
        self.assertNotIn(str(self.root), str(health))
        self.assertNotIn("private", str(health))
        self.assertNotIn("sandbox", str(health))
        for provider in startup.HUB_PROVIDERS:
            self.assertIn("未验证登录", health[provider])
        self.assertIn("就绪", health["hub_switch"])
        self.assertIn("就绪", health["codex_review"])
        codex.unlink()
        self.assertIn("待定位", startup.client_health(config)["codex_review"])
