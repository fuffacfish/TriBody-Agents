"""Work lanes, Git-backed quick checks, and local quick-fix accounting."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from fnmatch import fnmatchcase
import os
from pathlib import Path
import shutil
import subprocess

from scripts.privacy_audit import FORBIDDEN_PATTERNS

from .store import _append_jsonl, _read_jsonl, utc_now


LANES = ("auto", "quick", "task", "release")
DEFAULT_LANE = LANES[0]
LEDGER = "quick_ledger.jsonl"
LANE_POLICY = {
    "lanes": LANES,
    "quick_limits": {
        "max_files": 2,
        "max_total_lines": 30,
        "allow_new_files": False,
        "allow_dependency_changes": False,
        "allow_protected_changes": False,
        "allow_privacy_findings": False,
    },
    "verification_tiers": {
        "C0": ["Git quick-check", "Diff privacy scan", "Relevant smoke or regression check"],
        "C1": ["Affected-module tests", "UI spot check when relevant", "Task status recorded"],
        "C2": [
            "python -m unittest discover -s tests",
            "python scripts/verify_setup.py",
            "python scripts/privacy_audit.py",
            "Browser verification",
            "tribody verify SHA-256 receipt and task closure",
        ],
    },
    "instruction_zh": (
        "lane 与复杂度和执行器独立。auto 按规模选通道并先声明。quick 仅限主控小改，"
        "须通过快修检查并用 quick-check --record 登记，失败须回滚或升为 task。"
        "task 由独立执行星完成并通过定向检查。release 先对齐计划，再用高复杂度执行并通过封版检查。"
        "推送或封版前须通过封版检查。"
    ),
    "instruction_en": (
        "Lane is independent of complexity and executor mode. In auto, announce the chosen lane. "
        "Quick permits small Hub edits with quick-fix checks and quick-check --record. Revert or escalate a failed check. "
        "Task uses an independent Executor and targeted checks. Release requires an agreed plan, high complexity, "
        "and release checks. Complete release checks before pushing or releasing."
    ),
}
DEPENDENCY_FILES = {
    "pyproject.toml", "package.json", "package-lock.json", "yarn.lock",
    "pnpm-lock.yaml", "setup.py", "setup.cfg", "cargo.toml", "go.mod",
}
PROTECTED_FILES = {"agents.md", "config.json", "tribody/config.py", "tribody/server.py"}
PROTECTED_DIRS = (".agents/", "data/", "scripts/")


def find_git(git_bin: str | None = None) -> str | None:
    if git_bin is not None:
        return shutil.which(git_bin)
    git = shutil.which("git")
    if git or os.name != "nt":
        return git

    installations = [Path(os.environ[key]) / "Git" for key in
                     ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)") if os.environ.get(key)]
    if os.environ.get("LOCALAPPDATA"):
        installations.append(Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Git")
    for installation in installations:
        for relative in ("cmd/git.exe", "bin/git.exe"):
            candidate = installation / relative
            if candidate.is_file():
                return str(candidate)
    return None


def _git(git: str, workspace: Path, *args: str) -> str:
    # Inspect the requested checkout even when invoked from a Git hook.
    env = {key: value for key, value in os.environ.items() if key not in {
        "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_PREFIX",
    }}
    result = subprocess.run(
        [git, "-C", str(workspace), *args], env=env, capture_output=True, timeout=30,
    )
    if result.returncode:
        # Git stderr can include local paths or values from configuration.
        raise ValueError(f"Git {args[0]} failed (exit {result.returncode}).")
    return result.stdout.decode("utf-8", errors="backslashreplace")


def _status_paths(output: str) -> dict[str, str]:
    return {entry[3:]: entry[:2] for entry in output.split("\x00") if entry}


def _numstat(output: str) -> tuple[set[str], int, int, bool]:
    files = set()
    added_lines = deleted_lines = 0
    binary = False
    for entry in output.split("\x00"):
        if not entry:
            continue
        added, deleted, path = entry.split("\t", 2)
        files.add(path)
        if (added, deleted) == ("-", "-"):
            binary = True
        else:
            added_lines += int(added)
            deleted_lines += int(deleted)
    return files, added_lines, deleted_lines, binary


def _redact_path(path: str) -> str:
    for _, pattern in FORBIDDEN_PATTERNS:
        path = pattern.sub("[redacted]", path)
    return path


def _quick_result(status: dict[str, str], diffs: list[tuple[str, str]]) -> dict:
    files = set(status)
    new_files = {path for path, code in status.items() if code == "??" or "A" in code}
    added = deleted = 0
    binary = False
    privacy = set()
    for numbers, patch in diffs:
        paths, additions, deletions, has_binary = _numstat(numbers)
        files.update(paths)
        added += additions
        deleted += deletions
        binary |= has_binary
        privacy.update(label for label, pattern in FORBIDDEN_PATTERNS if pattern.search(patch))
    privacy.update(label for label, pattern in FORBIDDEN_PATTERNS if any(map(pattern.search, files)))

    dependencies = set()
    protected = set()
    for path in files:
        lower = path.lower()
        name = lower.rsplit("/", 1)[-1]
        if name in DEPENDENCY_FILES or fnmatchcase(name, "requirements*.txt"):
            dependencies.add(path)
        if (name in {"agents.md", "config.json"} or lower in PROTECTED_FILES
                or ".agents" in lower.split("/") or lower.startswith(PROTECTED_DIRS) or "auth" in lower or "privacy" in lower):
            protected.add(path)

    limits = LANE_POLICY["quick_limits"]
    violations = [
        message for failed, message in (
            (len(files) > limits["max_files"], f"Changed file count exceeds {limits['max_files']}."),
            (added + deleted > limits["max_total_lines"], f"Changed line count exceeds {limits['max_total_lines']}."),
            (new_files, "New files are forbidden in the quick lane."),
            (dependencies, "Dependency changes are forbidden in the quick lane."),
            (protected, "Protected paths are forbidden in the quick lane."),
            (privacy, "Quick-fix privacy scan found sensitive patterns in the Git changes."),
            (binary, "Binary changes cannot be verified by the quick-fix diff check."),
            (any("U" in code or code in {"AA", "DD"} for code in status.values()), "Resolve unmerged paths first."),
        ) if failed
    ]
    return {
        "ok": True,
        "allowed": not violations,
        "violations": violations,
        "stats": {
            "files": sorted(map(_redact_path, files)),
            "file_count": len(files),
            "added_lines": added,
            "deleted_lines": deleted,
            "total_lines": added + deleted,
            "new_files": sorted(map(_redact_path, new_files)),
            "dependency_files": sorted(map(_redact_path, dependencies)),
            "protected_files": sorted(map(_redact_path, protected)),
            "privacy_findings": sorted(privacy),
        },
        "recommendation": "task" if violations else "quick",
    }


def run_quick_check(workspace: Path | str = ".", git_bin: str | None = None) -> dict:
    """Check staged and unstaged edits separately so neither can hide the other."""
    try:
        git = find_git(git_bin)
        if not git:
            raise ValueError("Git executable not found. Supply --git-bin or add Git to PATH.")
        workspace = Path(workspace).resolve()
        if _git(git, workspace, "rev-parse", "--is-inside-work-tree").strip() != "true":
            raise ValueError("The workspace must be inside a Git working tree.")
        root = Path(_git(git, workspace, "rev-parse", "--show-toplevel").rstrip("\r\n"))
        status = _status_paths(_git(
            git, root, "status", "--porcelain=v1", "-z", "--untracked-files=all",
            "--no-renames", "--ignore-submodules=none",
        ))
        diffs = []
        for layer in (("--cached",), ()):
            options = ("diff", *layer, "--no-renames", "--no-ext-diff", "--no-textconv",
                       "--ignore-submodules=none", "--submodule=short")
            numbers = _git(git, root, *options, "--numstat", "-z", "--")
            patch = _git(git, root, *options, "--no-color", "--unified=0", "--")
            diffs.append((numbers, patch))
        return _quick_result(status, diffs)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        message = str(exc) if isinstance(exc, ValueError) else "Could not inspect the Git working tree."
        return dict(_quick_result({}, []), ok=False, allowed=False, violations=[message], recommendation="task")


def record_quick_check(data_dir: Path, workspace: Path, stats: dict, tests: list[str], note: str) -> None:
    fields = ("files", "added_lines", "deleted_lines", "total_lines")
    _append_jsonl(data_dir / LEDGER, {
        "at": utc_now(), "workspace": str(workspace.resolve()), **{key: stats[key] for key in fields},
        "tests": tests, "note": note,
    })


def quick_ratio_stats(store, days: int = 7) -> dict:
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days)

    def within_window(row: dict) -> bool:
        try:
            at = datetime.fromisoformat(row["at"].replace("Z", "+00:00"))
        except (KeyError, AttributeError, ValueError):
            return False
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        return cutoff <= at <= now

    quick_count = task_count = 0
    if store is not None:
        quick_count = sum(map(within_window, _read_jsonl(store.data_dir / LEDGER)))
        task_count = sum(row.get("kind") == "dispatch" and within_window(row)
                         for row in store.get_dispatches(limit=0))
    total = quick_count + task_count
    ratio = quick_count * 100 / total if total else 0.0
    return {
        "window_days": days, "quick_count": quick_count, "task_count": task_count, "total": total,
        "quick_ratio_pct": round(ratio, 2), "warning": ratio > 60.0,
    }
