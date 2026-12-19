"""Thread-safe local JSON / JSONL persistence for TriBody."""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager, nullcontext
import datetime as dt
import json
import os
import re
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
COMPANY_IDS = ("gemini", "deepseek", "gpt", "claude", "unknown")
KNOWN_COMPANY_IDS = ("gemini", "deepseek", "gpt", "claude")

_COMPANY_PATTERNS = (
    ("gemini", ("gemini",)),
    ("deepseek", ("deepseek",)),
    ("gpt", ("openai", "codex", "gpt")),
    ("claude", ("anthropic", "claude")),
)


def _company_from_text(value: Any) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return "unknown"
    matches = [
        company for company, markers in _COMPANY_PATTERNS
        if any(marker in text for marker in markers)
    ]
    return matches[0] if len(matches) == 1 else "unknown"


def classify_company(provider: Any = None, model: Any = None, company: Any = None) -> str:
    """Map provider/model markers (case-insensitive) to Gemini, DeepSeek, GPT or Claude."""
    explicit = str(company or "").strip().lower()
    if explicit in COMPANY_IDS:
        return explicit
    by_provider = _company_from_text(provider)
    by_model = _company_from_text(model)
    if by_provider != "unknown" and by_model != "unknown":
        return by_provider if by_provider == by_model else "unknown"
    return by_provider if by_provider != "unknown" else by_model


def empty_companies() -> dict[str, int]:
    return {company: 0 for company in COMPANY_IDS}


def normalize_companies(raw: Any, total: int) -> dict[str, int]:
    """Return all five company buckets with a sum equal to the row total."""
    total = max(0, int(total or 0))
    out = empty_companies()
    if isinstance(raw, dict):
        for company in COMPANY_IDS:
            value = raw.get(company, 0)
            if value is None:
                value = 0
            if type(value) is not int or value < 0:
                out["unknown"] = total
                return out
            out[company] = value
        known = sum(out[company] for company in KNOWN_COMPANY_IDS)
        if known > total:
            out = empty_companies()
            out["unknown"] = total
            return out
        if out["unknown"] > total - known:
            out["unknown"] = total - known
        remainder = total - sum(out.values())
        if remainder > 0:
            out["unknown"] += remainder
        return out
    out["unknown"] = total
    return out


def is_complete_companies(raw: Any, total: int) -> bool:
    total = max(0, int(total or 0))
    return (
        isinstance(raw, dict)
        and set(raw.keys()) == set(COMPANY_IDS)
        and all(type(raw.get(company)) is int and raw[company] >= 0 for company in COMPANY_IDS)
        and sum(raw[company] for company in COMPANY_IDS) == total
    )


COMPANIES_VERSION = 1


def is_migrated_companies(row: Any) -> bool:
    """Return True when a row was produced or recomputed by the company-aware logic."""
    if not isinstance(row, dict):
        return False
    if row.get("companies_version") != COMPANIES_VERSION:
        return False
    total = row.get("total")
    if type(total) is not int or total < 0:
        total = sum(
            value for value in (row.get(role, 0) for role in ROLE_IDS)
            if type(value) is int and value > 0
        )
    return is_complete_companies(row.get("companies"), total)


def _day_companies(total: int, *, companies: Any = None, company: Any = None,
                   provider: Any = None, model: Any = None) -> dict[str, int]:
    if companies is not None:
        if not isinstance(companies, dict):
            raise ValueError("Expected companies to be an object")
        out = empty_companies()
        for key, value in companies.items():
            if key not in COMPANY_IDS:
                raise ValueError("Unknown company key")
            if type(value) is not int or value < 0:
                raise ValueError("Company token counts must be non-negative integers")
            out[key] = value
        if sum(out.values()) > total:
            raise ValueError("Company token counts exceed daily total")
        remainder = total - sum(out.values())
        if remainder > 0:
            out["unknown"] += remainder
        return out
    if any(value not in (None, "") for value in (company, provider, model)):
        resolved = classify_company(provider=provider, model=model, company=company)
        out = empty_companies()
        out[resolved] = total
        return out
    out = empty_companies()
    out["unknown"] = total
    return out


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
        elif config.get("hub_switch") and config["roles"]["hub"]["provider"] == "DeepSeek":
            from .deepseek import balance_snapshot
            quotas["hub"] = balance_snapshot(self.data_dir, config)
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

    def _task_rows(self):
        try:
            rows = json.loads(self.tasks_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("Invalid task ledger")
        return rows

    def get_tasks(self) -> list[dict[str, Any]]:
        with _LOCK:
            rows = self._task_rows()
            for row in rows:
                status = row.get("status")
                row.setdefault("stage", status if status in ("review", "done") else "execute")
                row.setdefault("progress", STAGE_DEFAULT_PROGRESS.get(row["stage"], 50))
                row.setdefault("version", 0)
            return rows

    @contextmanager
    def _locked_tasks(self):
        from .quota_policy import writer

        self.data_dir.mkdir(parents=True, exist_ok=True)
        with _LOCK, writer(self.tasks_path, blocking=True):
            yield self._task_rows()

    @contextmanager
    def _task_write(self):
        with self._locked_tasks() as rows:
            yield rows
            _atomic_write_json(self.tasks_path, rows)

    @contextmanager
    def _edit_task(self, task_id, expected_version=None, *, finishing=None, client=None,
                   run_completion=False, with_rows=False):
        from .handover import require_control
        with self._task_write() as rows:
            matches = [row for row in rows if row.get("task_id") == task_id]
            if len(matches) != 1:
                raise KeyError(f"Expected a unique task: {task_id}")
            task = matches[0]
            if task.get("status") == "archived":
                raise ValueError("task_archived")
            version = task.get("version", 0)
            if task.get("active_run_id") != finishing:
                raise ValueError("task_running" if not finishing else "stale_run")
            if expected_version is not None and (type(expected_version) is not int or expected_version != version):
                raise ValueError("stale_task_version")
            if not (run_completion and finishing):
                require_control(task, client, expected_version)
            yield (task, rows) if with_rows else task
            task["version"] = version + 1
            task["updated_at"] = utc_now()

    @staticmethod
    def _validate_state(status, stage, progress, *, closing=False):
        if status not in ("in_progress", "review", "blocked", "done") or stage not in VALID_STAGES:
            raise ValueError("Invalid task status or stage")
        if type(progress) is not int or not 0 <= progress <= 100:
            raise ValueError("Invalid task progress")
        if (status == "done", stage == "done", progress == 100) != (closing,) * 3:
            raise ValueError("Completion requires verified receipt and consistent done state")
        if (status == "review") != (stage == "review"):
            raise ValueError("Inconsistent review state")

    @staticmethod
    def _invalidate(task):
        task.pop("receipt_binding", None)
        task["receipt_verified"] = None

    def _start_run(self, task_id, version, run_id, workspace, *, client=None, plan_id=None,
                   fingerprint=None, recheck=None, auto_rework=False, execution=None, review_request=None, issue=None, creative=None):
        from .verify import project_matches
        with self._edit_task(task_id, version, client=client) as task:
            if not run_id or not project_matches(task, workspace, self, pin_default=True):
                raise ValueError("task_workspace_mismatch")
            workspace = workspace.resolve()
            if task.get("status") == "done":
                raise ValueError("task_done")
            if plan_id is not None:
                from .dispatch_plan import validate
                if recheck is None:
                    raise ValueError("plan_unavailable")
                recheck(task)
                validate(self, plan_id, fingerprint)
            self._invalidate(task)
            if review_request is not None:
                from . import review
                review.check(plan_id and client and version is not None)
                review.begin(task, run_id, plan_id, **review_request)
                return
            if plan_id is not None:
                task["plan_id"] = plan_id
            if auto_rework:
                from .acceptance import check_retry
                check_retry(task, version)
                task["active_auto_rework"] = True
            from .workflow import begin
            begin(task, run_id, auto_rework, issue, creative)
            if execution and task.get("acceptance_plan"):
                from .validation import freeze
                freeze(task, workspace, run_id, execution, self)
            else:
                from .validation import freeze_snapshot
                frozen, _, _ = freeze_snapshot(workspace, execution or {}, self)
                task.update(snapshot=frozen["snapshot"], snapshot_digest=frozen["snapshot_digest"])
            task.update(active_run_id=run_id, run_id=run_id, workspace=str(workspace),
                        run_version=task.get("run_version", 0) + 1, run_result="running",
                        status="in_progress", stage="execute", progress=20)

    def _finish_run(self, task_id, run_id, result, *, review_completion=None, review_phase=None, reason=None, exit_code=None):
        with self._edit_task(task_id, finishing=run_id, run_completion=True) as task:
            from . import review
            if review_phase:
                sha256 = None
                if result == "done_unverified":
                    try:
                        sha256 = review_completion(task)
                    except review.SaveError:
                        result, reason = "failed", "save_failed"
                    except (ValueError, OSError, KeyError, RuntimeError, TypeError):
                        result, reason = "failed", "binding_changed"
                review.finish(task, run_id, result, reason, exit_code, sha256)
                return result
            if task.get("run_id") != run_id:
                raise ValueError("stale_run")
            if "validation" in task:
                from .validation import finish
                finish(task, run_id)
            task.pop("active_run_id")
            from .workflow import finish
            finish(task, run_id, result)
            if task.pop("active_auto_rework", False) and result == "done_unverified":
                task["auto_rework_count"] = task.get("auto_rework_count", 0) + 1
            task["run_result"] = result
            if result == "done_unverified":
                task.update(status="review", stage="review", progress=88)
            else:
                task.update(status="blocked", stage="execute", progress=40)
            self._validate_state(task["status"], task["stage"], task["progress"])
        return result

    def recover_run(self, task_id, expected_version, run_id, reason, *, confirmed_stopped=False, client=None):
        if (confirmed_stopped is not True or type(expected_version) is not int or
                not run_id or not reason or not reason.strip()):
            raise ValueError("Confirm the run has stopped and provide version, run ID and reason")
        from . import review
        task = None
        inline = False
        try:
            with self._edit_task(task_id, expected_version, finishing=run_id, client=client) as task:
                inline = bool(review.attempts(task)) and task.get("run_id") != run_id
                if inline:
                    review.check(client and os.getenv("TRIBODY_EXECUTOR_CHILD") != "1")
                    review.finish(task, run_id, "interrupted", "interrupted")
                else:
                    if task.get("run_id") != run_id or task.get("run_result") != "running":
                        raise ValueError("stale_run")
                    detail = "Manual recovery: " + reason.strip()
                    if "review_binding" in task:
                        task["review_failure"] = review.interruption(task, client)
                        detail = "主控确认复核已停止，手动恢复，中断原因未确定。"
                    self._invalidate(task)
                    task.pop("active_run_id")
                    task.pop("active_auto_rework", None)
                    from .workflow import finish
                    finish(task, run_id, "interrupted")
                    task.update(status="blocked", stage="execute", progress=40, run_result="interrupted")
                    task.setdefault("events", []).append(dict(at=utc_now(), run_id=run_id,
                                                             detail=detail))
        except OSError:
            if task is None or not (inline or "review_binding" in task):
                raise
            # A replace may have succeeded even if the writer reported an error.
            try:
                saved, = [row for row in self._task_rows() if row["task_id"] == task_id]
                if saved == task and saved["version"] == expected_version + 1:
                    return self._close_review_session(task_id, run_id, saved)
            except (OSError, ValueError, KeyError):
                pass
            return review.recovery_required(task_id, run_id, expected_version)
        if inline or "review_binding" in task:
            return self._close_review_session(task_id, run_id, task)
        return task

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
        receipt_verified: Any = None,
        *, acceptance_level="auto", budget_minutes=None, delivery_type=None,
        acceptance_brief=None, complexity=None, blind_review=False, expected_acceptance=None, creation_plan_id=None, _rows=None,
    ) -> dict[str, Any]:
        if owner not in ROLE_IDS:
            raise ValueError(f"owner must be one of {ROLE_IDS}")
        title = title.strip()
        if not title:
            raise ValueError("title is required")
        if receipt_verified is not None:
            raise ValueError("receipt_verified is read-only")
        resolved_stage = stage if stage is not None else ("review" if status == "review" else "execute")
        if resolved_stage == "review" and status == "in_progress":
            status = "review"
        if resolved_stage not in VALID_STAGES:
            raise ValueError("Invalid stage")
        resolved_progress = STAGE_DEFAULT_PROGRESS[resolved_stage] if progress is None else progress
        self._validate_state(status, resolved_stage, resolved_progress)
        now = utc_now()
        with (self._task_write() if _rows is None else nullcontext(_rows)) as tasks:
            cfg = self.get_config()
            task_id = f"T-{uuid.uuid4().hex[:6].upper()}"
            while any(row.get("task_id") == task_id for row in tasks):
                task_id = f"T-{uuid.uuid4().hex[:6].upper()}"
            from .projects import bind_task
            task = {
                "task_id": task_id,
                "version": 1,
                "hub_provider": cfg["roles"]["hub"]["provider"],
                "executor_mode": executor_mode or cfg.get("executor_mode", "Codex"),
                "title": title,
                **bind_task(self, project.strip() or "default"),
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
            if policy_version is None:
                from .scheduler import POLICY_VERSION
                policy_version = POLICY_VERSION
            if policy_version is not None:
                task["policy_version"] = policy_version
            from .acceptance import plan
            task["acceptance_plan"] = plan(
                self, acceptance_brief or (title + " " + notes), task.get("project_id", task["project"]),
                acceptance_level=acceptance_level, budget_minutes=budget_minutes,
                delivery_type=delivery_type, complexity=complexity, blind_review=blind_review)
            if expected_acceptance is not None and task["acceptance_plan"] != expected_acceptance:
                raise ValueError("plan_mismatch")
            if creation_plan_id is not None:
                if any(row.get("creation_plan_id") == creation_plan_id for row in tasks):
                    raise ValueError("plan_mismatch")
                task["creation_plan_id"] = creation_plan_id
            tasks.insert(0, task)
            return task

    def archive_task(self, task_id, *, client, expected_version, successor, reason):
        from .config import HUB_PROVIDERS

        if (client not in HUB_PROVIDERS or type(expected_version) is not int
                or os.getenv("TRIBODY_EXECUTOR_CHILD") == "1"
                or not isinstance(reason, str) or not reason.strip()):
            raise ValueError("invalid_archive_request")
        with self._edit_task(task_id, expected_version, client=client, with_rows=True) as (task, rows):
            if task.get("status") != "blocked" or task.get("run_result") == "running":
                raise ValueError("archive_requires_blocked")
            matches = [row for row in rows if row.get("task_id") == successor]
            if not successor or successor == task_id or len(matches) != 1:
                raise ValueError("invalid_successor")
            other = matches[0]
            if (other.get("status") != "done" or other.get("receipt_verified") is not True
                    or other.get("active_run_id") or other.get("run_result") == "running"
                    or not task.get("project") or task["project"] != other.get("project")
                    or task.get("project_id") != other.get("project_id")):
                raise ValueError("invalid_successor")
            if "review_binding" in task or "review_retry_of" in task or "reviews" in task:
                old, new = task.get("review_binding"), other.get("review_binding")
                if (not isinstance(old, dict) or not isinstance(new, dict)
                        or not old.get("target") or not old.get("run")
                        or any(old.get(k) != new.get(k) for k in ("target", "run", "run_version"))):
                    raise ValueError("review_successor_mismatch")
            task["archive"] = dict(from_status=task["status"], successor=successor,
                                   at=utc_now(), reason=reason.strip(), client=client)
            task["status"] = "archived"
        return task

    def _archive_failed_reviews(self, task, rows, client):
        from . import handover, review
        from .config import HUB_PROVIDERS

        if (client not in HUB_PROVIDERS or os.getenv("TRIBODY_EXECUTOR_CHILD") == "1"
                or task.get("executor_mode") != "Codex" or task.get("review_failure")
                or task.get("receipt_verified") is not True or task.get("run_result") != "done_unverified"
                or not task.get("project") or not isinstance(task.get("review_binding"), dict)):
            return []

        def identity(row):
            bound = row["review_binding"].copy()
            version = bound["version"]
            review.check((type(version) is int and version > 0)
                         or (isinstance(version, str) and re.fullmatch("[0-9a-f]{64}", version)))
            if isinstance(version, str) or "snapshot_hash" in bound or "run_version" in bound:
                review.check(re.fullmatch("sha256:[0-9a-f]{64}", bound.pop("snapshot_hash"))
                             and type(bound["run_version"]) is int and bound["run_version"] > 0)
            return bound

        invalid = (KeyError, TypeError, ValueError, AttributeError, OverflowError, OSError)
        try:
            bound = identity(task)
            reports = task["reviews"]
            created = dt.datetime.fromisoformat(task["created_at"].replace("Z", "+00:00"))
            review.check(isinstance(bound["target"], str) and bound["target"]
                         and bound["target"] != task["task_id"] and isinstance(bound["run"], str)
                         and bound["run"].strip()
                         and isinstance(bound["files"], dict) and bound["files"]
                         and all(bound["files"])
                         and all(re.fullmatch("[0-9a-f]{64}", h)
                                 for h in [bound["brief"], *bound["files"].values()])
                         and set(reports) == {"blind", "compare"}
                         and reports["compare"]["run_id"] == task["run_id"]
                         and len({bound["run"], task["run_id"], reports["blind"]["run_id"]}) == 3)
            for offset, phase in enumerate(("compare", "blind")):
                entry = reports[phase]
                if "snapshot_hash" in task["review_binding"]:
                    review.check(entry["binding_hash"] == review.digest(task["review_binding"])
                                 and entry["run_version"] == task["run_version"] - offset)
                review.report(self, entry)
        except invalid:
            return []

        archived = []
        counts = Counter(r["task_id"] for r in rows if isinstance(r.get("task_id"), str))
        position = rows.index(task)
        # create_task prepends rows, including retries. Timestamps have second precision.
        for index, old in enumerate(rows):
            if (old.get("status") not in ("blocked", "in_progress") or old.get("active_run_id")
                    or old.get("run_result") not in ("failed", "timeout", "interrupted")
                    or old.get("executor_mode") != "Codex" or "archive" in old
                    or old.get("receipt_verified") or old.get("project") != task["project"]
                    or old.get("project_id") != task.get("project_id") or not old.get("review_failure")):
                continue
            try:
                key, version = old["task_id"], old["version"]
                when = dt.datetime.fromisoformat(old["created_at"].replace("Z", "+00:00"))
                if (when > created or (when == created and index <= position)
                        or not isinstance(key, str) or not key or key == bound["target"]
                        or counts[key] != 1
                        or type(version) is not int or version < 1 or identity(old) != bound
                        or handover.pending(old.get("handover", []), version)):
                    continue
                handover.require_control(old, client, version)
                info = review.failure(old)
                reason = info["reason"]
                expected = reason if reason in ("timeout", "interrupted") else "failed"
                previous = old.get("reviews", {})
                if (old["run_result"] != expected or not isinstance(previous, dict)
                        or set(previous) != ({"blind"} if info["phase"] == "compare" else set())
                        or (previous and previous["blind"]["run_id"] == old["run_id"])):
                    continue
            except invalid:
                continue
            now = utc_now()
            old.update(status="archived", version=version + 1, updated_at=now,
                       archive=dict(from_status=old["status"], successor=task["task_id"], at=now,
                                    client=client, source="auto_review", reason="同一成果的接续复核已验收结单"))
            archived.append(key)
        return archived

    def update_task(self, task_id: str, *, expected_version=None, client=None, **updates: Any) -> dict[str, Any]:
        from .verify import require_verified

        fields = {"title", "project", "owner", "track", "status", "stage", "progress", "notes", "rework_count"}
        changes = {k: v for k, v in updates.items() if v is not None}
        if changes.keys() - fields:
            raise ValueError("Unknown or read-only task field")
        if "owner" in changes and changes["owner"] not in ROLE_IDS:
            raise ValueError("Invalid owner")
        if "rework_count" in changes and (type(changes["rework_count"]) is not int or changes["rework_count"] < 0):
            raise ValueError("Invalid rework count")
        with self._edit_task(task_id, expected_version, client=client, with_rows=True) as (task, rows):
            if changes.get("rework_count", 0) < task.get("rework_count", 0) and "rework_count" in changes:
                raise ValueError("Cannot decrease rework count")
            closing = changes.get("status") == "done"
            if closing:
                if changes.keys() - {"status", "stage", "progress"}:
                    raise ValueError("Close separately from other changes")
                waiting = task.get("workflow", {}).get("awaiting_sample_run")
                if waiting and waiting == task.get("run_id"):
                    raise ValueError("小样待用户反馈，请在原单继续，或在用户明确同意本阶段完成后用 "
                                     f"workflow --run-id {waiting} --status confirmed 记录决定、依据和来源。")
                changes.setdefault("stage", "done")
                changes.setdefault("progress", 100)
                require_verified(task, self)
            else:
                if task.get("status") == "done" or ("project" in changes and (task.get("workspace") or task.get("handover"))):
                    raise ValueError("Closed task or bound workspace")
                self._invalidate(task)
                if changes.get("status") == "review" or changes.get("stage") == "review":
                    changes.setdefault("status", "review")
                    changes.setdefault("stage", "review")
                    changes.setdefault("progress", 88)
                elif changes.get("status") in ("in_progress", "blocked"):
                    changes.setdefault("stage", "execute")
                    changes.setdefault("progress", 50)
                elif "stage" in changes and task.get("status") == "review":
                    changes["status"] = "in_progress"
                if (task.get("review_failure") and task.get("run_result") in ("failed", "timeout", "interrupted")
                        and changes.get("status") in ("in_progress", "review")):
                    raise ValueError("复核已停止，请用 review-show 核对原因并在原任务复核，不能手动恢复运行")
            project_changed = False
            if "project" in changes:
                from .projects import bind_task
                previous_id = task.get("project_id")
                previous_name = task["project"].strip().casefold()
                task.pop("project_id", None)
                changes.update(bind_task(self, changes["project"]))
                project_changed = (changes["project"].strip().casefold() != previous_name
                                   and not (previous_id and previous_id == changes.get("project_id")))
            if project_changed and task.get("workflow"):
                raise ValueError("workflow_project_bound")
            if changes.keys() & {"title", "notes"} and any(task.get(k) != changes[k] for k in changes.keys() & {"title", "notes"}):
                from .workflow import supersede
                supersede(task)
            task.update(changes)
            if changes.keys() & {"title", "notes", "project"}:
                from .acceptance import strengthen
                strengthen(self, task, project_changed=project_changed)
            task.setdefault("stage", "review" if task.get("status") == "review" else "execute")
            task.setdefault("progress", STAGE_DEFAULT_PROGRESS.get(task["stage"], 50))
            self._validate_state(task["status"], task["stage"], task["progress"], closing=closing)
            if "status" in changes:
                events = task.setdefault("events", [])
                events.append({"at": utc_now(), "detail": f"Status: {task['status']}"})
                task["events"] = events[-12:]
            archived = self._archive_failed_reviews(task, rows, client) if closing and expected_version is not None else []
        result = dict(task, auto_archived_reviews=archived) if closing else task
        return result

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

    def _review_sessions(self):
        # A failed read must never become an empty list for a subsequent write.
        try:
            rows = json.loads(self.sessions_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("Invalid sessions")
        return rows

    def _close_review_session(self, task_id, run_id, result):
        from .quota_policy import writer

        try:
            with _LOCK, writer(self.sessions_path, blocking=True):
                rows = self._review_sessions()
                for row in rows:
                    if (row.get("session_id") == run_id and row.get("task_id") == task_id
                            and row.get("role") == "executor" and row.get("status") == "running"):
                        state = result.get("run_result", "stopped")
                        row.update(status="done", label=f"codex ({state})", updated_at=utc_now())
                        _atomic_write_json(self.sessions_path, rows)
                        break
        except Exception:
            return dict(result, session_warning="Could not confirm review session closure.")
        return result

    def upsert_session(
        self,
        session_id: str,
        role: str,
        label: str,
        status: str = "running",
        task_id: str | None = None,
        *, review_start=False,
    ) -> dict[str, Any]:
        if role not in ROLE_IDS:
            raise ValueError(f"role must be one of {ROLE_IDS}")
        from .quota_policy import writer
        with _LOCK, (writer(self.sessions_path, blocking=True) if review_start else nullcontext()):
            sessions = self._review_sessions() if review_start else self.get_sessions()
            now = utc_now()
            for row in sessions:
                if row.get("session_id") == session_id:
                    if review_start:
                        raise ValueError("Duplicate review session")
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

    def record_dispatch(self, source, target, summary, kind="dispatch", status="active",
                        task_id=None, receipt_hash=None, *, client=None, expected_version=None):
        from .handover import require_control
        from .quota_policy import writer
        if task_id:
            with _LOCK, writer(self.tasks_path, blocking=True):
                for task in self._task_rows():
                    if task.get("task_id") == task_id:
                        require_control(task, client, expected_version)
                return self._record_event(source, target, summary, kind, status, task_id, receipt_hash)
        return self._record_event(source, target, summary, kind, status, task_id, receipt_hash)

    def _record_event(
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
                series = []
                companies = empty_companies()
                for row in raw["series"]:
                    if not isinstance(row, dict) or not (cutoff <= row.get("date", "") <= today.isoformat()):
                        continue
                    item = dict(row)
                    total = item.get("total")
                    if type(total) is not int or total < 0:
                        total = sum(int(item.get(r, 0) or 0) for r in ROLE_IDS)
                        total = max(0, total)
                        item["total"] = total
                    item["companies"] = normalize_companies(item.get("companies"), total)
                    for company in COMPANY_IDS:
                        companies[company] += item["companies"][company]
                    series.append(item)
                totals = {r: sum(int(row.get(r, 0)) for row in series) for r in ROLE_IDS}
                grand = sum(totals.values())
                shares = {r: (totals[r] / grand if grand else 0.0) for r in ROLE_IDS}
                totals["total"] = grand
                return {
                    "days": days,
                    "totals": totals,
                    "shares": shares,
                    "companies": companies,
                    "series": series,
                    "is_demo": False,
                }
            return {
                "days": days,
                "totals": {"hub": 0, "executor": 0, "advisor": 0, "total": 0},
                "shares": {"hub": 0.0, "executor": 0.0, "advisor": 0.0},
                "companies": empty_companies(),
                "series": [],
                "is_demo": False,
            }

    def record_token_day(self, date_str: str, hub: int, executor: int, advisor: int, *,
                         companies: dict[str, int] | None = None,
                         company: str | None = None,
                         provider: str | None = None,
                         model: str | None = None) -> dict[str, Any]:
        from .quota_policy import writer

        counts = {
            "hub": max(0, int(hub)),
            "executor": max(0, int(executor)),
            "advisor": max(0, int(advisor)),
        }
        total = sum(counts.values())
        company_counts = _day_companies(
            total, companies=companies, company=company, provider=provider, model=model,
        )
        self.data_dir.mkdir(parents=True, exist_ok=True)
        with _LOCK, writer(self.tokens_path, blocking=True):
            raw, days = self._token_history()
            return self._save_token_day(
                raw, days, date_str, counts, company_counts, mark_migrated=True,
            )

    def add_tokens(self, date_str: str, role: str, delta: int, *, event_key: str | None = None,
                   company: str | None = None) -> dict[str, Any]:
        from .quota_policy import writer

        if role not in ROLE_IDS or type(delta) is not int or delta <= 0:
            raise ValueError("Expected a valid role and a positive integer token count")
        company_text = "" if company is None else str(company).strip().lower()
        normalized_company = company_text or "unknown"
        if normalized_company not in COMPANY_IDS:
            raise ValueError("Expected a valid company: gemini, deepseek, gpt, claude or unknown")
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
            had_existing = date_str in days and isinstance(existing, dict)
            existing = existing if isinstance(existing, dict) else {}
            counts = {r: int(existing.get(r, 0)) for r in ROLE_IDS}
            existing_total = sum(counts.values())
            if "companies" in existing:
                company_counts = normalize_companies(existing.get("companies"), existing_total)
            else:
                company_counts = empty_companies()
                company_counts["unknown"] = existing_total
            keep_migrated = (
                had_existing
                and existing.get("companies_version") == COMPANIES_VERSION
                and is_complete_companies(existing.get("companies"), existing_total)
            )
            counts[role] += delta
            company_counts[normalized_company] += delta
            return {
                "recorded": True,
                "row": self._save_token_day(
                    raw, days, date_str, counts, company_counts,
                    mark_migrated=(keep_migrated if had_existing else True),
                ),
            }

    def migrate_token_companies(self) -> dict[str, Any]:
        from .token_migration import migrate_token_companies

        with _LOCK:
            return migrate_token_companies(self)

    def _token_history(self) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
        raw = _read_json(self.tokens_path, {})
        raw = raw if isinstance(raw, dict) else {}
        return raw, {row["date"]: row for row in raw.get("series", []) if "date" in row}

    def _save_token_day(self, raw: dict, days: dict, date_str: str, counts: dict[str, int],
                        companies: dict[str, int] | None = None, *,
                        mark_migrated: bool = False) -> dict[str, Any]:
        total = sum(counts.values())
        row = {
            "date": date_str,
            "label": date_str[5:],
            **counts,
            "companies": normalize_companies(companies, total),
            "total": total,
        }
        if mark_migrated:
            row["companies_version"] = COMPANIES_VERSION
        days[date_str] = row
        cutoff = (dt.date.today() - dt.timedelta(days=89)).isoformat()
        raw["series"] = [days[key] for key in sorted(days) if key >= cutoff][-90:]
        _atomic_write_json(self.tokens_path, raw)
        return row
