"""Opt-in Antigravity telemetry for the local cockpit and CLI routing."""

from __future__ import annotations

import datetime as dt
import re
import threading
import time
from pathlib import Path
from typing import Any

from .activity import collect_activity
from .agy_usage import fetch_agy_usage
from .config import ROLE_IDS, load_config
from . import quota_policy as policy
from .store import _read_json

POLL_SECONDS = policy.IDLE
MAX_AGE_SECONDS = policy.EXPIRE
CACHE = "antigravity-usage.json"


def enabled(config: dict) -> bool:
    return config.get("collectors", {}).get("antigravity", {}).get("enabled") is True


def mapped_roles(config: dict) -> dict[str, str]:
    """Follow provider labels when roles move. Never charge an unrelated provider."""
    roles = {}
    for role in ROLE_IDS:
        name = str(config.get("roles", {}).get(role, {}).get("provider", "")).strip().lower()
        if re.search(r"\bclaude[-_ ]+code\b", name):
            continue
        if re.search(r"\b(claude|opus|sonnet)\b", name):
            roles[role] = "claude"
        elif re.search(r"\b(gemini|antigravity)\b", name):
            roles[role] = "gemini"
    return roles


def usage_snapshot(data_dir: Path, config: dict, manual: dict) -> tuple[dict, dict]:
    """Overlay recent readings without ever writing them into the manual ledger."""
    active = enabled(config)
    roles = mapped_roles(config) if active else {}
    status = "unmapped" if active else "off"
    info = dict(enabled=active, roles=roles, quota_status=status, activity_status=status, unattributed=0)
    if not roles:
        return manual, info

    cache = _read_json(data_dir / CACHE, {})
    if not isinstance(cache, dict):
        cache = {}
    status = cache.get("status", "pending")
    readings = cache.get("quotas")
    readings = readings if isinstance(readings, dict) and (status in ("ok", "partial") or cache.get("fallback")) else {}
    now = dt.datetime.now(dt.timezone.utc)
    result = dict(manual)
    for role, model in roles.items():
        # An unavailable reading is unknown, even if the user tried example values earlier.
        result[role] = dict(remaining_pct=None, window_label="unknown", source="agy_usage",
                            pool="gemini" if model == "gemini" else "claude_gpt", synced_at=None)
        row = readings.get(model)
        if not isinstance(row, dict):
            continue
        try:
            stamp = dt.datetime.fromisoformat(row["synced_at"].replace("Z", "+00:00"))
            age = (now - stamp).total_seconds()
            if not -5 <= age < MAX_AGE_SECONDS:
                continue
            windows = row.get("windows")
            if isinstance(windows, dict):
                current = {}
                for key in ("300", "10080"):
                    window = windows.get(key)
                    if not isinstance(window, dict):
                        continue
                    pct = window.get("remaining_pct")
                    reset = window.get("resets_at")
                    if type(pct) not in (float, int) or not 0 <= pct <= 100:
                        continue
                    try:
                        if reset is not None and dt.datetime.fromisoformat(reset.replace("Z", "+00:00")) <= now:
                            continue
                    except (AttributeError, TypeError, ValueError):
                        continue
                    current[key] = {"remaining_pct": pct, "resets_at": reset}
                if not current:
                    continue
                label = row.get("window_label")
                key = {"5h": "300", "7d": "10080"}.get(label)
                if key not in current:
                    key = min(current, key=lambda k: current[k]["remaining_pct"])
                    label = "5h" if key == "300" else "7d"
                row = dict(row, **current[key], window_label=label, windows=current)
            elif row.get("resets_at") and dt.datetime.fromisoformat(row["resets_at"].replace("Z", "+00:00")) <= now:
                continue
            pct = row.get("remaining_pct")
            if type(pct) in (float, int) and 0 <= pct <= 100:
                result[role] = dict(row, cache_state=policy.stage(age, cache.get("fallback")),
                                    age_seconds=max(0,int(age)))
                if cache.get("fallback"):
                    result[role]["last_error"] = status
        except (KeyError, ValueError, TypeError, AttributeError):
            continue
    if status in ("ok", "partial"):
        count = sum(result[r]["remaining_pct"] is not None for r in roles)
        status = "ok" if count == len(roles) else "partial" if count else "unavailable"
    info["quota_status"] = "cached" if cache.get("fallback") and any(result[r].get("synced_at") for r in roles) else status
    return result, info


class AntigravityMonitor:
    """One background quota reader per live server, independent of browser polling."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self._lock = threading.Lock()
        self._stop: threading.Event | None = None
        self._activity: dict[str, Any] = {}
        self._next_scan = 0.0

    def configure(self, config: dict, demo: bool) -> None:
        run = not demo and enabled(config) and bool(mapped_roles(config))
        with self._lock:
            if run == (self._stop is not None):
                return
            self._next_scan = 0.0
            self._activity = {}
            if run:
                self._stop = threading.Event()
                threading.Thread(target=self._poll, args=(self._stop,), name="agy-usage", daemon=True).start()
            else:
                self._stop.set()
                self._stop = None

    def _poll(self, stop: threading.Event) -> None:
        path = self.data_dir / CACHE
        migration_attempted = False
        while not stop.is_set():
            current = load_config(self.data_dir)
            roles = mapped_roles(current) if enabled(current) else {}
            if not roles:
                with self._lock:
                    if self._stop is stop:
                        self._stop = None
                return
            force = False
            if not migration_attempted:
                cache = _read_json(path, {})
                if isinstance(cache, dict) and cache.get("status") in ("ok", "partial"):
                    quotas = cache.get("quotas")
                    if isinstance(quotas, dict):
                        for model in set(roles.values()):
                            row = quotas.get(model)
                            if isinstance(row, dict):
                                windows = row.get("windows")
                                if not isinstance(windows, dict) or not windows:
                                    force = True
                                    break
            remaining = policy.delay(path, POLL_SECONDS)
            if remaining > 0 and not force:
                stop.wait(min(remaining, 5))
                continue
            # Bypass the delay inside refresh too, once even if the cache cannot be written.
            migration_attempted |= force
            policy.refresh(path, fetch_agy_usage, force=force, idle=POLL_SECONDS, cancelled=stop)
            stop.wait(0.2)

    def sessions(self, info: dict) -> list[dict]:
        roles = info["roles"]
        if not roles:
            return []
        with self._lock:
            if time.monotonic() >= self._next_scan:
                try:
                    self._activity = collect_activity()
                except Exception:
                    self._activity = {"status": "unavailable", "unattributed": 0, "sessions": []}
                self._next_scan = time.monotonic() + 1.0
            sample = self._activity
        info.update(activity_status=sample["status"], unattributed=sample["unattributed"])
        return [dict(session, role=role, source="antigravity") for session in sample["sessions"]
                for role, model in roles.items() if session["role"] == model]
