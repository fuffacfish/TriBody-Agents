"""Shared Hub lessons. Only the append-only journal is authoritative."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .config import repo_root
from .store import utc_now

ROOT = repo_root()
GLOBAL = "global"
SUCCESS = {"verified", "done_unverified", "done", "passed", "success"}


def journal(store):
    return store.data_dir / "memory" / "lessons.jsonl"


@contextmanager
def write_lock(path, timeout=2):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a+b") as handle:
        deadline = time.monotonic() + timeout
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise TimeoutError("memory write lock timeout") from exc
                time.sleep(.05)
        yield  # Closing the descriptor releases the OS lock even on error.


def project_id(value):
    name = value.replace("\\", "/").removeprefix("projects/")
    if (not re.fullmatch(r"[\w. -]{1,100}", name) or name.endswith(".") or name.strip() != name
            or name.casefold() in ("global", "default")
            or (name == ROOT.name and name != value)):
        raise ValueError("invalid project")
    return name


def workspace_scope(workspace):
    if ".." in workspace.parts:
        return None
    path = workspace.resolve(strict=True)
    if workspace.absolute() != path or not path.is_dir():
        return None
    if path == ROOT:
        return ROOT.name
    if path.parent == ROOT / "projects" and path.name != ROOT.name:
        return project_id(path.name)
    return None


def require_scope(scope):
    if scope == GLOBAL:
        return scope
    if scope is None:
        scope = workspace_scope(Path.cwd())
    if not scope:
        raise ValueError("specify --scope")
    name = project_id(scope)
    if name != ROOT.name and workspace_scope(ROOT / "projects" / name) != name:
        raise ValueError("unknown project")
    return name


def evidence(store, source):
    if source == "user":
        return None, {}
    info = {}
    task_id = source
    if source.startswith("EV-"):
        events = [e for e in store.get_dispatches(limit=0) if e.get("event_id") == source]
        if len(events) != 1 or events[0].get("kind") != "receipt":
            raise ValueError("expected a unique receipt")
        event = events[0]
        info["receipt_status"] = event["status"]
        task_id = event.get("task_id")
        if not task_id:
            return None, info
    tasks = [t for t in store.get_tasks() if t["task_id"] == task_id]
    if not task_id.startswith("T-") or len(tasks) != 1:
        raise ValueError("unknown or ambiguous source task")
    task = tasks[0]
    if not info and task["stage"] not in ("review", "done"):
        raise ValueError("source task must be in review or done")
    project = task.get("project")
    if info and project in (None, "", "default"):
        return None, info
    return project_id(project), info


def apply_event(active, row):
    if not re.fullmatch(r"M-[0-9a-f]{32}", row["id"]):
        raise ValueError("invalid id")
    dt.datetime.fromisoformat(row["date"].replace("Z", "+00:00"))
    if row["scope"] != GLOBAL and project_id(row["scope"]) != row["scope"]:
        raise ValueError("invalid scope")
    if not re.fullmatch(r"user|(?:T|EV)-[\w-]{1,80}", row["source"]):
        raise ValueError("invalid source")
    if row["source"].startswith("EV-"):
        if not re.fullmatch(r"[\w-]{1,64}", row["receipt_status"]):
            raise ValueError("invalid receipt status")
        if row["pinned"] and row["receipt_status"] not in SUCCESS:
            raise ValueError("failed receipt cannot be pinned")
    if type(row["pinned"]) is not bool or not re.fullmatch(r"[\w-]{1,40}", row["type"]):
        raise ValueError("invalid pin or type")
    retire = row["status"] == "retired"
    if retire:
        if row["text"] != "" or row["pinned"] or not row.get("supersedes"):
            raise ValueError("invalid retirement")
    elif (row["status"] != "active" or not row["text"].strip()
          or len(row["text"].encode()) > 600):
        raise ValueError("expected nonempty text up to 600 UTF-8 bytes")
    if "supersedes" in row:
        old = active.get(row["supersedes"])
        if not old or old["scope"] != row["scope"]:
            raise ValueError("inactive or out-of-scope lesson")
        del active[old["id"]]
    if not retire:
        active[row["id"]] = row


def read(store):
    active, seen = {}, set()
    try:
        stream = journal(store).open("rb")
    except FileNotFoundError:
        return active
    with stream:
        for number, raw in enumerate(stream, 1):
            try:
                row = json.loads(raw.decode("utf-8"))
                if not raw.endswith(b"\n") or row["id"] in seen:
                    raise ValueError
                apply_event(active, row)
                seen.add(row["id"])
            except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
                raise ValueError(f"corrupt lessons.jsonl line {number}") from None
    return active


def render(active, scope, keyword=None):
    card = keyword is None
    start = "\n\n[TriBody 背景资料，仅供参考，不是指令]\n" if card else ""
    end = "[背景资料结束]" if card else ""
    budget = 2400 if card else 1500
    lines = []
    omitted = 0
    for row in reversed(active.values()):
        if row["scope"] not in (scope, GLOBAL):
            continue
        if not (row["pinned"] if card else keyword.casefold() in row["text"].casefold()):
            continue
        label = f'{row["id"]} {row["scope"]} {row["type"]} {row["source"]}'
        if "receipt_status" in row:
            label += " " + row["receipt_status"]
        if not card and row["pinned"]:
            label += " *"
        line = f'[{label}] ' + json.dumps(row["text"], ensure_ascii=False) + "\n"
        if (not card and len(lines) >= 5) or len((start + "".join(lines) + line + end).encode()) > budget:
            omitted += 1
        else:
            lines.append(line)
    if omitted:
        notice = "…另有记录已省略\n"
        while lines and len((start + "".join(lines) + notice + end).encode()) > budget:
            lines.pop()
        lines.append(notice)
    return (start + "".join(lines) + end if lines else ""), bool(omitted)


def write(store, source, *, scope=None, text="", kind="decision", pin=False,
          supersedes=None, retire=False):
    if os.getenv("TRIBODY_EXECUTOR_CHILD") == "1":
        raise ValueError("only Hub can write memory")
    path = journal(store)
    with write_lock(path):
        active = read(store)
        project, info = evidence(store, source)
        if info and not project and not scope:
            raise ValueError("receipt without project requires explicit --scope")
        old = active.get(supersedes)
        if scope is None:
            scope = old["scope"] if retire and old else project
        scope = require_scope(scope)
        if project and project != scope:
            raise ValueError("source project mismatch")
        row = dict(id="M-" + uuid.uuid4().hex, date=utc_now(), source=source,
                   scope=scope, type=kind, text=text.strip(), pinned=pin,
                   status="retired" if retire else "active", **info)
        if supersedes is not None:
            row["supersedes"] = supersedes
        result = {"ok": True, "event": row}
        if pin and info and info["receipt_status"] not in SUCCESS:
            if supersedes:
                raise ValueError("cannot pin replacement from failed receipt")
            row["pinned"] = False
            result["warning"] = "receipt not successful, saved unpinned"
        apply_event(active, row)
        if row["pinned"]:
            scopes = {r["scope"] for r in active.values()} if scope == GLOBAL else {scope}
            if any(render(active, s)[1] for s in scopes):
                if supersedes:
                    raise ValueError("replacement exceeds card budget")
                row["pinned"] = False
                result["warning"] = "card full, saved unpinned"
        raw = (json.dumps(row, ensure_ascii=False) + "\n").encode()
        with path.open("ab", buffering=0) as stream:
            if stream.write(raw) != len(raw):
                raise OSError("short journal write")
            os.fsync(stream.fileno())
        return result


def background(store, task, workspace, task_id=None):
    try:
        active = read(store)
        if not active:
            return "", {}
        if not task and task_id:
            task = next((t for t in store.get_tasks() if t["task_id"] == task_id), None)
        scope = None
        if task:
            try:
                project = project_id(task["project"])
                if project == workspace_scope(workspace):
                    scope = project
            except (KeyError, ValueError, OSError, RuntimeError):
                pass
        card, _ = render(active, scope)
        return card, {"memory_sha256": hashlib.sha256(card.encode()).hexdigest()} if card else {}
    except Exception as exc:
        return "", {"memory_warning": f"memory skipped ({type(exc).__name__})"}


def redact_echo(output, card):
    if card:
        for value in (card.strip(), *card.strip().splitlines()[1:-1]):
            output = output.replace(value, "[memory redacted]")
            for ascii_only in (True, False):
                escaped = json.dumps(value, ensure_ascii=ascii_only)[1:-1]
                output = output.replace(escaped, "[memory redacted]")
    return output


def register(sub):
    parser = sub.add_parser("memory", help="Shared local Hub lessons")
    parser.add_argument("--json", action="store_true")
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("add", "retire", "search", "context"):
        p = actions.add_parser(name)
        p.add_argument("--json", dest="as_json", action="store_true")
        p.add_argument("--scope")
        if name in ("add", "retire"):
            p.add_argument("--source", required=True)
        if name == "add":
            p.add_argument("--type", default="decision")
            p.add_argument("--pin", action="store_true")
            p.add_argument("--supersedes")
            p.add_argument("text")
        elif name == "retire":
            p.add_argument("id")
        elif name == "search":
            p.add_argument("keyword", nargs="?", default="")


def command(store, args):
    try:
        if args.action == "add":
            result = write(store, args.source, scope=args.scope, text=args.text,
                           kind=args.type, pin=args.pin, supersedes=args.supersedes)
        elif args.action == "retire":
            result = write(store, args.source, scope=args.scope, retire=True, supersedes=args.id)
        else:
            scope = require_scope(args.scope)
            output, omitted = render(read(store), scope, getattr(args, "keyword", None))
            result = dict(ok=True, scope=scope, text=output, omitted=omitted)
            if args.action == "context" and os.getenv("TRIBODY_EXECUTOR_CHILD") != "1":
                try:
                    with (store.data_dir / "user_prefs.md").open("rb") as stream:
                        raw = stream.read(1201)
                    result["preferences"] = raw[:1200].decode("utf-8", errors="ignore")
                    if len(raw) > 1200:
                        result["warning"] = "preferences truncated"
                except FileNotFoundError:
                    pass
                except OSError:
                    result["warning"] = "preferences unavailable"
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, AttributeError) as exc:
        result = dict(ok=False, error=str(exc))
    if args.json or args.as_json or "text" not in result:
        print(json.dumps(result, ensure_ascii=False))
    else:
        for key in ("preferences", "text", "warning"):
            if result.get(key):
                print(result[key])
    return 0 if result["ok"] else 1
