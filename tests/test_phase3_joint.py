"""Phase 3 joint acceptance tests with isolated temporary data.

Real business modules are exercised for 3A preflight, 3B dispatch plans, 3C
review and 3D advisor. Only the model subprocess and external quota/balance
boundaries are simulated in-process. No network, real credentials, GUI or real
executor is used. tests/fixtures/phase3/sample.py is a test-only simulated
blind-review sample with a deliberately planted defect; it is not product code.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
import uuid
from unittest.mock import patch

from tribody import advisor, deepseek, handover, memory, projects, review
from tribody.executor import dispatch_to_executor
from tribody.preflight import Requirements
from tribody.store import TriBodyStore, utc_now

SOURCE_TEXT = "def clamp(value):\n    return min(max(value, 0), 100)\n"
REVIEW_BRIEF = "检查 clamp 边界与离线测试，仅检查副本。"
BLIND_REPORT = "模拟盲审报告：请核对边界实现；仅临时测试数据。"
COMPARE_REPORT = "模拟对照报告：维持盲审意见并核对模拟证据；仅临时测试数据。"
EVIDENCE = "模拟执行证据：仅使用临时测试数据，正式源码未变。"
FAKE_DSH_KEY = "FAKE_PHASE3_TEST_KEY_NOT_REAL"
TASK_BRIEF = "实现边界检查并运行离线测试。"


class Phase3JointFixture(unittest.TestCase):
    def setUp(self):
        self.root = (Path(tempfile.gettempdir()) /
                     ("tribody-phase3-" + uuid.uuid4().hex)).resolve()
        self.root.mkdir()
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.home = self.root / "data"
        self.ws = self.root / "projects" / "alpha"
        self.ws.mkdir(parents=True)
        (self.home / "plans").mkdir(parents=True, exist_ok=True)
        self.source = self.ws / "src.py"
        self.source.write_text(SOURCE_TEXT, encoding="utf-8")
        self.store = TriBodyStore(self.home, initialize=False)
        self.codex_bin = self.root / "codex.exe"
        self.codex_bin.touch()
        self.dsh_bin = self.root / "dsh-sim.cmd"
        self.dsh_bin.write_text("simulated dsh boundary\n", encoding="utf-8")
        self.review_tmp = self.root / "review-tmp"
        self.review_tmp.mkdir()
        cfg = self.store.get_config()
        cfg["executors"]["codex"]["command"] = [
            str(self.codex_bin), "-c", "windows.sandbox=mxc",
            "exec", "-s", "workspace-write", "{prompt}",
        ]
        cfg["executors"]["deepseek"] = {
            "command": [str(self.dsh_bin)],
            "timeout_seconds": 30,
            "max_log_bytes": 16384,
        }
        self.cfg = cfg
        self.before_quota = dict(
            status="ok", is_available=True, balance_display="¥28.50",
            currency="CNY", total_balance="28.50", source="deepseek_api",
            synced_at=utc_now(), key_configured=True, dsh_found=True,
        )
        self.after_quota = dict(
            self.before_quota, balance_display="¥28.39",
            total_balance="28.39", synced_at=utc_now(),
        )
        self.codex_quota = dict(remaining_pct=70, synced_at=utc_now(), window_label="5h")
        self.tools = {"python"}
        self.child_calls = []
        self.model_calls = []
        self.dsh_patch_path = None

        def fake_which(name):
            try:
                path = Path(name)
                if path.is_file():
                    return str(path)
            except OSError:
                pass
            return name if name in self.tools else None

        def fake_run(cmd, **kwargs):
            argv = list(cmd)
            self.child_calls.append(argv)
            if argv and argv[0] == str(self.dsh_bin):
                return self.fake_deepseek(argv, kwargs)
            if argv and argv[0] == str(self.codex_bin):
                return self.fake_review(argv, kwargs)
            raise AssertionError(f"unexpected subprocess call: {argv!r}")

        def safe_mkdtemp(suffix=None, prefix=None, dir=None):
            base = Path(dir) if dir is not None else self.review_tmp
            base.mkdir(parents=True, exist_ok=True)
            path = base / f"{prefix or 'tmp'}{uuid.uuid4().hex}{suffix or ''}"
            path.mkdir()
            return str(path)

        fixtures = (
            patch.object(memory, "ROOT", self.root),
            patch.object(self.store, "get_config", return_value=self.cfg),
            patch.dict(os.environ, {
                "TRIBODY_EXECUTOR_CHILD": "0",
                "TRIBODY_HOME": str(self.home),
                "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
                "PRIVATE": "hidden",
            }),
            patch("subprocess.Popen", side_effect=AssertionError("unexpected process launch")),
            patch("subprocess.run", side_effect=fake_run),
            patch("tempfile.mkdtemp", side_effect=safe_mkdtemp),
            patch("urllib.request.urlopen", side_effect=AssertionError("unexpected network")),
            patch("shutil.which", side_effect=fake_which),
            patch("tribody.executor.pools", side_effect=lambda *a, **k: {
                "Codex": dict(self.codex_quota),
                "Gemini": dict(self.codex_quota),
                "DeepSeek": dict(self.before_quota),
            }),
            patch("tribody.quota_policy.refresh_for_dispatch", return_value=False),
            patch.object(deepseek, "dsh_path", return_value=str(self.dsh_bin)),
            patch.object(deepseek, "read_api_key", return_value=FAKE_DSH_KEY),
            patch.object(deepseek, "fetch_deepseek_balance",
                         side_effect=AssertionError("unexpected external balance access")),
            patch.object(deepseek, "balance_snapshot",
                         side_effect=lambda *a, **k: dict(self.before_quota)),
            patch.object(deepseek, "refresh_balance",
                         side_effect=lambda *a, **k: dict(self.after_quota)),
        )
        for fixture in fixtures:
            fixture.start()
            self.addCleanup(fixture.stop)
        self.pid = projects.change(
            self.store, "register", "alpha",
            goal="phase3 goal", architecture="phase3 architecture",
            constraints="offline temp only",
        )["project_id"]
        self.memory_id = memory.write(
            self.store, "user", scope="alpha", text="phase3 adopted rule",
            pin=True, state="adopted", reason="fixture",
        )["event"]["id"]
        self.task = self.store.create_task(
            "phase3 joint task", project="alpha", executor_mode="DeepSeek")
        self.task_id = self.task["task_id"]
        self.client = self.task["hub_provider"]
        self.needs = Requirements(("python",), ("src.py",), ("out.txt",), ("test",))

    def fake_deepseek(self, argv, kwargs):
        self.model_calls.append(("deepseek", argv, kwargs))
        self.assertEqual(kwargs["cwd"], str(self.ws.resolve()))
        prompt = kwargs["input"]
        self.assertIsInstance(prompt, str)
        self.assertIn("[TriBody Executor]", prompt)
        self.assertIn("phase3 adopted rule", prompt)
        self.assertNotIn(str(self.root), prompt)
        env = kwargs["env"]
        self.assertEqual(env["TRIBODY_EXECUTOR_CHILD"], "1")
        self.assertEqual(env[deepseek.KEY], FAKE_DSH_KEY)
        self.assertEqual(argv[0], str(self.dsh_bin))
        profile = argv.index("--profile")
        self.assertEqual(argv[profile + 1], "headless")
        self.assertEqual(argv[profile + 2], "--patch")
        patch_path = Path(argv[profile + 3])
        self.assertTrue(patch_path.is_file())
        body = patch_path.read_text(encoding="utf-8")
        for line in ("provider: deepseek-official", "model: deepseek-flash",
                     "reasoningEffort: high"):
            self.assertIn(line, body)
        self.dsh_patch_path = patch_path
        return subprocess.CompletedProcess(
            argv, 0, '{"usage":{"input_tokens":5,"output_tokens":7}}', "")

    def fake_review(self, argv, kwargs):
        prompt = kwargs["input"]
        self.assertIsInstance(prompt, str)
        self.assertIn("[TriBody Executor]", prompt)
        env = kwargs["env"]
        self.assertEqual(env["TRIBODY_EXECUTOR_CHILD"], "1")
        self.assertNotIn(FAKE_DSH_KEY, env.values())
        self.assertNotIn("PRIVATE", env)
        work = Path(kwargs["cwd"])
        self.assertNotEqual(work, self.ws.resolve())
        self.assertEqual([p.name for p in work.iterdir()], ["src.py"])
        copy = work / "src.py"
        self.assertEqual(copy.read_text(encoding="utf-8"), SOURCE_TEXT)
        copy.write_text("scratch only in review copy", encoding="utf-8")
        self.assertEqual(self.source.read_text(encoding="utf-8"), SOURCE_TEXT)
        if "独立盲审" in prompt:
            phase, report = "blind", BLIND_REPORT
            self.assertNotIn(EVIDENCE, prompt)
            self.assertNotIn(BLIND_REPORT, prompt)
        elif "逐项对照" in prompt:
            phase, report = "compare", COMPARE_REPORT
            self.assertIn(EVIDENCE, prompt)
            self.assertIn(BLIND_REPORT, prompt)
        else:
            raise AssertionError("unexpected review phase prompt")
        for arg in ("--ignore-user-config", "--ephemeral", "--skip-git-repo-check",
                    "--sandbox", "workspace-write", "windows.sandbox=mxc"):
            self.assertIn(arg, argv)
        answer = Path(argv[-2])
        self.assertEqual(argv[-1], "-")
        answer.write_text(report, encoding="utf-8")
        self.model_calls.append((phase, argv, prompt, kwargs))
        return subprocess.CompletedProcess(argv, 0, "simulated model stdout", "")

    def current(self, task_id):
        return next(t for t in self.store.get_tasks() if t["task_id"] == task_id)

    def workspace_bytes(self):
        return {
            p.relative_to(self.ws).as_posix(): p.read_bytes()
            for p in sorted(self.ws.rglob("*")) if p.is_file()
        }

    def ledger_bytes(self):
        return (
            self.store.gates_path.read_bytes() if self.store.gates_path.exists() else b"",
            self.store.dispatches_path.read_bytes() if self.store.dispatches_path.exists() else b"",
        )


class Phase3JointTests(Phase3JointFixture):
    def test_3a_permission_classification_and_preview(self):
        before = self.workspace_bytes()
        base = dict(task_id=self.task_id, expected_version=1, client=self.client)
        cases = [
            (Requirements(operations=("external",)), "authorization_required", {}),
            (Requirements(operations=("gui",)), "role_denied", {}),
            (Requirements(role="reviewer"), "review_isolation_required", {}),
            (self.needs, "permission_denied", {"hub_permissions": frozenset({"read", "write"})}),
            (Requirements(writes=(".agents/rules/x",)), "path_denied", {}),
        ]
        for requirements, reason, extra in cases:
            with self.subTest(reason=reason):
                out = dispatch_to_executor(
                    self.store, "configured", TASK_BRIEF, self.ws,
                    requirements=requirements, **base, **extra)
                self.assertFalse(out["ok"], out)
                self.assertEqual(out["preflight"]["reasons"], [reason], out)
        preview = dispatch_to_executor(
            self.store, "configured", TASK_BRIEF, self.ws,
            requirements=self.needs, **base)
        self.assertTrue(preview["ok"], preview)
        self.assertTrue(preview["dry_run"])
        self.assertTrue(preview["preflight"]["executable"])
        self.assertEqual(preview["selection"]["provider"], "DeepSeek")
        self.assertEqual(preview["selection"]["model"], "DeepSeek-V4.1-Flash")
        self.assertNotIn("plan_id", preview)
        self.assertEqual(self.workspace_bytes(), before)
        self.assertEqual(self.child_calls, [])
        self.assertEqual(self.current(self.task_id)["version"], 1)

    def test_joint_chain_dispatch_blind_compare_and_advisor(self):
        initial = self.workspace_bytes()
        base = dict(task_id=self.task_id, expected_version=1, client=self.client)
        options = dict(requirements=self.needs, complexity="normal")
        preview = dispatch_to_executor(
            self.store, "configured", TASK_BRIEF, self.ws, **options, **base)
        self.assertTrue(preview["ok"], preview)
        self.assertEqual(preview["selection"]["provider"], "DeepSeek")

        first_plan = dispatch_to_executor(
            self.store, "configured", TASK_BRIEF, self.ws,
            prepare_plan=True, **options, **base)
        self.assertTrue(first_plan["ok"], first_plan)
        changed_permissions = dispatch_to_executor(
            self.store, "configured", TASK_BRIEF, self.ws,
            execute=True, plan_id=first_plan["plan_id"], expect_provider="DeepSeek",
            hub_permissions=frozenset({"read", "write", "test", "execute"}),
            **options, **base)
        self.assertFalse(changed_permissions["ok"], changed_permissions)
        self.assertEqual(changed_permissions["state"], "plan_mismatch")
        self.assertEqual(self.child_calls, [])
        self.assertNotIn("run_id", self.current(self.task_id))

        second_plan = dispatch_to_executor(
            self.store, "configured", TASK_BRIEF, self.ws,
            prepare_plan=True, **options, **base)
        self.assertTrue(second_plan["ok"], second_plan)
        memory.write(
            self.store, "user", scope="alpha", text="phase3 new pinned rule",
            pin=True, state="adopted", reason="simulated change",
        )
        stale_memory = dispatch_to_executor(
            self.store, "configured", TASK_BRIEF, self.ws,
            execute=True, plan_id=second_plan["plan_id"], expect_provider="DeepSeek",
            **options, **base)
        self.assertFalse(stale_memory["ok"], stale_memory)
        self.assertEqual(stale_memory["state"], "plan_mismatch")
        self.assertEqual(self.child_calls, [])
        self.assertNotIn("run_id", self.current(self.task_id))

        third_plan = dispatch_to_executor(
            self.store, "configured", TASK_BRIEF, self.ws,
            prepare_plan=True, **options, **base)
        self.assertTrue(third_plan["ok"], third_plan)
        run = dispatch_to_executor(
            self.store, "configured", TASK_BRIEF, self.ws,
            execute=True, plan_id=third_plan["plan_id"], expect_provider="DeepSeek",
            **options, **base)
        self.assertTrue(run["ok"], run)
        self.assertEqual(run["run_result"], "done_unverified")
        self.assertEqual(run["executor"], "deepseek")
        self.assertEqual(run["selection"]["provider"], "DeepSeek")
        self.assertEqual(run["selection"]["model"], "DeepSeek-V4.1-Flash")
        self.assertEqual(len(self.child_calls), 1)
        self.assertEqual(self.model_calls[0][0], "deepseek")
        self.assertIsNotNone(self.dsh_patch_path)
        self.assertFalse(self.dsh_patch_path.exists())
        self.assertEqual(self.workspace_bytes(), initial)
        self.assertNotIn(FAKE_DSH_KEY, (self.home / run["log_file"]).read_text(encoding="utf-8"))
        self.assertNotIn(FAKE_DSH_KEY, json.dumps(run, ensure_ascii=False))
        after_rows = [r for r in self.store.scheduler_history() if r.get("phase") == "after"]
        self.assertTrue(any(r.get("cost_amount") == "0.11" and r.get("currency") == "CNY"
                            for r in after_rows), after_rows)
        self.assertEqual(self.store.get_tokens()["totals"]["executor"], 12)
        target = self.current(self.task_id)
        self.assertEqual(target["status"], "review")
        self.assertEqual(target["stage"], "review")
        self.assertEqual(target["run_result"], "done_unverified")
        self.assertNotIn("active_run_id", target)
        self.assertEqual(target["plan_id"], third_plan["plan_id"])
        self.assertEqual(target["version"], 3)

        review_id = self.task_id
        review_needs = Requirements(role="reviewer")

        def review_call(phase, version, **extra):
            opts = dict(
                task_id=review_id, expected_version=version, client=self.client,
                review_phase=phase,
                review_files=["src.py"], requirements=review_needs,
                complexity="normal",
            )
            opts.update(extra)
            return dispatch_to_executor(
                self.store, "codex", REVIEW_BRIEF, self.ws, **opts)

        blind_plan = review_call("blind", 3, prepare_plan=True)
        self.assertTrue(blind_plan["ok"], blind_plan)
        blind = review_call(
            "blind", 3, execute=True, plan_id=blind_plan["plan_id"],
            expect_provider="Codex")
        self.assertTrue(blind["ok"], blind)
        self.assertEqual(blind["run_result"], "done_unverified")
        self.assertEqual(len(self.model_calls), 2)
        self.assertEqual(self.model_calls[1][0], "blind")
        blind_row = self.current(review_id)
        self.assertEqual(blind_row["status"], "review")
        self.assertEqual(blind_row["run_result"], "done_unverified")
        self.assertEqual(blind_row["version"], 5)
        self.assertEqual(review.report(self.store, review.attempts(blind_row)[0]), BLIND_REPORT)
        self.assertEqual(self.workspace_bytes(), initial)

        compare_plan = review_call(
            "compare", 5, prepare_plan=True, review_evidence=EVIDENCE)
        self.assertTrue(compare_plan["ok"], compare_plan)
        compare = review_call(
            "compare", 5, execute=True, plan_id=compare_plan["plan_id"],
            expect_provider="Codex", review_evidence=EVIDENCE)
        self.assertTrue(compare["ok"], compare)
        self.assertEqual(compare["run_result"], "done_unverified")
        self.assertEqual(len(self.model_calls), 3)
        self.assertEqual(self.model_calls[2][0], "compare")
        reviewed = self.current(review_id)
        self.assertEqual(reviewed["version"], 7)
        self.assertEqual(reviewed["run_id"], target["run_id"])
        self.assertEqual(reviewed["executor_mode"], "DeepSeek")
        blind_entry, compare_entry = review.attempts(reviewed)
        self.assertEqual(review.report(self.store, blind_entry), BLIND_REPORT)
        self.assertEqual(review.report(self.store, compare_entry), COMPARE_REPORT)
        self.assertEqual(self.workspace_bytes(), initial)
        accepted_target = self.current(self.task_id)
        self.assertEqual(
            (accepted_target["status"], accepted_target["stage"],
             accepted_target["run_result"], accepted_target["version"]),
            ("review", "review", "done_unverified", 7))

        advisor_version = accepted_target["version"]
        tasks_before = self.store.tasks_path.read_bytes()
        calls_before = len(self.child_calls)
        with patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="1"):
            with self.assertRaises(ValueError) as blocked_child:
                advisor.begin(
                    self.store, self.task_id, self.client, advisor_version,
                    question="child blocked", judgment="j", basis="b",
                    uncertainties=["u"])
            self.assertEqual(str(blocked_child.exception), "executor_advisor_disabled")
        begun = advisor.begin(
            self.store, self.task_id, self.client, advisor_version,
            question="是否保持离线验收？", judgment="主控判断仅供本地",
            basis="本地核对", uncertainties=["模型边界未真实调用"])
        adv_id = begun["consultation"]["id"]
        material = advisor.material(
            self.store, adv_id, self.client, advisor_version,
            profile_fields=("goal",), memory_ids=(self.memory_id,))
        self.assertTrue(material["preview_only"])
        self.assertFalse(material["sent"])
        self.assertEqual(material["material"]["profile"], {"goal": "phase3 goal"})
        self.assertEqual(
            [item["id"] for item in material["material"]["memories"]], [self.memory_id])
        ledger_before = self.ledger_bytes()
        with self.assertRaises(ValueError) as unauthorized:
            advisor.request(
                self.store, adv_id, self.client, advisor_version,
                gate="major_plan_fork", reason="未授权不得外发")
        self.assertEqual(str(unauthorized.exception), "user_authorization_required")
        self.assertEqual(self.ledger_bytes(), ledger_before)
        self.assertEqual(len(self.child_calls), calls_before)
        with self.assertRaises(ValueError) as no_declaration:
            advisor.authorize(
                self.store, adv_id, self.client, advisor_version,
                user_authorized=False, material_digest=material["material_digest"],
                material_version=material["material_version"])
        self.assertEqual(str(no_declaration.exception), "explicit_user_authorization_required")
        authorized = advisor.authorize(
            self.store, adv_id, self.client, advisor_version,
            user_authorized=True, material_digest=material["material_digest"],
            material_version=material["material_version"],
            note="模拟用户授权，仅测试")
        self.assertFalse(authorized["authenticated"])
        request = advisor.request(
            self.store, adv_id, self.client, advisor_version,
            gate="major_plan_fork", reason="模拟关口")
        self.assertFalse(request["sent"])
        self.assertFalse(request["auto_called"])
        self.assertFalse(request["request"]["authenticated"])
        prompt = request["request"]["prompt"]
        self.assertIn("phase3 goal", prompt)
        self.assertIn("phase3 adopted rule", prompt)
        for hidden in ("主控判断仅供本地", "本地核对", "模型边界未真实调用",
                       "phase3 architecture", "phase3 new pinned rule"):
            self.assertNotIn(hidden, prompt)
        reply_path = self.root / "simulated-advisor-reply.json"
        reply_path.write_text(json.dumps({"items": [
            {"id": "S1", "opinion": "模拟顾问意见：保持离线验证",
             "evidence": "模拟证据：临时目录测试"},
            {"id": "S2", "suggestion": "模拟顾问建议：补充独立复核",
             "evidence": "模拟证据：本轮集成测试"},
        ]}, ensure_ascii=False), encoding="utf-8")
        imported = advisor.import_reply(
            self.store, adv_id, self.client, advisor_version, file=reply_path)
        self.assertEqual(imported["item_ids"], ["S1", "S2"])
        advisor.decide(
            self.store, adv_id, self.client, advisor_version,
            item_id="S1", decision="adopt", reason="与离线测试一致")
        advisor.decide(
            self.store, adv_id, self.client, advisor_version,
            item_id="S2", decision="verify", reason="留待主控正式验收")
        final = advisor.finalize(self.store, adv_id, self.client, advisor_version)
        self.assertEqual(final["counts"], {"adopted": 1, "rejected": 0, "verify": 1})
        self.assertFalse(final["acceptance_affected"])
        self.assertFalse(final["task_modified"])
        self.assertFalse(final["auto_called"])
        self.assertEqual(advisor.show(self.store, adv_id)["consultation"]["status"], "closed")
        self.assertEqual(len(self.child_calls), calls_before)
        self.assertEqual(self.store.tasks_path.read_bytes(), tasks_before)
        still = self.current(self.task_id)
        self.assertEqual(
            (still["status"], still["stage"], still["run_result"], still["version"]),
            ("review", "review", "done_unverified", advisor_version))
        self.assertIsNone(still.get("receipt_verified"))
        self.assertEqual(self.workspace_bytes(), initial)

    def test_handover_invalidates_old_plan_without_start(self):
        task = self.store.create_task(
            "handover plan task", project="alpha", executor_mode="Codex")
        task_id = task["task_id"]
        base = dict(task_id=task_id, expected_version=1, client=self.client)
        options = dict(requirements=self.needs, complexity="normal")
        plan = dispatch_to_executor(
            self.store, "configured", TASK_BRIEF, self.ws,
            prepare_plan=True, **options, **base)
        self.assertTrue(plan["ok"], plan)
        sheet = self.root / "handover-sheet.json"
        sheet.write_text(json.dumps({
            "goal": "simulated goal", "boundaries": "temp fixture only",
            "decisions": "offline only", "progress": "prepared",
            "pending": "acceptance", "evidence": "not verified",
            "risks": "simulated", "next": "review",
        }), encoding="utf-8")
        prepared = handover.execute(self.store, SimpleNamespace(
            action="prepare", task_id=task_id, default=False, client=self.client,
            to="Codex", expected_version=1, file=sheet))
        self.assertTrue(prepared["ok"], prepared)
        shown = handover.execute(self.store, SimpleNamespace(
            action="preview", task_id=task_id, default=False))
        self.assertEqual(shown["version"], 2)
        self.assertEqual(shown["controller"], self.client)
        self.assertTrue(shown["pending"])
        confirmed = handover.execute(self.store, SimpleNamespace(
            action="confirm", task_id=task_id, default=False, client=self.client,
            to="Codex", expected_version=shown["version"], file=None,
            digest=shown["digest"]))
        self.assertTrue(confirmed["ok"], confirmed)
        self.assertEqual(confirmed["version"], 3)
        self.assertEqual(confirmed["controller"], "Codex")
        old = dispatch_to_executor(
            self.store, "configured", TASK_BRIEF, self.ws,
            execute=True, plan_id=plan["plan_id"], expect_provider="Codex",
            **options, **base)
        self.assertFalse(old["ok"], old)
        self.assertEqual(old["state"], "stale_task_version")
        stale = dispatch_to_executor(
            self.store, "configured", TASK_BRIEF, self.ws,
            execute=True, task_id=task_id, expected_version=3, client="Codex",
            plan_id=plan["plan_id"], expect_provider="Codex", **options)
        self.assertFalse(stale["ok"], stale)
        self.assertEqual(stale["state"], "plan_mismatch")
        self.assertEqual(self.child_calls, [])
        row = self.current(task_id)
        self.assertEqual(row["version"], 3)
        self.assertEqual(handover.controller(row), "Codex")
        self.assertNotIn("active_run_id", row)
        self.assertNotIn("run_id", row)
        self.assertFalse(row.get("plan_id"))

    def test_sample_fixture_has_only_planted_upper_bound_defect(self):
        fixture = Path(__file__).resolve().parent / "fixtures" / "phase3" / "sample.py"
        source = fixture.read_text(encoding="utf-8")
        namespace = {}
        exec(compile(source, str(fixture), "exec"), namespace)
        eligible = namespace["eligible"]

        def expected(score, verified):
            return verified is True and type(score) is int and 60 <= score <= 100

        cases = [(score, verified) for score in range(55, 106)
                 for verified in (True, False)]
        cases += [
            (60.0, True), (True, True), ("60", True),
            (None, True), (60, 1), (60, 0),
        ]
        mismatches = [
            (score, verified) for score, verified in cases
            if eligible(score, verified) != expected(score, verified)
        ]
        self.assertEqual(mismatches, [(100, True)])
        self.assertIs(eligible(100, True), False)
        self.assertIs(eligible(60, True), True)
        self.assertIs(eligible(99, True), True)
        self.assertIs(eligible(100, False), False)


if __name__ == "__main__":
    unittest.main()
