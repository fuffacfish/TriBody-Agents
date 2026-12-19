"""Deterministic snapshot hashing and isolated receipt verification (macOS/Linux/Windows)."""

from __future__ import annotations

import hashlib
import json
import os
import ntpath
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import snapshots
from .store import utc_now

EXCLUDED_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules", "data", ".tribody", ".pytest_cache"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo", ".log", ".tmp", ".env"}

DEFAULT_ALLOWED_PREFIXES: tuple[str, ...] = (
    "python -m unittest",
    "python3 -m unittest",
    "py -3 -m unittest",
    "py -3 scripts/verify",
    "pytest",
    "python scripts/verify",
    "python3 scripts/verify",
)


_STATE_FILES = {
    "tasks.json", "tokens.json", "sessions.json", "quotas.json", "decisions.json",
    "dispatches.jsonl", "scheduler.jsonl", "advisor-gates.jsonl", "user_prefs.md",
    "config.json", "advisor.json", "acceptance_preferences.json", "antigravity-usage.json",
    "codex-rate-limits.json", "deepseek-balance.json",
}
_STATE_FILES.update({
    "tasks.lock", "tokens.lock", "config.lock", "advisor.lock", "acceptance_preferences.lock",
    "antigravity-usage.lock", "codex-rate-limits.lock", "deepseek-balance.lock",
})


def snapshot_hash(root: Path, include_globs: list[str] | None = None, *, schema_version=3,
                  manifest=None, store=None, snapshot_dependencies=None) -> tuple[str, int]:
    """Compute a deterministic SHA-256 hash over tracked/source files inside root."""
    if schema_version == 3:
        if root.absolute() != root.resolve() or not root.is_dir():
            raise snapshots.SnapshotError("unsafe_snapshot_workspace")
        root = root.resolve()
        return snapshots.capture(root, snapshots.policy(root, snapshot_dependencies, store),
                                 store, manifest, include_globs)
    if snapshot_dependencies:
        raise ValueError("legacy_snapshot_scope")
    root = root.resolve()
    if schema_version not in (1, 2) or not root.is_dir():
        raise ValueError("Unsupported receipt version or missing workspace")
    private = store.data_dir.resolve() if store is not None else None
    files: list[Path] = []
    if include_globs:
        seen: set[Path] = set()
        for pattern in include_globs:
            for p in sorted(root.glob(pattern)):
                if p.is_file() and p not in seen:
                    seen.add(p)
                    files.append(p)
    else:
        for p in sorted(root.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(root)
            if schema_version == 1:
                excluded = any(part in EXCLUDED_DIRS or part.startswith(".") for part in rel.parts)
            else:
                excluded = any(part.lower() in EXCLUDED_DIRS or
                               (part.startswith(".") and part.lower() != ".agents")
                               for part in rel.parts)
            if excluded:
                continue
            if p.suffix.lower() in EXCLUDED_SUFFIXES:
                continue
            files.append(p)

    if private is not None and private.is_relative_to(root):
        # Only store-owned paths are private, even when the store is nested.
        def runtime_file(path):
            if not path.is_relative_to(private):
                return False
            parts = path.relative_to(private).parts
            if len(parts) == 1:
                return parts[0].casefold() in _STATE_FILES
            return parts[0].casefold() in {"runs", "plans", "deliveries", "inbox", "memory"}

        files = [path for path in files if not runtime_file(path)]

    h = hashlib.sha256()
    for p in sorted(files):
        rel_str = p.relative_to(root).as_posix()
        h.update(rel_str.encode("utf-8"))
        h.update(b"\0")
        raw = hashlib.sha256(p.read_bytes()).digest()
        if manifest is not None:
            manifest[rel_str] = raw.hex()
        h.update(raw)
        h.update(b"\n")
    return f"sha256:{h.hexdigest()}", len(files)


def run_fields(task):
    """An unversioned frozen run predates project isolation (v2)."""
    state = task.get("validation", {}).get(task.get("run_id"), task)
    if "snapshot" not in state and "snapshot_digest" not in state:
        # Removing both v3 metadata fields must not cause a full-tree rescan.
        # Replay the old path ordering and byte framing without touching disk.
        if "before" in state and "before_hash" in state:
            h = hashlib.sha256()
            for name in sorted(state["before"], key=Path):
                h.update(name.encode("utf-8") + b"\0" + bytes.fromhex(state["before"][name]) + b"\n")
            if state["before_hash"] != "sha256:" + h.hexdigest():
                raise snapshots.SnapshotError("snapshot_policy_changed")
        return {}
    spec = state.get("snapshot")
    if (not isinstance(spec, dict) or _digest(spec) != state.get("snapshot_digest")
            or "before" in state and snapshots.hash_manifest(spec, state["before"]) != state["before_hash"]):
        raise snapshots.SnapshotError("snapshot_policy_changed")
    return {"snapshot": spec}


def record_schema(record):
    schema = record.get("schema_version", 3 if "snapshot" in record else 2)
    if type(schema) is not int or schema not in (1, 2, 3) or (schema == 3) != ("snapshot" in record):
        raise snapshots.SnapshotError("invalid_snapshot_version")
    return schema


def record_hash(root, record, store=None, manifest=None):
    """Use exactly the algorithm bound to a receipt, review, delivery or run."""
    schema = record_schema(record)
    if schema == 3:
        if root.absolute() != root.resolve() or not root.is_dir():
            raise snapshots.SnapshotError("unsafe_snapshot_workspace")
        return snapshots.capture(root.resolve(), record["snapshot"], store, manifest)
    return snapshot_hash(root, schema_version=schema, store=store, manifest=manifest)


def create_receipt(
    workspace: Path,
    task_id: str,
    commands: list[str],
    artifacts: list[str] | None = None,
    summary: str = "",
    output_path: Path | None = None,
    *, store=None, expected_version=None, client=None, evidence=None, delivery=None, authorize=False,
    snapshot_dependencies=None, standalone=False,
) -> dict[str, Any]:
    if standalone and (expected_version is not None or client or evidence is not None or delivery or authorize):
        raise ValueError("standalone_receipt_cannot_bind")
    if store is not None and not standalone:
        current = next((t for t in store.get_tasks() if t["task_id"] == task_id), None)
        if current is None:
            raise ValueError("unknown_task")
        from .handover import require_control
        require_control(current, client, expected_version)
        if expected_version is not None and (type(expected_version) is not int or current["version"] != expected_version):
            raise ValueError("stale_task_version")
        _reviewable(current, workspace, store)
        fields = run_fields(current)
        if snapshot_dependencies is not None and fields.get("snapshot") != snapshots.policy(
                workspace.resolve(), snapshot_dependencies, store):
            raise ValueError("snapshot_dependencies_frozen")
    else:
        fields = dict(snapshot=snapshots.policy(workspace.resolve(), snapshot_dependencies, store))
    digest, file_count = record_hash(workspace, fields, store)
    receipt = {
        "schema_version": 3 if fields else 2,
        **fields,
        "task_id": task_id,
        "workspace": str(workspace.resolve()),
        "snapshot_hash": digest,
        "file_count": file_count,
        "commands": commands,
        "artifacts": artifacts or [],
        "summary": summary,
        "created_at": utc_now(),
    }
    if store is None or standalone:
        if output_path:
            _write_receipt(output_path, receipt)
        return receipt
    if output_path is None:
        raise ValueError("Bound receipts need an output path")
    with store._edit_task(task_id, current["version"], client=client) as task:
        _reviewable(task, workspace, store)
        if fields != run_fields(task):
            raise ValueError("snapshot_policy_changed")
        task["workspace"] = receipt["workspace"]
        store._invalidate(task)
        receipt.update(task_version=task.get("version", 0) + 1,
                       run_id=task.get("run_id"), run_version=task.get("run_version", 0))
        if "validation" in task:
            from .validation import attach
            attach(store, task, receipt, {} if evidence is None else evidence, delivery, authorize)
            digest = receipt["snapshot_hash"]
        elif delivery or evidence is not None or authorize:
            raise ValueError("acceptance_not_enabled")
        _write_receipt(output_path, receipt)
        task["receipt_binding"] = {
            **fields,
            "path": str(output_path.resolve()), "digest": _digest(receipt),
            "snapshot_hash": digest, "task_version": receipt["task_version"],
            "task_id": task_id, "workspace": receipt["workspace"],
            "run_id": receipt["run_id"], "run_version": receipt["run_version"],
        }
    return receipt


def _write_receipt(path, receipt):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as output:
            json.dump(receipt, output, ensure_ascii=False, indent=2)
    except FileExistsError as exc:
        raise ValueError("Receipt already exists, choose a new path") from exc


def _digest(receipt):
    return hashlib.sha256(json.dumps(receipt, sort_keys=True).encode()).hexdigest()


def _reviewable(task, workspace, store):
    if task.get("status") != "review" or task.get("stage") != "review" or task.get("active_run_id"):
        raise ValueError("Task must be in review")
    if (not task.get("run_id") or type(task.get("run_version")) is not int
            or task["run_version"] < 1 or task.get("run_result") != "done_unverified"):
        raise ValueError("Run did not succeed")
    if task.get("workspace") != str(workspace.resolve()):
        raise ValueError("task_workspace_mismatch")
    if not project_matches(task, workspace, store):
        raise ValueError("task_project_mismatch")


def project_matches(task, workspace, store=None, *, pin_default=False):
    from . import projects
    from .memory import ROOT, project_id, workspace_scope
    project = task.get("project", "default")
    path = workspace.resolve()
    if ".." in workspace.parts or workspace.absolute() != path or not path.is_dir():
        return False
    if "project_id" in task and (not task["project_id"] or not store or project == "default"):
        return False
    default = project == "default"
    try:
        records = projects.load(store) if store else {}
        if default:
            key = projects.directory_identity(path)
            if task.get("workspace_identity", key) != key:
                return False
        if records or "project_id" in task:
            try:
                project_id(path.name)
            except ValueError:
                # Legacy labels such as C++ have no memory scope. A renamed
                # registered directory must still go through a confirmed move.
                if "project_id" in task or projects.ID.fullmatch(path.name):
                    return False
                if not default:
                    key = projects.directory_identity(path)
                if any(r["identity"] == key for r in records.values()):
                    return False
            else:
                if not default:
                    item = projects.task_record(records, task)
                    if item:
                        return projects.status(item) == "linked" and workspace_scope(workspace) == item["scope"]
                if path == ROOT or path.parent == ROOT / "projects":
                    current = projects.resolve(store, path.name, records=records)
                    # A path-only run predating identity pins cannot be
                    # attributed safely after a move into or reuse of this name.
                    if (default and task.get("workspace") and "workspace_identity" not in task
                            and current and current["legacy_scope"] != path.name):
                        return False
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError):
        return False
    if task.get("workspace") not in (None, str(path)):
        return False
    if default:
        project = path.name
    if project not in (path.name, "projects/" + path.name):
        return False
    if path.name == ROOT.name:
        if path != ROOT or project != ROOT.name:
            return False
    else:
        known = ROOT / "projects" / path.name
        if (known.is_dir() or known.is_symlink() or project.startswith("projects/")) and path != known:
            return False
    if default and pin_default:
        task["workspace_identity"] = key
    return True


def _check_binding(task, path, receipt, store):
    binding = task.get("receipt_binding")
    if not binding or str(path.resolve()) != binding["path"] or _digest(receipt) != binding["digest"]:
        raise ValueError("Missing or changed receipt")
    _reviewable(task, Path(binding["workspace"]), store)
    if (run_fields(task).get("snapshot") != receipt.get("snapshot")
            or binding.get("snapshot") != receipt.get("snapshot")):
        raise ValueError("snapshot_policy_changed")
    if any(binding[key] != receipt.get(key) for key in
           ("task_id", "workspace", "snapshot_hash", "run_id", "run_version")):
        raise ValueError("Changed receipt binding")
    if (binding["task_id"] != task["task_id"] or binding["workspace"] != task["workspace"]
            or binding["run_id"] != task.get("run_id") or binding["run_version"] != task.get("run_version", 0)
            or binding["task_version"] != task["version"]):
        raise ValueError("Stale receipt")
    return binding


def require_verified(task, store=None):
    if "validation" in task:
        from .validation import require_plan
        require_plan(task)
    binding = task.get("receipt_binding", {})
    if task.get("receipt_verified") is not True or not binding.get("verified_at"):
        raise ValueError("Run verify create and verify check before closing")
    path = Path(binding["path"])
    try:
        receipt = json.loads(path.read_text(encoding="utf-8"))
        _check_binding(task, path, receipt, store)
        if "validation" in task:
            from .validation import current as run_state, verdict
            checks = run_state(task)["history"][-1]["checks"]
            if not checks or checks[-1]["verdict"] != "PASS" or verdict(store, task, receipt) != "PASS":
                raise ValueError("acceptance_incomplete")
        current, _ = record_hash(Path(binding["workspace"]), receipt, store)
        if "validation" in task:
            from .validation import applicable
            if not applicable(Path(binding["workspace"]), receipt, current):
                raise ValueError("Workspace changed after verification")
    except OSError as exc:
        raise ValueError("Receipt or workspace unavailable") from exc
    if current != binding["snapshot_hash"]:
        raise ValueError("Workspace changed after verification")


def _build_argv(cmd: str) -> list[str]:
    argv = shlex.split(cmd, posix=(os.name != "nt"))
    if os.name == "nt":
        argv = [part[1:-1] if len(part) >= 2 and part[0] == part[-1] and part[0] in "\"'" else part for part in argv]
    if argv:
        name = ntpath.basename(argv[0]).lower()
        if name in ("py", "py.exe") and argv[1:2] == ["-3"]:
            argv[:2] = [sys.executable]
        elif re.fullmatch(r"python(?:[0-9]+(?:\.[0-9]+)*)?(?:\.exe)?", name):
            argv[0] = sys.executable
    return argv


def verify_receipt(
    receipt_path: Path,
    allowed_prefixes: tuple[str, ...] = DEFAULT_ALLOWED_PREFIXES,
    timeout_seconds: int = 120,
    *, store=None, expected_version=None, client=None,
) -> dict[str, Any]:
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    if not isinstance(receipt, dict) or not isinstance(receipt.get("workspace"), str):
        raise ValueError("Invalid receipt")
    schema = receipt.get("schema_version", 1)
    workspace = Path(receipt["workspace"])
    if schema in (1, 2):
        workspace = workspace.resolve()
    bound = store is not None and schema in (2, 3) and "task_version" in receipt
    if expected_version is not None and not bound:
        raise ValueError("Expected version requires a bound receipt")
    if store is not None and not bound:
        # A modified bound file cannot downgrade itself to a legacy check.
        if any((t.get("receipt_binding") or {}).get("path") == str(receipt_path.resolve())
               for t in store.get_tasks()):
            raise ValueError("Changed bound receipt")
    if bound:
        # Invalidate any previous PASS before running commands, including on timeout.
        with store._edit_task(receipt["task_id"], expected_version, client=client) as task:
            binding = _check_binding(task, receipt_path, receipt, store)
            if "validation" in task:
                from . import validation
                validation.advance(task)
                state = validation.current(task)
                validation.require(state["history"][-1]["receipt"] == receipt)
                state["history"][-1]["checks"].append(dict(verdict="PENDING", started_at=utc_now()))
            binding.pop("verified_at", None)
            binding["task_version"] += 1
            task["receipt_verified"] = None
        version = task["version"]
    if bound and "validation" in task:
        return _accept(store, task, receipt_path, receipt, client, allowed_prefixes, timeout_seconds)
    try:
        return _run(workspace, dict(receipt, schema_version=schema), allowed_prefixes, timeout_seconds,
                    store if bound else None, receipt_path, version if bound else None, client,
                    snapshot_store=store if schema == 3 else None)
    except snapshots.SnapshotError as exc:
        return dict(verdict="FAIL", applicability="STALE", error=str(exc), results=[])


def _accept(store, task, path, receipt, client, prefixes, timeout):
    import tempfile
    import time
    from . import validation
    start = time.monotonic()
    workspace = Path(receipt["workspace"])
    state = validation.current(task)
    try:
        if receipt["delivery"]:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                entry = state["deliveries"][receipt["delivery"]]
                validation.restore(store, entry, root)
                # The restored copy contains only explicitly selected files.
                # The original workspace is checked separately with its frozen scope.
                scratch = dict(receipt)
                if "snapshot" in scratch:
                    scratch["snapshot"] = snapshots.policy(root)
                scratch["snapshot_hash"] = record_hash(root, scratch)[0]
                result = _run(root, scratch, prefixes, timeout)
        else:
            result = _run(workspace, receipt, prefixes, timeout, snapshot_store=store)
    except subprocess.TimeoutExpired:
        result = dict(verdict="PENDING", error="timeout")
    except snapshots.SnapshotError as exc:
        result = dict(verdict="FAIL", error=str(exc))
    except (OSError, ValueError, RuntimeError):
        result = dict(verdict="FAIL", error="verification_unavailable")
    with store._edit_task(task["task_id"], task["version"], client=client) as locked:
        binding = _check_binding(locked, path, json.loads(path.read_text(encoding="utf-8")), store)
        state = validation.current(locked)
        if result["verdict"] == "PASS":
            result["verdict"] = validation.verdict(store, locked, receipt)
        try:
            applicable = validation.applicable(workspace, receipt, record_hash(workspace, receipt, store)[0])
        except (OSError, ValueError, RuntimeError):
            applicable = False
        if any(not r["ok"] for r in result.get("results", [])):
            result["error"] = "verification_command_failed"
        elif not result.get("hash_matches_before", True):
            result.update(verdict="PENDING", error="snapshot_stale")
        elif not result.get("clean_tree_after", True):
            result["error"] = "workspace_changed_during_verification"
        elif not applicable:
            result.setdefault("error", "snapshot_stale")
        elif result["verdict"] != "PASS":
            result.setdefault("error", "acceptance_failed" if result["verdict"] == "FAIL" else "acceptance_incomplete")
        elapsed = time.monotonic() - start
        budget = state["plan"]["budget_seconds"]
        check = state["history"][-1]["checks"][-1]
        check.update(verdict=result["verdict"], applicability="CURRENT" if applicable else "STALE",
                     elapsed_seconds=elapsed, over_budget=budget is not None and elapsed >= budget,
                     checked_at=utc_now(), error=result.get("error"),
                     commands=[r["ok"] for r in result.get("results", [])])
        validation.advance(locked)
        binding["task_version"] += 1
        if applicable and check["verdict"] == "PASS":
            binding["verified_at"] = check["checked_at"]
            locked["receipt_verified"] = True
        return dict(result, **check, task_id=task["task_id"], receipt_id=receipt["receipt_id"])


def _run(workspace, receipt, allowed_prefixes, timeout_seconds,
         store=None, receipt_path=None, version=None, client=None, *, snapshot_store=None):
    bound = store is not None
    before_hash, _ = record_hash(workspace, receipt, snapshot_store or store)
    hash_matches_before = before_hash == receipt.get("snapshot_hash")

    results: list[dict[str, Any]] = []
    all_passed = hash_matches_before
    for cmd in receipt.get("commands", []) if hash_matches_before else []:
        if not any(cmd.strip().startswith(prefix) for prefix in allowed_prefixes):
            results.append({"command": cmd, "ok": False, "error": "command not in verification allowlist"})
            all_passed = False
            continue
        env = dict(os.environ)
        env["PYTHONUTF8"] = "1"
        proc = subprocess.run(
            _build_argv(cmd),
            cwd=str(workspace),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
        )
        ok = proc.returncode == 0
        all_passed = all_passed and ok
        results.append({
            "command": cmd,
            "ok": ok,
            "returncode": proc.returncode,
            "stdout_tail": proc.stdout[-400:],
            "stderr_tail": proc.stderr[-400:],
        })

    after_hash, _ = record_hash(workspace, receipt, snapshot_store or store)
    clean_tree = after_hash == before_hash
    verdict = "PASS" if (all_passed and clean_tree) else "FAIL"
    verified_at = utc_now()
    if bound and verdict == "PASS":
        with store._edit_task(receipt["task_id"], version, client=client) as task:
            binding = _check_binding(task, receipt_path, json.loads(receipt_path.read_text(encoding="utf-8")), store)
            binding.update(verified_at=verified_at, task_version=version + 1)
            task["receipt_verified"] = True
    return {
        "verdict": verdict,
        "task_id": receipt.get("task_id"),
        "hash_matches_before": hash_matches_before,
        "clean_tree_after": clean_tree,
        "expected_hash": receipt.get("snapshot_hash"),
        "observed_hash": before_hash,
        "results": results,
        "verified_at": verified_at,
    }
