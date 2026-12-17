"""Read only the quota windows reported by Antigravity's `agy usage --json`."""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
from pathlib import Path
from typing import Any

from .store import utc_now


def _find_agy() -> Path | None:
    # Avoid implicit current-directory lookup and shell wrappers on Windows.
    override = os.environ.get("TRIBODY_AGY_BIN")
    name = "agy.exe" if os.name == "nt" else "agy"
    candidates = [Path(override)] if override else [Path(p.strip('"')) / name for p in os.get_exec_path()]
    for path in candidates:
        if not path.is_absolute() or (os.name == "nt" and path.suffix.lower() != ".exe"):
            continue
        if path.is_file() and os.access(path, os.X_OK):
            if override or path.resolve().parent != Path.cwd().resolve():
                return path
    return None


def _reset_time(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is not None:
            return stamp.astimezone(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    except (ValueError, OverflowError):
        pass
    return None


def parse_agy_usage(payload: Any) -> dict[str, Any]:
    """Keep both windows and summarize each pool by its tighter limit."""
    invalid = {"status": "invalid_response", "quotas": {}}
    if not isinstance(payload, dict) or payload.get("status") != "SUCCESS":
        return invalid
    command = payload.get("command")
    data = command.get("data") if isinstance(command, dict) else None
    groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(groups, list):
        return invalid

    stamp = utc_now()
    quotas: dict[str, Any] = {}
    limits: dict[str, tuple[float, bool]] = {}
    windows: dict[str, dict[str, Any]] = {}
    fractions: dict[tuple[str, str], float] = {}
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("buckets"), list):
            continue
        name = str(group.get("name", "")).lower()
        for bucket in group["buckets"]:
            if not isinstance(bucket, dict):
                continue
            bid = str(bucket.get("id", "")).lower()
            if bid.startswith("gemini-") or "gemini" in name:
                model = "gemini"
            elif bid.startswith(("3p-", "claude-")) or "claude" in name:
                model = "claude"
            else:
                continue
            tag = str(bucket.get("window") or bid.rsplit("-", 1)[-1]).lower()
            label = {"5h": "5h", "hours": "5h", "weekly": "7d", "7d": "7d"}.get(tag)
            frac = bucket.get("remaining_fraction")
            if not label or type(frac) not in (float, int) or not 0 <= frac <= 1:
                continue
            key = "300" if label == "5h" else "10080"
            if fractions.get((model, key), 2) <= frac:
                continue
            fractions[model, key] = frac
            bucket_reading = {
                "remaining_pct": round(frac * 100.0, 1),
                "resets_at": _reset_time(bucket.get("reset_time")),
            }
            pool_windows = windows.setdefault(model, {})
            pool_windows[key] = bucket_reading
            # Compare before rounding and prefer 5h when both windows tie.
            limit = (frac, label == "7d")
            if model in limits and limits[model] <= limit:
                continue
            limits[model] = limit
            quotas[model] = {
                **bucket_reading,
                "window_label": label,
                "windows": pool_windows,
                "pool": "gemini" if model == "gemini" else "claude_gpt",
                "source": "agy_usage",
                "synced_at": stamp,
            }
    if not quotas:
        return invalid
    return {"status": "ok" if len(quotas) == 2 else "partial", "quotas": quotas}


def fetch_agy_usage(timeout: float = 20.0) -> dict[str, Any]:
    """Run a bounded read-only request without exporting prompts, errors or credentials."""
    try:
        binary = _find_agy()
        if binary is None:
            return {"status": "missing_cli", "quotas": {}}
        # Let the CLI use its own signed-in profile. Do not forward API keys or session data.
        keys = (
            "HOME", "PATH", "LANG", "TMPDIR", "TMP", "TEMP", "USERPROFILE", "APPDATA",
            "LOCALAPPDATA", "SYSTEMROOT", "WINDIR", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR",
            "XDG_DATA_HOME", "DBUS_SESSION_BUS_ADDRESS",
        )
        proc = subprocess.run(
            [str(binary), "usage", "--json"], shell=False, timeout=timeout,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env={
                **{key: os.environ[key] for key in keys if key in os.environ},
                "AGY_CLI_DISABLE_AUTO_UPDATE": "true",
            },
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode:
            return {"status": "cli_error", "quotas": {}}
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "quotas": {}}
    except (OSError, RuntimeError, ValueError):
        return {"status": "cli_error", "quotas": {}}
    try:
        payload = json.loads(proc.stdout)
    except (ValueError, RecursionError):
        return {"status": "invalid_response", "quotas": {}}
    return parse_agy_usage(payload)
