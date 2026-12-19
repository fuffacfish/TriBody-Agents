"""Local, versioned Hub handover. Client declarations are not authentication."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from .config import HUB_PROVIDERS, deep_merge, edit_config, hub_patch, load_config
from .store import utc_now

FIELDS = ("goal", "boundaries", "decisions", "progress", "pending", "evidence", "risks", "next")


def active(task):
    return _latest_confirmed(task.get("handover", []))


def _latest_confirmed(history):
    return next((row for row in reversed(history) if row["action"] == "confirm"), None)


def controller(task):
    row = active(task)
    return row["to"] if row else task.get("hub_provider", "Gemini")


def require_control(task, client, version):
    """Legacy callers may omit identity only until the first confirmed transfer."""
    if task.get("status") == "archived":
        raise ValueError("task_archived")
    if version is not None and (type(version) is not int or version != task.get("version", 0)):
        raise ValueError("stale_task_version")
    if client is not None and client != controller(task):
        raise ValueError("wrong_task_controller")
    from .review import attempts
    reviewed = attempts(task)
    if reviewed and (client not in HUB_PROVIDERS or version is None
                     or os.getenv("TRIBODY_EXECUTOR_CHILD") == "1"):
        raise ValueError("review_requires_client_and_version")
    if active(task):
        if (client not in HUB_PROVIDERS or version is None or
                os.getenv("TRIBODY_EXECUTOR_CHILD") == "1"):
            raise ValueError("handover_requires_client_and_version")
    if client is not None:
        from .startup import require_rules
        require_rules()


def register(sub):
    actions = sub.add_parser("handover", help="Preview, prepare, confirm or cancel a Hub change").add_subparsers(
        dest="action", required=True)
    for name in ("preview", "history", "prepare", "confirm", "cancel"):
        cmd = actions.add_parser(name)
        selector = cmd.add_mutually_exclusive_group(required=True)
        selector.add_argument("--task-id")
        selector.add_argument("--default", action="store_true", help="Change the default for future tasks only")
        cmd.add_argument("--json", action="store_true")
        if name in ("preview", "history"):
            continue
        cmd.add_argument("--client", choices=HUB_PROVIDERS, required=True)
        cmd.add_argument("--to", choices=HUB_PROVIDERS, required=True)
        cmd.add_argument("--expected-version", type=int, required=True)
        if name == "prepare":
            cmd.add_argument("--file", type=Path, help="UTF-8 JSON work sheet (required for task transfer)")
        else:
            cmd.add_argument("--digest", required=True, help="SHA-256 shown in preview")


def _sheet(path):
    from .startup import redact
    if not path:
        raise ValueError("task_sheet_required")
    try:
        item = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        raise ValueError("unreadable_sheet") from None
    if (not isinstance(item, dict) or set(item) != set(FIELDS)
            or any(not isinstance(v, str) or not v.strip() or len(v.encode()) > 4096
                   or redact(v) != v for v in item.values())):
        raise ValueError("expected_safe_nonempty_fields: " + ", ".join(FIELDS))
    return item


def _digest(row):
    return hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()


def task_view(task):
    return dict(task_id=task["task_id"], title=task.get("title"), project=task.get("project"),
                project_id=task.get("project_id"), version=task.get("version", 0),
                status=task.get("status"), stage=task.get("stage"), progress=task.get("progress"),
                run_id=task.get("run_id"), run_result=task.get("run_result"),
                running=bool(task.get("active_run_id") or task.get("run_result") == "running"),
                receipt_verified=task.get("receipt_verified") is True,
                hub_provider=task.get("hub_provider", "Gemini"), controller=controller(task),
                executor_mode=task.get("executor_mode", "Codex"))


def pending(history, version):
    if history and history[-1]["action"] == "prepare" and history[-1]["version"] == version:
        return history[-1]
    return None


def _view(args, info, history):
    draft = pending(history, info["version"])
    result = dict(ok=True, mode="default" if args.default else "task", **info,
                  pending=draft, digest=_digest(draft) if draft else None,
                  active=_latest_confirmed(history))
    if args.action == "history":
        result["history"] = history
    return result


def _change(args, info, history, sheet):
    version = info["version"]
    if version != args.expected_version:
        raise ValueError("stale_handover_version")
    if info["controller"] != args.client or args.to == args.client:
        raise ValueError("invalid_handover_controller_or_target")
    if info.get("running") or info.get("status") == "done":
        raise ValueError("task_running_or_done")
    row = dict(action=args.action, at=utc_now(), version=version + 1,
               mode="default" if args.default else "task", source=args.client, to=args.to)
    if args.action == "prepare":
        row.update(snapshot=info.copy(), work=sheet)
    else:
        draft = pending(history, version)
        if (not draft or draft["to"] != args.to or args.digest != _digest(draft)
                or draft["snapshot"] != dict(info, version=version - 1)):
            raise ValueError("stale_or_changed_preview")
        row.update(digest=args.digest, work=draft["work"])
    history.append(row)
    info["version"] += 1
    if args.action == "confirm":
        info["controller"] = args.to
    return _view(args, info, history)


def _default_info(config, state):
    return dict(controller=config["roles"]["hub"]["provider"], version=state.get("version", 0),
                executor_mode=config.get("executor_mode", "Codex"), lane=config["lane"])


def execute(store, args):
    if os.getenv("TRIBODY_EXECUTOR_CHILD") == "1":
        raise ValueError("executor_handover_disabled")
    if args.action in ("preview", "history"):
        if args.default:
            config = load_config(store.data_dir, strict=True, private=True)
            state = config.get("_handover", {})
            return _view(args, _default_info(config, state), state.get("history", []))
        tasks = [t for t in store.get_tasks() if t.get("task_id") == args.task_id]
        if len(tasks) != 1:
            raise ValueError("unknown_or_duplicate_task")
        return _view(args, task_view(tasks[0]), tasks[0].get("handover", []))

    if args.default:
        from .startup import require_rules
        require_rules()
        if getattr(args, "file", None):
            raise ValueError("default_switch_has_no_task_sheet")
        with edit_config(store.data_dir) as (config, state):
            patch = hub_patch(config, args.to)
            state.setdefault("version", 0)
            result = _change(args, _default_info(config, state), state.setdefault("history", []), None)
            if args.action == "confirm":
                config.update(deep_merge(config, patch))
            return result

    sheet = _sheet(args.file) if args.action == "prepare" else None
    with store._edit_task(args.task_id, args.expected_version, client=args.client) as task:
        result = _change(args, task_view(task), task.setdefault("handover", []), sheet)
        if args.action == "confirm":
            store._invalidate(task)
            result["receipt_verified"] = False
        elif task.get("receipt_binding"):
            # A draft/cancellation changes no execution facts. Preserve a current receipt.
            binding = task["receipt_binding"]
            if binding["task_version"] == args.expected_version:
                binding["task_version"] += 1
        return result


def command(store, args):
    from .startup import redact
    try:
        out = execute(store, args)
    except (OSError, KeyError, TypeError, AttributeError, RuntimeError, json.JSONDecodeError):
        out = dict(ok=False, error="handover_data_unavailable")
    except ValueError as exc:
        out = dict(ok=False, error=str(exc))
    print(json.dumps(redact(out), ensure_ascii=False, indent=2))
    return 0 if out["ok"] else 1
