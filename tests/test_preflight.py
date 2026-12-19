"""3A dispatch checks with isolated state and no external processes."""
from contextlib import redirect_stdout
import io
import json
import os
import stat
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tribody import memory, startup
from tribody.__main__ import main
from tribody.executor import dispatch_to_executor
from tribody.preflight import Requirements
from tribody.store import TriBodyStore, utc_now


class Preflight(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.ws = self.root / "projects" / "alpha"
        self.ws.mkdir(parents=True)
        (self.ws / "input").write_text("fixture")
        self.home = self.root / "state"
        self.store = TriBodyStore(self.home, initialize=False)
        self.quota = dict(remaining_pct=70, synced_at=utc_now())
        self.tools = {"codex", "python"}
        self.needs = Requirements(("python",), ("input",), ("output",), ("test",))
        for fixture in (
            patch.object(memory, "ROOT", self.root),
            patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="0", TRIBODY_HOME=str(self.home)),
            patch("subprocess.Popen", side_effect=AssertionError("unexpected process")),
            patch("urllib.request.urlopen", side_effect=AssertionError("unexpected network")),
            patch("shutil.which", side_effect=lambda name: name if name in self.tools else None),
            patch("tribody.executor.pools", return_value={"Codex": self.quota}),
            patch("tribody.quota_policy.refresh_for_dispatch", return_value=False),
            patch("tribody.executor._launch", return_value=dict(ok=True, run_result="done_unverified")),
        ):
            self.launch = fixture.start()
            self.addCleanup(fixture.stop)

    def dispatch(self, needs=None, **options):
        return dispatch_to_executor(self.store, "configured", "authorized! token=PRIVATE", self.ws,
                                    requirements=needs, **options)

    def snapshot(self):
        return {p.relative_to(self.root): p.read_bytes() if p.is_file() else None
                for p in self.root.rglob("*") if not p.is_symlink()}

    def reject(self, reason, needs, **options):
        before = self.snapshot()
        out = self.dispatch(needs, execute=True, **options)
        self.assertFalse(out["ok"], out)
        check = out["preflight"]
        self.assertFalse(check["executable"])
        self.assertEqual(check["reasons"], [reason])
        self.assertTrue(check["missing"] and check["suggestions"])
        self.assertNotIn(str(self.root), str(out))
        self.assertNotIn("PRIVATE", str(out))
        self.assertEqual(before, self.snapshot())
        self.launch.assert_not_called()

    def ticket(self):
        task = self.store.create_task("work", project="alpha")
        opts = dict(task_id=task["task_id"], expected_version=task["version"], client=task["hub_provider"])
        before = self.snapshot()
        self.assertNotIn("plan_id", self.dispatch(self.needs, **opts))
        self.assertEqual(before, self.snapshot())
        plan = self.dispatch(self.needs, prepare_plan=True, **opts)
        self.assertTrue(plan["ok"], plan)
        return dict(opts, execute=True, plan_id=plan["plan_id"], expect_provider="Codex")

    def test_cli_required_fields(self):
        opts = self.ticket()
        fields = {"--task-id": opts["task_id"], "--client": opts["client"],
                  "--expected-version": str(opts["expected_version"]), "--plan-id": opts["plan_id"],
                  "--expect-provider": "Codex"}
        for omitted in fields:
            args = [item for key, value in fields.items() if key != omitted for item in (key, value)]
            output = io.StringIO()
            before = self.snapshot()
            with redirect_stdout(output):
                code = main(["dispatch", "--exec", "configured", "--run", "--workspace", str(self.ws),
                             *args, "work"])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(output.getvalue())["state"], "plan_context_required")
            self.assertEqual(before, self.snapshot())
        self.launch.assert_not_called()

    def test_ticket_changed_inputs(self):
        opts = self.ticket()
        opts.pop("execute")
        with patch("tribody.executor.memory.background", return_value=("PRIVATE", {})):
            self.reject("plan_mismatch", self.needs, **opts)
        with patch("tribody.startup.require_rules", return_value="changed"):
            self.reject("plan_mismatch", self.needs, **opts)
        config = self.store.get_config()
        config["executors"]["codex"]["command"].append("--changed")
        with patch.object(self.store, "get_config", return_value=config):
            self.reject("plan_mismatch", self.needs, **opts)

    def test_acceptance_ticket(self):
        from tribody import acceptance
        opts = dict(client=self.store.get_config()["roles"]["hub"]["provider"])
        ticket = self.dispatch(self.needs, prepare_plan=True, **opts)
        self.assertTrue(ticket["ok"], ticket)
        opts.update(plan_id=ticket["plan_id"], expect_provider="Codex")
        for change in (dict(acceptance_level="L1"), dict(budget_minutes=3), dict(delivery_type="web")):
            self.reject("plan_mismatch", self.needs, **opts, **change)
        acceptance.preference(self.store, project="alpha", action="set", level="L2")
        self.reject("plan_mismatch", self.needs, **opts)

        acceptance.preference(self.store, project="alpha", action="clear")
        out = self.dispatch(self.needs, execute=True, **opts)
        self.assertTrue(out["ok"], out)
        self.assertEqual(self.store.get_tasks()[0]["acceptance_plan"], ticket["acceptance_plan"])
        self.launch.reset_mock()
        self.reject("plan_mismatch", self.needs, **opts)

    def test_retry_ticket(self):
        opts = self.ticket()
        tid = opts["task_id"]
        self.store._start_run(tid, 1, "R", self.ws)
        self.store._finish_run(tid, "R", "done_unverified")
        args = dict(client=opts["client"], expected_version=3, task_id=tid)
        ticket = self.dispatch(self.needs, prepare_plan=True, **args)
        args.update(plan_id=ticket["plan_id"], expect_provider="Codex")
        self.reject("plan_mismatch", self.needs, auto_rework=True, **args)
        for change in (dict(acceptance_level="L1"), dict(budget_minutes=3), dict(delivery_type="web")):
            self.reject("acceptance_create_only", self.needs, **args, **change)

    def test_ticket_integrity(self):
        opts = self.ticket()
        opts.pop("execute")
        path = self.home / "plans" / opts["plan_id"]
        self.assertNotIn("PRIVATE", path.read_text())
        for change in (dict(timeout=30), dict(wait=False), dict(verify_commands=["python -m unittest"]),
                       dict(confirm_low_quota=True), dict(complexity="expert"),
                       dict(hub_permissions=frozenset({"read", "write", "test", "execute"}))):
            self.reject("plan_mismatch", self.needs, **opts, **change)
        self.reject("plan_mismatch", None, **opts)
        self.reject("plan_mismatch", Requirements(writes=("other",)), **opts)
        self.reject("plan_required", self.needs, **dict(opts, plan_id=None))
        self.reject("provider_changed", self.needs, **dict(opts, expect_provider="Gemini"))
        with patch("tribody.dispatch_plan.TTL", 0):
            self.reject("plan_expired", self.needs, **opts)
        self.quota["remaining_pct"] = 1
        self.reject("quota_confirmation_required", self.needs, **opts)
        self.quota["remaining_pct"] = 70
        path.write_text("[]")
        self.reject("invalid_plan", self.needs, **opts)

    def test_rules_changed_while_waiting_for_task_lock(self):
        from contextlib import contextmanager
        opts = self.ticket()
        before = self.snapshot()
        write = self.store._task_write

        @contextmanager
        def delayed_write():
            with patch.object(startup, "require_rules", return_value="changed"), write() as rows:
                yield rows

        with patch.object(self.store, "_task_write", delayed_write):
            out = self.dispatch(self.needs, **opts)
        self.assertFalse(out["ok"], out)
        self.assertEqual(out["preflight"]["reasons"], ["plan_mismatch"])
        self.launch.assert_not_called()
        self.assertEqual(before, self.snapshot())

    def test_ticket_race(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        opts = self.ticket()
        self.quota["remaining_pct"] = 65
        start = self.store._start_run
        barrier = Barrier(2)

        def race(*args, **kwargs):
            barrier.wait(timeout=5)
            start(*args, **kwargs)

        with patch.object(self.store, "_start_run", side_effect=race), ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.dispatch(self.needs, **opts), range(2)))
        self.assertEqual(sum(row["ok"] for row in results), 1, results)
        self.assertFalse(self.dispatch(self.needs, **opts)["ok"])
        self.launch.assert_called_once()
        self.assertEqual(self.store.get_tasks()[0]["plan_id"], opts["plan_id"])

    def test_cli_and_run(self):
        output = io.StringIO()
        before = self.snapshot()
        with redirect_stdout(output):
            code = main(["--data-dir", str(self.home), "dispatch", "--exec", "configured",
                         "--workspace", str(self.ws), "--require-tool", "python",
                         "--read-path", "input", "--write-path", "output", "--operation", "test",
                         "token=PRIVATE"])
        self.assertEqual(code, 0, output.getvalue())
        preview = json.loads(output.getvalue())
        self.assertTrue(preview["preflight"]["executable"])
        self.assertNotIn("PRIVATE", str(preview))
        self.assertNotIn(str(self.root), str(preview))
        self.assertEqual(before, self.snapshot())
        self.launch.assert_not_called()
        result = self.dispatch(self.needs, execute=True, expect_provider="Codex")
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["preflight"]["executable"])
        self.launch.assert_called_once()

    def test_rerun_checks_environment(self):
        self.assertTrue(self.dispatch(self.needs)["preflight"]["executable"])
        self.tools.remove("python")
        self.reject("tool_not_found", self.needs)
        self.tools.add("python")
        self.tools.remove("codex")
        self.reject("binary_not_found", self.needs)
        self.tools.add("codex")
        with patch("tribody.quota_policy.refresh_for_dispatch", side_effect=lambda *_: self.tools.remove("python")):
            self.reject("tool_not_found", self.needs)
        (self.ws / "input").unlink()
        self.reject("read_target_missing", self.needs)

    def test_cli_private_inputs_and_review(self):
        self.home.mkdir()
        prefs = self.home / "user_prefs.md"
        prefs.write_text("PRIVATE")
        key = self.root / ".ssh" / "id_test"
        key.parent.mkdir()
        key.write_text("PRIVATE")
        task = self.store.create_task("work", project="alpha")
        for workspace, args, state in (
            (self.ws, ["--role", "reviewer"], "review_isolation_required"),
            (self.ws, ["--prompt-file", str(prefs)], "brief_unavailable"),
            (self.ws, ["--prompt-file", str(key)], "brief_unavailable"),
            (self.home, [], "path_denied"),
        ):
            before = self.snapshot()
            output = io.StringIO()
            with redirect_stdout(output):
                code = main(["dispatch", "--exec", "configured", "--run", "--workspace", str(workspace),
                             "--task-id", task["task_id"], "--client", task["hub_provider"],
                             "--expected-version", str(task["version"]), "--plan-id", "invalid",
                             "--expect-provider", "Codex", "--require-tool", "python", *args])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(output.getvalue())["state"], state)
            self.assertNotIn("PRIVATE", output.getvalue())
            self.assertEqual(before, self.snapshot())
            self.launch.assert_not_called()

    def test_paths(self):
        for target in ("../outside", "/outside", r"C:\outside", r"\\server\share", "x:stream",
                       ".AgEnTs/rules/a", ".agents./x", "AGENTS.md", "docs/core/CORE_RULES.md",
                       "data/tasks.json", ".git/config", ".tribody/private", "NUL.txt", "CON/file"):
            with self.subTest(target=target):
                self.reject("path_denied", Requirements(writes=(target,)))
        self.reject("authorization_required", Requirements(reads=(".env",)))
        self.reject("path_denied", Requirements(reads=("data/user_prefs.md",)))
        self.ws = self.root
        self.reject("path_denied", Requirements(writes=("state/events",)))
        self.reject("path_denied", Requirements(reads=("projects/alpha/input",)))
        self.ws = self.root / "docs" / "core"
        self.ws.mkdir(parents=True)
        self.reject("path_denied", Requirements(writes=("CORE_RULES.md",)))

    def test_protected_workspaces_stop_before_quota(self):
        repo = self.root / "repo"
        external = self.root / "external"
        project = repo / "projects" / "some"
        denied = [repo / "projects", repo / "data", self.home, repo / "docs/core",
                  project / "docs/core", project / "data", external / "Docs/Core"]
        denied.extend(base / name for base in (repo, external)
                      for name in (".CoDeX", ".ssh", ".aws", ".git", ".tribody", ".agents"))
        with patch.object(memory, "ROOT", repo), patch("tribody.executor.pools") as pools, \
                patch("tribody.quota_policy.refresh_for_dispatch") as refresh:
            for folder in denied:
                paths = (folder,) if folder == repo / "projects" else (folder, folder / "child")
                for self.ws in paths:
                    self.ws.mkdir(parents=True, exist_ok=True)
                    for needs in (None, Requirements(), Requirements(writes=("new.md",))):
                        with self.subTest(workspace=self.ws, needs=needs):
                            self.reject("path_denied", needs)
            pools.assert_not_called()
            refresh.assert_not_called()

    def test_nested_data_paths(self):
        repo = self.root / "repo"
        with patch.object(memory, "ROOT", repo):
            for self.ws in (repo / "projects/alpha", self.root / "data/external"):
                fixture = self.ws / "fixtures/data/file.csv"
                fixture.parent.mkdir(parents=True)
                fixture.write_text("sample")
                paths = ("fixtures/data/file.csv",)
                for needs in (Requirements(reads=paths), Requirements(writes=paths),
                              Requirements(writes=("fixtures/data/new.csv",))):
                    with self.subTest(workspace=self.ws, needs=needs):
                        self.assertTrue(self.dispatch(needs)["preflight"]["executable"])
                self.reject("path_denied", Requirements(reads=("Data/file.csv",)))
                self.reject("path_denied", Requirements(writes=("data/new.csv",)))

            self.ws = repo / "projects/alpha/fixtures"
            self.assertTrue(self.dispatch(Requirements(reads=("data/file.csv",),
                                                       writes=("data/new.csv",)))["preflight"]["executable"])

    def test_external_and_project_briefs(self):
        repo = self.root / "repo"
        with patch.object(memory, "ROOT", repo):
            for self.ws in (repo / "projects/alpha", self.root / "external"):
                self.ws.mkdir(parents=True)
                for target in ("nested/Docs/Core/new.md", "nested/.codex/new.md"):
                    self.reject("path_denied", Requirements(writes=(target,)))
                brief = self.ws / "brief.md"
                brief.write_text("work")
                task = self.store.create_task("work", project=self.ws.name)
                args = ["dispatch", "--exec", "configured", "--workspace", str(self.ws),
                        "--task-id", task["task_id"], "--client", task["hub_provider"],
                        "--expected-version", str(task["version"]),
                        "--prompt-file", str(brief), "--write-path", "new.md"]
                prepared = io.StringIO()
                with redirect_stdout(prepared):
                    self.assertEqual(main([*args, "--prepare-plan"]), 0, prepared.getvalue())
                output = io.StringIO()
                with redirect_stdout(output):
                    code = main([*args, "--run", "--expect-provider", "Codex",
                                 "--plan-id", json.loads(prepared.getvalue())["plan_id"]])
                self.assertEqual(code, 0, output.getvalue())
                self.assertTrue(json.loads(output.getvalue())["preflight"]["executable"])
                self.launch.assert_called_once()
                self.launch.reset_mock()

    def test_link_replacement(self):
        self.assertTrue(self.dispatch(self.needs)["preflight"]["executable"])
        alias = self.ws / "alias"
        try:
            alias.symlink_to(self.root, target_is_directory=True)
        except OSError:
            # Windows can deny link creation. Simulate the same lstat result.
            original = Path.lstat
            def metadata(path):
                if path == alias:
                    return os.stat_result((stat.S_IFLNK,) + (0,) * 9)
                return original(path)
            with patch.object(Path, "lstat", metadata):
                self.reject("path_denied", Requirements(writes=("alias/new",)))
            return
        self.reject("path_denied", Requirements(writes=("alias/new",)))

    def test_controls_and_role(self):
        self.reject("review_isolation_required", Requirements(role="reviewer"))
        self.reject("permission_denied", self.needs, hub_permissions={"read", "execute"})
        self.reject("wrong_default_controller", self.needs, client="Codex")
        for op in ("external", "billing", "credentials", "delete", "publish", "force-push"):
            self.reject("authorization_required", Requirements(operations=(op,)),
                        confirm_low_quota=True, hub_permissions={"execute", "read", "write", op})
        self.reject("role_denied", Requirements(operations=("gui",)))
        self.reject("unsupported_operation", Requirements(operations=("grant-all",)))
        with patch.object(startup, "DOCS", self.root):
            self.reject("core_rules_unavailable", None)
        task = self.store.create_task("test", project="beta")
        self.reject("task_workspace_mismatch", self.needs, task_id=task["task_id"])
        self.ws = self.root / "absent"
        self.reject("invalid_workspace", self.needs)

    def test_quota_and_credentials(self):
        self.quota.clear()
        preview = self.dispatch()
        self.assertTrue(preview["ok"])
        self.assertFalse(preview["preflight"]["executable"])
        self.assertIn("quota", preview["preflight"]["unknown"])
        self.reject("quota_confirmation_required", self.needs)
        self.quota.update(remaining_pct=2, synced_at=utc_now())
        self.reject("quota_confirmation_required", self.needs)
        self.quota.update(status="auth_required")
        self.reject("auth_required", self.needs, confirm_low_quota=True)
        self.quota.update(status="missing_key", key_configured=False)
        self.reject("missing_key", self.needs, confirm_low_quota=True)
