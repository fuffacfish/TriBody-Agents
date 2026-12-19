"""Run-pinned acceptance ledger. Only the store's versioned task writer mutates it."""
from copy import deepcopy
import hashlib
from pathlib import Path
import re
import stat
import time
import uuid

from . import preflight, review, snapshots
from .store import utc_now
from .verify import _digest, _reviewable, record_hash, record_schema, run_fields


def require(ok):
    if not ok:
        raise ValueError("invalid_acceptance")


def freeze_snapshot(root, execution, store):
    before = {}
    execution = deepcopy(execution)
    if "snapshot" not in execution:
        execution["snapshot"] = snapshots.policy(root, execution.pop("snapshot_dependencies", None), store)
    execution["snapshot_digest"] = _digest(execution["snapshot"])
    digest, _ = record_hash(root, execution, store, before)
    if ("dependency_hash" in execution
            and execution["dependency_hash"] != snapshots.dependency_hash(execution["snapshot"], before)):
        raise ValueError("plan_mismatch")
    return execution, digest, before


def freeze(task, root, run, execution, store):
    plan = deepcopy(task["acceptance_plan"])
    execution, digest, before = freeze_snapshot(root, execution, store)
    runs = task.setdefault("validation", {})
    require(run not in runs)
    runs[run] = dict(**execution, plan=plan, plan_version=_digest(plan), before=before,
                     before_hash=digest, started=time.time(), history=[], deliveries={})


def finish(task, run):
    state = task["validation"][run]
    state["development_seconds"] = max(0, time.time() - state["started"])


def current(task):
    return task["validation"][task["run_id"]]


def require_plan(task):
    if _digest(task["acceptance_plan"]) != current(task)["plan_version"]:
        raise ValueError("acceptance_plan_changed: redispatch and verify against the updated plan")


def anchor(task, previous=None):
    require_plan(task)
    # Legacy 4B signed an integer task version. Preserve it verbatim only
    # when checking an existing binding; run, snapshot and files still match separately.
    if type(previous) is int and 0 < previous <= task["version"]:
        return previous
    return _digest(dict(target=task["task_id"], run=task["run_id"],
                        run_version=task["run_version"], plan=current(task)["plan_version"]))


def advance(task):
    state = current(task)
    state["anchor"] = anchor(task)


def selected(store, root, names):
    require(isinstance(names, list) and names)
    files = {}
    for name in names:
        require(isinstance(name, str) and name and "\\" not in name
                and Path(name).as_posix() == name and not preflight._target(root, store.data_dir, name, False))
        require(all(not p.startswith(".") and p.casefold() not in
                    {"data", "projects", "logs", "runs", "agents.md", "tasks.json", "preferences.json",
                     "auth.json", "credentials", "secrets", "node_modules", "venv", "__pycache__"}
                    and not p.casefold().startswith(("config", "credentials.", "secrets.", "settings."))
                    for p in Path(name).parts))
        require(Path(name).suffix.lower() not in {".log", ".jsonl", ".db", ".sqlite", ".pfx", ".ini",
                                                  ".toml", ".tmp", ".pyc", ".pyo", ".env"})
        require(name.casefold() not in {k.casefold() for k in files})
        files[name] = (root / name).read_bytes()
    return files


def hashes(files):
    return {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}


def copy_files(root, files, readonly=False):
    for name, raw in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        require(path.parent.resolve() == path.parent)
        with path.open("xb") as stream:
            stream.write(raw)
        if readonly:
            path.chmod(0o444)


def location(store, key):
    require(re.fullmatch("[a-f0-9]{32}", key))
    path = store.data_dir.absolute() / "deliveries" / key
    require(path.resolve() == path)
    for part in (path.parent, path):
        if part.exists() or part.is_symlink():
            plain(part)
    return path


def plain(path):
    info = path.lstat()
    require(not stat.S_ISLNK(info.st_mode) and
            not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def deliver(store, task_id, version, artifacts, dependencies, client=None):
    require(type(version) is int and artifacts)
    with store._edit_task(task_id, version, client=client) as task:
        root = Path(task["workspace"])
        _reviewable(task, root, store)
        require("validation" in task)
        state = current(task)
        key = uuid.uuid4().hex
        files = selected(store, root, artifacts + dependencies)
        manifest = {}
        fields = run_fields(task)
        digest = record_hash(root, fields, store, manifest)[0]
        require(all(manifest.get(k) == v for k, v in hashes(files).items()))
        path = location(store, key)
        path.mkdir(parents=True, exist_ok=False)
        copy_files(path, files, True)
        entry = dict(**fields, id=key, task_version=version, artifacts=artifacts, dependencies=dependencies,
                     snapshot_hash=digest, manifest=manifest, files=hashes(files), created_at=utc_now())
        state["deliveries"][key] = entry
        store._invalidate(task)
        advance(task)
    return entry


def restore(store, entry, root=None):
    path = location(store, entry["id"])
    files = {}
    for name in entry["files"]:
        source = path / name
        require(source.is_relative_to(path) and ".." not in Path(name).parts)
        part = path
        for component in Path(name).parts:
            part /= component
            plain(part)
        require(source.resolve(strict=True) == source
                and source.is_file() and source.stat().st_nlink == 1)
        files[name] = source.read_bytes()
    require(hashes(files) == entry["files"])
    if root:
        copy_files(root, files)


def text(value):
    return isinstance(value, str) and bool(value.strip())


def attach(store, task, receipt, evidence, delivery, authorize):
    require_plan(task)
    state = current(task)
    plan = state["plan"]
    require(isinstance(evidence, dict))
    items = deepcopy(evidence.get("items", {}))
    require(isinstance(items, dict))
    for name in plan["required_checks"]:
        items.setdefault(name, {"status": "PENDING"})
    for name, item in items.items():
        require(text(name) and isinstance(item, dict) and item.get("status") in ("PASS","FAIL","PENDING","WAIVED"))
        if item["status"] == "WAIVED":
            require(authorize is True and name.startswith("optional:") and name not in plan["required_checks"]
                    and not re.search("安全|强制|security|safety|mandatory", name, re.I)
                    and item.get("safety") is False and text(item.get("reason")))
    root = Path(task["workspace"])
    require(run_fields(task).get("snapshot") == receipt.get("snapshot"))
    if delivery:
        require(delivery in state["deliveries"])
        entry = state["deliveries"][delivery]
        require(entry.get("snapshot") == receipt.get("snapshot"))
        restore(store, entry)
        after = entry["manifest"]
        receipt.update(snapshot_hash=entry["snapshot_hash"], file_count=len(after),
                       artifacts=entry["artifacts"], dependencies=entry["dependencies"])
    else:
        after = {}
        require(record_hash(root, receipt, store, after)[0] == receipt["snapshot_hash"])
        receipt.update(artifacts=evidence.get("artifacts", receipt["artifacts"]),
                       dependencies=evidence.get("dependencies", []))
        require(all(isinstance(receipt[k], list) for k in ("artifacts","dependencies")))
        names = receipt["artifacts"] + receipt["dependencies"]
        if names:
            require(all(after.get(k) == v for k,v in hashes(selected(store, root, names)).items()))
    before = state["before"]
    changes = dict(added=sorted(after.keys()-before.keys()), deleted=sorted(before.keys()-after.keys()),
                   modified=sorted(k for k in before.keys() & after.keys() if before[k]!=after[k]))
    if not delivery and not receipt["artifacts"]:
        receipt["artifacts"] = [k for k in changes["added"] + changes["modified"]
                                if not (receipt.get("snapshot", {}).get("system") and k.startswith("projects/"))]
    scope = receipt["artifacts"] + receipt["dependencies"]
    receipt.update(receipt_id=uuid.uuid4().hex, plan_version=state["plan_version"], items=items,
                   scope_hashes={k: after[k] for k in scope},
                   changes=changes, delivery=delivery, authorized_waiver=authorize,
                   rework_count=task.get("rework_count",0), auto_rework_count=task.get("auto_rework_count",0),
                   major=evidence.get("major", []), remaining=evidence.get("remaining", []),
                   major_resolutions=evidence.get("major_resolutions", []),
                   responses=evidence.get("responses", {}),
                   review_reports=review.references(review.batch(review.attempts(task))))
    if "review_task" in evidence:  # Historical two-task receipts only.
        receipt["review_task"] = evidence["review_task"]
    require(isinstance(receipt["responses"], dict) and isinstance(receipt["major"], list)
            and isinstance(receipt["remaining"], list) and isinstance(receipt["major_resolutions"], list))
    state["history"].append(dict(receipt=deepcopy(receipt), checks=[]))
    advance(task)


def independent(store, task, receipt, state):
    required = review.policy(state)
    history = review.attempts(task)
    if history:
        require(not task.get("active_run_id") and not receipt.get("review_task")
                and history[-1]["result"] == "done_unverified")
        binding = history[-1]["binding"]
        require(review.applicable(store, task, binding) and binding["snapshot_hash"] == receipt["snapshot_hash"]
                and all(binding["files"].get(k) == v for k, v in receipt["scope_hashes"].items()))
        reports = review.rounds(store, task, binding)
        require("blind" in reports and ("compare" in reports or not required["required_compare"])
                and receipt["review_reports"] == review.references(reports.values()))
        require(set(receipt["responses"]) == {entry["run_id"] for entry in reports.values()})
        for entry in reports.values():
            response = receipt["responses"].get(entry["run_id"])
            require(isinstance(response, dict) and response.get("sha256") == entry["sha256"])
            items = response.get("items")
            ids = entry["issues"]
            require(isinstance(items, dict) and set(items) == set(ids) and len(items) == len(ids)
                    and all(text(items.get(key)) for key in ids))
        return True
    if receipt.get("review_reports"):
        return False
    return legacy_independent(store, task, receipt, required)


def legacy_independent(store, task, receipt, required):
    candidates = []
    for row in store.get_tasks():
        b = row.get("review_binding", {})
        if (b.get("target") == task["task_id"] and b.get("run") == task["run_id"]
                and b.get("run_version") == task["run_version"]
                and b.get("snapshot_hash") == receipt["snapshot_hash"] and row.get("reviews")):
            if b.get("version") != anchor(task, b.get("version")):
                return False
            candidates.append(row)
    if not candidates:
        return not required["required_blind"] and not receipt.get("review_task") and not receipt["responses"]
    matched = False
    for row in candidates:
        reports = row["reviews"]
        # A stranded blind report still requires a response, but cannot certify the run.
        if (set(reports) == {"blind"} and row["task_id"] != receipt.get("review_task")
                and row.get("status") in ("blocked", "archived") and not row.get("active_run_id")
                and row.get("run_result") != "done_unverified"):
            blind = reports["blind"]
            if (blind.get("binding_hash") != review.digest(row["review_binding"])
                    or not text(receipt["responses"].get(blind["sha256"]))):
                return False
            review.report(store, blind)
            continue
        if (set(reports) != {"blind","compare"} or row["run_id"] != reports["compare"]["run_id"]
                or row["run_result"] != "done_unverified"
                or len({task["run_id"], *(r["run_id"] for r in reports.values())}) != 3):
            return False
        files = row["review_binding"]["files"]
        if not files or any(files.get(k) != v for k,v in receipt["scope_hashes"].items()):
            return False
        for offset, phase in enumerate(("compare", "blind")):
            entry = reports[phase]
            if (entry.get("run_version") != row["run_version"] - offset or
                    entry.get("binding_hash") != review.digest(row["review_binding"])):
                return False
            review.report(store, entry)
            if not text(receipt["responses"].get(entry["sha256"])):
                return False
        matched |= row["task_id"] == receipt.get("review_task")
    return matched


def unresolved_major(task, receipt):
    # Task versions order snapshots across runs even when JSON keys are sorted.
    entries = sorted((h for run in task["validation"].values() for h in run["history"]),
                     key=lambda h: h["receipt"]["task_version"])
    pending = set()
    for entry in entries:
        source = entry["receipt"]
        checks = entry["checks"]
        # Only a successful, applicable recheck makes a resolution durable.
        if source == receipt or (checks and checks[-1]["verdict"] == "PASS"
                                 and checks[-1].get("applicability") == "CURRENT"):
            for row in source.get("major_resolutions", []):
                if (isinstance(row, dict) and text(row.get("receipt_id"))
                        and type(row.get("index")) is int
                        and row.get("action") in ("fixed", "adjudicated")
                        and text(row.get("evidence"))):
                    pending.discard((row["receipt_id"], row["index"]))
        # Add after applying responses so a finding cannot resolve itself.
        pending.update((source["receipt_id"], i) for i in range(len(source.get("major", []))))
    return pending


def verdict(store, task, receipt):
    require_plan(task)
    state = current(task)
    require(state["history"][-1]["receipt"] == receipt and receipt["plan_version"] == state["plan_version"])
    if receipt["delivery"]:
        entry = state["deliveries"][receipt["delivery"]]
        require(entry.get("snapshot") == receipt.get("snapshot") and entry["snapshot_hash"] == receipt["snapshot_hash"])
        restore(store, entry)
    items = receipt["items"]
    if receipt["major"] or any(i["status"] == "FAIL" for i in items.values()):
        return "FAIL"
    if (unresolved_major(task, receipt) or receipt["remaining"] or not items or any(i["status"] == "PENDING" or
            (i["status"] == "PASS" and not text(i.get("evidence"))) for i in items.values())):
        return "PENDING"
    try:
        return "PASS" if independent(store, task, receipt, state) else "PENDING"
    except (ValueError, OSError, KeyError, TypeError, RuntimeError, AttributeError):
        return "PENDING"


def applicable(root, receipt, digest):
    return digest == receipt["snapshot_hash"] and scope_matches(root, receipt)


def scope_matches(root, receipt, manifest=None):
    try:
        for name, expected in receipt.get("scope_hashes", receipt.get("files", {})).items():
            if manifest is not None and manifest.get(name) != expected:
                return False
            part = root
            for component in Path(name).parts:
                part /= component
                plain(part)
            require(part.stat().st_nlink == 1)
    except (OSError, ValueError):
        return False
    return True


def history(store, task_id):
    task = next((t for t in store.get_tasks() if t["task_id"] == task_id), None)
    require(task and "validation" in task)
    root = Path(task["workspace"])
    cache = {}
    runs = task["validation"]
    try:
        frozen = run_fields(task)
    except (ValueError, KeyError, TypeError):
        frozen = None
    for run, state in runs.items():
        for entry in [*state["deliveries"].values(), *(h["receipt"] for h in state["history"])]:
            active = run == task["run_id"] and frozen is not None
            digest, manifest = None, {}
            if active:
                try:
                    require(frozen.get("snapshot") == entry.get("snapshot"))
                    key = record_schema(entry)
                    if key not in cache:
                        cache[key] = record_hash(root, entry, store, manifest)[0], manifest
                    digest, manifest = cache[key]
                except (ValueError, OSError, RuntimeError):
                    active = False
            same = active and applicable(root, entry, digest)
            scoped = active and (scope_matches(root, entry, manifest)
                                 if entry.get("scope_hashes") or entry.get("files") else same)
            entry["scope_applicability"] = "CURRENT" if scoped else "STALE"
            entry["applicability"] = "CURRENT" if same else "STALE"
    return runs
