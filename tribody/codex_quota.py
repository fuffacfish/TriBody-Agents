"""Read Codex account limits through the App Server's stdio protocol."""

from __future__ import annotations

import datetime as dt
import json
import os
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import quota_policy as policy
from .codex_path import pinned_cli
from .store import _read_json

CACHE = "codex-rate-limits.json"
POLL_SECONDS = policy.IDLE
MAX_AGE_SECONDS = policy.EXPIRE
WINDOW_LABELS = {"300": "5h", "10080": "7d"}
SOURCE = "codex_app_server"
PLAN_TYPES = {"free", "go", "plus", "pro", "team", "business", "enterprise", "edu"}


def uses_codex(config: dict) -> bool:
    provider = config.get("roles", {}).get("executor", {}).get("provider", "")
    return str(provider).strip().casefold() == "codex"


def enabled(config: dict) -> bool:
    settings = config.get("collectors", {}).get("codex_quota", {})
    return uses_codex(config) and isinstance(settings, dict) and settings.get("enabled", True) is True


def resolve_codex_binary(config: dict) -> str | None:
    command = config.get("executors", {}).get("codex", {}).get("command")
    if isinstance(command, list) and command and isinstance(command[0], str):
        path = Path(command[0]).expanduser()
        if path.is_absolute() and path.name.lower() == "codex.exe":
            return pinned_cli(path)
        if path.is_absolute() and path.name.lower() == "codex" and path.is_file():
            return str(path)
    # On Windows use the native binary so stopping App Server also closes its pipes.
    binary = shutil.which("codex.exe" if os.name == "nt" else "codex")
    if binary:
        return binary
    bundled = (Path.home() / ".codex" / ".sandbox-bin" / "codex.exe" if os.name == "nt"
               else Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"))
    return str(bundled) if bundled.is_file() else None


class QuotaError(Exception):
    """A public status code that excludes App Server diagnostics."""


def _rpc_error(error: object) -> QuotaError:
    if isinstance(error, dict):
        message = str(error.get("message", "")).lower()
        if (error.get("code") in (401, 403)
                or any(hint in message for hint in ("log in", "login", "logged in", "sign in", "signed in",
                                                     "authentication required", "unauthorized", "chatgpt auth"))):
            return QuotaError("auth_required")
        if any(hint in message for hint in ("network", "connection", "sending request", "dns")):
            return QuotaError("network_error")
    return QuotaError("unavailable")


def _read_rate_limits(command: list[str], timeout: float, cancel: threading.Event | None = None) -> dict:
    replies: queue.Queue = queue.Queue()

    def exchange() -> None:
        def send(message: dict) -> None:
            process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()

        def result(request_id: int) -> dict:
            for line in process.stdout:
                try:
                    message = json.loads(line)
                except ValueError as exc:
                    raise QuotaError("invalid_response") from exc
                if isinstance(message, dict) and message.get("id") == request_id and "method" not in message:
                    if "error" in message:
                        raise _rpc_error(message["error"])
                    value = message.get("result")
                    if isinstance(value, dict):
                        return value
                    raise QuotaError("invalid_response")
            raise QuotaError("unavailable")

        try:
            send({"id": 1, "method": "initialize",
                  "params": {"clientInfo": {"name": "tribody_quota", "version": "1.0.0"}}})
            result(1)
            send({"method": "initialized", "params": {}})
            send({"id": 2, "method": "account/rateLimits/read"})
            replies.put(result(2))
        except QuotaError as exc:
            replies.put(exc)
        except (OSError, ValueError):
            replies.put(QuotaError("unavailable"))

    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, encoding="utf-8", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as process:
        reader = threading.Thread(target=exchange, name="codex-quota-stdio", daemon=True)
        reader.start()
        deadline = time.monotonic() + timeout
        try:
            while True:
                if cancel is not None and cancel.is_set():
                    raise QuotaError("cancelled")
                left = deadline - time.monotonic()
                if left <= 0:
                    raise queue.Empty
                try:
                    payload = replies.get(timeout=min(left, 0.1))
                    break
                except queue.Empty:
                    continue
        finally:
            try:
                process.stdin.close()
            except OSError:
                pass
            try:
                process.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            reader.join()
        if isinstance(payload, QuotaError):
            raise payload
        return payload


def _parse_quota(payload: dict) -> tuple[dict, str | None]:
    buckets = payload.get("rateLimitsByLimitId")
    bucket = buckets.get("codex") if isinstance(buckets, dict) else None
    if not isinstance(bucket, dict):
        bucket = payload.get("rateLimits")
    if not isinstance(bucket, dict) or bucket.get("limitId") not in (None, "codex"):
        return {}, None

    windows = {}
    for key in ("primary", "secondary"):
        row = bucket.get(key)
        if row is None:
            continue
        if not isinstance(row, dict):
            return {}, None
        duration = row.get("windowDurationMins")
        if duration is None:
            continue
        if type(duration) is not int:
            return {}, None
        label = str(duration)
        if label not in WINDOW_LABELS:
            continue
        used, reset = row.get("usedPercent"), row.get("resetsAt")
        if type(used) not in (int, float) or not 0 <= used <= 100 or label in windows:
            return {}, None
        if reset is not None and type(reset) is not int:
            return {}, None
        windows[label] = {"remaining_pct": round(100 - used, 8), "used_pct": used,
                          "resets_at": reset, "window_minutes": duration}
    plan = bucket.get("planType")
    return windows, plan if isinstance(plan, str) and plan in PLAN_TYPES else None


def fetch_codex_quota(timeout: float = 15.0, *, config: dict | None = None,
                     cancel: threading.Event | None = None) -> dict:
    """Return only timing and percentages. Never persist raw protocol messages."""
    binary = resolve_codex_binary(config or {})
    if not binary:
        return {"status": "missing_cli"}
    try:
        windows, plan = _parse_quota(_read_rate_limits([binary, "app-server", "--listen", "stdio://"], timeout, cancel))
    except queue.Empty:
        return {"status": "timeout"}
    except QuotaError as exc:
        return {"status": str(exc)}
    except OSError:
        return {"status": "unavailable"}
    if not windows:
        return {"status": "invalid_response"}
    sample = {"status": "ok", "source": SOURCE, "checked_at": int(time.time()), "windows": windows}
    if plan:
        sample["plan_type"] = plan
    return sample


def _iso(timestamp: int) -> str:
    return dt.datetime.fromtimestamp(timestamp, dt.timezone.utc).isoformat().replace("+00:00", "Z")


def executor_quota(data_dir: Path) -> dict:
    """Project a fresh reading onto the quota fields used by routing and Orbit."""
    sample = _read_json(data_dir / CACHE, {})
    if not isinstance(sample, dict):
        sample = {}
    status = sample.get("status", "pending")
    if status not in ("pending", "ok", "missing_cli", "timeout", "auth_required",
                      "network_error", "invalid_response", "unavailable"):
        status = "unavailable"
    now = time.time()
    checked = sample.get("checked_at")
    try:
        last_success = _iso(checked) if type(checked) is int and 0 < checked <= now + 5 else None
    except (ValueError, OSError, OverflowError):
        last_success = None
    age = now - checked if last_success else MAX_AGE_SECONDS
    cached = bool(sample.get("fallback"))
    fresh = (status == "ok" or cached) and last_success is not None and age < MAX_AGE_SECONDS
    windows = sample.get("windows")
    if not isinstance(windows, dict):
        windows = {}

    parsed = {}
    for duration in WINDOW_LABELS.keys() & windows.keys():
        row = windows[duration]
        parsed[duration] = {"window_minutes": int(duration), "remaining_pct": None, "used_pct": None, "resets_at": None}
        if not fresh:
            continue
        try:
            pct, reset = row["remaining_pct"], row["resets_at"]
            if type(pct) not in (int, float) or not 0 <= pct <= 100:
                continue
            if reset is not None and (type(reset) is not int or reset <= now):
                continue
            parsed[duration].update(remaining_pct=pct, used_pct=round(100 - pct, 8),
                                    resets_at=_iso(reset) if reset is not None else None)
        except (KeyError, OSError, OverflowError, TypeError, ValueError):
            continue
    valid = [duration for duration, row in parsed.items() if row["remaining_pct"] is not None]
    quota = {"source": SOURCE, "remaining_pct": None, "window_label": "unknown",
             "resets_at": None, "synced_at": None, "last_success_at": last_success,
             "status": status, "windows": parsed}
    if valid:
        limiting = min(valid, key=lambda duration: (parsed[duration]["remaining_pct"], int(duration)))
        quota.update(parsed[limiting], window_label=WINDOW_LABELS[limiting], synced_at=last_success,
                     status="ok" if len(valid) == len(parsed) else "partial")
    elif status == "ok":
        quota["status"] = "stale"
    quota["cache_state"] = policy.stage(age, cached) if valid else "unknown"
    quota["age_seconds"] = max(0,int(age)) if valid else None
    if cached:
        quota["last_error"] = status
        if valid:
            quota["status"] = "cached"
    plan = sample.get("plan_type")
    if isinstance(plan, str) and plan in PLAN_TYPES:
        quota["plan_type"] = plan
    return quota


class CodexQuotaMonitor:
    """Refresh from the local account on demand and according to activity while the live server runs."""

    def __init__(self, data_dir: Path, config: dict) -> None:
        self.cache = data_dir / CACHE
        self._config = config
        self._condition = threading.Condition()
        self._stop: threading.Event | None = None
        self._thread: threading.Thread | None = None
        self._closed = False
        self._refreshing = False
        self._next_poll = 0.0
        self._manual = False

    def configure(self, run: bool) -> None:
        with self._condition:
            if self._closed or run == (self._stop is not None):
                return
            if run:
                self._stop = threading.Event()
                self._next_poll = 0.0
                self._manual = self._thread is not None
                if self._thread is None:
                    self._thread = threading.Thread(target=self._poll, name="codex-quota", daemon=True)
                    self._thread.start()
            else:
                self._stop.set()
                self._stop = None
            self._condition.notify_all()

    def refresh(self) -> bool:
        with self._condition:
            if self._stop is None:
                return False
            if not self._refreshing:
                self._manual = True
                self._next_poll = 0.0
                self._condition.notify()
            return True

    def refreshing(self) -> bool:
        with self._condition:
            return self._stop is not None and (self._refreshing or self._next_poll == 0.0)

    def close(self) -> None:
        self.configure(False)
        with self._condition:
            self._closed = True
            self._condition.notify_all()
        if self._thread is not None:
            self._thread.join()

    def _poll(self) -> None:
        while True:
            with self._condition:
                while not self._closed:
                    if self._stop is None:
                        self._condition.wait()
                        continue
                    remaining = policy.delay(self.cache, POLL_SECONDS)
                    if self._manual or remaining <= 0:
                        break
                    self._next_poll = time.monotonic() + remaining
                    self._condition.wait(min(5, remaining))
                if self._closed:
                    return
                stop, manual = self._stop, self._manual
                self._manual = False
                self._refreshing = True
            policy.refresh(self.cache, lambda: dict(fetch_codex_quota(config=self._config, cancel=stop),
                           source=SOURCE), force=manual, idle=POLL_SECONDS, cancelled=stop)
            with self._condition:
                self._refreshing = False
                if self._stop is stop and not self._manual:
                    self._next_poll = time.monotonic() + 1
                    self._condition.wait(0.2)
