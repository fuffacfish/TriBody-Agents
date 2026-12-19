"""Zero-permission optional telemetry collectors (JSON drop-in inbox + opt-in session metadata)."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import threading
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any

from .config import _replace_with_retry
from .store import TriBodyStore


_HUB_EVENT = re.compile(
    rb'^[ \t]*\{[ \t]*"timestamp"[ \t]*:[ \t]*"[0-9T:.Z+-]+"[ \t]*,[ \t]*'
    rb'(?:"ordinal"[ \t]*:[ \t]*[0-9]+[ \t]*,[ \t]*)?'
    rb'"type"[ \t]*:[ \t]*"event_msg"[ \t]*,[ \t]*"payload"[ \t]*:[ \t]*'
    rb'\{[ \t]*"type"[ \t]*:[ \t]*"(task_started|(?:task|turn)_'
    rb'(?:complete|completed|aborted|cancelled|canceled|interrupted|failed|error)|error|shutdown_complete)"'
    rb'[ \t]*[,}]')


def _hub_rollout_active(sessions: Path, raw: str) -> bool:
    if not isinstance(raw, str):
        return False
    path = Path(raw.replace("\\", "/").removeprefix("//?/"))
    if (not path.is_absolute() or path.suffix.lower() != ".jsonl"
            or ".." in path.parts or not path.is_relative_to(sessions)):
        return False
    # Reject links (including junctions) before following any path component.
    current = sessions.parent
    for part in path.relative_to(current).parts:
        if ":" in part:
            return False
        current /= part
        if current.is_symlink() or (hasattr(current, "is_junction") and current.is_junction()):
            return False
    if not path.resolve(strict=True).is_relative_to(sessions) or not path.is_file():
        return False

    with path.open("rb") as stream:
        end = stream.seek(0, os.SEEK_END)
        floor = max(0, end - 16 * 1024 * 1024)
        carry = b""
        suffix = b""
        while end > floor:
            start = max(floor, end - 65536)
            stream.seek(start)
            block = stream.read(end - start)
            if len(block) != end - start:
                return False
            # Keep only the header and closing-brace check across block boundaries.
            rows = block.split(b"\n")
            for i in range(len(rows) - 1, -1, -1):
                row = rows[i]
                suffix = (row[-128:] + suffix)[-128:]
                header = (row[:512] + carry)[:512]
                if i == 0 and start:
                    carry = header
                    break
                event = _HUB_EVENT.match(header)
                if event:
                    return event[1] == b"task_started" and re.search(rb'}\s*}\s*$', suffix) is not None
                carry = b""
                suffix = b""
            end = start
    return False


def codex_hub_count(store: TriBodyStore, config: dict[str, Any]) -> int | None:
    """Read only a short-lived aggregate for the live desktop Hub."""
    collectors = config.get("collectors")
    option = collectors.get("codex_hub") if isinstance(collectors, dict) else None
    if (config["roles"]["hub"]["provider"] != "Codex"
            or not isinstance(option, dict) or option.get("enabled") is not True):
        return None
    try:
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").absolute()
        home = Path(home.as_posix().removeprefix("//?/"))
        if home.as_posix().startswith("//") or not home.is_absolute():
            return None
        uri = (home.absolute() / "state_5.sqlite").as_uri() + "?mode=ro"
        root = str(store.data_dir.parent.absolute()).replace("\\", "/").removeprefix("//?/").rstrip("/")
        projects = root + "/projects/"
        now = int(time.time())
        with closing(sqlite3.connect(uri, uri=True, timeout=0.1)) as db:
            candidates = db.execute("""
                WITH recent AS (
                    SELECT replace(cwd, char(92), '/') AS path, rollout_path FROM threads
                    WHERE source = ? AND originator = ? AND thread_source = ?
                      AND archived = ? AND updated_at BETWEEN ? AND ?
                ), normalized AS (
                    SELECT rtrim(CASE WHEN substr(path,1,4) = '//?/' THEN substr(path,5)
                                      ELSE path END, '/') AS dir, rollout_path FROM recent
                )
                SELECT rollout_path FROM normalized
                WHERE dir = ? COLLATE NOCASE OR
                      (substr(dir,1,?) = ? COLLATE NOCASE AND instr(dir || '/', '/../') = 0)
            """, ("vscode", "Codex Desktop", "user", 0, now - 300, now,
                  root, len(projects), projects)).fetchall()
        count = 0
        for (raw,) in candidates:
            try:
                count += _hub_rollout_active(home / "sessions", raw)
            except (OSError, ValueError, RuntimeError):
                continue
        return count
    except (sqlite3.Error, OSError, ValueError, RuntimeError):
        return None


class InboxCollector:
    """Ingests structured JSON event files dropped into `<data_dir>/inbox/`."""

    def __init__(self, store: TriBodyStore) -> None:
        self._lock = threading.RLock()
        self.store = store
        self.inbox_dir = store.data_dir / "inbox"
        self.processed_dir = self.inbox_dir / "processed"
        self.inbox_dir.mkdir(parents=True, exist_ok=True)

    def poll(self, min_interval_sec: float = 0.0) -> int:
        with self._lock:
            return self._poll_locked(min_interval_sec)

    def _poll_locked(self, min_interval_sec: float) -> int:
        if not self.inbox_dir.exists():
            return 0
        applied = 0
        for path in sorted(self.inbox_dir.glob("*.json")):
            if not path.is_file():
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                items = payload if isinstance(payload, list) else [payload]
                for item in items:
                    if isinstance(item, dict) and self._apply_event(item):
                        applied += 1
                self.processed_dir.mkdir(parents=True, exist_ok=True)
                dest = self.processed_dir / f"{int(time.time())}-{uuid.uuid4().hex}-{path.name}"
                _replace_with_retry(path, dest)
                old = sorted(self.processed_dir.glob("*.json"))
                for stale in old[:-100]:
                    stale.unlink(missing_ok=True)
            except (OSError, ValueError, KeyError):
                continue
        return applied

    def _apply_event(self, ev: dict[str, Any]) -> bool:
        kind = str(ev.get("type", "")).lower().strip()
        if kind == "quota":
            self.store.set_quota(
                role=str(ev.get("role", "")),
                remaining_pct=ev.get("remaining_pct"),
                burn_rate_pct_per_h=ev.get("burn_rate_pct_per_h"),
                window_label=str(ev.get("window_label", "5h window")),
                source=str(ev.get("source", "inbox")),
                eta_minutes=ev.get("eta_minutes"),
                resets_at=ev.get("resets_at"),
            )
            return True
        if kind == "session":
            self.store.upsert_session(
                session_id=str(ev.get("session_id", "")),
                role=str(ev.get("role", "executor")),
                label=str(ev.get("label", "")),
                status=str(ev.get("status", "running")),
                task_id=ev.get("task_id"),
            )
            return True
        if kind == "dispatch":
            self.store.record_dispatch(
                source=str(ev.get("source", "hub")),
                target=str(ev.get("target", "executor")),
                summary=str(ev.get("summary", "")),
                kind=str(ev.get("kind", "dispatch")),
                status=str(ev.get("status", "active")),
                task_id=ev.get("task_id"),
                receipt_hash=ev.get("receipt_hash"),
            )
            return True
        if kind == "task":
            task_id = ev.get("task_id")
            if task_id:
                try:
                    self.store.update_task(
                        str(task_id),
                        status=ev.get("status"),
                        owner=ev.get("owner"),
                        stage=ev.get("stage"),
                        progress=ev.get("progress"),
                        notes=ev.get("notes"),
                        rework_count=ev.get("rework_count"),
                        receipt_verified=ev.get("receipt_verified"),
                        expected_version=ev.get("expected_version", ev.get("version")),
                    )
                    return True
                except KeyError:
                    return False
            self.store.create_task(
                title=str(ev.get("title", "")),
                owner=str(ev.get("owner", "executor")),
                project=str(ev.get("project", "default")),
                notes=str(ev.get("notes", "")),
                track=str(ev.get("track", "track2")),
                status=str(ev.get("status", "in_progress")),
                receipt_verified=ev.get("receipt_verified"),
                stage=ev.get("stage"),
                progress=ev.get("progress"),
            )
            return True
        if kind == "decision":
            self.store.create_decision(
                question=str(ev.get("question", "")),
                options=list(ev.get("options", [])),
                task_id=ev.get("task_id"),
                recommended=ev.get("recommended"),
            )
            return True
        if kind == "tokens":
            extra: dict[str, Any] = {}
            companies = ev.get("companies")
            if isinstance(companies, dict):
                extra["companies"] = companies
            for field in ("company", "provider", "model"):
                value = ev.get(field)
                if isinstance(value, str) and value.strip():
                    extra[field] = value.strip()
            self.store.record_token_day(
                date_str=str(ev.get("date", "")),
                hub=int(ev.get("hub", 0)),
                executor=int(ev.get("executor", 0)),
                advisor=int(ev.get("advisor", 0)),
                **extra,
            )
            return True
        return False


def collect_local_sessions_metadata(
    store: TriBodyStore,
    enabled_override: bool | None = None,
    sessions_dir: Path | None = None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Opt-in metadata-only collector for standard local Codex session files.

    Privacy & safety guarantees:
    - Disabled by default (`collectors.codex_sessions.enabled = false`). Performs ZERO reads when off.
    - Reads ONLY file counts and `mtime` (NEVER reads file contents, transcripts, tokens, or cookies).
    - Emits ONLY sanitized generic satellite IDs/labels with zero filesystem/home paths.
    - Never fabricates quota percentages.
    """
    cfg = store.get_config().get("collectors", {}).get("codex_sessions", {})
    enabled = bool(cfg.get("enabled", False)) if enabled_override is None else bool(enabled_override)
    if not enabled:
        return {"enabled": False, "scanned": False, "active_count": 0, "satellites": []}

    active_window = int(cfg.get("active_window_seconds", 600))
    max_sats = int(cfg.get("max_satellites", 6))
    now = time.time() if now_ts is None else now_ts

    if sessions_dir is not None:
        base_dir = sessions_dir.expanduser().resolve()
    else:
        codex_home = os.environ.get("CODEX_HOME")
        base_dir = (Path(codex_home).expanduser() / "sessions") if codex_home else (Path.home() / ".codex" / "sessions")

    if not base_dir.exists() or not base_dir.is_dir():
        return {"enabled": True, "scanned": True, "active_count": 0, "satellites": []}

    recent_mtimes: list[float] = []
    for p in base_dir.rglob("*.jsonl"):
        try:
            st = p.stat()
        except OSError:
            continue
        age = now - st.st_mtime
        if -5.0 <= age <= active_window:
            recent_mtimes.append(st.st_mtime)

    recent_mtimes.sort(reverse=True)
    active_count = len(recent_mtimes)
    satellites: list[dict[str, Any]] = []

    # Mark stale collector-owned satellites idle first
    for existing in store.get_sessions():
        sid = str(existing.get("session_id", ""))
        if sid.startswith("COL-EXE-") and existing.get("status") == "running":
            store.upsert_session(sid, role="executor", label=str(existing.get("label", "")), status="idle")

    for idx, mtime in enumerate(recent_mtimes[:max_sats], start=1):
        age_min = max(0, int((now - mtime) // 60))
        sid = f"COL-EXE-{idx:02d}"
        label = f"活跃执行会话 #{idx}（{age_min}m 前活跃）"
        store.upsert_session(sid, role="executor", label=label, status="running")
        satellites.append({"session_id": sid, "role": "executor", "label": label, "age_minutes": age_min})

    return {
        "enabled": True,
        "scanned": True,
        "active_count": active_count,
        "satellites": satellites,
    }
