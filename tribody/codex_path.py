"""Resolve a pinned Store CLI without trusting the service's PATH."""

import os
from pathlib import Path
import re
import shutil


_PACKAGE = re.compile(
    r"OpenAI\.Codex_([0-9]{1,5}(?:\.[0-9]{1,5}){3})_(x64|arm64|x86)__2p2nqsd0c76g0",
    re.ASCII | re.IGNORECASE,
)
_CLI = Path("app/resources/codex.exe")


def _store_root():
    import winreg

    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion",
                        0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
        return Path(winreg.QueryValueEx(key, "ProgramFilesDir")[0]) / "WindowsApps"


def _registered_packages():
    # Family-specific lookup sees updates even in a long-lived process. No
    # enumeration permission on WindowsApps or external PowerShell is needed.
    import ctypes as c

    query = c.WinDLL("kernel32").GetPackagesByPackageFamily
    uint = c.c_uint32
    query.argtypes = [c.c_wchar_p, c.POINTER(uint), c.POINTER(c.c_wchar_p),
                      c.POINTER(uint), c.c_wchar_p]
    family = "OpenAI.Codex_2p2nqsd0c76g0"
    count, length = uint(), uint()
    if query(family, c.byref(count), None, c.byref(length), None) != 122:  # insufficient buffer
        return ()
    names = (c.c_wchar_p * count.value)()
    buffer = c.create_unicode_buffer(length.value)
    if query(family, c.byref(count), names, c.byref(length), buffer):
        return ()
    return names[:count.value]


def pinned_cli(path, *, probe=None):
    """An absolute codex.exe never falls through to PATH, even on failure."""
    try:
        current = str(path) if path.is_file() else None
    except OSError:
        current = None
    try:
        if os.name != "nt" or path.parent.name.lower() != "resources":
            if current:
                return current
            found = (probe.which if probe else shutil.which)(str(path))
            return found if found and Path(found) == path else None
        package = path.parents[2]
        old = _PACKAGE.fullmatch(package.name)
        if not old or path != package / _CLI or package.parent != _store_root():
            return current
        baseline = tuple(map(int, old[1].split(".")))
        candidates = []
        for name in _registered_packages():
            match = _PACKAGE.fullmatch(name)
            if match and match[2].lower() == old[2].lower():
                version = tuple(map(int, match[1].split(".")))
                if version > baseline:
                    candidates.append((version, name))
        for _, name in sorted(candidates, reverse=True):
            candidate = package.parent / name / _CLI
            try:
                if candidate.is_file() and candidate.resolve(strict=True) == candidate:
                    return str(candidate)
            except (OSError, RuntimeError):
                continue
    except (OSError, RuntimeError, AttributeError, IndexError, ImportError):
        pass
    return current


def codex_binary(config, *, probe=None):
    command = config.get("executors", {}).get("codex", {}).get("command", ["codex", "exec"])
    if not isinstance(command, list) or not command or not isinstance(command[0], str):
        raise ValueError("Invalid Codex command")
    if probe:
        probe.check(command[0])
    which = probe.which if probe else shutil.which
    path = Path(command[0])
    if path.suffix.lower() == ".ps1" and path.is_file():
        return str(path.resolve()) if which("pwsh") or which("powershell") else None
    if path.is_absolute() and path.name.lower() == "codex.exe":
        return pinned_cli(path, probe=probe)
    return which(command[0])
