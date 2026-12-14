#!/usr/bin/env python3
"""Verify clean archive/ZIP installation across macOS, Linux, and Windows."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _run(cmd: list[str], cwd: Path) -> None:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["TRIBODY_PYTHON"] = sys.executable
    proc = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed ({proc.returncode}): {' '.join(cmd)}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")


def main() -> int:
    zip_arg = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else None
    with tempfile.TemporaryDirectory(prefix="tribody-zip-verify-") as tmp:
        tmp_path = Path(tmp)
        if zip_arg and zip_arg.is_file():
            archive = zip_arg
        else:
            archive = tmp_path / "TriBody-Agents.zip"
            _run(["git", "archive", "--format=zip", "--prefix=TriBody-Agents/", "-o", str(archive), "HEAD"], cwd=ROOT)

        extract_dir = tmp_path / "extracted"
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(extract_dir)
        roots = [p for p in extract_dir.iterdir() if p.is_dir()]
        assert len(roots) == 1, f"Expected single root folder in archive, found: {roots}"
        pkg = roots[0]

        if os.name == "nt":
            shell = "pwsh" if _which("pwsh") else "powershell"
            _run([shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(pkg / "scripts" / "setup.ps1")], cwd=pkg)
        else:
            _run(["bash", "scripts/setup.sh"], cwd=pkg)

        _run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=pkg)
        _run([sys.executable, "scripts/verify_setup.py"], cwd=pkg)
        _run([sys.executable, "scripts/privacy_audit.py"], cwd=pkg)

        print(json.dumps({
            "ok": True,
            "platform": sys.platform,
            "python": sys.version.split()[0],
            "archive": archive.name,
            "package_dir": pkg.name,
        }, indent=2))
        return 0


def _which(name: str) -> str | None:
    import shutil
    return shutil.which(name)


if __name__ == "__main__":
    raise SystemExit(main())
