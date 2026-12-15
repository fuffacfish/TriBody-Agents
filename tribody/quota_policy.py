"""One cached quota read per provider, shared by the server and dispatch CLI."""
import datetime as dt
import os
import time
from contextlib import contextmanager

from .config import _atomic_write_json
from .store import _read_json

IDLE, ACTIVE, PREFLIGHT, STALE, EXPIRE = 600, 180, 300, 900, 1800
MIN_SAMPLES = 5


def stamp(value):
    try:
        if type(value) in (int, float):
            return value
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError, AttributeError, OverflowError, OSError):
        return 0


def stage(age, fallback=False):
    if age < -5 or age >= EXPIRE:
        return "unknown"
    if age >= STALE:
        return "stale"
    if age >= PREFLIGHT:
        return "estimate"
    return "cached" if fallback else "fresh"


def active(folder):
    sessions = _read_json(folder / "sessions.json", [])
    return isinstance(sessions, list) and any(
        isinstance(row, dict) and str(row.get("session_id", "")).startswith("RUN-")
        and row.get("status") == "running"
        and time.time() - stamp(row.get("updated_at")) < 86400 for row in sessions)


def delay(path, idle=IDLE, now=None):
    now = time.time() if now is None else now
    cache = _read_json(path, {})
    if not isinstance(cache, dict):
        return 0
    last = stamp(cache.get("attempt_at"))
    interval = min(ACTIVE, idle) if active(path.parent) else idle
    if not last or last > now + 5:
        return 0
    limits = cache.get("windows") or cache.get("quotas") or {}
    if isinstance(limits, dict):
        for row in limits.values():
            reset = stamp(row.get("resets_at")) if isinstance(row, dict) else 0
            if reset > last:
                interval = min(interval, reset - last)
    return max(0, interval - (now - last))


@contextmanager
def writer(path, *, blocking=False):
    # OS locks release automatically if a process exits during a query.
    with path.with_suffix(".lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def refresh(path, fetch, *, preflight=False, force=False, idle=IDLE, cancelled=None):
    try:
        with writer(path):
            previous = _read_json(path, {})
            if not isinstance(previous, dict):
                previous = {}
            now = time.time()
            if preflight:
                # One retry per minute at most, including concurrent dispatches.
                last = stamp(previous.get("attempt_at"))
                if 0 <= now - last < 60 and delay(path, idle, now) > 0:
                    return
            elif not force and delay(path, idle, now) > 0:
                return
            try:
                result = fetch()
            except Exception:
                # Never persist raw CLI errors or stop the polling thread.
                result = {"status":"unavailable"}
            if cancelled and cancelled.is_set():
                return
            if result.get("status") in ("timeout", "network_error", "unavailable", "cli_error"):
                if previous.get("status") in ("ok", "partial") or previous.get("fallback"):
                    result = dict(previous, status=result["status"], fallback=True)
            result["attempt_at"] = now
            _atomic_write_json(path, result)
    except OSError:
        # A concurrent reader or a read-only cache must not break dispatch.
        return


def refresh_for_dispatch(store, config, mode, readings):
    from . import codex_quota as codex, antigravity as agy
    queried = False
    for name, quota in readings.items():
        if mode not in (name, "Auto"):
            continue
        now = time.time()
        age = now - stamp(quota.get("synced_at"))
        if 0 <= age < PREFLIGHT and quota.get("status") != "partial":
            continue
        if name == "Codex" and codex.enabled(config) and quota.get("source") == codex.SOURCE:
            queried = True
            refresh(store.data_dir / codex.CACHE, lambda: dict(codex.fetch_codex_quota(config=config), source=codex.SOURCE), preflight=True)
        if name == "Gemini" and agy.enabled(config) and quota.get("source") == "agy_usage":
            queried = True
            refresh(store.data_dir / agy.CACHE, agy.fetch_agy_usage, preflight=True)
    return queried
