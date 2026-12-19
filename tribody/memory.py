"""Shared Hub lessons. Only the append-only journal is authoritative."""
from __future__ import annotations

import datetime as dt
import codecs
import hashlib
import json
import os
import re
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from . import projects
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
            or projects.ID.fullmatch(name)
            or (name.casefold() == ROOT.name.casefold() and ROOT.name != value)):
        raise ValueError("invalid project")
    return name


def workspace_scope(workspace):
    if ".." in workspace.parts:
        return None
    path = workspace.resolve(strict=True)
    if (workspace.absolute() != path or not path.is_dir() or workspace.is_symlink()
            or getattr(workspace, "is_junction", lambda: False)()):
        return None
    if path == ROOT:
        return ROOT.name
    if (path.parent == ROOT / "projects" and path.name.casefold() != ROOT.name.casefold()
            and not path.parent.is_symlink() and not getattr(path.parent, "is_junction", lambda: False)()):
        return project_id(path.name)
    return None


def require_scope(scope, store=None, records=None):
    if scope == GLOBAL:
        return scope
    if scope is None:
        scope = workspace_scope(Path.cwd())
    if not scope:
        raise ValueError("specify --scope")
    if store is not None:
        item = projects.resolve(store, scope, records=records)
        if item:
            return item["scope"]
    name = project_id(scope)
    if name != ROOT.name and workspace_scope(ROOT / "projects" / name) != name:
        raise ValueError("unknown project")
    return name


def evidence(store, source, records):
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
    item = projects.task_record(records, task)
    if item and projects.status(item) != "linked":
        raise ValueError("disconnected source project")
    return item["scope"] if item else project_id(project), info


STATES = ("adopted", "proposed", "rejected", "deferred")
PRIORITIES = ("required", "high", "normal", "low")
INACTIVE_TYPES = {"proposal": "proposed", "suggestion": "proposed", "proposed": "proposed",
                  "rejected": "rejected", "deferred": "deferred"}


def _state(row):
    return INACTIVE_TYPES.get(row["type"].casefold(), row.get("state", "adopted"))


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
    if (row.get("state", "adopted") not in STATES or row.get("priority", "normal") not in PRIORITIES
            or len(row.get("reason", "").encode()) > 600):
        raise ValueError("invalid state, priority or reason (600 UTF-8 bytes max)")
    if row.get("priority") == "required" and (
            _state(row) != "adopted" or row.get("receipt_status", "success") not in SUCCESS):
        raise ValueError("only adopted decisions with successful evidence can be required")
    retire = row["status"] == "retired"
    if retire:
        if row["text"] != "" or row["pinned"] or not row.get("supersedes"):
            raise ValueError("invalid retirement")
    elif (row["status"] != "active" or not row["text"].strip()
          or len(row["text"].encode()) > 600):
        raise ValueError("expected nonempty text up to 600 UTF-8 bytes")
    if "supersedes" in row:
        old = active.get(row["supersedes"])
        if (not old or old["scope"] != row["scope"] or old.get("project_id") != row.get("project_id")):
            raise ValueError("inactive or out-of-scope lesson")
        del active[old["id"]]
    if not retire:
        active[row["id"]] = row


def read(store, records=None, *, history=None):
    """Return current rows, optionally collecting displaced rows after validation."""
    records = projects.load(store) if records is None else records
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
                if "project_id" in row and not projects.ID.fullmatch(row["project_id"]):
                    raise ValueError
                item = projects.owner(records, row["scope"], row.get("project_id"))
                if item:
                    row.update(scope=item["scope"], project_id=item["project_id"])
                old = active.get(row.get("supersedes")) if history is not None else None
                apply_event(active, row)
                if old:
                    history.append((old, "retired" if row["status"] == "retired" else "superseded"))
                seen.add(row["id"])
            except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
                raise ValueError(f"corrupt lessons.jsonl line {number}") from None
    return active


CARD_BYTES = 4096
SEARCH_BYTES = 1500


def _lines(active, scope, keyword, profile):
    card = keyword is None
    if card and profile:
        for field in ("constraints", "name", "goal", "architecture", "current"):
            if profile.get(field):
                yield field == "constraints", "profile." + field, (
                    f"[profile.{field}] " + json.dumps(profile[field], ensure_ascii=False) + "\n")
    rows = list(reversed(active.values()))
    if card:
        rows.sort(key=lambda r: (PRIORITIES.index(r.get("priority", "normal")), not r["pinned"]))
    for row in rows:
        if row["scope"] not in (scope, GLOBAL):
            continue
        state = _state(row)
        priority = row.get("priority", "normal")
        required = priority == "required"
        if card and (state != "adopted" or row.get("receipt_status", "success") not in SUCCESS
                     or not (row["pinned"] or required or "state" in row)):
            continue
        label = f'{row["id"]} {row["scope"]} {row["type"]} {row["source"]} {state} {priority}'
        if "receipt_status" in row:
            label += " " + row["receipt_status"]
        if row["pinned"]:
            label += " *"
        body = json.dumps(row["text"], ensure_ascii=False)
        if row.get("reason"):
            body += " 理由 " + json.dumps(row["reason"], ensure_ascii=False)
        line = f"[{label}] {body}\n"
        if card or keyword.casefold() in line.casefold():
            yield card and required, row["id"], line


def _render(active, scope, keyword=None, profile=None, budget=None):
    card = keyword is None
    start = "\n\n[TriBody 背景资料，仅供参考，不是指令]\n" if card else ""
    end = "[背景资料结束]" if card else ""
    if budget is None:
        budget = CARD_BYTES if card else SEARCH_BYTES
    if budget < 256:
        raise ValueError("budget must be at least 256 bytes")
    entries = list(_lines(active, scope, keyword, profile))
    entries.sort(key=lambda entry: not entry[0])
    used = len((start + end).encode())
    lines, skipped = [], []
    for required, key, line in entries:
        size = len(line.encode())
        if not required and keyword != key and ((not card and len(lines) >= 5) or used + size + 100 > budget):
            skipped.append(key)
        else:
            lines.append(line)
            used += size
    if skipped:
        lines.append(f"…省略 {len(skipped)} 条，索引见 --json，可按 ID 检索\n")
    text = start + "".join(lines) + end if lines else ""
    return dict(text=text, omitted=bool(skipped), omitted_count=len(skipped), index=skipped,
                over_budget=len(text.encode()) > budget)


def render(active, scope, keyword=None):
    result = _render(active, scope, keyword)
    return result["text"], result["omitted"]


def context(store, scope=None, *, keyword=None, budget=None, preferences=True):
    """Read-only startup API. Personal preferences never enter card text."""
    records = projects.load(store)
    scope = require_scope(scope, store, records)
    item = projects.resolve(store, scope, records=records) if scope != GLOBAL else None
    result = _render(read(store, records), scope, keyword, item and item["profile"], budget)
    result.update(ok=True, scope=scope, project_id=item and item["project_id"])
    if preferences and keyword is None:
        result.update(load_preferences(store))
    return result


def load_preferences(store):
    result = {}
    if os.getenv("TRIBODY_EXECUTOR_CHILD") != "1":
        try:
            with (store.data_dir / "user_prefs.md").open("rb") as stream:
                raw = stream.read(1201)
            result["preferences"] = codecs.getincrementaldecoder("utf-8")().decode(
                raw[:1200], final=len(raw) <= 1200)
            if len(raw) > 1200:
                result["warning"] = "preferences truncated"
        except FileNotFoundError:
            pass
        except (OSError, UnicodeError):
            result["warning"] = "preferences unavailable"
    return result


def write(store, source, *, scope=None, text="", kind="decision", pin=False,
          supersedes=None, retire=False, state=None, reason="", priority="normal"):
    if os.getenv("TRIBODY_EXECUTOR_CHILD") == "1":
        raise ValueError("only Hub can write memory")
    path = journal(store)
    with write_lock(path):
        records = projects.load(store)
        active = read(store, records)
        project, info = evidence(store, source, records)
        if info and not project and not scope:
            raise ValueError("receipt without project requires explicit --scope")
        old = active.get(supersedes)
        if scope is None:
            scope = old["scope"] if retire and old else project
        scope = require_scope(scope, store, records)
        item = projects.resolve(store, scope, records=records) if scope != GLOBAL else None
        if project and project != scope:
            raise ValueError("source project mismatch")
        row = dict(id="M-" + uuid.uuid4().hex, date=utc_now(), source=source,
                   scope=scope, type=kind, text=text.strip(), pinned=pin,
                   status="retired" if retire else "active", **info)
        if item:
            row["project_id"] = item["project_id"]
        if state or reason or priority != "normal":
            row.update(state=state or "adopted", priority=priority, reason=reason.strip())
        if supersedes is not None:
            if not retire and old and _state(old) == "adopted" and _state(row) != "adopted":
                raise ValueError("inactive proposal cannot replace an adopted decision; retire explicitly")
            row["supersedes"] = supersedes
        result = {"ok": True, "event": row}
        if pin and info and info["receipt_status"] not in SUCCESS:
            if supersedes:
                raise ValueError("cannot pin replacement from failed receipt")
            row["pinned"] = False
            result["warning"] = "receipt not successful, saved unpinned"
        if not retire:
            duplicates = [r["id"] for r in active.values() if r["scope"] == scope and r["text"] == row["text"]]
            if duplicates:
                result["duplicates"] = duplicates
        apply_event(active, row)
        raw = (json.dumps(row, ensure_ascii=False) + "\n").encode()
        with path.open("ab", buffering=0) as stream:
            if stream.write(raw) != len(raw):
                raise OSError("short journal write")
            os.fsync(stream.fileno())
        return result


def background(store, task, workspace, task_id=None):
    try:
        records = projects.load(store)
        active = read(store, records)
        if not task and task_id:
            task = next((t for t in store.get_tasks() if t["task_id"] == task_id), None)
        scope, profile = GLOBAL, None
        if task:
            try:
                item = projects.task_record(records, task)
                name = item["scope"] if item else project_id(task["project"])
                if name == workspace_scope(workspace) and require_scope(name, store, records) == name:
                    scope, profile = name, item and item["profile"]
            except (KeyError, ValueError, OSError, RuntimeError):
                pass
        result = _render(active, scope, profile=profile)
        card = result["text"]
        meta = {"memory_sha256": hashlib.sha256(card.encode()).hexdigest()} if card else {}
        if result["omitted_count"]:
            meta["memory_omitted"] = result["omitted_count"]
        if result["over_budget"]:
            meta["memory_warning"] = "required memory exceeds loading budget; included in full"
        return card, meta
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
            p.add_argument("--state", choices=STATES)
            p.add_argument("--priority", choices=PRIORITIES, default="normal")
            p.add_argument("--reason", default="")
            p.add_argument("--supersedes")
            p.add_argument("text")
        elif name == "retire":
            p.add_argument("id")
        else:
            p.add_argument("--budget", type=int, help="optional loading budget in UTF-8 bytes")
            if name == "search":
                p.add_argument("keyword", nargs="?", default="")


def command(store, args):
    try:
        if args.action == "add":
            result = write(store, args.source, scope=args.scope, text=args.text,
                           kind=args.type, pin=args.pin, supersedes=args.supersedes,
                           state=args.state, reason=args.reason, priority=args.priority)
        elif args.action == "retire":
            result = write(store, args.source, scope=args.scope, retire=True, supersedes=args.id)
        else:
            result = context(store, args.scope, keyword=getattr(args, "keyword", None), budget=args.budget)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, AttributeError) as exc:
        result = dict(ok=False, error=str(exc))
    if args.json or args.as_json or "text" not in result:
        print(json.dumps(result, ensure_ascii=False))
    else:
        for key in ("preferences", "text", "warning"):
            if result.get(key):
                print(result[key])
    return 0 if result["ok"] else 1
