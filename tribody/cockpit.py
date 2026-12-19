"""Read-only local dashboard projections. Only explicit memory detail includes lesson text."""
import re
from itertools import chain
from pathlib import Path

from . import acceptance, advisor, handover, memory, projects, review, validation, verify

from .config import load_config

CHECKS = {c for spec in acceptance.LEVELS.values() for c in spec[3]}
CHECKS.update(("浏览器实际操作验证", "核对尺寸和装配干涉"))


def provider(name):
    return name if name in ("Codex", "Gemini", "DeepSeek", "Claude", "Antigravity") else None


def label(value):
    return value if re.fullmatch(r"[\w .-]{1,64}", value or "") else "—"


def plan_view(p):
    if not p:
        return None
    return {k: p[k] for k in ("level", "goal", "reason", "required_checks",
                               "budget_seconds", "auto_rework_limit")}


def detail(store, task, tasks):
    rows = []
    eligible = False
    active = task.get("validation", {}).get(task.get("run_id"), {})
    progress = review_progress(store, task, active)
    if task.get("validation"):
        runs = validation.history(store, task["task_id"])
        try:
            validation.require_plan(task)
            if task.get("acceptance_plan"):
                try:
                    verify._reviewable(task, Path(task["workspace"]), store)
                    eligible = True
                except (KeyError, ValueError, OSError, RuntimeError):
                    pass
            binding = task.get("receipt_binding") or {}
            valid = (binding.get("run_id") == task.get("run_id")
                     and binding.get("task_version") == task["version"] - int(task.get("status") == "done"))
        except (KeyError, ValueError):
            valid = False
        for run, state in runs.items():
            for h in state["history"]:
                r = h["receipt"]
                check = h["checks"][-1] if h["checks"] else {}
                latest = (valid and run == task.get("run_id") and h is state["history"][-1]
                          and r["applicability"] == "CURRENT"
                          and binding.get("snapshot_hash") == r["snapshot_hash"]
                          and (check.get("verdict") != "PASS" or task.get("receipt_verified") is True))
                legacy = tasks.get(r.get("review_task"), {})
                review_binding = legacy.get("review_binding", {})
                reports = legacy.get("reviews", {}) if (
                    review_binding.get("target") == task["task_id"] and review_binding.get("run") == run
                    and review_binding.get("snapshot_hash") == r["snapshot_hash"]) else {}
                if r.get("review_reports"):
                    if progress and progress["stale"]:
                        latest = False
                    reports = {e["phase"] for e in r["review_reports"]}
                scope = r.get("snapshot")
                rows.append(dict(
                    version=int(r["task_version"]), automatic=r.get("auto_rework_count", 0),
                    current=latest, stale=r["applicability"] != "CURRENT",
                    scoped=r["scope_applicability"] == "CURRENT",
                    result=check.get("verdict", "PENDING"), plan=plan_view(state["plan"]),
                    provider=provider(state.get("provider")), reviews=len(r.get("review_reports") or reports),
                    blind="blind" in reports, compare="compare" in reports,
                    dev=state.get("development_seconds"), elapsed=check.get("elapsed_seconds"),
                    over=check.get("over_budget", False), retries=r["rework_count"],
                    remaining=len(r["remaining"]), major=len(r["major"]),
                    snapshot=r["snapshot_hash"][:12], files=r["file_count"],
                    snapshot_projects=(len(scope["dependencies"]) if isinstance(scope, dict)
                                       and scope.get("system") is True
                                       and isinstance(scope.get("dependencies"), list) else None),
                    delivery=bool(r["delivery"]), attempts=len(h["checks"]),
                    commands=len(check.get("commands", [])),
                    failed=check.get("commands", []).count(False),
                    items=[dict(name=k if k in CHECKS else None, status=v["status"],
                                evidence=bool(v.get("evidence"))) for k, v in r["items"].items()]))
        if next((t for t in store.get_tasks() if t["task_id"] == task["task_id"]), None) != task:
            raise ValueError("changed")
    return dict(plan=plan_view(task.get("acceptance_plan")), rows=sorted(rows[::-1], key=lambda r: -r["version"]),
                eligible=eligible and not any(r["current"] and r["result"] == "PASS" for r in rows),
                review=progress,
                execution=provider(active.get("provider")), dev=active.get("development_seconds"),
                retries=task.get("rework_count", 0))


def review_progress(store, task, state):
    if not state or not state.get("complexity"):
        return None
    required = review.policy(state)
    history = review.attempts(task)
    recent = review.batch(history)
    reports = review.references(recent)
    stale = False
    if store is not None and recent:
        stale = not review.applicable(store, task, recent[-1]["binding"])
        try:
            for entry in recent:
                if entry["result"] == "done_unverified":
                    review.completed(store, entry)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            stale = True
    return dict(**required, attempts=len(history), stale=stale,
                blind=sum(e["phase"] == "blind" for e in reports),
                compare=any(e["phase"] == "compare" for e in reports),
                running=bool(history and history[-1]["result"] == "running"),
                failed=bool(history and history[-1]["result"] in ("failed", "timeout", "interrupted")))


def remote_summary(snap):
    """Keep activity and route counts without forwarding private free text."""
    snap["decisions"] = []
    snap["config"] = {k: v for k, v in snap["config"].items() if k != "workflow_profile"}
    fields = ("task_id", "owner", "track", "status", "stage", "progress",
              "rework_count", "receipt_verified", "created_at", "updated_at")
    snap["tasks"] = [
        dict({k: task[k] for k in fields if k in task}, title=task.get("task_id", ""))
        for task in snap.get("tasks", [])
    ]
    for rows in (snap.get("dispatches", []), snap.get("gates", []),
                 snap["orbit"].get("events", []), snap.get("sessions", []),
                 snap.get("scheduler_recent", [])):
        for row in rows:
            for key in ("reason", "summary", "label", "workspace", "log_path", "path",
                        "title", "task_title", "project", "project_id", "project_name"):
                row.pop(key, None)
    for node in snap["orbit"].get("nodes", []):
        for sat in node.get("satellites", []):
            sat["label"] = sat.get("id", "")


def memory_view(store, body):
    records = projects.load(store)
    history = []
    active = memory.read(store, records, history=history)

    def key(row):
        return row.get("project_id") or row["scope"]

    if body["view"] == "memory_detail":
        selected = body["project"]
        if not isinstance(selected, str) or not selected:
            raise ValueError()
        rows = []
        current = ((r, "active") for r in active.values())
        for row, status in chain(current, history):
            if key(row) != selected:
                continue
            fields = {k: row[k] for k in ("id", "date", "source", "type", "text", "pinned")}
            rows.append(dict(fields, status=status, state=memory._state(row),
                             priority=row.get("priority", "normal")))
        if not rows and selected not in records and selected != memory.GLOBAL:
            raise ValueError()
        return dict(project=selected, rows=sorted(rows, key=lambda r: r["date"], reverse=True))

    groups = {pid: dict(name=label(item["profile"]["name"]), pins=0, decisions=0,
                        archive=pid, link=projects.status(item), total=0)
              for pid, item in records.items()}

    def group_for(row):
        return groups.setdefault(key(row), dict(name=row["scope"], pins=0, decisions=0, total=0))

    for row in active.values():
        group = group_for(row)
        group["total"] += 1
        group["pins"] += int(row["pinned"])
        group["decisions"] += int(row["type"] == "decision")
    for row, _ in history:
        group = group_for(row)
        group["archived"] = group.get("archived", 0) + 1
    return dict(rows=list(groups.values()))


def project_view(store, body):
    action = body["view"]
    if action == "preview":
        p = acceptance.plan(store, body["title"].strip() + " " + body.get("notes", ""),
                            body.get("project", "").strip() or "default",
                            acceptance_level=body.get("acceptance_level", "auto"),
                            delivery_type=body.get("delivery_type"),
                            budget_minutes=body.get("budget_minutes"))
        return dict(plan=dict(plan_view(p), review_hint=p["review_hint"]))
    if action in ("memory", "memory_detail"):
        return memory_view(store, body)
    if action == "permissions":
        consults = advisor._load(store)["consultations"].values()
        return dict(consults=[dict(id=label(c.get("task_id")), recorded=bool(c.get("authorization")))
                              for c in consults],
                    boundaries=len(store.get_config().get("workflow_profile", {}).get("approval_boundaries", [])),
                    rows=[dict(id=label(d["decision_id"]), options=len(d.get("options") or []), pending=d["status"] == "pending")
                          for d in store.get_decisions()])
    tasks = {t["task_id"]: t for t in store.get_tasks()}
    if action == "receipt":
        return detail(store, tasks[body["id"]], tasks)
    rows = []
    if action not in ("center", "handover"):
        raise ValueError()
    for tid, task in tasks.items():
        if task.get("status") == "archived":
            continue
        if action == "handover":
            history = task.get("handover", [])
            rows.append(dict(id=label(tid), hub=provider(handover.controller(task)),
                             pending=bool(handover.pending(history, task.get("version", 0))),
                             done=task.get("status") == "done"))
        else:
            count = sum(len(r["history"]) for r in task.get("validation", {}).values())
            rows.append(dict(id=label(tid), count=count, review=task.get("status") == "review",
                             done=task.get("status") == "done", planned=bool(task.get("acceptance_plan")),
                             verified=task.get("receipt_verified") is True))
    if action == "handover":
        cfg = load_config(store.data_dir, strict=True, private=True)
        state = cfg.get("_handover", {})
        return dict(rows=rows, hub=provider(cfg["roles"]["hub"]["provider"]),
                    pending=bool(handover.pending(state.get("history", []), state.get("version", 0))))
    return dict(rows=rows)
