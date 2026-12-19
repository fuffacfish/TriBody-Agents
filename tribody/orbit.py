"""Bounded public telemetry projection for the 3D Orbital Visualizer."""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

from .config import ROLE_IDS
from .codex_quota import SOURCE as CODEX_QUOTA_SOURCE
from .scheduler import EFFORTS

_DISPLAY_EFFORTS = (*EFFORTS, "xhigh", "max")


def _is_fresh(stamp: str | None, now: dt.datetime, window_sec: int = 300) -> bool:
    ts = _time(stamp)
    return ts is not None and 0 <= (now - ts).total_seconds() < window_sec


_RUN_ID = re.compile(r"\[(RUN-[A-Za-z0-9]+)\]")
_TERMINAL_RECEIPTS = {"done_unverified", "verified", "failed", "timeout", "done", "verification_failed"}
_TERMINAL_TASKS = {"done", "review", "blocked", "failed", "timeout"}


def _run_id(event: dict[str, Any]) -> str | None:
    match = _RUN_ID.search(str(event.get("summary") or ""))
    return match.group(1) if match else None


def _time(stamp: Any) -> dt.datetime | None:
    try:
        value = dt.datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
        return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)
    except (TypeError, ValueError):
        return None


def project_orbit(snapshot: dict[str, Any], *, conversations: int | None = None,
                  history: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Project cockpit state into 3D orbit nodes, session satellites, directed arcs, and logs."""
    now = dt.datetime.now(dt.timezone.utc)
    config = snapshot.get("config", {})
    roles_cfg = config.get("roles", {})
    quotas = snapshot.get("quotas", {})
    tasks = snapshot.get("tasks", [])
    archived = {t["task_id"] for t in tasks if t.get("status") == "archived"}
    sessions = [s for s in snapshot.get("sessions", []) if s.get("task_id") not in archived]
    dispatches = [d for d in snapshot.get("dispatches", []) if d.get("task_id") not in archived]
    is_demo = bool(snapshot.get("is_demo", False))
    preview = snapshot.get("routing", {}).get("executor_preview", {})
    run_models = {}
    for run in snapshot.get("scheduler_recent", []):
        if run.get("run_id") and run.get("model"):
            run_models.setdefault(run["run_id"], run["model"])

    auto = snapshot.get("antigravity", {})
    nodes: list[dict[str, Any]] = []
    for role_id in ROLE_IDS:
        rc = roles_cfg.get(role_id, {})
        q = quotas.get(role_id, {})
        remaining = q.get("remaining_pct")
        known = isinstance(remaining, (int, float)) and not isinstance(remaining, bool)
        codex_quota = (role_id in ("hub", "executor")) and not is_demo and q.get("source") == CODEX_QUOTA_SOURCE

        # A task card can stay open for days. When tracking a provider directly,
        # only its confirmed running sessions drive that planet's activity.
        tracked = role_id in auto.get("roles", {})
        sats: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        executor_ids = set()
        linked = set()
        live_model = scheduler_model = ""
        desktop = role_id == "hub" and not is_demo and rc.get("provider") == "Codex"
        for s in ([] if desktop else sessions):
            if s.get("role") != role_id or s.get("status") != "running":
                continue
            if role_id == "executor" and rc.get("provider") in ("Gemini", "DeepSeek") and str(s.get("session_id","")).startswith("COL-EXE-"):
                continue
            sid = str(s.get("session_id") or "")
            scheduler_model = scheduler_model or run_models.get(sid, "")
            if role_id == "executor" and sid and s.get("source") != "antigravity":
                executor_ids.add(sid)
                if s.get("task_id"):
                    linked.add(s["task_id"])
            if tracked and s.get("source") != "antigravity":
                continue
            live_model = live_model or s.get("model")
            if sid and sid not in seen_ids:
                seen_ids.add(sid)
                sats.append({
                    "id": sid,
                    "label": str(s.get("label") or sid),
                    "task_id": s.get("task_id"),
                })
        active_sessions = len(sats)
        if desktop:
            sats = [{"id": f"Hub-{i+1}", "label": "Codex Desktop", "task_id": None}
                    for i in range(min(conversations or 0, 8))]
        for t in ([] if tracked or desktop or role_id == "executor" else tasks):
            if t.get("owner") == role_id and t.get("status") == "in_progress":
                tid = str(t.get("task_id") or "")
                if tid and not any(s.get("task_id") == tid for s in sats):
                    sats.append({
                        "id": tid,
                        "label": str(t.get("title") or tid),
                        "task_id": tid,
                    })

        if not known:
            pressure = "unknown"
        elif codex_quota:
            pressure = "critical" if remaining < 20 else "warning" if remaining <= 50 else "normal"
        elif remaining <= 15:
            pressure = "critical"
        elif remaining <= 30:
            pressure = "warning"
        else:
            pressure = "normal"

        synced_at = q.get("synced_at")
        reliability = "demo" if is_demo else ("live" if _is_fresh(synced_at, now, 3600) else ("stale" if synced_at else "unconfigured"))

        telemetry = {}
        if tracked:
            state = "idle" if auto.get("activity_status") == "ok" and not auto.get("unattributed") else "unknown"
            telemetry = {"activity": "running" if sats else state, "pool": q.get("pool")}
        if desktop:
            telemetry["active_conversation_count"] = conversations
        if role_id == "executor":
            telemetry["active_session_count"] = active_sessions
            telemetry["executing_task_count"] = len({
                t["task_id"] for t in tasks if t.get("status") == "in_progress"
                and t.get("task_id") in linked
            })
            efforts = {}
            rows = reversed(history) if history is not None else snapshot.get("scheduler_recent", [])
            for row in rows:
                if len(efforts) == len(executor_ids):
                    break
                if row.get("run_id") in executor_ids and row.get("phase") == "before":
                    efforts.setdefault(row["run_id"], row.get("effort"))
            telemetry["active_efforts"] = [e for e in _DISPLAY_EFFORTS if e in efforts.values()]
            if len(efforts) < max(active_sessions, len(executor_ids)) or any(
                    e not in _DISPLAY_EFFORTS for e in efforts.values()):
                telemetry["active_efforts"].append(None)
        if q.get("source") == "deepseek_api":
            telemetry.update(balance_status=q.get("status"), **{k: q.get(k) for k in
                             ("balance_display", "currency", "total_balance", "key_configured", "dsh_found")})
        if q.get("windows") or codex_quota:
            telemetry["quota_windows"] = q.get("windows", {})

        if role_id == "hub" and rc.get("provider") == "DeepSeek":
            # A previous session cannot identify the model chosen in Harness.
            live_model = scheduler_model = ""
        preview_model = preview.get("model") if role_id == "executor" else None
        nodes.append({
            **telemetry,
            "shared_with": q.get("shared_with"),
            "id": role_id,
            "name": rc.get("name", role_id.title()),
            "provider": rc.get("provider", ""),
            "model": live_model or scheduler_model or preview_model or rc.get("model", ""),
            "role_en": rc.get("role_en", ""),
            "role_zh": rc.get("role_zh", ""),
            "color": rc.get("color", "#3B82F6"),
            "accent": rc.get("accent", "#7C3AED"),
            "radius": float(rc.get("radius", 0.35)),
            "remaining_pct": remaining if known else None,
            "burn_rate_pct_per_h": q.get("burn_rate_pct_per_h"),
            "eta_minutes": q.get("eta_minutes"),
            "resets_at": q.get("resets_at"),
            "window": q.get("window_label", "unknown"),
            "source": q.get("source", "unconfigured"),
            "synced_at": synced_at,
            "reliability": reliability,
            "pressure": pressure,
            "concurrent": (conversations or 0) if desktop else len(sats),
            "satellites": sats[:8],
            "active": len(sats) > 0,
        })

    links: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    tasks_by_id = {t.get("task_id"): t for t in tasks if t.get("task_id")}
    sessions_by_id = {s.get("session_id"): s for s in sessions if s.get("session_id")}

    def active_event(ev: dict[str, Any]) -> bool:
        started = _time(ev.get("at"))
        status = ev.get("status")
        if ev.get("kind") == "consult" and status in {"active", "running"}:
            event_id = ev.get("event_id")
            return (is_demo or _is_fresh(ev.get("at"), now, 900)) and not any(
                other.get("kind") == "receipt"
                and other.get("source") == ev.get("target")
                and other.get("target") == ev.get("source")
                and other.get("status") in _TERMINAL_RECEIPTS
                and ((event_id and event_id in (other.get("summary") or ""))
                     or (started and (received := _time(other.get("at"))) and received >= started))
                for other in dispatches
            )
        if (ev.get("kind") == "receipt" and ev.get("source") == "advisor"
                and ev.get("target") == "hub" and status in {"done", "verified"}):
            return _is_fresh(ev.get("at"), now, 8)

        task = tasks_by_id.get(ev.get("task_id"))
        task_updated = _time(task.get("updated_at")) if task else None
        closed = (task and task.get("status") in {"done", "blocked", "failed", "timeout"}
                  and (not task_updated or not started or task_updated >= started))
        if not is_demo and closed:
            return False
        if ev.get("status") != "active":
            # A completion can briefly travel back to Hub before review.
            return (not is_demo and ev.get("kind") == "receipt"
                    and ev.get("source") == "executor" and ev.get("target") == "hub"
                    and ev.get("status") == "done_unverified"
                    and _is_fresh(ev.get("at"), now, 8)
                    and not any(other.get("kind") == "receipt"
                                and other.get("status") in _TERMINAL_RECEIPTS - {"done_unverified"}
                                and _run_id(other) == _run_id(ev)
                                and _run_id(ev) is not None
                                and (_time(other.get("at")) or dt.datetime.min.replace(tzinfo=dt.timezone.utc))
                                    >= (_time(ev.get("at")) or now)
                                for other in dispatches))
        if is_demo:
            return True
        run_id = _run_id(ev)
        if ev.get("kind") != "dispatch" or ev.get("source") != "hub" or ev.get("target") != "executor":
            return _is_fresh(ev.get("at"), now, 900)

        if not run_id:
            if task and task.get("status") == "review" and task_updated and started and task_updated >= started:
                return False
            return _is_fresh(ev.get("at"), now, 900)
        if started is None or started > now or (now - started).total_seconds() >= 86400:
            return False  # Lost asynchronous workers must not glow forever.
        # A receipt for this RUN closes only this RUN, even if the task is dispatched again.
        if any(other.get("kind") == "receipt" and other.get("status") in _TERMINAL_RECEIPTS
               and _run_id(other) == run_id and (_time(other.get("at")) or started) >= started
               for other in dispatches):
            return False
        other_run_on_task = any(s.get("task_id") == ev.get("task_id")
                                and s.get("session_id") != run_id
                                and str(s.get("session_id") or "").startswith("RUN-")
                                and (_time(s.get("updated_at")) or started) >= started
                                for s in sessions)
        if (task_updated and task_updated >= started and task.get("status") in _TERMINAL_TASKS
                and not other_run_on_task):
            return False
        session = sessions_by_id.get(run_id)
        if session:
            if session.get("status") != "running":
                return False
            updated = _time(session.get("updated_at"))
            return updated is not None and 0 <= (now - updated).total_seconds() < 86400
        if task_updated and task_updated >= started and task.get("status") == "in_progress":
            return True
        return _is_fresh(ev.get("at"), now, 900)

    for index, ev in enumerate(dispatches):
        src = ev.get("source")
        tgt = ev.get("target")
        if src not in ROLE_IDS or tgt not in ROLE_IDS or src == tgt:
            continue
        is_active = active_event(ev)
        if index >= 12 and not is_active:
            continue
        events.append({
            "id": ev.get("event_id"),
            "source": src,
            "target": tgt,
            "kind": ev.get("kind", "dispatch"),
            "summary": ev.get("summary", ""),
            "status": ev.get("status", "logged"),
            "task_id": ev.get("task_id"),
            "receipt_hash": ev.get("receipt_hash"),
            "at": ev.get("at"),
            "active": is_active,
        })
        existing = next((l for l in links if l["source"] == src and l["target"] == tgt), None)
        if not existing:
            links.append({
                "source": src,
                "target": tgt,
                "kind": ev.get("kind", "dispatch"),
                "active": is_active,
            })
        elif is_active:
            existing["active"] = True
            existing["kind"] = ev.get("kind", "dispatch")

    return {
        "schema_version": 1,
        "is_demo": is_demo,
        "server_time": snapshot.get("server_time"),
        "routing": snapshot.get("routing", {}),
        "nodes": nodes,
        "links": links,
        "events": events,
    }
