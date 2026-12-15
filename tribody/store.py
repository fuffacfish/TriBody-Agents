"""Thread-safe local JSON / JSONL persistence for TriBody."""

from __future__ import annotations

import datetime as dt
import json
import threading
import uuid
from pathlib import Path
from typing import Any

from .config import ROLE_IDS, _atomic_write_json, ensure_initialized, load_config

_LOCK = threading.RLock()

VALID_STAGES = ("intake", "plan", "execute", "review", "done")
STAGE_DEFAULT_PROGRESS = {
    "intake": 15,
    "plan": 32,
    "execute": 64,
    "review": 88,
    "done": 100,
}


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def _read_jsonl(path: Path, limit: int | None = None) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
                if isinstance(item, dict):
                    rows.append(item)
            except ValueError:
                continue
    except OSError:
        return []
    if limit is not None and limit > 0:
        return rows[-limit:]
    return rows


class TriBodyStore:
    """Manages local telemetry, tasks, decisions, dispatches, gates, and token history."""

    def __init__(self, data_dir: Path, *, initialize: bool = True) -> None:
        self.data_dir = data_dir
        if initialize:
            ensure_initialized(self.data_dir)

    @property
    def quotas_path(self) -> Path:
        return self.data_dir / "quotas.json"

    @property
    def tasks_path(self) -> Path:
        return self.data_dir / "tasks.json"

    @property
    def decisions_path(self) -> Path:
        return self.data_dir / "decisions.json"

    @property
    def sessions_path(self) -> Path:
        return self.data_dir / "sessions.json"

    @property
    def dispatches_path(self) -> Path:
        return self.data_dir / "dispatches.jsonl"

    @property
    def scheduler_path(self) -> Path:
        return self.data_dir / "scheduler.jsonl"

    def scheduler_history(self) -> list[dict[str, Any]]:
        with _LOCK:
            return _read_jsonl(self.scheduler_path)

    def record_scheduler(self, row: dict[str, Any]) -> None:
        with _LOCK:
            _append_jsonl(self.scheduler_path, row)

    @property
    def gates_path(self) -> Path:
        return self.data_dir / "advisor-gates.jsonl"

    @property
    def tokens_path(self) -> Path:
        return self.data_dir / "tokens.json"

    def get_config(self) -> dict[str, Any]:
        return load_config(self.data_dir)

    def get_quotas(self) -> dict[str, Any]:
        return self.quota_snapshot(self.get_config())[0]

    def quota_snapshot(self, config: dict) -> tuple[dict, dict]:
        from .antigravity import usage_snapshot
        from .codex_quota import SOURCE, enabled, executor_quota

        quotas, antigravity = usage_snapshot(self.data_dir, config, self._manual_quotas())
        if enabled(config):
            quotas["executor"] = executor_quota(self.data_dir)
        elif quotas["executor"].get("source") == SOURCE:
            quotas["executor"] = dict(quotas["executor"], source="manual")
        if config.get("hub_switch") and config["roles"]["hub"]["provider"] == "Codex":
            # One account, one collector. Keep the manual Gemini ledger untouched.
            quotas["hub"] = dict(quotas["executor"], shared_with="executor")
        return quotas, antigravity

    def _manual_quotas(self) -> dict[str, Any]:
        with _LOCK:
            raw = _read_json(self.quotas_path, {})
            out: dict[str, Any] = {}
            for role in ROLE_IDS:
                entry = raw.get(role) if isinstance(raw, dict) else None
                out[role] = entry if isinstance(entry, dict) else {
                    "remaining_pct": None,
                    "burn_rate_pct_per_h": None,
                    "eta_minutes": None,
                    "resets_at": None,
                    "window_label": "unknown",
                    "source": "unconfigured",
                    "synced_at": None,
                }
            return out

    def set_quota(
        self,
        role: str,
        remaining_pct: float | None,
        burn_rate_pct_per_h: float | None = None,
        window_label: str = "5h window",
        source: str = "manual",
        eta_minutes: int | None = None,
        resets_at: str | None = None,
    ) -> dict[str, Any]:
        if role not in ROLE_IDS:
            raise ValueError(f"role must be one of {ROLE_IDS}")
        if remaining_pct is not None and not (0.0 <= float(remaining_pct) <= 100.0):
            raise ValueError("remaining_pct must be between 0 and 100")
        with _LOCK:
            data = self._manual_quotas()
            if eta_minutes is None and remaining_pct is not None and burn_rate_pct_per_h and burn_rate_pct_per_h > 0:
                eta_minutes = int(round((float(remaining_pct) / float(burn_rate_pct_per_h)) * 60))
            data[role] = {
                "remaining_pct": round(float(remaining_pct), 2) if remaining_pct is not None else None,
                "burn_rate_pct_per_h": round(float(burn_rate_pct_per_h), 2) if burn_rate_pct_per_h is not None else None,
                "eta_minutes": eta_minutes,
                "resets_at": resets_at or None,
                "window_label": window_label,
                "source": source,
                "synced_at": utc_now(),
            }
            _atomic_write_json(self.quotas_path, data)
            return data[role]

    def get_tasks(self) -> list[dict[str, Any]]:
        with _LOCK:
            raw = _read_json(self.tasks_path, [])
            if not isinstance(raw, list):
                return []
            for t in raw:
                if "stage" not in t:
                    t["stage"] = "done" if t.get("status") == "done" else ("review" if t.get("status") == "review" else "execute")
                if "progress" not in t:
                    t["progress"] = STAGE_DEFAULT_PROGRESS.get(t["stage"], 50)
            return raw

    def create_task(
        self,
        title: str,
        owner: str = "hub",
        project: str = "default",
        notes: str = "",
        track: str = "track2",
        status: str = "in_progress",
        stage: str | None = None,
        progress: int | None = None,
        policy_version: int | None = None,
        executor_mode: str | None = None,
    ) -> dict[str, Any]:
        if owner not in ROLE_IDS:
            raise ValueError(f"owner must be one of {ROLE_IDS}")
        title = title.strip()
        if not title:
            raise ValueError("title is required")
        resolved_stage = stage if stage in VALID_STAGES else ("done" if status == "done" else ("review" if status == "review" else "execute"))
        resolved_progress = (
            max(0, min(100, int(progress)))
            if progress is not None
            else STAGE_DEFAULT_PROGRESS.get(resolved_stage, 50)
        )
        now = utc_now()
        with _LOCK:
            tasks = self.get_tasks()
            cfg = self.get_config()
            task = {
                "task_id": f"T-{uuid.uuid4().hex[:6].upper()}",
                "hub_provider": cfg["roles"]["hub"]["provider"],
                "executor_mode": executor_mode or cfg.get("executor_mode", "Codex"),
                "title": title,
                "project": project.strip() or "default",
                "owner": owner,
                "track": track,
                "status": status,
                "stage": resolved_stage,
                "progress": resolved_progress,
                "notes": notes.strip(),
                "rework_count": 0,
                "receipt_verified": None,
                "events": [{"at": now, "detail": f"Created on {track} ({owner})"}],
                "created_at": now,
                "updated_at": now,
            }
            if policy_version is None and self.get_config().get("hub_switch"):
                from .scheduler import POLICY_VERSION
                policy_version = POLICY_VERSION
            if policy_version is not None:
                task["policy_version"] = policy_version
            tasks.insert(0, task)
            _atomic_write_json(self.tasks_path, tasks)
            return task

    def update_task(self, task_id: str, **updates: Any) -> dict[str, Any]:
        with _LOCK:
            tasks = self.get_tasks()
            for task in tasks:
                if task.get("task_id") == task_id:
                    now = utc_now()
                    events = task.setdefault("events", [])
                    for key in ("title", "project", "owner", "track", "status", "stage", "progress", "notes", "rework_count", "receipt_verified"):
                        if key in updates and updates[key] is not None:
                            task[key] = updates[key]
                    if updates.get("status") == "done":
                        task["stage"] = "done"
                        task["progress"] = 100
                        events.append({"at": now, "detail": "Marked done"})
                    elif updates.get("status") == "review":
                        task["stage"] = "review"
                        task["progress"] = max(int(task.get("progress") or 0), 88)
                        events.append({"at": now, "detail": "Moved to verification review"})
                    elif updates.get("status") == "in_progress" and updates.get("rework_count") is not None:
                        task["stage"] = "execute"
                        task["progress"] = 50
                        events.append({"at": now, "detail": f"Rework round #{task['rework_count']}"})
                    task["events"] = events[-12:]
                    task["updated_at"] = now
                    _atomic_write_json(self.tasks_path, tasks)
                    return task
            raise KeyError(f"task not found: {task_id}")

    def get_decisions(self) -> list[dict[str, Any]]:
        with _LOCK:
            raw = _read_json(self.decisions_path, [])
            return raw if isinstance(raw, list) else []

    def create_decision(
        self,
        question: str,
        options: list[str],
        task_id: str | None = None,
        recommended: str | None = None,
    ) -> dict[str, Any]:
        with _LOCK:
            decisions = self.get_decisions()
            item = {
                "decision_id": f"D-{uuid.uuid4().hex[:6].upper()}",
                "task_id": task_id,
                "question": question.strip(),
                "options": [o.strip() for o in options if o.strip()],
                "recommended": recommended,
                "chosen": None,
                "status": "pending",
                "created_at": utc_now(),
                "resolved_at": None,
            }
            decisions.insert(0, item)
            _atomic_write_json(self.decisions_path, decisions)
            return item

    def resolve_decision(self, decision_id: str, chosen: str) -> dict[str, Any]:
        with _LOCK:
            decisions = self.get_decisions()
            for item in decisions:
                if item.get("decision_id") == decision_id:
                    item["chosen"] = chosen.strip()
                    item["status"] = "resolved"
                    item["resolved_at"] = utc_now()
                    _atomic_write_json(self.decisions_path, decisions)
                    return item
            raise KeyError(f"decision not found: {decision_id}")

    def get_sessions(self) -> list[dict[str, Any]]:
        with _LOCK:
            raw = _read_json(self.sessions_path, [])
            return raw if isinstance(raw, list) else []

    def upsert_session(
        self,
        session_id: str,
        role: str,
        label: str,
        status: str = "running",
        task_id: str | None = None,
    ) -> dict[str, Any]:
        if role not in ROLE_IDS:
            raise ValueError(f"role must be one of {ROLE_IDS}")
        with _LOCK:
            sessions = self.get_sessions()
            now = utc_now()
            for row in sessions:
                if row.get("session_id") == session_id:
                    row.update(role=role, label=label, status=status, task_id=task_id, updated_at=now)
                    _atomic_write_json(self.sessions_path, sessions)
                    return row
            row = {
                "session_id": session_id,
                "role": role,
                "label": label,
                "status": status,
                "task_id": task_id,
                "updated_at": now,
            }
            sessions.insert(0, row)
            _atomic_write_json(self.sessions_path, sessions[:60])
            return row

    def record_dispatch(
        self,
        source: str,
        target: str,
        summary: str,
        kind: str = "dispatch",
        status: str = "active",
        task_id: str | None = None,
        receipt_hash: str | None = None,
    ) -> dict[str, Any]:
        if source not in ROLE_IDS or target not in ROLE_IDS:
            raise ValueError(f"source/target must be one of {ROLE_IDS}")
        entry = {
            "event_id": f"EV-{uuid.uuid4().hex[:6].upper()}",
            "source": source,
            "target": target,
            "kind": kind,
            "summary": summary.strip(),
            "status": status,
            "task_id": task_id,
            "receipt_hash": receipt_hash,
            "at": utc_now(),
        }
        with _LOCK:
            _append_jsonl(self.dispatches_path, entry)
        return entry

    def get_dispatches(self, limit: int = 24) -> list[dict[str, Any]]:
        with _LOCK:
            rows = _read_jsonl(self.dispatches_path, limit=limit)
            rows.reverse()
            return rows

    def get_gates(self, limit: int | None = 50) -> list[dict[str, Any]]:
        with _LOCK:
            return _read_jsonl(self.gates_path, limit=limit)

    def append_gate(self, record: dict[str, Any]) -> None:
        with _LOCK:
            _append_jsonl(self.gates_path, record)

    def append_gate_once(self, record: dict[str, Any]) -> list[dict[str, Any]] | None:
        """Append a new event and return the ledger, or None for a duplicate."""
        with _LOCK:
            records = self.get_gates(limit=None)
            if any(row.get("event_id") == record["event_id"] for row in records):
                return None
            self.append_gate(record)
            records.append(record)
            return records

    def get_tokens(self, days: int = 7) -> dict[str, Any]:
        with _LOCK:
            raw = _read_json(self.tokens_path, None)
            if isinstance(raw, dict) and isinstance(raw.get("series"), list):
                today = dt.date.today()
                cutoff = (today - dt.timedelta(days=days - 1)).isoformat()
                series = [row for row in raw["series"] if cutoff <= row.get("date", "") <= today.isoformat()]
                totals = {r: sum(int(row.get(r, 0)) for row in series) for r in ROLE_IDS}
                grand = sum(totals.values())
                shares = {r: (totals[r] / grand if grand else 0.0) for r in ROLE_IDS}
                totals["total"] = grand
                return {
                    "days": days,
                    "totals": totals,
                    "shares": shares,
                    "series": series,
                    "is_demo": False,
                }
            return {
                "days": days,
                "totals": {"hub": 0, "executor": 0, "advisor": 0, "total": 0},
                "shares": {"hub": 0.0, "executor": 0.0, "advisor": 0.0},
                "series": [],
                "is_demo": False,
            }

    def record_token_day(self, date_str: str, hub: int, executor: int, advisor: int) -> dict[str, Any]:
        from .quota_policy import writer

        self.data_dir.mkdir(parents=True, exist_ok=True)
        with _LOCK, writer(self.tokens_path, blocking=True):
            raw, days = self._token_history()
            return self._save_token_day(raw, days, date_str, {
                "hub": max(0, int(hub)), "executor": max(0, int(executor)), "advisor": max(0, int(advisor)),
            })

    def add_tokens(self, date_str: str, role: str, delta: int, *, event_key: str | None = None) -> dict[str, Any]:
        from .quota_policy import writer

        if role not in ROLE_IDS or type(delta) is not int or delta <= 0:
            raise ValueError("Expected a valid role and a positive integer token count")
        date = dt.date.fromisoformat(date_str)
        if date.isoformat() != date_str:
            raise ValueError("Expected a date in YYYY-MM-DD format")
        if date < dt.date.today() - dt.timedelta(days=89):
            return {"recorded": False, "reason": "outside_retention"}
        self.data_dir.mkdir(parents=True, exist_ok=True)
        with _LOCK, writer(self.tokens_path, blocking=True):
            raw, days = self._token_history()
            keys = raw.get("recorded_keys", [])
            if event_key is not None:
                if event_key in keys:
                    return {"recorded": False}
                raw["recorded_keys"] = [*keys, event_key][-1000:]
            existing = days.get(date_str, {})
            counts = {r: int(existing.get(r, 0)) for r in ROLE_IDS}
            counts[role] += delta
            return {"recorded": True, "row": self._save_token_day(raw, days, date_str, counts)}

    def _token_history(self) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
        raw = _read_json(self.tokens_path, {})
        raw = raw if isinstance(raw, dict) else {}
        return raw, {row["date"]: row for row in raw.get("series", []) if "date" in row}

    def _save_token_day(self, raw: dict, days: dict, date_str: str, counts: dict[str, int]) -> dict[str, Any]:
        row = {"date": date_str, "label": date_str[5:], **counts, "total": sum(counts.values())}
        days[date_str] = row
        cutoff = (dt.date.today() - dt.timedelta(days=89)).isoformat()
        raw["series"] = [days[key] for key in sorted(days) if key >= cutoff][-90:]
        _atomic_write_json(self.tokens_path, raw)
        return row
