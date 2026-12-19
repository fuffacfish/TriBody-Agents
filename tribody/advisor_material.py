"""Whitelisted Advisor material selection and binding validation.

This module contains the substantive selection and binding checks so they can be
reviewed and tested independently from the CLI workflow. Sensitive-content
scanning is deliberately not implemented here: callers pass the existing
sanitizer from ``advisor._safe`` so the original filter remains authoritative.
"""
from __future__ import annotations

import hashlib
import json

from . import memory, projects

MAX_MATERIAL_VERSION = 1_000_000


def is_valid_version(value):
    """Material and authorization versions must be positive, bounded integers."""
    return type(value) is int and 0 < value <= MAX_MATERIAL_VERSION


def require_material_version(row):
    """Validate the current material version against the recorded history."""
    if not isinstance(row, dict):
        raise ValueError("stale_material_version")
    version = row.get("material_version")
    if not is_valid_version(version):
        raise ValueError("stale_material_version")
    digest_value = row.get("material_digest")
    materials = row.get("materials")
    if (not isinstance(materials, list) or not materials
            or not isinstance(digest_value, str)):
        raise ValueError("stale_material_version")
    previous = 0
    for entry in materials:
        if not isinstance(entry, dict):
            raise ValueError("stale_material_version")
        entry_version = entry.get("version")
        if not is_valid_version(entry_version) or entry_version <= previous:
            raise ValueError("stale_material_version")
        previous = entry_version
    latest = materials[-1]
    if latest["version"] != version or latest.get("digest") != digest_value:
        raise ValueError("stale_material_version")
    history = row.get("history")
    if not isinstance(history, list):
        raise ValueError("stale_material_version")
    events = [entry for entry in history
              if isinstance(entry, dict) and entry.get("action") == "material"]
    if not events:
        raise ValueError("stale_material_version")
    last_event = events[-1]
    if (not is_valid_version(last_event.get("material_version"))
            or last_event.get("material_version") != version
            or last_event.get("material_digest") != digest_value):
        raise ValueError("stale_material_version")
    return version


def next_material_version(row):
    """Return the next material version for a valid recorded consultation row."""
    if not isinstance(row, dict):
        raise ValueError("stale_material_version")
    current = row.get("material_version")
    if type(current) is int and current == 0:
        if (row.get("material") is not None
                or row.get("material_digest") is not None
                or row.get("materials") not in (None, [])):
            raise ValueError("stale_material_version")
        version = 0
    else:
        version = require_material_version(row)
    if version >= MAX_MATERIAL_VERSION:
        raise ValueError("stale_material_version")
    return version + 1


def digest(payload):
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def normalize_selection(profile_fields=(), memory_ids=()):
    fields = list(dict.fromkeys(profile_fields or ()))
    for field in fields:
        if field not in projects.FIELDS:
            raise ValueError("invalid_profile_field")
    mids = list(dict.fromkeys(memory_ids or ()))
    return fields, mids


def row_selection(row):
    """Recover the exact whitelist selection for a recorded material version."""
    selection = row.get("selection")
    material = row.get("material")
    if isinstance(selection, dict):
        fields = selection.get("profile_fields")
        mids = selection.get("memory_ids")
        if (not isinstance(fields, list) or not isinstance(mids, list)
                or any(not isinstance(item, str) for item in fields + mids)):
            raise ValueError("invalid_material_selection")
        fields, mids = normalize_selection(fields, mids)
    else:
        profile = material.get("profile") if isinstance(material, dict) else None
        memories = material.get("memories") if isinstance(material, dict) else None
        if not isinstance(profile, dict) or not isinstance(memories, list):
            raise ValueError("invalid_material_selection")
        fields = list(profile)
        mids = []
        for entry in memories:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                raise ValueError("invalid_material_selection")
            mids.append(entry["id"])
        fields, mids = normalize_selection(fields, mids)
    # The stored payload must describe the same selection that is recorded.
    if isinstance(material, dict):
        profile = material.get("profile")
        memories = material.get("memories")
        if (not isinstance(profile, dict) or not isinstance(memories, list)
                or list(profile) != fields
                or [entry.get("id") if isinstance(entry, dict) else None
                    for entry in memories] != mids):
            raise ValueError("invalid_material_selection")
    return fields, mids


def project_binding(store, task):
    records = projects.load(store)
    try:
        item = projects.task_record(records, task)
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ValueError("invalid_task_project") from None
    if item:
        if projects.status(item) != "linked":
            raise ValueError("project_disconnected")
        return records, item, item["scope"], item["project_id"], item.get("profile", {})
    try:
        scope = memory.project_id(task.get("project", ""))
        resolved = memory.require_scope(scope, store, records)
    except (OSError, RuntimeError, ValueError):
        raise ValueError("task_requires_project") from None
    if resolved != scope:
        raise ValueError("task_requires_project")
    return records, None, scope, None, {}


def build_payload(store, task, row, fields, mids, safe):
    """Build the current whitelist payload using the caller's sanitizer."""
    records, _, scope, pid, profile = project_binding(store, task)
    selected_profile = {}
    for field in fields:
        value = profile.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ValueError("profile_field_unavailable")
        selected_profile[field] = safe(value, 4096, field="profile_field")
    active = memory.read(store, records)
    selected_memories = []
    for mid in mids:
        entry = active.get(mid)
        if not isinstance(entry, dict):
            raise ValueError("inactive_or_unknown_memory")
        if entry.get("scope") not in (scope, memory.GLOBAL):
            raise ValueError("cross_project_memory")
        if (entry.get("scope") != memory.GLOBAL and pid
                and entry.get("project_id") not in (None, pid)):
            raise ValueError("cross_project_memory")
        selected_memories.append({
            "id": entry["id"],
            "scope": entry["scope"],
            "type": entry["type"],
            "text": safe(entry.get("text", ""), 600, field="memory"),
            "state": memory._state(entry),
            "priority": entry.get("priority", "normal"),
            "pinned": bool(entry.get("pinned")),
            "reason": safe(entry.get("reason", ""), 600, allow_empty=True, field="reason"),
        })
    payload = {
        "consultation_id": row["id"],
        "task_id": row["task_id"],
        "project_scope": scope,
        "project_id": pid,
        "mode": row["mode"],
        "question": safe(row.get("question"), 4096, field="question"),
        "profile": selected_profile,
        "memories": selected_memories,
    }
    if row["mode"] == "plan_review":
        payload["plan"] = safe(row.get("plan"), 12000, field="plan")
    return payload, scope, pid


def validate_current_material(store, task, row, safe):
    """Rebuild the selected material and verify the stored payload and digest."""
    require_material_version(row)
    fields, mids = row_selection(row)
    rebuilt, _, _ = build_payload(store, task, row, fields, mids, safe)
    stored = row.get("material")
    computed = digest(rebuilt)
    stored_digest = row.get("material_digest")
    if (not isinstance(stored, dict) or stored != rebuilt
            or not isinstance(stored_digest, str) or stored_digest != computed
            or digest(stored) != computed):
        raise ValueError("stale_material_binding")
    return rebuilt, computed, fields, mids


def validate_authorization(row, computed_digest):
    auth = row.get("authorization")
    if not isinstance(auth, dict) or auth.get("declared") is not True:
        raise ValueError("user_authorization_required")
    version = require_material_version(row)
    auth_version = auth.get("material_version")
    if (not is_valid_version(auth_version) or auth_version != version
            or auth.get("material_digest") != computed_digest
            or row.get("material_digest") != computed_digest):
        raise ValueError("stale_authorization")
    return auth
