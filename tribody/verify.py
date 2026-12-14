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


def snapshot_hash(root: Path, include_globs: list[str] | None = None) -> tuple[str, int]:
    """Compute a deterministic SHA-256 hash over tracked/source files inside root."""
    root = root.resolve()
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
            if any(part in EXCLUDED_DIRS or part.startswith(".") for part in rel.parts):
                continue
            if p.suffix.lower() in EXCLUDED_SUFFIXES:
                continue
            files.append(p)

    h = hashlib.sha256()
    for p in sorted(files):
        rel_str = p.relative_to(root).as_posix()
        h.update(rel_str.encode("utf-8"))
        h.update(b"\0")
        h.update(hashlib.sha256(p.read_bytes()).digest())
        h.update(b"\n")
    return f"sha256:{h.hexdigest()}", len(files)


def create_receipt(
    workspace: Path,
    task_id: str,
    commands: list[str],
    artifacts: list[str] | None = None,
    summary: str = "",
    output_path: Path | None = None,
) -> dict[str, Any]:
    digest, file_count = snapshot_hash(workspace)
    receipt = {
        "schema_version": 1,
        "task_id": task_id,
        "workspace": str(workspace.resolve()),
        "snapshot_hash": digest,
        "file_count": file_count,
        "commands": commands,
        "artifacts": artifacts or [],
        "summary": summary,
        "created_at": utc_now(),
    }
    if output_path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return receipt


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
) -> dict[str, Any]:
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    workspace = Path(receipt["workspace"]).resolve()
    before_hash, _ = snapshot_hash(workspace)
    hash_matches_before = before_hash == receipt.get("snapshot_hash")

    results: list[dict[str, Any]] = []
    all_passed = hash_matches_before
    for cmd in receipt.get("commands", []):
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

    after_hash, _ = snapshot_hash(workspace)
    clean_tree = after_hash == before_hash
    verdict = "PASS" if (all_passed and clean_tree) else "FAIL"
    return {
        "verdict": verdict,
        "task_id": receipt.get("task_id"),
        "hash_matches_before": hash_matches_before,
        "clean_tree_after": clean_tree,
        "expected_hash": receipt.get("snapshot_hash"),
        "observed_hash": before_hash,
        "results": results,
        "verified_at": utc_now(),
    }
