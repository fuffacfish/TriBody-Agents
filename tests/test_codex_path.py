"""Simulate a Store upgrade with no real package, quota or process access."""

import ctypes
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from tribody.codex_path import _registered_packages, codex_binary
from tribody.codex_quota import resolve_codex_binary
from tribody.executor import dispatch_to_executor
from tribody import review
from tribody.store import TriBodyStore


class PackageLookupTests(unittest.TestCase):
    def test_windows_family_query(self):
        package = "OpenAI.Codex_26.10.0.0_x64__2p2nqsd0c76g0"

        def query(family, count, names, length, buffer):
            self.assertEqual(family, "OpenAI.Codex_2p2nqsd0c76g0")
            if names is None:
                count._obj.value = 1
                length._obj.value = len(package) + 1
                return 122
            buffer.value = package
            names[0] = ctypes.cast(buffer, ctypes.c_wchar_p)
            return 0

        with patch.object(ctypes, "WinDLL", create=True) as loader:
            loader.return_value.GetPackagesByPackageFamily = query
            self.assertEqual(_registered_packages(), [package])


class StoreUpgradeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name).resolve()
        self.root = self.ws / "Program Files/WindowsApps"
        self.store = TriBodyStore(self.ws / "state")
        self.config = self.store.get_config()
        self.old = self.cli(1)
        self.command = [str(self.old), "-c", "windows.sandbox=mxc", "exec",
                        "--sandbox", "workspace-write", "{prompt}"]
        self.config["executors"]["codex"]["command"] = self.command
        self.packages = []
        for p in (
            patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="0"),
            patch.object(self.store, "get_config", return_value=self.config),
            patch("tribody.codex_path.os", SimpleNamespace(name="nt")),
            patch("tribody.codex_path._store_root", return_value=self.root),
            patch("tribody.codex_path._registered_packages", return_value=self.packages),
            patch("tribody.executor.pools", return_value={"Codex": {}}),
            patch("tribody.executor.memory.background", return_value=("", {})),
            patch("tribody.quota_policy.refresh_for_dispatch", return_value=False),
            patch("shutil.which", return_value=str(self.ws / "codex.exe")),
        ):
            p.start()
            self.addCleanup(p.stop)
        (self.ws / "codex.exe").touch()
        run = patch("tribody.executor.subprocess.run",
                    return_value=SimpleNamespace(returncode=0, stdout="ok", stderr=""))
        self.launch = run.start()
        self.addCleanup(run.stop)

    def cli(self, version, publisher="2p2nqsd0c76g0"):
        return self.root / f"OpenAI.Codex_26.{version}.0.0_x64__{publisher}/app/resources/codex.exe"

    def install(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        self.packages.append(path.parents[2].name)

    def dispatch(self, execute=False):
        return dispatch_to_executor(self.store, "configured", "hello", self.ws,
                                    execute=execute, confirm_low_quota=True)

    def test_upgrade_between_preview_and_run(self):
        self.install(self.old)
        self.install(self.cli(9))
        self.assertEqual(self.dispatch()["argv"][0], str(self.cli(9)))
        self.old.unlink()
        self.install(self.cli(10))
        self.install(self.cli(99, "fakepublisher"))
        self.assertEqual(resolve_codex_binary(self.config), str(self.cli(10)))
        preview = self.dispatch()
        self.assertEqual(preview["argv"][0], str(self.cli(10)))
        self.assertTrue(preview["selection"]["allowed"])
        self.cli(10).unlink()
        self.install(self.cli(11))
        result = self.dispatch(True)
        self.assertTrue(result["ok"], result)
        argv = self.launch.call_args.args[0]
        self.assertEqual(argv[0], str(self.cli(11)))
        self.assertEqual(argv[1:-1], preview["argv"][1:-1])
        self.assertIn("windows.sandbox=mxc", argv)
        self.assertEqual(argv[-4:-1], ["exec", "--sandbox", "workspace-write"])
        self.assertEqual(self.command[0], str(self.old))

    def test_coexistence_and_registration_boundary(self):
        self.install(self.old)
        self.install(self.cli(9))
        self.install(self.cli(10))
        self.install(Path(str(self.cli(12)).replace("_x64__", "_arm64__")))
        self.install(self.cli(13))
        self.packages.pop()
        binary = codex_binary(self.config)
        self.assertEqual(binary, str(self.cli(10)))
        self.assertEqual(resolve_codex_binary(self.config), binary)
        is_file = Path.is_file
        def inaccessible(path):
            if path in (self.old, self.cli(10)):
                raise PermissionError()
            return is_file(path)

        with patch.object(Path, "is_file", inaccessible):
            self.assertEqual(codex_binary(self.config), str(self.cli(9)))
        with patch.object(review, "os", SimpleNamespace(name="nt")):
            self.assertEqual(review.command(self.command, binary, dict(
                provider="Codex", model="gpt-test", effort="low"), self.ws / "work")[0], binary)
        with patch("tribody.codex_path._registered_packages", side_effect=OSError):
            self.assertEqual(codex_binary(self.config), str(self.old))
            self.old.unlink()
            self.assertIsNone(codex_binary(self.config))

    def test_no_trusted_candidate(self):
        self.install(self.cli(12, "fakepublisher"))
        self.install(self.cli(13))
        self.packages.pop()  # plausible directory, unregistered
        for execute in (False, True):
            self.assertEqual(self.dispatch(execute)["state"], "binary_not_found")
        self.assertIsNone(resolve_codex_binary(self.config))
        self.launch.assert_not_called()
        self.assertFalse(self.store.tasks_path.exists())

    def test_custom_pin_and_lookalike_root(self):
        self.install(self.cli(10))
        self.command[0] = str(self.ws / "codex.exe")
        self.assertEqual(codex_binary(self.config), self.command[0])
        for missing in (self.ws / "other/codex.exe", self.ws / self.old.relative_to(self.root),
                        self.cli(1, "fakepublisher")):
            self.command[0] = str(missing)
            self.assertIsNone(codex_binary(self.config))
