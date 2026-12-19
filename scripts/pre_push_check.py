#!/usr/bin/env python3
"""Run the automated release checks, or install them as a local Git pre-push hook."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shlex
import stat
import subprocess
import sys


CHECKS = (
    ("-m", "unittest", "discover", "-s", "tests"),
    ("scripts/verify_setup.py",),
    ("scripts/privacy_audit.py",),
)


def install_hook(workspace: Path | str = ".") -> Path:
    root = Path(workspace).resolve()
    git_dir = root / ".git"
    if not git_dir.is_dir() or git_dir.resolve() != git_dir:
        raise ValueError("Expected a local .git directory in the workspace root.")
    hooks_dir = git_dir / "hooks"
    hook = hooks_dir / "pre-push"
    if hooks_dir.resolve() != hooks_dir or hook.resolve() != hook:
        raise ValueError("The hooks directory and pre-push hook must stay inside .git.")

    python = shlex.quote(Path(sys.executable).as_posix())
    script = shlex.quote(Path(__file__).resolve().as_posix())
    content = f"#!/bin/sh\nexec {python} {script} --workspace .\n".encode("utf-8")
    hooks_dir.mkdir(exist_ok=True)
    try:
        with hook.open("xb") as stream:
            stream.write(content)
    except FileExistsError:
        if not hook.is_file() or hook.read_bytes() != content:
            raise ValueError("A different pre-push hook already exists. Keep it and integrate the release check command manually.")
    hook.chmod(hook.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return hook


def run_checks(workspace: Path) -> int:
    # Git exports repository-specific variables to hooks. Avoid inheriting that
    # repository in checks that initialize and operate on a temporary checkout.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    for check in CHECKS:
        print(f"Release check: python {' '.join(check)}", flush=True)
        result = subprocess.run([sys.executable, *check], cwd=workspace, env=env)
        if result.returncode:
            return result.returncode
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", action="store_true", help="Install the local pre-push hook")
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    args = parser.parse_args()
    try:
        if args.install:
            print(f"Installed pre-push hook for release checks: {install_hook(args.workspace)}")
            return 0
        return run_checks(args.workspace.resolve())
    except (OSError, ValueError) as exc:
        print(f"Pre-push release check: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
