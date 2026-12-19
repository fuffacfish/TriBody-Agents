"""Offline, local-only Advisor consultation workflow.

This module prepares consultation material, records explicit Hub-declared user
authorization, and registers requests in the existing advisor ledgers. It never
starts a model, calls a CLI, elevates privileges, or treats a ledger row as a
reply. Client/authorization declarations are not authentication. Only the
advisor.json file is replaced atomically under its lock; dispatch and gate
ledger appends are separate files and are not a cross-file transaction. A
commit re-validates material and authorization under the memory journal lock
and the task ledger lock (memory lock first) so material changes cannot race
the advisor.json write. Dispatch/gate appends are idempotent and reused on
retry: after an interruption between the ledger append and the advisor.json
write, the consultation remains unrequested in advisor.json and the next
request reuses the existing ledger rows instead of appending duplicates.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from pathlib import Path

from . import advisor_material, handover, memory, projects, startup
from .config import HUB_PROVIDERS, _atomic_write_json
from .quota_policy import writer
from .routing import reserve_advisor_gate
from .store import utc_now

MAJOR_CATEGORIES = {"architecture", "cost", "permission", "preference"}
CATEGORIES = ("none", "architecture", "cost", "permission", "preference", "other")
DECISIONS = {"adopt": "adopted", "adopted": "adopted", "reject": "rejected",
             "rejected": "rejected", "verify": "verify", "pending_verify": "verify"}
FINAL_DECISIONS = ("adopted", "rejected", "verify")
TEXT_GUARD = "严禁调用任何工具、不要读文件或执行命令，仅基于下方内联上下文直接用纯文本回复。"
SENSITIVE = re.compile(
    r"(?i)\x00|-----BEGIN .*PRIVATE KEY|sk-[\w-]{10,}|gh[pousr]_\w{12,}|"
    r"bearer\s+\S+|(?:password|api[_-]?key|secret|token|authorization)"
    r"[\"']?\s*[:=]\s*[\"']?[\w/-]+|(?<![a-z])[a-z]:[\\/]|"
    r"/(?:Users|home)/|TRIBODY_HOME|TriBody 背景资料"
)


def _path(store):
    return store.data_dir / "advisor.json"


def _load(store):
    path = _path(store)
    if not path.exists():
        return {"consultations": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        raise ValueError("advisor_data_unavailable") from None
    if not isinstance(data, dict) or not isinstance(data.get("consultations"), dict):
        raise ValueError("advisor_data_unavailable")
    return data


def _safe(value, limit, *, allow_empty=False, field="text"):
    if not isinstance(value, str):
        raise ValueError(f"invalid_{field}")
    text = value.strip()
    if not allow_empty and not text:
        raise ValueError(f"empty_{field}")
    if len(text.encode("utf-8")) > limit:
        raise ValueError(f"too_long_{field}")
    if SENSITIVE.search(text) or startup.redact(text) != text:
        raise ValueError("sensitive_content")
    return text


def _digest(payload):
    return advisor_material.digest(payload)


def _event(row, action, **fields):
    entry = {"at": fields.pop("at", utc_now()), "action": action}
    entry.update(fields)
    row.setdefault("history", []).append(entry)


def _mutate(store, action, *, guard=None):
    if os.getenv("TRIBODY_EXECUTOR_CHILD") == "1":
        raise ValueError("executor_advisor_disabled")
    path = _path(store)
    path.parent.mkdir(parents=True, exist_ok=True)
    with writer(path, blocking=True):
        data = _load(store)
        result = action(data)
        if guard is None:
            _atomic_write_json(path, data)
        else:
            # Re-check task control, version and action-specific bindings while
            # holding the memory journal lock and then the task ledger lock
            # (same order as projects.change), so memory/project/task changes
            # cannot commit between the check and the advisor.json write.
            from .store import _LOCK
            with memory.write_lock(memory.journal(store)):
                with _LOCK, writer(store.tasks_path, blocking=True):
                    guard(data, result)
                    _atomic_write_json(path, data)
        return result


def _task(store, task_id):
    rows = [row for row in store.get_tasks() if row.get("task_id") == task_id]
    if len(rows) != 1:
        raise ValueError("unknown_or_duplicate_task")
    return rows[0]


def _check_task(store, task_id, client, expected_version):
    if client not in HUB_PROVIDERS:
        raise ValueError("invalid_client")
    task = _task(store, task_id)
    handover.require_control(task, client, expected_version)
    if task.get("status") == "done":
        raise ValueError("task_done")
    return task


def _project_binding(store, task):
    return advisor_material.project_binding(store, task)


def _find(data, adv_id):
    row = data.get("consultations", {}).get(adv_id)
    if not isinstance(row, dict):
        raise ValueError("unknown_consultation")
    return row


def _bind(store, row, client, expected_version, task_id=None):
    if task_id is not None and task_id != row.get("task_id"):
        raise ValueError("task_mismatch")
    task = _check_task(store, row["task_id"], client, expected_version)
    if task.get("version", 0) != row.get("task_version"):
        raise ValueError("stale_consultation_binding")
    if handover.controller(task) != row.get("controller"):
        raise ValueError("controller_changed")
    records, item, scope, pid, profile = _project_binding(store, task)
    if scope != row.get("project_scope") or pid != row.get("project_id"):
        raise ValueError("project_binding_changed")
    return task, records, item, scope, pid, profile


def _guard_row(store, adv_id, client, expected_version):
    def guard(data, _result):
        _bind(store, _find(data, adv_id), client, expected_version)
    return guard


def _require_ledger(store, row):
    event_id = row.get("event_id")
    if not event_id:
        raise ValueError("consultation_not_registered")
    gates = [g for g in store.get_gates(limit=None) if g.get("event_id") == event_id]
    dispatches = [d for d in store.get_dispatches(limit=0)
                  if d.get("event_id") == event_id and d.get("kind") == "consult"
                  and d.get("target") == "advisor"]
    if len(gates) != 1 or not dispatches or gates[0].get("gate") != row.get("gate"):
        raise ValueError("consultation_not_registered")
    return gates[0]


REQUEST_KEYS = {"prompt", "event_id", "gate", "material_version",
                "material_digest", "at", "sent", "auto_called", "authenticated"}


def _check_cached_request(row, verified, computed):
    """Reject a cached request whose prompt or metadata no longer matches."""
    cached = row.get("request")
    if not isinstance(cached, dict) or set(cached) != REQUEST_KEYS:
        raise ValueError("stale_request_metadata")
    if not isinstance(cached.get("prompt"), str) or cached["prompt"] != _prompt(verified):
        raise ValueError("stale_request_prompt")
    event_id = row.get("event_id")
    gate = row.get("gate")
    row_version = advisor_material.require_material_version(row)
    if (not isinstance(event_id, str) or not event_id
            or cached.get("event_id") != event_id
            or cached.get("gate") != gate
            or not advisor_material.is_valid_version(cached.get("material_version"))
            or cached.get("material_version") != row_version
            or cached.get("material_digest") != computed
            or cached.get("sent") is not False
            or cached.get("auto_called") is not False
            or cached.get("authenticated") is not False
            or not isinstance(cached.get("at"), str) or not cached.get("at")):
        raise ValueError("stale_request_metadata")
    history = row.get("history")
    if not isinstance(history, list):
        raise ValueError("stale_request_history")
    matches = [entry for entry in history
               if isinstance(entry, dict) and entry.get("action") == "request"
               and entry.get("event_id") == event_id
               and entry.get("gate") == gate
               and advisor_material.is_valid_version(entry.get("material_version"))
               and entry.get("material_version") == row_version
               and entry.get("material_digest") == computed
               and entry.get("sent") is False]
    if not any(entry.get("at") == cached.get("at") for entry in matches):
        raise ValueError("stale_request_history")
    return cached


def _prompt(material):
    body = json.dumps(material, ensure_ascii=False, indent=2)
    return TEXT_GUARD + "\n\n" + body + "\n\n" + TEXT_GUARD


def begin(store, task_id, client, expected_version, *, question, judgment, basis,
          uncertainties, mode="independent", plan=""):
    question = _safe(question, 4096, field="question")
    judgment = _safe(judgment, 4096, field="judgment")
    basis = _safe(basis, 4096, field="basis")
    if mode not in ("independent", "plan_review"):
        raise ValueError("invalid_mode")
    if not isinstance(uncertainties, (list, tuple)) or not uncertainties:
        raise ValueError("uncertainties_required")
    uncertainties = [_safe(item, 1024, field="uncertainty") for item in uncertainties]
    plan = _safe(plan or "", 12000, allow_empty=(mode == "independent"), field="plan")
    if mode == "independent" and plan:
        raise ValueError("plan_not_allowed_for_independent")
    if mode == "plan_review" and not plan:
        raise ValueError("plan_required")

    def action(data):
        task = _check_task(store, task_id, client, expected_version)
        _, _, scope, pid, _ = _project_binding(store, task)
        for row in data["consultations"].values():
            if (row.get("task_id") == task_id and row.get("status") != "closed"
                    and row.get("question") == question):
                raise ValueError("duplicate_consultation")
        adv_id = "ADV-" + uuid.uuid4().hex[:8].upper()
        while adv_id in data["consultations"]:
            adv_id = "ADV-" + uuid.uuid4().hex[:8].upper()
        now = utc_now()
        row = {
            "id": adv_id,
            "task_id": task_id,
            "task_version": task.get("version", 0),
            "controller": client,
            "hub_provider": task.get("hub_provider", "Gemini"),
            "project_scope": scope,
            "project_id": pid,
            "mode": mode,
            "question": question,
            "judgment": judgment,
            "basis": basis,
            "uncertainties": uncertainties,
            "plan": plan,
            "status": "recorded",
            "created_at": now,
            "updated_at": now,
            "material_version": 0,
            "material_digest": None,
            "material": None,
            "selection": None,
            "materials": [],
            "authorization": None,
            "request": None,
            "event_id": None,
            "gate": None,
            "gate_reason": "",
            "items": [],
            "reply_imports": [],
            "result": None,
            "history": [],
        }
        _event(row, "begin", mode=mode, task_version=row["task_version"],
               project_scope=scope, project_id=pid)
        data["consultations"][adv_id] = row
        return {"ok": True, "consultation": row}

    def guard(data, result):
        _bind(store, _find(data, result["consultation"]["id"]), client, expected_version)

    return _mutate(store, action, guard=guard)


def material(store, adv_id, client, expected_version, *, profile_fields=(), memory_ids=()):
    if os.getenv("TRIBODY_EXECUTOR_CHILD") == "1":
        raise ValueError("executor_advisor_disabled")
    fields, mids = advisor_material.normalize_selection(profile_fields, memory_ids)

    def action(data):
        row = _find(data, adv_id)
        task, _, _, scope, pid, _ = _bind(store, row, client, expected_version)
        if row.get("status") in ("requested", "imported", "closed"):
            raise ValueError("consultation_already_requested")
        payload, _, _ = advisor_material.build_payload(
            store, task, row, fields, mids, _safe)
        selected_memories = payload["memories"]
        digest = _digest(payload)
        version = advisor_material.next_material_version(row)
        invalidated = bool(row.get("authorization"))
        row.update(material_version=version, material_digest=digest, material=payload,
                   selection={"profile_fields": fields,
                              "memory_ids": [item["id"] for item in selected_memories]},
                   authorization=None, status="prepared")
        row.setdefault("materials", []).append({
            "version": version, "digest": digest, "at": utc_now(), "material": payload,
        })
        _event(row, "material", material_version=version, material_digest=digest,
               profile_fields=fields, memory_ids=[m["id"] for m in selected_memories],
               authorization_invalidated=invalidated)
        row["updated_at"] = utc_now()
        return {
            "ok": True,
            "consultation_id": row["id"],
            "material_version": version,
            "material_digest": digest,
            "material": payload,
            "hidden_fields": ["judgment", "basis", "uncertainties"],
            "preview_only": True,
            "sent": False,
        }

    return _mutate(store, action,
                   guard=_guard_row(store, adv_id, client, expected_version))


def authorize(store, adv_id, client, expected_version, *, user_authorized,
              material_digest, material_version=None, note=""):
    if user_authorized is not True:
        raise ValueError("explicit_user_authorization_required")
    if not isinstance(material_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", material_digest):
        raise ValueError("material_digest_required")
    if not advisor_material.is_valid_version(material_version):
        raise ValueError("stale_material_version")
    note = _safe(note or "", 1000, allow_empty=True, field="note")

    def action(data):
        row = _find(data, adv_id)
        task, _, _, _, _, _ = _bind(store, row, client, expected_version)
        if row.get("status") in ("requested", "imported", "closed"):
            raise ValueError("consultation_already_requested")
        if not row.get("material"):
            raise ValueError("material_required")
        _, computed, _, _ = advisor_material.validate_current_material(
            store, task, row, _safe)
        current_version = advisor_material.require_material_version(row)
        if material_version != current_version:
            raise ValueError("stale_material_version")
        if material_digest != row.get("material_digest"):
            raise ValueError("stale_material_digest")
        current = row.get("authorization")
        if current is not None:
            if (not isinstance(current, dict)
                    or not advisor_material.is_valid_version(
                        current.get("material_version"))
                    or current.get("material_version") != current_version
                    or current.get("material_digest") != computed):
                raise ValueError("stale_authorization")
            if current.get("declared") is True:
                raise ValueError("duplicate_authorization")
            raise ValueError("stale_authorization")
        row["authorization"] = {
            "declared": True,
            "authenticated": False,
            "declared_by": client,
            "at": utc_now(),
            "material_version": current_version,
            "material_digest": computed,
            "user_note": note,
        }
        row["status"] = "authorized"
        _event(row, "authorize", material_version=current_version,
               material_digest=row["material_digest"], declared_by=client,
               authenticated=False)
        row["updated_at"] = utc_now()
        return {"ok": True, "consultation_id": row["id"],
                "authorization": row["authorization"], "authenticated": False,
                "note": "CLI declaration is not authentication."}

    def guard(data, _result):
        row = _find(data, adv_id)
        task, _, _, _, _, _ = _bind(store, row, client, expected_version)
        _, computed, _, _ = advisor_material.validate_current_material(
            store, task, row, _safe)
        advisor_material.validate_authorization(row, computed)

    return _mutate(store, action,
                   guard=guard)


def request(store, adv_id, client, expected_version, *, gate, reason=""):
    gate = (gate or "").strip()
    if not gate:
        raise ValueError("gate_required")
    reason = _safe(reason or "", 1000, allow_empty=True, field="reason")

    def action(data):
        row = _find(data, adv_id)
        task, _, _, _, _, _ = _bind(store, row, client, expected_version)
        if row.get("status") == "closed":
            raise ValueError("consultation_closed")
        if not row.get("material"):
            raise ValueError("material_required")
        verified, computed, _, _ = advisor_material.validate_current_material(
            store, task, row, _safe)
        advisor_material.validate_authorization(row, computed)
        if row.get("status") in ("requested", "imported"):
            _require_ledger(store, row)
            if row.get("gate") != gate:
                raise ValueError("duplicate_consultation_request")
            cached = _check_cached_request(row, verified, computed)
            return {
                "ok": True,
                "consultation_id": row["id"],
                "request": cached,
                "material_version": row["material_version"],
                "material_digest": row["material_digest"],
                "event_id": row["event_id"],
                "gate": row["gate"],
                "reused": True,
                "sent": False,
                "auto_called": False,
            }
        config = store.get_config()
        allowed = config.get("advisor_gates", {}).get(
            "allowed_gates", ["visual_or_tone", "major_plan_fork", "rework_arbitration"])
        if gate not in allowed:
            raise ValueError("invalid_gate")
        gate_reason = reason or row["question"]
        prompt = _prompt(verified)
        marker = f"[{row['id']}]"
        existing = next((d for d in store.get_dispatches(limit=0)
                         if d.get("kind") == "consult" and d.get("target") == "advisor"
                         and d.get("task_id") == row["task_id"]
                         and str(d.get("summary", "")).startswith(marker)), None)
        if existing:
            event = existing
        else:
            _bind(store, row, client, expected_version)
            event = store.record_dispatch(
                source="hub", target="advisor",
                summary=f"{marker} 咨询 {gate}: {row['question'][:80]}",
                kind="consult", status="active", task_id=row["task_id"],
                client=client, expected_version=expected_version,
            )
        # record_dispatch may race a memory/project change; re-check before
        # adding the gate row so an invalidated material cannot reserve a gate.
        verified, computed, _, _ = advisor_material.validate_current_material(
            store, task, row, _safe)
        advisor_material.validate_authorization(row, computed)
        prompt = _prompt(verified)
        event_id = event["event_id"]
        gate_row = next((g for g in store.get_gates(limit=None)
                         if g.get("event_id") == event_id), None)
        if gate_row is not None:
            if gate_row.get("gate") != gate:
                raise ValueError("duplicate_consultation_request")
            if isinstance(gate_row.get("reason"), str):
                gate_reason = gate_row["reason"]
        else:
            _bind(store, row, client, expected_version)
            reserved = reserve_advisor_gate(store, event_id=event_id, gate=gate,
                                            reason=gate_reason)
            if not reserved.get("allowed"):
                raise ValueError(reserved.get("code", "gate_rejected"))
            gate_row = reserved["record"]
        now = utc_now()
        row.update(
            status="requested",
            event_id=event_id,
            gate=gate,
            gate_reason=gate_reason,
            request={
                "prompt": prompt,
                "event_id": event_id,
                "gate": gate,
                "material_version": row["material_version"],
                "material_digest": computed,
                "at": now,
                "sent": False,
                "auto_called": False,
                "authenticated": False,
            },
        )
        _event(row, "request", at=now, event_id=event_id, gate=gate,
               material_version=row["material_version"],
               material_digest=row["material_digest"], sent=False)
        row["updated_at"] = utc_now()
        return {
            "ok": True,
            "consultation_id": row["id"],
            "request": row["request"],
            "material_version": row["material_version"],
            "material_digest": row["material_digest"],
            "event_id": event_id,
            "gate": gate,
            "gate_ledger": gate_row,
            "reused": False,
            "sent": False,
            "auto_called": False,
            }

    def guard(data, _result):
        row = _find(data, adv_id)
        task, _, _, _, _, _ = _bind(store, row, client, expected_version)
        if row.get("status") not in ("requested", "imported"):
            raise ValueError("request_not_committed")
        if row.get("gate") != gate:
            raise ValueError("duplicate_consultation_request")
        verified, computed, _, _ = advisor_material.validate_current_material(
            store, task, row, _safe)
        advisor_material.validate_authorization(row, computed)
        _require_ledger(store, row)
        _check_cached_request(row, verified, computed)

    return _mutate(store, action,
                   guard=guard)


def _reply_items(path):
    try:
        path = Path(path)
        if not path.is_file() or path.stat().st_size > 512 * 1024:
            raise ValueError
        raw = path.read_bytes()
    except (OSError, ValueError):
        raise ValueError("unreadable_reply_file") from None
    digest = hashlib.sha256(raw).hexdigest()
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeError, ValueError):
        raise ValueError("unreadable_reply_file") from None
    if isinstance(payload, dict):
        if set(payload) != {"items"}:
            raise ValueError("invalid_reply_file")
        raw_items = payload.get("items")
    else:
        raw_items = payload
    if not isinstance(raw_items, list) or not 0 < len(raw_items) <= 50:
        raise ValueError("invalid_reply_items")
    items, seen = [], set()
    for raw_item in raw_items:
        if not isinstance(raw_item, dict):
            raise ValueError("invalid_reply_item")
        if set(raw_item) - {"id", "opinion", "suggestion", "evidence"}:
            raise ValueError("invalid_reply_item")
        item_id = raw_item.get("id")
        if (not isinstance(item_id, str) or not re.fullmatch(r"[\w.-]{1,40}", item_id)
                or item_id in seen):
            raise ValueError("invalid_or_duplicate_item_id")
        seen.add(item_id)
        opinion = _safe(raw_item.get("opinion", ""), 4000, allow_empty=True, field="opinion")
        suggestion = _safe(raw_item.get("suggestion", ""), 4000, allow_empty=True,
                           field="suggestion")
        if not opinion and not suggestion:
            raise ValueError("empty_opinion_or_suggestion")
        evidence = _safe(raw_item.get("evidence", ""), 8000, allow_empty=True,
                         field="evidence")
        if "evidence" in raw_item and not isinstance(raw_item["evidence"], str):
            raise ValueError("invalid_evidence")
        items.append({
            "id": item_id,
            "opinion": opinion,
            "suggestion": suggestion,
            "evidence": evidence,
            "decision": None,
            "reason": "",
            "disagreement": "",
            "category": "none",
            "user_ruling": None,
            "decided_at": None,
            "ruled_at": None,
            "status": "pending",
        })
    return digest, items


def import_reply(store, adv_id, client, expected_version, *, file):
    digest, items = _reply_items(file)

    def action(data):
        row = _find(data, adv_id)
        _bind(store, row, client, expected_version)
        if row.get("status") not in ("requested", "imported"):
            if row.get("status") == "closed":
                raise ValueError("consultation_closed")
            raise ValueError("consultation_not_requested")
        _require_ledger(store, row)
        if any(entry.get("sha256") == digest for entry in row.get("reply_imports", [])):
            raise ValueError("duplicate_reply_import")
        existing = {item["id"] for item in row.get("items", [])}
        if any(item["id"] in existing for item in items):
            raise ValueError("duplicate_item_id")
        row.setdefault("items", []).extend(items)
        row.setdefault("reply_imports", []).append({
            "at": utc_now(), "sha256": digest, "item_ids": [item["id"] for item in items],
        })
        row["status"] = "imported"
        _event(row, "import", reply_sha256=digest, item_ids=[item["id"] for item in items])
        row["updated_at"] = utc_now()
        return {"ok": True, "consultation_id": row["id"], "imported": len(items),
                "item_ids": [item["id"] for item in items],
                "reply_sha256": digest, "items": row["items"]}

    return _mutate(store, action,
                   guard=_guard_row(store, adv_id, client, expected_version))


def decide(store, adv_id, client, expected_version, *, item_id, decision, reason,
           disagreement="", category="none"):
    mapped = DECISIONS.get(decision)
    if mapped not in FINAL_DECISIONS:
        raise ValueError("invalid_decision")
    reason = _safe(reason, 2000, field="reason")
    disagreement = _safe(disagreement or "", 2000, allow_empty=True, field="disagreement")
    if category not in CATEGORIES:
        raise ValueError("invalid_category")
    if disagreement and category == "none":
        category = "other"
    if category != "none" and not disagreement:
        raise ValueError("disagreement_required_for_category")

    def action(data):
        row = _find(data, adv_id)
        _bind(store, row, client, expected_version)
        if row.get("status") == "closed":
            raise ValueError("consultation_closed")
        if not row.get("items"):
            raise ValueError("consultation_not_requested")
        _require_ledger(store, row)
        item = next((entry for entry in row["items"] if entry.get("id") == item_id), None)
        if not item:
            raise ValueError("unknown_item")
        if (item.get("decision") == mapped and item.get("reason") == reason
                and item.get("disagreement", "") == disagreement
                and item.get("category", "none") == category):
            raise ValueError("duplicate_decision")
        previous = {key: item.get(key) for key in
                    ("decision", "reason", "disagreement", "category", "user_ruling")}
        # A user ruling is bound to the exact decision, reason, disagreement and
        # category that were present when it was recorded. Any revision must
        # clear it so a new user ruling is required instead of reusing the old.
        invalidated_ruling = item.get("user_ruling") is not None and (
            previous["decision"] != mapped or previous["reason"] != reason
            or previous["disagreement"] != disagreement
            or previous["category"] != category)
        if invalidated_ruling:
            item["user_ruling"] = None
            item["ruled_at"] = None
        item.update(decision=mapped, reason=reason, disagreement=disagreement,
                    category=category, decided_at=utc_now(), status="decided")
        _event(row, "decide", item_id=item_id, decision=mapped, reason=reason,
               disagreement=disagreement, category=category, previous=previous,
               ruling_invalidated=invalidated_ruling)
        row["updated_at"] = utc_now()
        return {"ok": True, "consultation_id": row["id"], "item": item,
                "ruling_invalidated": invalidated_ruling}

    return _mutate(store, action,
                   guard=_guard_row(store, adv_id, client, expected_version))


def ruling(store, adv_id, client, expected_version, *, item_id, text, user_confirmed):
    if user_confirmed is not True:
        raise ValueError("explicit_user_ruling_required")
    text = _safe(text, 2000, field="ruling")

    def action(data):
        row = _find(data, adv_id)
        _bind(store, row, client, expected_version)
        if row.get("status") == "closed":
            raise ValueError("consultation_closed")
        if not row.get("items"):
            raise ValueError("consultation_not_requested")
        _require_ledger(store, row)
        item = next((entry for entry in row["items"] if entry.get("id") == item_id), None)
        if not item:
            raise ValueError("unknown_item")
        if not item.get("disagreement"):
            raise ValueError("no_disagreement")
        current = item.get("user_ruling")
        if isinstance(current, dict) and current.get("text") == text:
            raise ValueError("duplicate_ruling")
        item["user_ruling"] = {
            "text": text,
            "at": utc_now(),
            "confirmed_by": client,
            "authenticated": False,
            "decision": item.get("decision"),
            "category": item.get("category", "none"),
        }
        item["ruled_at"] = utc_now()
        _event(row, "ruling", item_id=item_id, ruling=text,
               category=item.get("category", "none"), confirmed_by=client,
               authenticated=False)
        row["updated_at"] = utc_now()
        return {"ok": True, "consultation_id": row["id"], "item": item,
                "authenticated": False}

    return _mutate(store, action,
                   guard=_guard_row(store, adv_id, client, expected_version))


def finalize(store, adv_id, client, expected_version):
    def action(data):
        row = _find(data, adv_id)
        _bind(store, row, client, expected_version)
        if row.get("status") == "closed":
            raise ValueError("duplicate_finalize")
        if row.get("status") not in ("requested", "imported"):
            raise ValueError("consultation_not_requested")
        _require_ledger(store, row)
        if not row.get("items"):
            raise ValueError("no_reply_items")
        for item in row["items"]:
            if item.get("decision") not in FINAL_DECISIONS:
                raise ValueError(f"undecided_item:{item['id']}")
            if not str(item.get("reason", "")).strip():
                raise ValueError(f"missing_reason:{item['id']}")
            if item.get("category") in MAJOR_CATEGORIES and not item.get("user_ruling"):
                raise ValueError(f"user_ruling_required:{item['id']}")
        counts = {state: sum(1 for item in row["items"] if item["decision"] == state)
                  for state in FINAL_DECISIONS}
        disagreements = [{
            "item_id": item["id"], "text": item.get("disagreement", ""),
            "category": item.get("category", "none"),
            "user_ruling": (item.get("user_ruling") or {}).get("text"),
            "requires_ruling": item.get("category") in MAJOR_CATEGORIES,
        } for item in row["items"] if item.get("disagreement")]
        result = {
            "consultation_id": row["id"],
            "task_id": row["task_id"],
            "task_version_bound": row["task_version"],
            "event_id": row["event_id"],
            "gate": row["gate"],
            "counts": counts,
            "items": [{
                "id": item["id"], "decision": item["decision"], "reason": item["reason"],
                "disagreement": item.get("disagreement", ""),
                "category": item.get("category", "none"),
                "user_ruling": (item.get("user_ruling") or {}).get("text"),
            } for item in row["items"]],
            "disagreements": disagreements,
            "acceptance_affected": False,
            "task_modified": False,
            "auto_called": False,
        }
        row["status"] = "closed"
        row["closed_at"] = utc_now()
        row["result"] = result
        _event(row, "finalize", counts=counts,
               item_ids=[item["id"] for item in row["items"]])
        row["updated_at"] = utc_now()
        return {"ok": True, **result}

    return _mutate(store, action,
                   guard=_guard_row(store, adv_id, client, expected_version))


def show(store, adv_id):
    if os.getenv("TRIBODY_EXECUTOR_CHILD") == "1":
        raise ValueError("executor_advisor_disabled")
    data = _load(store)
    row = _find(data, adv_id)
    return {"ok": True, "consultation": row}


def listing(store, task_id=None):
    if os.getenv("TRIBODY_EXECUTOR_CHILD") == "1":
        raise ValueError("executor_advisor_disabled")
    data = _load(store)
    rows = list(data["consultations"].values())
    if task_id is not None:
        rows = [row for row in rows if row.get("task_id") == task_id]
    rows.sort(key=lambda row: row.get("created_at", ""), reverse=True)
    summaries = [{
        "id": row.get("id"),
        "task_id": row.get("task_id"),
        "project_scope": row.get("project_scope"),
        "project_id": row.get("project_id"),
        "mode": row.get("mode"),
        "status": row.get("status"),
        "question": row.get("question"),
        "material_version": row.get("material_version"),
        "material_digest": row.get("material_digest"),
        "event_id": row.get("event_id"),
        "gate": row.get("gate"),
        "item_count": len(row.get("items", [])),
        "created_at": row.get("created_at"),
    } for row in rows]
    return {"ok": True, "consultations": summaries}


def execute(store, args):
    if os.getenv("TRIBODY_EXECUTOR_CHILD") == "1":
        raise ValueError("executor_advisor_disabled")
    if args.action == "begin":
        return begin(store, args.task_id, args.client, args.expected_version,
                     question=args.question, judgment=args.judgment, basis=args.basis,
                     uncertainties=args.uncertainty, mode=args.mode, plan=args.plan)
    if args.action == "material":
        return material(store, args.id, args.client, args.expected_version,
                        profile_fields=args.profile_field, memory_ids=args.memory_id)
    if args.action == "authorize":
        return authorize(store, args.id, args.client, args.expected_version,
                         user_authorized=args.user_authorized,
                         material_digest=args.material_digest,
                         material_version=args.material_version, note=args.note)
    if args.action == "request":
        return request(store, args.id, args.client, args.expected_version,
                       gate=args.gate, reason=args.reason)
    if args.action == "import":
        return import_reply(store, args.id, args.client, args.expected_version,
                            file=args.file)
    if args.action == "decide":
        return decide(store, args.id, args.client, args.expected_version,
                      item_id=args.item, decision=args.decision, reason=args.reason,
                      disagreement=args.disagreement, category=args.category)
    if args.action == "rule":
        return ruling(store, args.id, args.client, args.expected_version,
                      item_id=args.item, text=args.ruling,
                      user_confirmed=args.user_confirmed)
    if args.action == "finalize":
        return finalize(store, args.id, args.client, args.expected_version)
    if args.action == "show":
        return show(store, args.id)
    if args.action == "list":
        return listing(store, args.task_id)
    raise ValueError("unknown_advisor_action")


def register(sub):
    parser = sub.add_parser("advisor", help="Offline local-only Advisor consultation workflow")
    parser.add_argument("--json", action="store_true")
    actions = parser.add_subparsers(dest="action", required=True)

    def base(action, *, existing=False, with_binding=False):
        p = actions.add_parser(action)
        p.add_argument("--json", dest="as_json", action="store_true")
        if existing:
            p.add_argument("--id", required=True)
        if with_binding:
            p.add_argument("--client", choices=HUB_PROVIDERS, required=True)
            p.add_argument("--expected-version", type=int, required=True)
        return p

    p = base("begin", with_binding=True)
    p.add_argument("--task-id", required=True)
    p.add_argument("--question", required=True)
    p.add_argument("--judgment", required=True)
    p.add_argument("--basis", required=True)
    p.add_argument("--uncertainty", action="append", default=[])
    p.add_argument("--mode", choices=("independent", "plan_review"), default="independent")
    p.add_argument("--plan", default="")

    p = base("material", existing=True, with_binding=True)
    p.add_argument("--profile-field", action="append", choices=projects.FIELDS, default=[])
    p.add_argument("--memory-id", action="append", default=[])

    p = base("authorize", existing=True, with_binding=True)
    p.add_argument("--user-authorized", action="store_true")
    p.add_argument("--material-version", type=int, required=True)
    p.add_argument("--material-digest", required=True)
    p.add_argument("--note", default="")

    p = base("request", existing=True, with_binding=True)
    p.add_argument("--gate", required=True)
    p.add_argument("--reason", default="")

    p = base("import", existing=True, with_binding=True)
    p.add_argument("--file", type=Path, required=True)

    p = base("decide", existing=True, with_binding=True)
    p.add_argument("--item", required=True)
    p.add_argument("--decision", choices=("adopt", "reject", "verify"), required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--disagreement", default="")
    p.add_argument("--category", choices=CATEGORIES, default="none")

    p = base("rule", existing=True, with_binding=True)
    p.add_argument("--item", required=True)
    p.add_argument("--ruling", required=True)
    p.add_argument("--user-confirmed", action="store_true", required=True)

    base("finalize", existing=True, with_binding=True)
    base("show", existing=True)
    p = base("list")
    p.add_argument("--task-id")


def command(store, args):
    try:
        out = execute(store, args)
    except (OSError, KeyError, TypeError, AttributeError, RuntimeError):
        out = {"ok": False, "error": "advisor_data_unavailable"}
    except ValueError as exc:
        out = {"ok": False, "error": str(exc)}
    print(json.dumps(startup.redact(out), ensure_ascii=False, indent=2))
    return 0 if out.get("ok") else 1
