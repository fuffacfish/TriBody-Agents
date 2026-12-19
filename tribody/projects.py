"""Local identities. Only a verified current directory or ID is a live selector."""
from __future__ import annotations

import json
import os
import re
import uuid

from . import memory
from .config import _atomic_write_json
from .store import utc_now

ID = re.compile(r"P-[0-9a-f]{32}")
FIELDS = ("name", "goal", "architecture", "constraints", "current")


def _path(store):
    return store.data_dir / "memory" / "projects.json"


def directory(scope):
    root = memory.ROOT
    return root if scope == root.name else root / "projects" / scope


def identity(scope):
    path = directory(memory.project_id(scope))
    if memory.workspace_scope(path) != scope:
        raise ValueError("not a canonical project directory")
    return directory_identity(path)


def directory_identity(path):
    stat = path.stat()
    if not stat.st_ino:
        raise ValueError("filesystem has no stable directory identity")
    return [stat.st_dev, stat.st_ino, getattr(stat, "st_birthtime_ns", None)]


def _validate(records):
    current, identities, legacy = set(), set(), set()
    for pid, item in records.items():
        if not ID.fullmatch(pid) or item["project_id"] != pid:
            raise ValueError("invalid project ID")
        key = tuple(item["identity"])
        if len(key) != 3 or key in identities:
            raise ValueError("invalid or duplicate directory identity")
        identities.add(key)
        scope = item["scope"]
        if scope.casefold() in current:
            raise ValueError("duplicate project scope")
        current.add(scope.casefold())
        if not isinstance(item["history"], list):
            raise ValueError("invalid project history")
        original = item["legacy_scope"]
        if original is not None:
            if original != scopes(item)[0] or original.casefold() in legacy:
                raise ValueError("ambiguous legacy ownership")
            legacy.add(original.casefold())
        for revision in [*item["history"], item]:
            name = revision["scope"]
            if memory.project_id(name) != name or (name == memory.ROOT.name) != (scope == memory.ROOT.name):
                raise ValueError("invalid project alias")
            _profile(revision["profile"])


def _profile(profile):
    if (set(profile) - set(FIELDS) or not profile.get("name")
            or any(not isinstance(v, str) or len(v.encode()) > 4096 for v in profile.values())):
        raise ValueError("invalid profile (name required, 4096 UTF-8 bytes per field)")


def load(store):
    try:
        records = json.loads(_path(store).read_text(encoding="utf-8"))
        _validate(records)
        return records
    except FileNotFoundError:
        return {}
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        raise ValueError("corrupt project registry") from None


def scopes(item):
    return [revision["scope"] for revision in item["history"]] + [item["scope"]]


def owner(records, scope, pid=None):
    """Resolve historical rows. Only the original registration owns untagged data."""
    if pid is not None:
        if pid not in records or scope not in scopes(records[pid]):
            raise ValueError("project ID/scope mismatch")
        return records[pid]
    return next((item for item in records.values() if item["legacy_scope"] == scope), None)


def status(item):
    try:
        return "linked" if identity(item["scope"]) == item["identity"] else "replaced"
    except FileNotFoundError:
        return "missing"
    except (OSError, ValueError, RuntimeError):
        return "invalid"


def resolve(store, selector, *, records=None, linked=True):
    """Return registered record or None for a free name. Never follow old aliases."""
    records = load(store) if records is None else records
    if ID.fullmatch(selector):
        if selector not in records:
            raise ValueError("unknown project ID")
        item = records[selector]
    else:
        scope = memory.project_id(selector)
        item = next((r for r in records.values() if r["scope"] == scope), None)
        if not item:
            if any(scope.casefold() == old.casefold() for r in records.values() for old in scopes(r)):
                raise ValueError("reserved former scope; register new directory explicitly")
            if records and directory(scope).is_dir():
                key = identity(scope)
                if any(r["identity"] == key for r in records.values()):
                    raise ValueError("unconfirmed project move")
            return None
    if linked and status(item) != "linked":
        raise ValueError("project disconnected or replaced")
    return item


def bind_task(store, project):
    """Keep arbitrary legacy labels usable; attach ID only to a verified project."""
    if not ID.fullmatch(project):
        try:
            memory.project_id(project)
        except ValueError:
            return {"project": project}
    item = resolve(store, project)
    if not item:
        return {"project": project}
    return {"project": item["scope"], "project_id": item["project_id"]}


def task_record(records, task):
    scope = memory.project_id(task["project"])
    item = owner(records, scope, task.get("project_id"))
    if not item and any(scope.casefold() == old.casefold() for r in records.values() for old in scopes(r)):
        raise ValueError("ambiguous historical task")
    if item and task.get("workspace") and task["workspace"] not in {str(directory(s)) for s in scopes(item)}:
        raise ValueError("foreign task workspace")
    return item


def _legacy_names(store):
    for task in store._task_rows():
        if task.get("project_id"):
            continue
        try:
            yield memory.project_id(task.get("project", "default"))
        except (ValueError, AttributeError):
            continue
    for row in memory.read(store).values():
        if row["scope"] != memory.GLOBAL and not row.get("project_id"):
            yield row["scope"]


def change(store, action, selector, *, target=None, confirm=False, **fields):
    if os.getenv("TRIBODY_EXECUTOR_CHILD") == "1":
        raise ValueError("only Hub can write projects")
    # Same lock as the lesson journal so move and lesson append cannot interleave.
    from .quota_policy import writer
    with memory.write_lock(memory.journal(store)), writer(store.tasks_path, blocking=True):
        records = load(store)
        if action == "register":
            scope = memory.project_id(selector)
            key = identity(scope)
            if any(r["scope"].casefold() == scope.casefold() or r["identity"] == key for r in records.values()):
                raise ValueError("already bound; use move for a renamed directory")
            pid = "P-" + uuid.uuid4().hex
            reused = any(scope.casefold() == old.casefold() for r in records.values() for old in scopes(r))
            item = dict(project_id=pid, identity=key, scope=scope, history=[],
                        legacy_scope=None if reused else scope, profile={"name": scope})
            records[pid] = item
        else:
            move = action == "move"
            if action not in ("update", "move") or (move and (confirm is not True or not ID.fullmatch(selector))):
                raise ValueError("move requires permanent ID and --confirm")
            item = resolve(store, selector, records=records, linked=not move)
            if not item:
                raise ValueError("unregistered project")
            item["history"].append({k: item[k] for k in ("scope", "profile", "updated_at")})
            if move:
                scope = memory.project_id(target)
                if memory.ROOT.name in (scope, item["scope"]):
                    raise ValueError("cannot move root")
                try:
                    directory(item["scope"]).lstat()
                except FileNotFoundError:
                    pass
                else:
                    raise ValueError("old directory still exists")
                if identity(scope) != item["identity"]:
                    raise ValueError("different directory identity")
                if any(scope.casefold() == old.casefold() for r in records.values() if r is not item for old in scopes(r)):
                    raise ValueError("conflicting alias")
                if scope not in scopes(item) and any(n.casefold() == scope.casefold() for n in _legacy_names(store)):
                    raise ValueError("target has unrelated legacy records")
                item["scope"] = scope
            elif not fields:
                raise ValueError("specify at least one profile field")
        item["profile"] = {**item["profile"], **fields}
        item["updated_at"] = utc_now()
        _validate(records)
        _atomic_write_json(_path(store), records)
        return item


def preview(store):
    records = load(store)
    root = memory.ROOT
    directories, conflicts, tasks, lost = [], [], [], []
    base = root / "projects"
    paths = [root]
    if (base.is_dir() and base.resolve() == base and not base.is_symlink()
            and not getattr(base, "is_junction", lambda: False)()):
        paths.extend(sorted(p for p in base.iterdir() if p.is_dir() or p.is_symlink()))
    elif base.exists() or base.is_symlink():
        conflicts.append("invalid projects directory")
    for path in paths:
        try:
            if memory.workspace_scope(path) != path.name:
                raise ValueError("invalid directory")
            key = identity(path.name)
            candidate = next((r for r in records.values() if r["identity"] == key), None)
            row = {"scope": path.name}
            directories.append(row)
            if candidate and candidate["scope"] != path.name:
                row["possible_move"] = candidate["project_id"]
                conflicts.append("unconfirmed move: " + path.name)
                continue
            item = resolve(store, path.name, records=records)
            if item:
                row["project_id"] = item["project_id"]
        except (OSError, ValueError, RuntimeError):
            conflicts.append("invalid or ambiguous: " + path.name)
            if directories and directories[-1]["scope"] == path.name:
                directories[-1]["ambiguous"] = True
    for item in records.values():
        if status(item) != "linked":
            conflicts.append("disconnected: " + item["project_id"])
    live = {r["scope"] for r in directories if "possible_move" not in r and not r.get("ambiguous")}
    for task in store.get_tasks():
        label = task.get("project", "default")
        row = dict(task_id=task.get("task_id"), project=label)
        try:
            item = task_record(records, task)
            name = item["scope"] if item else memory.project_id(label)
            row["scope"] = name
            if item:
                row["project_id"] = item["project_id"]
            if name not in live or (item and status(item) != "linked"):
                raise ValueError
        except (KeyError, AttributeError, TypeError, ValueError):
            row["unresolved"] = True
            if label != "default":
                conflicts.append("unresolved task: " + str(row["task_id"]))
        if not task.get("project_id") or row.get("unresolved"):
            tasks.append(row)
    for lesson in memory.read(store, records).values():
        scope = lesson["scope"]
        if scope != memory.GLOBAL and (scope not in live or (
                lesson.get("project_id") and status(records[lesson["project_id"]]) != "linked")):
            lost.append({"id": lesson["id"], "scope": scope})
    return dict(directories=directories, legacy_or_unresolved_tasks=tasks, lost_lessons=lost, conflicts=conflicts)


def register(sub):
    parser = sub.add_parser("project", help="Local project registry")
    parser.add_argument("--json", action="store_true")
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("list", "preview", "show", "register", "update", "move"):
        p = actions.add_parser(action)
        p.add_argument("--json", action="store_true")
        if action not in ("list", "preview"):
            p.add_argument("selector", help="directory name or permanent ID (move requires ID)")
        if action in ("register", "update"):
            for field in FIELDS:
                p.add_argument("--" + field)
        if action == "move":
            p.add_argument("target", help="new direct child directory name")
            p.add_argument("--confirm", action="store_true", required=True)


def command(store, args):
    try:
        if args.action == "preview":
            result = preview(store)
        elif args.action == "list":
            result = {"projects": [dict(project_id=r["project_id"], scope=r["scope"],
                                        name=r["profile"]["name"], status=status(r)) for r in load(store).values()]}
        else:
            if args.action == "show":
                item = resolve(store, args.selector, linked=False)
                if not item:
                    raise ValueError("unregistered project")
            else:
                fields = {k: v for k, v in vars(args).items() if k in FIELDS and v is not None}
                item = change(store, args.action, args.selector, target=getattr(args, "target", None),
                              confirm=getattr(args, "confirm", False), **fields)
            result = {"project": item, "status": status(item)}
        result["ok"] = True
    except (ValueError, OSError, RuntimeError, TypeError, KeyError, AttributeError) as exc:
        result = {"ok": False, "error": str(exc)}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1
