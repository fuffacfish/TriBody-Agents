"""Offline advisor workflow tests. No model, network, GUI or live executor."""
import io
import json
import os
import shutil
import tempfile
import unittest
import uuid
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tribody import advisor, memory, projects
from tribody.__main__ import main
from tribody.store import TriBodyStore


class AdvisorFlow(unittest.TestCase):
    def setUp(self):
        self.root = (Path(tempfile.gettempdir()) /
                     ("tribody-advisor-" + uuid.uuid4().hex)).resolve()
        self.root.mkdir()
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.home = self.root / "data"
        self.alpha = self.root / "projects" / "alpha"
        self.beta = self.root / "projects" / "beta"
        self.alpha.mkdir(parents=True)
        self.beta.mkdir()
        self.store = TriBodyStore(self.home)
        for stub in (patch.object(memory, "ROOT", self.root),
                     patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="0")):
            stub.start()
            self.addCleanup(stub.stop)
        self.pid = projects.change(
            self.store, "register", "alpha", goal="goal-one",
            architecture="arch-one", constraints="facts-only", current="phase-one",
        )["project_id"]
        projects.change(self.store, "register", "beta", goal="beta-goal")
        self.task = self.store.create_task("advisor task", project="alpha")
        self.task_id = self.task["task_id"]
        self.adopted = memory.write(
            self.store, "user", scope="alpha", text="use metric units", pin=True,
            state="adopted", reason="user confirmed",
        )["event"]["id"]
        self.rejected = memory.write(
            self.store, "user", scope="alpha", text="use imperial units",
            state="rejected", reason="conflicts with metric rule",
        )["event"]["id"]
        self.retired = memory.write(
            self.store, "user", scope="alpha", text="old rule", pin=True,
        )["event"]["id"]
        memory.write(self.store, "user", retire=True, supersedes=self.retired)
        self.foreign = memory.write(
            self.store, "user", scope="beta", text="beta only", pin=True,
        )["event"]["id"]
        (self.home / "user_prefs.md").write_text("PRIVATE_PREFERENCE_VALUE", encoding="utf-8")

    def cli(self, *args, ok=True):
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["--data-dir", str(self.home), "advisor", *map(str, args)])
        result = json.loads(output.getvalue())
        self.assertEqual(code == 0, ok, result)
        self.assertEqual(result["ok"], ok, result)
        return result

    def begin(self, *, task_id=None, question="How should we split the work?",
              mode="independent", plan="", client="Gemini", version=1, ok=True):
        args = ["begin", "--task-id", task_id or self.task_id, "--client", client,
                "--expected-version", version, "--question", question,
                "--judgment", "Hub judgment stays local", "--basis", "checked local files",
                "--uncertainty", "hidden coupling", "--mode", mode]
        if plan:
            args += ["--plan", plan]
        return self.cli(*args, ok=ok)

    def material(self, adv_id, fields=("goal",), ids=None, *, version=1, ok=True):
        args = ["material", "--id", adv_id, "--client", "Gemini",
                "--expected-version", version]
        for field in fields:
            args += ["--profile-field", field]
        for mid in ([self.adopted] if ids is None else ids):
            args += ["--memory-id", mid]
        return self.cli(*args, ok=ok)

    def authorize(self, adv_id, digest, *, version=1, material_version=1, ok=True, flag=True):
        args = ["authorize", "--id", adv_id, "--client", "Gemini",
                "--expected-version", version, "--material-version", material_version,
                "--material-digest", digest]
        if flag:
            args += ["--user-authorized", "--note", "用户明确同意咨询"]
        return self.cli(*args, ok=ok)

    def request(self, adv_id, *, gate="major_plan_fork", version=1, ok=True):
        return self.cli("request", "--id", adv_id, "--client", "Gemini",
                        "--expected-version", version, "--gate", gate,
                        "--reason", "重大方案分叉", ok=ok)

    def prepare_request(self):
        adv = self.begin()["consultation"]["id"]
        mat = self.material(adv)
        self.authorize(adv, mat["material_digest"])
        self.request(adv)
        return adv

    def reply(self, name="reply.json", items=None):
        path = self.root / name
        path.write_text(json.dumps({"items": items or []}, ensure_ascii=False), encoding="utf-8")
        return path

    def test_binding_child_stale_duplicate_and_cross_project(self):
        default_task = self.store.create_task("no project", project="default")
        self.begin(task_id=default_task["task_id"], ok=False)
        self.begin(client="Codex", ok=False)
        self.begin(version=99, ok=False)
        # Duplicate active consultation for same task/question.
        self.begin(question="same question")
        self.begin(question="same question", ok=False)
        with patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="1"):
            self.cli("begin", "--task-id", self.task_id, "--client", "Gemini",
                     "--expected-version", "1", "--question", "q", "--judgment", "j",
                     "--basis", "b", "--uncertainty", "u", ok=False)
            self.cli("show", "--id", "ADV-00000000", ok=False)
            self.cli("list", ok=False)
        # Cross-project memory selection is rejected.
        beta_task = self.store.create_task("beta task", project="beta")
        beta_adv = self.begin(task_id=beta_task["task_id"], question="beta question")["consultation"]["id"]
        self.material(beta_adv, fields=(), ids=[self.adopted], version=1, ok=False)
        self.material(beta_adv, fields=(), ids=[self.foreign], version=1, ok=True)
        alpha_adv = self.begin(question="alpha question")["consultation"]["id"]
        self.material(alpha_adv, fields=(), ids=[self.foreign], version=1, ok=False)
        # Task version changes make the binding stale.
        self.store.update_task(beta_task["task_id"], expected_version=1, status="blocked")
        self.material(beta_adv, fields=(), ids=[self.foreign], version=1, ok=False)
        self.material(beta_adv, fields=(), ids=[self.foreign], version=2, ok=False)

    def test_material_minimal_preview_and_privacy(self):
        self.begin(mode="plan_review", plan="", question="no plan", ok=False)
        self.begin(mode="independent", plan="not allowed", question="bad mode", ok=False)
        # Use a clean independent consultation for deterministic checks.
        adv2 = self.begin(question="Independent question", mode="independent")["consultation"]["id"]
        mat = self.material(adv2, fields=("goal",), ids=[self.adopted, self.rejected])
        payload = mat["material"]
        self.assertEqual(payload["profile"], {"goal": "goal-one"})
        self.assertEqual([m["id"] for m in payload["memories"]], [self.adopted, self.rejected])
        self.assertEqual([m["state"] for m in payload["memories"]], ["adopted", "rejected"])
        self.assertEqual(payload["memories"][1]["reason"], "conflicts with metric rule")
        self.assertNotIn("judgment", payload)
        self.assertNotIn("basis", payload)
        self.assertNotIn("uncertainties", payload)
        self.assertEqual(payload["question"], "Independent question")
        text = json.dumps(mat, ensure_ascii=False)
        for hidden in ("Hub judgment stays local", "checked local files",
                       "hidden coupling", "arch-one", "beta only", "old rule",
                       "PRIVATE_PREFERENCE_VALUE", str(self.root)):
            self.assertNotIn(hidden, text)
        self.assertEqual(len(mat["material_digest"]), 64)
        self.assertTrue(mat["preview_only"])
        self.assertFalse(mat["sent"])
        second = self.material(adv2, fields=("goal",), ids=[self.adopted, self.rejected])
        self.assertEqual(second["material_version"], 2)
        self.assertEqual(second["material_digest"], mat["material_digest"])
        # Retired, unknown, cross-project and sensitive content are rejected.
        self.material(adv2, fields=("goal",), ids=[self.retired], ok=False)
        self.material(adv2, fields=("goal",), ids=["M-" + "0" * 32], ok=False)
        self.material(adv2, fields=("goal",), ids=[self.foreign], ok=False)
        self.material(adv2, fields=("constraints",), ids=[], ok=True)
        secret = memory.write(self.store, "user", scope="alpha", text="api_key=abc123",
                              pin=True)["event"]["id"]
        self.material(adv2, fields=(), ids=[secret], ok=False)
        private_path = "D" + ":" + "\\" + "secret" + "\\" + "file.txt"
        path_mem = memory.write(self.store, "user", scope="alpha",
                                text=private_path, pin=True)["event"]["id"]
        self.material(adv2, fields=(), ids=[path_mem], ok=False)
        # Plan review material contains the existing plan but still hides Hub judgment.
        plan_adv = self.begin(question="Review plan", mode="plan_review",
                              plan="plan-v1: adopt design A")["consultation"]["id"]
        plan_mat = self.material(plan_adv, fields=("goal",), ids=[self.adopted])
        self.assertEqual(plan_mat["material"]["plan"], "plan-v1: adopt design A")
        self.assertNotIn("judgment", plan_mat["material"])

    def test_authorization_request_and_ledger_reuse(self):
        adv = self.begin()["consultation"]["id"]
        self.request(adv, ok=False)  # No material yet.
        mat = self.material(adv, ids=[self.adopted])
        self.request(adv, ok=False)  # No authorization yet.
        self.authorize(adv, mat["material_digest"], flag=False, ok=False)
        bad_digest = "0" * 64
        self.authorize(adv, bad_digest, ok=False)
        auth = self.authorize(adv, mat["material_digest"])
        self.assertFalse(auth["authenticated"])
        self.assertEqual(auth["authorization"]["material_digest"], mat["material_digest"])
        self.authorize(adv, mat["material_digest"], ok=False)
        tasks_before = self.store.tasks_path.read_bytes()
        with patch("subprocess.Popen", side_effect=AssertionError("no process call")):
            with patch("subprocess.run", side_effect=AssertionError("no process call")):
                self.request(adv, gate="unknown_gate", ok=False)
                self.assertEqual(len(self.store.get_gates(limit=None)), 0)
                req = self.request(adv)
        self.assertFalse(req["sent"])
        self.assertFalse(req["auto_called"])
        self.assertEqual(req["gate"], "major_plan_fork")
        self.assertTrue(req["event_id"].startswith("EV-"))
        prompt = req["request"]["prompt"]
        self.assertTrue(prompt.startswith(advisor.TEXT_GUARD))
        self.assertTrue(prompt.endswith(advisor.TEXT_GUARD))
        self.assertIn("goal-one", prompt)
        self.assertIn("use metric units", prompt)
        self.assertNotIn("Hub judgment stays local", prompt)
        self.assertNotIn("checked local files", prompt)
        dispatches = [d for d in self.store.get_dispatches(limit=0)
                      if d.get("kind") == "consult" and d.get("target") == "advisor"]
        self.assertEqual(len(dispatches), 1)
        self.assertEqual(dispatches[0]["event_id"], req["event_id"])
        gates = self.store.get_gates(limit=None)
        self.assertEqual(len(gates), 1)
        self.assertEqual(gates[0]["event_id"], req["event_id"])
        reused = self.request(adv)
        self.assertTrue(reused["reused"])
        self.assertEqual(len(self.store.get_gates(limit=None)), 1)
        self.assertEqual(len([d for d in self.store.get_dispatches(limit=0)
                              if d.get("kind") == "consult"]), 1)
        self.request(adv, gate="visual_or_tone", ok=False)
        self.material(adv, fields=("goal",), ok=False)
        self.assertEqual(tasks_before, self.store.tasks_path.read_bytes())
        # Newer material requires fresh authorization.
        adv2 = self.begin(question="second question")["consultation"]["id"]
        m1 = self.material(adv2, fields=("goal",), ids=[self.adopted])
        self.authorize(adv2, m1["material_digest"])
        m2 = self.material(adv2, fields=("goal",), ids=[self.adopted])
        self.assertEqual(m2["material_version"], 2)
        self.request(adv2, ok=False)
        self.authorize(adv2, m1["material_digest"], ok=False)
        auth2 = self.authorize(adv2, m2["material_digest"], material_version=2)
        self.assertEqual(auth2["authorization"]["material_version"], 2)

    def test_import_decide_ruling_finalize_and_history(self):
        adv = self.prepare_request()
        tasks_before = self.store.tasks_path.read_bytes()
        self.cli("finalize", "--id", adv, "--client", "Gemini",
                 "--expected-version", "1", ok=False)
        # Import before request is rejected.
        unrequested = self.begin(question="unrequested")["consultation"]["id"]
        unrequested_mat = self.material(unrequested, fields=("goal",), ids=[self.adopted])
        self.authorize(unrequested, unrequested_mat["material_digest"])
        file1 = self.reply(items=[
            {"id": "C1", "opinion": "Use metric units", "evidence": "project goal"},
            {"id": "C2", "suggestion": "Add cloud sync", "evidence": "convenience"},
            {"id": "C3", "opinion": "Check latency later"},
        ])
        self.cli("import", "--id", unrequested, "--client", "Gemini",
                 "--expected-version", "1", "--file", file1, ok=False)
        self.cli("finalize", "--id", unrequested, "--client", "Gemini",
                 "--expected-version", "1", ok=False)
        # Sensitive reply is rejected without changing advisor state.
        before_secret = advisor._path(self.store).read_bytes()
        secret_file = self.reply("secret.json", [
            {"id": "C9", "opinion": "password: hunter2"},
        ])
        self.cli("import", "--id", adv, "--client", "Gemini",
                 "--expected-version", "1", "--file", secret_file, ok=False)
        self.assertEqual(before_secret, advisor._path(self.store).read_bytes())
        imported = self.cli("import", "--id", adv, "--client", "Gemini",
                            "--expected-version", "1", "--file", file1)
        self.assertEqual(imported["item_ids"], ["C1", "C2", "C3"])
        self.cli("import", "--id", adv, "--client", "Gemini",
                 "--expected-version", "1", "--file", file1, ok=False)
        duplicate_item = self.reply("dup.json", [
            {"id": "C1", "opinion": "duplicate id"},
            {"id": "C4", "opinion": "new id"},
        ])
        self.cli("import", "--id", adv, "--client", "Gemini",
                 "--expected-version", "1", "--file", duplicate_item, ok=False)
        # Every item must be decided explicitly with a reason.
        self.cli("finalize", "--id", adv, "--client", "Gemini",
                 "--expected-version", "1", ok=False)
        self.cli("decide", "--id", adv, "--client", "Gemini", "--expected-version", "1",
                 "--item", "C1", "--decision", "adopt", "--reason", " ", ok=False)
        self.cli("decide", "--id", adv, "--client", "Gemini", "--expected-version", "1",
                 "--item", "C1", "--decision", "adopt", "--reason", "matches project")
        self.cli("decide", "--id", adv, "--client", "Gemini", "--expected-version", "1",
                 "--item", "C1", "--decision", "adopt", "--reason", "matches project", ok=False)
        # Revision preserves history.
        self.cli("decide", "--id", adv, "--client", "Gemini", "--expected-version", "1",
                 "--item", "C1", "--decision", "adopt", "--reason", "matches project and tests")
        self.cli("finalize", "--id", adv, "--client", "Gemini",
                 "--expected-version", "1", ok=False)
        self.cli("decide", "--id", adv, "--client", "Gemini", "--expected-version", "1",
                 "--item", "C2", "--decision", "reject", "--reason", "out of scope",
                 "--disagreement", "是否增加云同步", "--category", "cost")
        self.cli("decide", "--id", adv, "--client", "Gemini", "--expected-version", "1",
                 "--item", "C3", "--decision", "verify", "--reason", "needs measurement")
        self.cli("finalize", "--id", adv, "--client", "Gemini",
                 "--expected-version", "1", ok=False)
        with self.assertRaises(ValueError):
            advisor.ruling(self.store, adv, "Gemini", 1, item_id="C2",
                           text="用户裁决", user_confirmed=False)
        ruled = self.cli("rule", "--id", adv, "--client", "Gemini",
                         "--expected-version", "1", "--item", "C2",
                         "--ruling", "用户决定暂不增加云同步", "--user-confirmed")
        self.assertFalse(ruled["authenticated"])
        self.cli("rule", "--id", adv, "--client", "Gemini",
                 "--expected-version", "1", "--item", "C2",
                 "--ruling", "用户决定暂不增加云同步", "--user-confirmed", ok=False)
        final = self.cli("finalize", "--id", adv, "--client", "Gemini",
                         "--expected-version", "1")
        self.assertEqual(final["counts"], {"adopted": 1, "rejected": 1, "verify": 1})
        self.assertEqual(final["items"][0]["decision"], "adopted")
        self.assertEqual(final["items"][1]["user_ruling"], "用户决定暂不增加云同步")
        self.assertFalse(final["acceptance_affected"])
        self.assertFalse(final["task_modified"])
        self.assertFalse(final["auto_called"])
        self.cli("finalize", "--id", adv, "--client", "Gemini",
                 "--expected-version", "1", ok=False)
        record = self.cli("show", "--id", adv)["consultation"]
        actions = [event["action"] for event in record["history"]]
        for action in ("begin", "material", "authorize", "request", "import",
                       "decide", "ruling", "finalize"):
            self.assertIn(action, actions)
        self.assertGreaterEqual(actions.count("decide"), 4)
        self.assertEqual(record["items"][0]["reason"], "matches project and tests")
        # Task acceptance state is untouched.
        self.assertEqual(tasks_before, self.store.tasks_path.read_bytes())
        tasks = self.store.get_tasks()
        self.assertEqual((tasks[0]["status"], tasks[0]["stage"], tasks[0]["version"]),
                         ("in_progress", "execute", 1))

    def test_all_major_categories_wait_for_user_ruling(self):
        adv = self.prepare_request()
        categories = ("architecture", "cost", "permission", "preference")
        items = [{"id": f"M{i}", "opinion": f"advisor option {i}"}
                 for i in range(len(categories) + 1)]
        path = self.reply("major.json", items)
        self.cli("import", "--id", adv, "--client", "Gemini",
                 "--expected-version", "1", "--file", path)
        for category, item in zip(categories, items):
            self.cli("decide", "--id", adv, "--client", "Gemini", "--expected-version", "1",
                     "--item", item["id"], "--decision", "reject", "--reason", "not chosen",
                     "--disagreement", "disagreement " + category, "--category", category)
        self.cli("decide", "--id", adv, "--client", "Gemini", "--expected-version", "1",
                 "--item", items[-1]["id"], "--decision", "reject", "--reason", "minor",
                 "--disagreement", "minor note", "--category", "other")
        for category, item in zip(categories, items):
            self.cli("finalize", "--id", adv, "--client", "Gemini",
                     "--expected-version", "1", ok=False)
            self.cli("rule", "--id", adv, "--client", "Gemini", "--expected-version", "1",
                     "--item", item["id"], "--ruling", "用户裁决 " + category,
                     "--user-confirmed")
        final = self.cli("finalize", "--id", adv, "--client", "Gemini",
                         "--expected-version", "1")
        self.assertEqual(final["counts"]["rejected"], 5)
        self.assertEqual(len(final["disagreements"]), 5)

    def test_tampered_ledger_and_corrupt_state(self):
        adv = self.prepare_request()
        # A ledger row alone is not a reply; deleting the consultation ledger blocks import/finalize.
        original_gates = self.store.gates_path.read_bytes()
        self.store.gates_path.write_text("", encoding="utf-8")
        path = self.reply(items=[{"id": "C1", "opinion": "ok"}])
        self.cli("import", "--id", adv, "--client", "Gemini",
                 "--expected-version", "1", "--file", path, ok=False)
        self.cli("finalize", "--id", adv, "--client", "Gemini",
                 "--expected-version", "1", ok=False)
        self.store.gates_path.write_bytes(original_gates)
        # Corrupt advisor state is reported and not overwritten.
        advisor._path(self.store).write_bytes(b"{")
        corrupted = advisor._path(self.store).read_bytes()
        self.cli("list", ok=False)
        self.cli("show", "--id", adv, ok=False)
        self.assertEqual(corrupted, advisor._path(self.store).read_bytes())

    def ledger_bytes(self):
        return (self.store.gates_path.read_bytes() if self.store.gates_path.exists() else b"",
                self.store.dispatches_path.read_bytes()
                if self.store.dispatches_path.exists() else b"")

    def test_retired_selected_memory_invalidates_authorize_and_request(self):
        adv = self.begin(question="retire check")["consultation"]["id"]
        mat = self.material(adv, fields=("goal",), ids=[self.adopted])
        self.authorize(adv, mat["material_digest"])
        memory.write(self.store, "user", retire=True, supersedes=self.adopted)
        before = self.ledger_bytes()
        self.request(adv, ok=False)
        self.authorize(adv, mat["material_digest"], ok=False)
        self.assertEqual(before, self.ledger_bytes())
        shown = self.cli("show", "--id", adv)["consultation"]
        self.assertEqual(shown["status"], "authorized")
        self.assertIsNone(shown["request"])
        # Still unregistered, so a fresh material selection and authorization is allowed.
        latest = self.material(adv, fields=("goal",), ids=[self.rejected])
        self.assertNotEqual(latest["material_version"], mat["material_version"])
        self.authorize(adv, latest["material_digest"],
                       material_version=latest["material_version"])
        self.request(adv)

    def test_selected_profile_change_invalidates_but_unselected_change_does_not(self):
        adv = self.begin(question="profile check")["consultation"]["id"]
        mat = self.material(adv, fields=("goal",), ids=[self.adopted])
        self.authorize(adv, mat["material_digest"])
        memory.write(self.store, "user", retire=True, supersedes=self.rejected)
        projects.change(self.store, "update", "alpha", architecture="arch-two")
        self.request(adv)
        # A second consultation isolates the selected-goal change.
        adv2 = self.begin(question="goal change")["consultation"]["id"]
        mat2 = self.material(adv2, fields=("goal",), ids=[self.adopted])
        self.authorize(adv2, mat2["material_digest"])
        projects.change(self.store, "update", "alpha", goal="goal-two")
        before = self.ledger_bytes()
        self.request(adv2, ok=False)
        self.authorize(adv2, mat2["material_digest"], ok=False)
        self.assertEqual(before, self.ledger_bytes())
        refreshed = self.material(adv2, fields=("goal",), ids=[self.adopted])
        self.assertEqual(refreshed["material"]["profile"]["goal"], "goal-two")
        self.authorize(adv2, refreshed["material_digest"],
                       material_version=refreshed["material_version"])
        self.request(adv2)

    def test_tampered_displayed_material_rejected_and_duplicate_rechecked(self):
        adv = self.begin(question="tamper check")["consultation"]["id"]
        mat = self.material(adv, fields=("goal",), ids=[self.adopted])
        self.authorize(adv, mat["material_digest"])
        path = advisor._path(self.store)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["consultations"][adv]["material"]["question"] = "tampered question"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        before = self.ledger_bytes()
        self.request(adv, ok=False)
        self.authorize(adv, mat["material_digest"], ok=False)
        self.assertEqual(before, self.ledger_bytes())
        self.assertIsNone(self.cli("show", "--id", adv)["consultation"]["request"])
        refreshed = self.material(adv, fields=("goal",), ids=[self.adopted])
        self.authorize(adv, refreshed["material_digest"],
                       material_version=refreshed["material_version"])
        self.request(adv)
        # Even a duplicate return must validate current displayed content.
        data = json.loads(path.read_text(encoding="utf-8"))
        data["consultations"][adv]["material"]["question"] = "tampered again"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        ledger_before = self.ledger_bytes()
        self.request(adv, ok=False)
        self.assertEqual(ledger_before, self.ledger_bytes())

    def test_decide_revision_after_user_ruling_requires_new_ruling(self):
        adv = self.prepare_request()
        path = self.reply("ruling.json", [
            {"id": "C1", "opinion": "split module"},
        ])
        self.cli("import", "--id", adv, "--client", "Gemini",
                 "--expected-version", "1", "--file", path)
        self.cli("decide", "--id", adv, "--client", "Gemini", "--expected-version", "1",
                 "--item", "C1", "--decision", "reject", "--reason", "old reason",
                 "--disagreement", "是否拆分模块", "--category", "cost")
        self.cli("rule", "--id", adv, "--client", "Gemini", "--expected-version", "1",
                 "--item", "C1", "--ruling", "用户决定暂不拆分", "--user-confirmed")
        revised = self.cli("decide", "--id", adv, "--client", "Gemini",
                           "--expected-version", "1", "--item", "C1",
                           "--decision", "adopt", "--reason", "new reason",
                           "--disagreement", "是否拆分模块", "--category", "cost")
        self.assertTrue(revised["ruling_invalidated"])
        self.assertIsNone(revised["item"]["user_ruling"])
        self.cli("finalize", "--id", adv, "--client", "Gemini",
                 "--expected-version", "1", ok=False)
        self.cli("rule", "--id", adv, "--client", "Gemini", "--expected-version", "1",
                 "--item", "C1", "--ruling", "用户按新理由重新裁决采纳",
                 "--user-confirmed")
        final = self.cli("finalize", "--id", adv, "--client", "Gemini",
                         "--expected-version", "1")
        self.assertEqual(final["items"][0]["user_ruling"], "用户按新理由重新裁决采纳")

    def test_handover_race_checked_at_write_time(self):
        adv = self.begin(question="race check")["consultation"]["id"]
        mat = self.material(adv, fields=("goal",), ids=[self.adopted])
        self.authorize(adv, mat["material_digest"])
        original = advisor.reserve_advisor_gate

        def racing_reserve(*args, **kwargs):
            result = original(*args, **kwargs)
            self.store.update_task(self.task_id, expected_version=1, status="blocked")
            return result

        with patch.object(advisor, "reserve_advisor_gate", side_effect=racing_reserve):
            self.request(adv, ok=False)
        shown = self.cli("show", "--id", adv)["consultation"]
        self.assertEqual(shown["status"], "authorized")
        self.assertIsNone(shown["request"])

    def test_memory_retired_during_dispatch_rejects_and_reuses_ledger(self):
        adv = self.begin(question="dispatch race")["consultation"]["id"]
        mat = self.material(adv, fields=("goal",), ids=[self.adopted])
        self.authorize(adv, mat["material_digest"])
        original = TriBodyStore.record_dispatch

        def racing_dispatch(store_obj, *args, **kwargs):
            event = original(store_obj, *args, **kwargs)
            memory.write(store_obj, "user", retire=True, supersedes=self.adopted)
            return event

        with patch.object(TriBodyStore, "record_dispatch", racing_dispatch):
            self.request(adv, ok=False)
        shown = self.cli("show", "--id", adv)["consultation"]
        self.assertEqual(shown["status"], "authorized")
        self.assertIsNone(shown["request"])
        # Fresh material and authorization are required after invalidation.
        refreshed = self.material(adv, fields=("goal",), ids=[self.rejected])
        self.authorize(adv, refreshed["material_digest"],
                       material_version=refreshed["material_version"])
        req = self.request(adv)
        self.assertFalse(req["reused"])
        dispatches = [d for d in self.store.get_dispatches(limit=0)
                      if d.get("kind") == "consult" and d.get("target") == "advisor"]
        gates = self.store.get_gates(limit=None)
        self.assertEqual(len(dispatches), 1)
        self.assertEqual(len(gates), 1)
        self.assertEqual(dispatches[0]["event_id"], req["event_id"])
        self.assertEqual(gates[0]["event_id"], req["event_id"])
        reused = self.request(adv)
        self.assertTrue(reused["reused"])
        self.assertEqual(len([d for d in self.store.get_dispatches(limit=0)
                              if d.get("kind") == "consult"
                              and d.get("target") == "advisor"]), 1)
        self.assertEqual(len(self.store.get_gates(limit=None)), 1)

    def test_duplicate_request_rejects_tampered_prompt_and_metadata(self):
        adv = self.prepare_request()
        path = advisor._path(self.store)
        original = path.read_text(encoding="utf-8")
        ledger_before = self.ledger_bytes()
        cases = (
            ("prompt", lambda req: req.__setitem__("prompt", "changed")),
            ("event_id", lambda req: req.__setitem__("event_id", "EV-000000")),
            ("gate", lambda req: req.__setitem__("gate", "visual_or_tone")),
            ("material_digest", lambda req: req.__setitem__("material_digest", "0" * 64)),
            ("material_version", lambda req: req.__setitem__("material_version", 99)),
            ("at", lambda req: req.__setitem__("at", "changed")),
            ("sent", lambda req: req.__setitem__("sent", True)),
        )
        for name, mutate in cases:
            with self.subTest(field=name):
                data = json.loads(original)
                mutate(data["consultations"][adv]["request"])
                path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                tampered = path.read_bytes()
                self.request(adv, ok=False)
                self.assertEqual(tampered, path.read_bytes())
                self.assertEqual(ledger_before, self.ledger_bytes())
        path.write_text(original, encoding="utf-8")
        reused = self.request(adv)
        self.assertTrue(reused["reused"])
        self.assertEqual(ledger_before, self.ledger_bytes())

    def test_interrupted_commit_reuses_ledger_without_duplicates(self):
        adv = self.begin(question="interrupt check")["consultation"]["id"]
        mat = self.material(adv, fields=("goal",), ids=[self.adopted])
        self.authorize(adv, mat["material_digest"])
        with patch.object(advisor, "_atomic_write_json",
                          side_effect=OSError("simulated interruption")):
            self.request(adv, ok=False)
        shown = self.cli("show", "--id", adv)["consultation"]
        self.assertEqual(shown["status"], "authorized")
        self.assertIsNone(shown["request"])
        dispatches = [d for d in self.store.get_dispatches(limit=0)
                      if d.get("kind") == "consult" and d.get("target") == "advisor"]
        gates = self.store.get_gates(limit=None)
        self.assertEqual(len(dispatches), 1)
        self.assertEqual(len(gates), 1)
        req = self.request(adv)
        self.assertFalse(req["reused"])
        self.assertEqual(req["event_id"], dispatches[0]["event_id"])
        self.assertEqual(req["event_id"], gates[0]["event_id"])
        self.assertEqual(len([d for d in self.store.get_dispatches(limit=0)
                              if d.get("kind") == "consult"
                              and d.get("target") == "advisor"]), 1)
        self.assertEqual(len(self.store.get_gates(limit=None)), 1)
        self.assertTrue(self.request(adv)["reused"])

    def test_versions_strict_controlled_and_before_ledger(self):
        adv = self.begin(question="version check")["consultation"]["id"]
        mat = self.material(adv, fields=("goal",), ids=[self.adopted])
        path = advisor._path(self.store)
        original = path.read_text(encoding="utf-8")
        ledger_before = self.ledger_bytes()

        with self.assertRaises(SystemExit):
            self.cli("authorize", "--id", adv, "--client", "Gemini",
                     "--expected-version", "1", "--user-authorized",
                     "--material-digest", mat["material_digest"], ok=False)
        with self.assertRaises(ValueError):
            advisor.authorize(self.store, adv, "Gemini", 1, user_authorized=True,
                              material_digest=mat["material_digest"],
                              material_version=None)
        self.assertEqual(path.read_text(encoding="utf-8"), original)
        self.assertEqual(ledger_before, self.ledger_bytes())

        def invalid_row(row, kind):
            if kind == "missing":
                del row["material_version"]
            elif kind == "bool":
                row["material_version"] = True
            elif kind == "float":
                row["material_version"] = 1.0
            elif kind == "null":
                row["material_version"] = None
            elif kind == "zero":
                row["material_version"] = 0
            elif kind == "negative":
                row["material_version"] = -1
            elif kind == "huge":
                row["material_version"] = 10 ** 9
            elif kind == "history":
                row["materials"][-1]["version"] = 2
                row["history"][-1]["material_version"] = 2

        for kind in ("missing", "bool", "float", "null", "zero",
                     "negative", "huge", "history"):
            with self.subTest(row_version=kind):
                data = json.loads(original)
                invalid_row(data["consultations"][adv], kind)
                path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                tampered = path.read_bytes()
                result = self.request(adv, ok=False)
                self.assertNotEqual(result["error"], "advisor_data_unavailable")
                self.assertEqual(path.read_bytes(), tampered)
                self.assertEqual(ledger_before, self.ledger_bytes())

        path.write_text(original, encoding="utf-8")
        self.authorize(adv, mat["material_digest"])
        authorized = path.read_text(encoding="utf-8")
        for kind in ("missing", "bool", "float", "null", "zero",
                     "negative", "huge"):
            with self.subTest(auth_version=kind):
                data = json.loads(authorized)
                auth = data["consultations"][adv]["authorization"]
                if kind == "missing":
                    del auth["material_version"]
                else:
                    auth["material_version"] = {
                        "bool": True, "float": 1.0, "null": None,
                        "zero": 0, "negative": -1, "huge": 10 ** 9,
                    }[kind]
                path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                tampered = path.read_bytes()
                result = self.request(adv, ok=False)
                self.assertNotEqual(result["error"], "advisor_data_unavailable")
                self.assertEqual(path.read_bytes(), tampered)
                self.assertEqual(ledger_before, self.ledger_bytes())

        path.write_text(authorized, encoding="utf-8")
        self.request(adv)
        requested = path.read_text(encoding="utf-8")
        ledger_after = self.ledger_bytes()
        data = json.loads(requested)
        data["consultations"][adv]["request"]["material_version"] = True
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tampered = path.read_bytes()
        result = self.request(adv, ok=False)
        self.assertNotEqual(result["error"], "advisor_data_unavailable")
        self.assertEqual(path.read_bytes(), tampered)
        self.assertEqual(ledger_after, self.ledger_bytes())

    def test_rebuild_refilters_question_plan_and_missing_reason(self):
        unreasoned = memory.write(
            self.store, "user", scope="alpha", text="legacy rejected rule",
            state="rejected",
        )["event"]["id"]
        adv = self.begin(question="refilter check", mode="plan_review",
                         plan="safe plan")["consultation"]["id"]
        mat = self.material(adv, fields=("goal",), ids=[self.adopted, unreasoned])
        memories = mat["material"]["memories"]
        self.assertEqual(memories[1]["state"], "rejected")
        self.assertEqual(memories[1]["reason"], "")
        self.assertNotIn("PRIVATE_PREFERENCE_VALUE",
                         json.dumps(mat, ensure_ascii=False))
        self.authorize(adv, mat["material_digest"])
        path = advisor._path(self.store)
        original = path.read_text(encoding="utf-8")
        ledger_before = self.ledger_bytes()
        for field in ("question", "plan"):
            with self.subTest(field=field):
                data = json.loads(original)
                data["consultations"][adv][field] = "password: hunter2"
                path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                result = self.request(adv, ok=False)
                self.assertEqual(result["error"], "sensitive_content")
                self.assertEqual(ledger_before, self.ledger_bytes())
        path.write_text(original, encoding="utf-8")
        self.assertFalse(self.cli("show", "--id", adv)["consultation"]["request"])


if __name__ == "__main__":
    unittest.main()
