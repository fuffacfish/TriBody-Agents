"""Offline project-boundary regressions. No model, network or real ledger."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import stat
from subprocess import CompletedProcess
import tempfile
import unittest
from unittest.mock import patch

from tribody import cockpit, memory, preflight, review, snapshots, validation, verify
from tribody.__main__ import main
from tribody.store import TriBodyStore, utc_now


class Snapshots(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.root = base / "Hub"
        self.store = TriBodyStore(base / "state", initialize=False)
        self.path = base / "receipt.json"
        self.a = self.write("projects/alpha/input.py", "one")
        self.b = self.write("projects/beta/input.py", "two")
        self.source = self.write("main.py", "before")
        for p in (patch.object(memory, "ROOT", self.root),
                  patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="0"),
                  patch("subprocess.Popen", side_effect=AssertionError),
                  patch("urllib.request.urlopen", side_effect=AssertionError)):
            p.start()
            self.addCleanup(p.stop)
        task = self.store.create_task("test", project="Hub")
        self.id = task["task_id"]
        self.client = task["hub_provider"]
        self.evidence = dict(items={k: dict(status="PASS", evidence="checked")
                                   for k in task["acceptance_plan"]["required_checks"]})

    def write(self, name, body):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf8")
        return path

    def row(self):
        return self.store.get_tasks()[0]

    def start(self, deps=None, *, old=False, run="RUN-11111111"):
        self.store._start_run(self.id, self.row()["version"], run, self.root, client=self.client,
                              execution=dict(role="executor", complexity="normal", snapshot_dependencies=deps))
        if old:
            # Reproduce a run already started by the v2 writer before deployment.
            with self.store._task_write() as rows:
                state = validation.current(rows[0])
                del state["snapshot"], state["snapshot_digest"]
                state["before"] = {}
                state["before_hash"] = verify.snapshot_hash(
                    self.root, store=self.store, schema_version=2, manifest=state["before"])[0]
        self.source.write_text(run)
        self.store._finish_run(self.id, run, "done_unverified")

    def receipt(self, **options):
        return verify.create_receipt(self.root, self.id, [], store=self.store, output_path=self.path,
                                     evidence=self.evidence, **options)

    def view(self):
        return cockpit.project_view(self.store, dict(view="receipt", id=self.id))

    def cli(self, *args, success=True):
        out = StringIO()
        with redirect_stdout(out):
            code = main(["--data-dir", str(self.store.data_dir), *args])
        self.assertEqual(code == 0, success, out.getvalue())
        return json.loads(out.getvalue())

    def test_system_projects_file_is_hashed(self):
        (self.root / "projects").rename(self.root.parent / "unused")
        file = self.write("projects", "one")
        before = verify.snapshot_hash(self.root)
        file.write_text("two")
        self.assertNotEqual(before, verify.snapshot_hash(self.root))

    def test_only_system_prunes_and_never_walks_unselected_projects(self):
        local = self.write("lib/projects/demo/app.js", "a")
        nested = self.write("projects/alpha/projects/demo/app.js", "a")
        rules = self.write(".agents/skills/demo/guide.md", "a")
        original = Path.iterdir

        def guarded(path):
            self.assertNotEqual(path, self.root / "projects")
            return original(path)
        with patch.object(Path, "iterdir", guarded):
            before = verify.snapshot_hash(self.root)
        self.b.write_text("changed")
        self.assertEqual(before, verify.snapshot_hash(self.root))
        for path in (rules, local):
            path.write_text("b")
            self.assertNotEqual(before, verify.snapshot_hash(self.root))
            path.write_text("a")
        before = verify.snapshot_hash(self.a.parent)
        nested.write_text("b")
        self.assertNotEqual(before, verify.snapshot_hash(self.a.parent))

    def test_review_receipt_and_close_ignore_unrelated_changes(self):
        self.start(["projects/alpha"])
        binding, files = review.material(self.store, self.root, self.row(), ["main.py"], "brief")
        self.assertEqual(list(files), ["main.py"])
        self.assertTrue(preflight._target(self.root, self.store.data_dir, "projects/alpha/input.py", False))
        with self.assertRaises(ValueError):
            review.inputs(self.store, self.root, ["projects/alpha/input.py"])
        with self.assertRaises(ValueError):
            self.receipt(snapshot_dependencies=["projects/beta"])
        receipt = self.receipt()
        self.assertEqual(receipt["snapshot"], binding["snapshot"])
        self.b.write_text("unrelated")
        self.assertTrue(review.applicable(self.store, self.row(), binding))
        self.assertEqual(verify.verify_receipt(self.path, store=self.store)["verdict"], "PASS")
        self.b.unlink()
        self.assertTrue(self.view()["rows"][0]["current"])
        self.assertEqual(self.view()["rows"][0]["snapshot_projects"], 1)
        self.assertNotIn("projects/alpha", json.dumps(self.view()))
        for changed in (self.a, self.source):
            body = changed.read_bytes()
            changed.write_text("different")
            self.assertFalse(review.applicable(self.store, self.row(), binding))
            self.assertTrue(self.view()["rows"][0]["stale"])
            with self.assertRaises(ValueError):
                self.store.update_task(self.id, status="done")
            changed.write_bytes(body)
        self.store.update_task(self.id, status="done")

    def test_delivery_scope_history_and_deleted_dependency(self):
        self.start(["projects/alpha"])
        entry = validation.deliver(self.store, self.id, 3, ["main.py"], [])
        self.assertEqual(list(entry["files"]), ["main.py"])
        receipt = self.receipt(delivery=entry["id"])
        self.assertEqual(receipt["dependencies"], [])
        self.b.write_text("unrelated")
        self.assertEqual(verify.verify_receipt(self.path, store=self.store)["applicability"], "CURRENT")
        self.a.unlink()
        self.a.parent.rmdir()
        self.assertEqual(verify.verify_receipt(self.path, store=self.store)["applicability"], "STALE")
        state = validation.history(self.store, self.id)["RUN-11111111"]
        self.assertEqual(state["deliveries"][entry["id"]]["applicability"], "STALE")
        self.assertTrue(self.view()["rows"][0]["stale"])
        with self.assertRaises(ValueError):
            self.store.update_task(self.id, status="done")

    def test_rule_change_and_declaration_tamper(self):
        self.start(["projects/alpha"])
        receipt = self.receipt()
        verify.verify_receipt(self.path, store=self.store)
        with patch.object(snapshots, "RULES", "next"):
            self.assertTrue(self.view()["rows"][0]["stale"])
            with self.assertRaises(ValueError):
                self.store.update_task(self.id, status="done")
        receipt["snapshot"]["dependencies"].clear()
        self.path.write_text(json.dumps(receipt))
        with self.assertRaises(ValueError):
            verify.verify_receipt(self.path, store=self.store)
        with self.store._task_write() as rows:
            validation.current(rows[0])["snapshot"]["dependencies"].clear()
        self.assertTrue(self.view()["rows"][0]["stale"])
        with self.assertRaisesRegex(ValueError, "snapshot_policy_changed"):
            self.receipt()
        with self.store._task_write() as rows:
            state = validation.current(rows[0])
            del state["snapshot"], state["snapshot_digest"]
        with self.assertRaisesRegex(ValueError, "snapshot_policy_changed"):
            self.receipt()

    def test_legacy_run_keeps_original_review_delivery_hash_and_closes(self):
        self.start(old=True)
        binding, _ = review.material(self.store, self.root, self.row(), ["main.py"], "brief")
        self.assertNotIn("snapshot", binding)
        entry = validation.deliver(self.store, self.id, 3, ["main.py"], [])
        receipt = self.receipt(delivery=entry["id"])
        self.assertEqual(receipt["schema_version"], 2)
        self.assertEqual(receipt["snapshot_hash"], verify.snapshot_hash(self.root, schema_version=2)[0])
        self.assertEqual(verify.verify_receipt(self.path, store=self.store)["verdict"], "PASS")
        self.b.write_text("changed")
        self.assertFalse(review.applicable(self.store, self.row(), binding))
        self.assertTrue(self.view()["rows"][0]["stale"])
        with self.assertRaises(ValueError):
            self.store.update_task(self.id, status="done")
        self.b.write_text("two")
        self.store.update_task(self.id, status="done")

    def test_legacy_history_coexists_with_v3(self):
        self.start(old=True)
        old = self.receipt()
        self.start(run="RUN-22222222")
        self.path = self.path.with_name("new.json")
        self.assertEqual(self.receipt()["schema_version"], 3)
        self.b.write_text("other")
        self.assertEqual(verify.verify_receipt(self.path, store=self.store)["verdict"], "PASS")
        self.assertEqual([r["stale"] for r in self.view()["rows"]], [False, True])
        self.assertEqual(self.row()["validation"]["RUN-11111111"]["history"][0]["receipt"], old)

    def test_old_and_new_review_on_original_task(self):
        for old, run in ((True, "RUN-11111111"), (False, "RUN-22222222")):
            with self.subTest(old=old):
                self.start(old=old, run=run)
                binding, _ = review.material(self.store, self.root, self.row(), ["main.py"], "brief")
                attempt = "RUN-AAAAAAAA" if old else "RUN-BBBBBBBB"
                body = "R1: checked"
                report = self.store.data_dir / "runs" / (attempt + ".review")
                report.parent.mkdir(exist_ok=True)
                report.write_text(body)
                with self.store._task_write() as rows:
                    review.begin(rows[0], attempt, "plan", binding, "blind", False, None)
                    review.finish(rows[0], attempt, "done_unverified", sha256=review.digest(body))
                self.evidence["responses"] = {attempt: dict(sha256=review.digest(body), items={"R1": "confirmed"})}
                self.path = self.path.with_name(run + ".json")
                self.receipt(client=self.client, expected_version=self.row()["version"])
                self.b.write_text(run)
                self.assertEqual(self.view()["review"]["stale"], old)
                if old:
                    self.b.write_text("two")
                result = verify.verify_receipt(self.path, store=self.store, client=self.client,
                                                expected_version=self.row()["version"])
                self.assertEqual(result["verdict"], "PASS")
                if old:
                    # The following run on this same task still requires controller and version.
                    continue
                self.store.update_task(self.id, status="done", client=self.client, expected_version=self.row()["version"])

    def test_static_references_and_samples(self):
        self.write("docs/example.md", "projects/beta/input.py")
        self.write("tests/test_app.py", "import projects.beta")
        self.write("src/demo.py", "'projects/beta/input.py'\n# from projects.beta import thing")
        verify.snapshot_hash(self.root)
        for name, body in [
            ("app.py", "from projects.alpha import input"),
            ("app.py", "import projects.alpha.input"),
            ("app.py", "importlib.import_module('projects.alpha.input')"),
            ("app.py", "p = Path('projects') / 'alpha' / 'input.py'"),
            ("app.py", "open('projects/alpha/input.py')"),
            ("src/app.ts", "import x from '../projects/alpha/x'"),
            ("config.yaml", "lib: ./projects/alpha/input.py"),
            ("package.json", '{"lib":"file:projects/alpha"}'),
            ("config.json", '{"module":"projects.alpha.input"}'),
        ]:
            with self.subTest(body=body):
                path = self.write(name, body)
                with self.assertRaisesRegex(ValueError, "--snapshot-dependency"):
                    verify.snapshot_hash(self.root)
                verify.snapshot_hash(self.root, snapshot_dependencies=["projects/alpha"])
                path.unlink()

    def test_system_script_local_python_imports(self):
        self.write("src/projects/local.py", "x = 1")
        self.write("src/projects/pkg/__init__.py", "")
        app = self.write("src/app.py", "import projects.local\nimport projects.pkg")
        original = Path.lstat

        def guarded(path):
            self.assertNotIn(self.root / "projects", path.parents)
            return original(path)

        with patch.object(Path, "lstat", guarded):
            verify.snapshot_hash(self.root)
            for script in (app, self.source):
                script.write_text("import projects.beta")
                with self.assertRaisesRegex(ValueError, "--snapshot-dependency"):
                    verify.snapshot_hash(self.root)
                script.write_text("")

    def test_local_python_modules_in_subproject_and_dependency(self):
        self.write("projects/alpha/projects/local.py", "x = 1")
        self.write("projects/alpha/projects/pkg/__init__.py", "")
        app = self.write("projects/alpha/src/app.py", (
            "import projects.local\nfrom projects import pkg\nfrom projects.local import x\n"
            "importlib.import_module('projects.pkg')\n__import__('projects.local')\n"
            "open('./projects/local.py')"))
        scopes = [(self.a.parent, []), (self.root, ["projects/alpha"])]
        for root, deps in scopes:
            verify.snapshot_hash(root, snapshot_dependencies=deps)
        app.write_text("import projects.beta")
        for root, deps in scopes:
            with self.subTest(root=root), self.assertRaisesRegex(ValueError, "--snapshot-dependency"):
                verify.snapshot_hash(root, snapshot_dependencies=deps)

    def test_root_relative_python_paths_and_source_relative_js(self):
        self.write("src/projects/local/index.js", "export default 1")
        self.write("src/app.js", "import './projects/local/index.js'")
        verify.snapshot_hash(self.root)
        for ref in ("./projects/alpha/file.txt", r".\projects\alpha\file.txt", "././projects/alpha/file.txt"):
            with self.subTest(ref=ref):
                self.write("src/app.py", f"open({ref!r})")
                with self.assertRaisesRegex(ValueError, "--snapshot-dependency"):
                    verify.snapshot_hash(self.root)
                verify.snapshot_hash(self.root, snapshot_dependencies=["projects/alpha"])

    def test_python_normalizes_from_owning_project(self):
        folder = "PROJECTS/ALPHA" if os.name == "nt" else "projects/alpha"
        self.write("src/app.py", f"open('src/../{folder}/file.txt')")
        with self.assertRaisesRegex(ValueError, "--snapshot-dependency"):
            verify.snapshot_hash(self.root)
        verify.snapshot_hash(self.root, snapshot_dependencies=["projects/alpha"])
        app = self.write("projects/alpha/src/app.py", "Path(__file__).parent / '../beta/file.txt'")
        verify.snapshot_hash(self.a.parent)
        app.write_text("open('../beta/file.txt')")
        for root, deps in [(self.a.parent, []), (self.root, ["projects/alpha"])]:
            with self.subTest(root=root), self.assertRaisesRegex(ValueError, "--snapshot-dependency"):
                verify.snapshot_hash(root, snapshot_dependencies=deps)
        verify.snapshot_hash(self.root, snapshot_dependencies=["projects/alpha", "projects/beta"])

    def test_js_ts_trailing_comments(self):
        for suffix in ("js", "ts"):
            with self.subTest(suffix=suffix):
                app = self.write(f"src/app.{suffix}", "const x=1; // 'projects/beta/a.js'")
                verify.snapshot_hash(self.root)
                app.write_text("const url='https://example.org'; import '../projects/alpha/a.js'; "
                               "// 'projects/beta/a.js'")
                with self.assertRaisesRegex(ValueError, "--snapshot-dependency"):
                    verify.snapshot_hash(self.root)
                verify.snapshot_hash(self.root, snapshot_dependencies=["projects/alpha"])
                app.write_text("")

    def test_cpp_includes_and_comments(self):
        self.write("src/projects/local/api.h", "")
        self.write("src/local.cpp", (
            '# include "./projects/local/api.h"\n// #include "projects/beta/x.h"\n'
            '/*\n#include <projects/beta/x.h>\n*/\n# ordinary "projects/beta/x.h"'))
        self.write("src/log.py", '#include "projects/beta/x.h"')
        verify.snapshot_hash(self.root)
        for name, directive in [
            ("src/app.cpp", '#include "projects/alpha/api.h"'),
            ("src/app.c", '  #  include  <projects/alpha/api.h>'),
            ("src/app.h", '#include<../projects/alpha/api.h>'),
        ]:
            with self.subTest(directive=directive):
                app = self.write(name, directive)
                with self.assertRaisesRegex(ValueError, "--snapshot-dependency"):
                    verify.snapshot_hash(self.root)
                verify.snapshot_hash(self.root, snapshot_dependencies=["projects/alpha"])
                app.unlink()

        self.write("projects/alpha/app.cpp", '#include "../beta/api.h"')
        with self.assertRaisesRegex(ValueError, "--snapshot-dependency"):
            verify.snapshot_hash(self.a.parent)
        verify.snapshot_hash(self.root, snapshot_dependencies=["projects/alpha", "projects/beta"])

    def test_python_static_path_bases_and_log_arguments(self):
        self.write("src/projects/local/api.py", "")
        for expr in [
            'Path(__file__).parent / "projects" / "local"',
            'pathlib.Path(__file__).resolve().parent / "projects/local/api.py"',
            'Path(__file__).parent / Path("projects", "local")',
            'Path(Path(__file__).parent, "projects/local")',
            'os.path.join(os.path.dirname(__file__), "projects", "local")',
            'Path("src") / "projects" / "local"',
            'print("projects", "alpha")', 'logger.info("projects", "alpha")',
            '",".join("projects", "alpha")',
        ]:
            with self.subTest(expr=expr):
                self.write("src/app.py", expr)
                verify.snapshot_hash(self.root)
        for expr in [
            'Path(__file__).resolve().parent.parent / "projects" / "alpha"',
            'Path(__file__).parent / "../projects/alpha"',
            'Path("projects", "alpha")', 'os.path.join("projects", "alpha")',
            'os.path.join("projects", "alpha", filename)',
            'Path(__file__).parent.joinpath("..", "projects", "alpha")',
            'Path.cwd() / "projects" / "alpha"', 'Path("./projects/alpha")',
            'print("projects", "alpha", Path("projects/alpha"))',
        ]:
            with self.subTest(expr=expr):
                self.write("src/app.py", expr)
                with self.assertRaisesRegex(ValueError, "--snapshot-dependency"):
                    verify.snapshot_hash(self.root)
                verify.snapshot_hash(self.root, snapshot_dependencies=["projects/alpha"])

    def test_workspace_anchored_globs(self):
        self.write("src/app.py", "pass")
        self.write("src/lib/sub.py", "pass")
        recursive = {p.relative_to(self.root).as_posix() for p in self.root.glob("src/**") if p.is_file()}
        self.write(".git/hidden.py", "pass")
        original = Path.iterdir

        def guarded(path):
            self.assertNotIn(path, (self.root / "projects", self.b.parent, self.root / ".git"))
            return original(path)

        with patch.object(Path, "iterdir", guarded):
            for pattern, expected in [
                ("*.py", {"main.py"}),
                ("**/*.py", {"main.py", "src/app.py", "src/lib/sub.py", "projects/alpha/input.py"}),
                ("src/**/*.py", {"src/app.py", "src/lib/sub.py"}),
                ("src/*.py", {"src/app.py"}),
                ("src/**", recursive),
            ]:
                with self.subTest(pattern=pattern):
                    files = {}
                    verify.snapshot_hash(self.root, snapshot_dependencies=["projects/alpha"],
                                         include_globs=[pattern], manifest=files)
                    self.assertEqual(set(files), expected)

    def test_nested_projects_and_relative_sibling_reference(self):
        self.write("projects/alpha/projects/local/index.js", "export default 1")
        app = self.write("projects/alpha/app.js", "import './projects/local/index.js'")
        verify.snapshot_hash(self.a.parent)
        app.write_text("import '../beta/input.py'")
        with self.assertRaisesRegex(ValueError, "--snapshot-dependency"):
            verify.snapshot_hash(self.a.parent)
        with self.assertRaisesRegex(ValueError, "--snapshot-dependency"):
            verify.snapshot_hash(self.root, snapshot_dependencies=["projects/alpha"])
        verify.snapshot_hash(self.root, snapshot_dependencies=["projects/alpha", "projects/beta"])

    def test_deleted_dependency_blocks_commands_and_clears_previous_pass(self):
        self.start(["projects/alpha"])
        verify.create_receipt(self.root, self.id, ["python -m unittest"], store=self.store,
                              output_path=self.path, evidence=self.evidence)
        with patch("subprocess.run", return_value=CompletedProcess([], 0, "", "")):
            self.assertEqual(verify.verify_receipt(self.path, store=self.store)["verdict"], "PASS")
        self.a.unlink()
        with patch("subprocess.run", side_effect=AssertionError):
            result = verify.verify_receipt(self.path, store=self.store)
        self.assertEqual(result["applicability"], "STALE")
        self.assertFalse(self.row()["receipt_verified"])
        with self.assertRaises(ValueError):
            self.store.update_task(self.id, status="done")

    def test_invalid_paths_and_reparse_points(self):
        for name in ("../alpha", "data", "/projects/alpha", "projects/../alpha", "projects/alpha/data",
                     "projects/.agents", "projects/data", "projects/missing", "projects/C:foo", "projects/alpha."):
            with self.subTest(name=name), self.assertRaises(ValueError):
                verify.snapshot_hash(self.root, snapshot_dependencies=[name])
        with self.assertRaises(ValueError):
            verify.snapshot_hash(self.a.parent, snapshot_dependencies=["projects/beta"])
        with self.assertRaises(ValueError):
            verify.snapshot_hash(self.root, store=TriBodyStore(self.a.parent, initialize=False),
                                 snapshot_dependencies=["projects/alpha"])
        with patch.dict(os.environ, TRIBODY_HOME=str(self.a.parent)), self.assertRaises(ValueError):
            verify.snapshot_hash(self.root, snapshot_dependencies=["projects/alpha"])
        original = Path.lstat
        for unsafe in (self.a.parent.parent, self.a.parent, self.a):
            def linked(path):
                if path == unsafe:
                    return type("Link", (), dict(st_mode=stat.S_IFDIR,
                                st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT))
                return original(path)
            with patch.object(Path, "lstat", linked), self.assertRaises(ValueError):
                verify.snapshot_hash(self.root, snapshot_dependencies=["projects/alpha"])
            if unsafe == self.root / "projects":
                with patch.object(Path, "lstat", linked), self.assertRaisesRegex(ValueError, "unsafe_snapshot_path"):
                    verify.snapshot_hash(self.root)

    def test_standalone_cli(self):
        receipt = self.cli("verify", "create", "--standalone", "--task-id", self.id,
                           "--workspace", str(self.root), "--out", str(self.path),
                           "--snapshot-dependency", "projects/beta", "--snapshot-dependency", "projects/alpha")
        self.assertEqual(receipt["snapshot"]["dependencies"], ["projects/alpha", "projects/beta"])
        self.assertEqual(self.cli("verify", "check", str(self.path))["verdict"], "PASS")
        self.a.write_text("changed")
        self.assertEqual(self.cli("verify", "check", str(self.path), success=False)["verdict"], "FAIL")
        self.assertNotIn("receipt_binding", self.row())

    def test_dispatch_ticket_binds_scope_and_dependency_content(self):
        args = ("dispatch", "--exec", "configured", "--client", self.client, "--task-id", self.id,
                "--expected-version", "1", "--workspace", str(self.root), "edit")
        dep = ("--snapshot-dependency", "projects/alpha")
        with patch("tribody.executor.pools", return_value={"Codex": dict(remaining_pct=70, synced_at=utc_now())}), \
                patch("tribody.memory.background", return_value=("", {})), \
                patch("tribody.quota_policy.refresh_for_dispatch", return_value=False), \
                patch("shutil.which", return_value="fake"), \
                patch("tribody.executor._launch", return_value=dict(ok=True, run_result="done_unverified")) as launch:
            plan = self.cli(*args, *dep, "--prepare-plan")
            run = (*args, "--run", "--plan-id", plan["plan_id"], "--expect-provider", "Codex")
            self.assertEqual(self.cli(*run, success=False)["state"], "plan_mismatch")
            self.a.write_text("changed")
            self.assertEqual(self.cli(*run, *dep, success=False)["state"], "plan_mismatch")
            launch.assert_not_called()
            self.a.write_text("one")
            self.b.write_text("changed")
            self.cli(*run, *dep)
            self.assertEqual(validation.current(self.row())["snapshot"], plan["snapshot"])
