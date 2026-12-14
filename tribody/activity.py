"""Opt-in, read-only Antigravity desktop and CLI activity snapshots.

The local SQLite schema is version-dependent. Only a positive, fresh run state
and a recognized model for that turn produce a satellite. No transcript,
title, prompt, credential, or provider session identifier is exported.
"""

from __future__ import annotations

import datetime as dt
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

_FRESH_SECONDS = 300
_MAX_ACTIVE = 32
_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_ERRORS = (OSError, sqlite3.Error, ValueError, OverflowError)


def _open_readonly(path: Path) -> sqlite3.Connection:
    # Live WAL files must be visible. With no WAL, immutable avoids creating
    # SQLite's own -wal/-shm files in the provider's directory.
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
        raise ValueError("Unavailable metadata file")
    wal, shm = (Path(str(path) + suffix) for suffix in ("-wal", "-shm"))
    if wal.is_symlink() or shm.is_symlink() or (wal.exists() and not shm.is_file()):
        raise ValueError("Unavailable SQLite sidecars")
    uri = path.as_uri() + "?mode=ro" + ("" if wal.exists() else "&immutable=1")
    return sqlite3.connect(uri, uri=True, timeout=0.02)


_Read = Callable[[int, int], bytes]
_Span = tuple[int, int]


def _varint(read: _Read, pos: int, end: int) -> tuple[int, int]:
    value = 0
    for shift in range(0, 70, 7):
        if pos >= end:
            break
        byte = read(pos, 1)[0]
        pos += 1
        value |= (byte & 127) << shift
        if byte < 128:
            return value, pos
    raise ValueError("Invalid protobuf integer")


def _field(read: _Read, span: _Span | int | None, number: int) -> _Span | int | None:
    """Locate a protobuf field by reading only tags and lengths. Skip bodies by offset."""
    if not isinstance(span, tuple):
        raise ValueError("Expected a nested message")
    pos, end = span
    for _ in range(64):
        if pos >= end or pos >= 8192:
            break
        tag, pos = _varint(read, pos, end)
        field, kind = divmod(tag, 8)
        if kind == 0:
            value, pos = _varint(read, pos, end)
            if field == number:
                return value
        elif kind == 2:
            size, pos = _varint(read, pos, end)
            if pos + size > end:
                raise ValueError("Truncated metadata")
            if field == number:
                return pos, pos + size
            pos += size
        elif kind in (1, 5):
            pos += 8 if kind == 1 else 4
        else:
            raise ValueError("Unsupported wire type")
    return None


def _model(read: _Read, size: int, last_input: int, generation: bool) -> tuple[str, str]:
    root = (0, size)
    if generation:
        # Generation field 2 contains the packed indexes of steps it produced.
        # Never borrow a previous turn's model after the user switches models.
        indexes = _field(read, root, 2)
        if not isinstance(indexes, tuple) or not 0 < indexes[1] - indexes[0] <= 512:
            raise ValueError("Missing generation step indexes")
        pos, end = indexes
        while pos < end:
            step, pos = _varint(read, pos, end)
            if step <= last_input:
                raise ValueError("Previous generation")
        planner = _field(read, root, 3)
        if planner is not None:
            name = _field(read, planner, 28)
        elif size <= 8192:
            # The compact representation has no planner field.
            name = _field(read, _field(read, root, 1), 19)
        else:
            raise ValueError("Unknown generation format")
    else:
        step = _field(read, root, 3)
        if not isinstance(step, int) or step < last_input:
            raise ValueError("Previous executor")
        planner = _field(read, _field(read, root, 10), 1)
        name = _field(read, planner, 28)
    if not isinstance(name, tuple) or not 1 <= name[1] - name[0] <= 103:
        raise ValueError("Missing model")
    model = read(name[0], name[1] - name[0])
    if not re.fullmatch(rb"(gemini|claude)-[a-z0-9.-]{1,96}", model):
        raise ValueError("Unknown model")
    model_id = model.decode("ascii")
    return model_id.split("-", 1)[0], model_id


def _session_path(directory: Path, sid: str) -> Path:
    if not _UUID.fullmatch(sid):
        raise ValueError("Invalid conversation identifier")
    return directory / "conversations" / f"{sid}.db"


def _session_mtime(directory: Path, sid: str) -> float:
    # The CLI can report the year 0001 until a new turn finishes. Only use
    # per-session file times to check freshness, never to infer a run or model.
    path = _session_path(directory, sid)
    wal = Path(str(path) + "-wal")
    if path.parent.is_symlink() or path.is_symlink() or wal.is_symlink():
        raise ValueError("Unsupported session link")
    return max(path.stat().st_mtime, wal.stat().st_mtime if wal.is_file() else 0)


def _session_model(directory: Path, sid: str, last_input: int) -> tuple[str, str]:
    if type(last_input) is not int or last_input < -1:
        raise ValueError("Invalid conversation metadata")
    with closing(_open_readonly(_session_path(directory, sid))) as db:
        db.execute("BEGIN")  # Keep the input index and the metadata read in one snapshot.
        tables = {r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name IN ('steps', 'gen_metadata', 'executor_metadata')"
        )}
        if "steps" in tables:
            # Type 14 denotes user input. Do not select any step payload.
            latest = db.execute("SELECT max(idx) FROM steps WHERE step_type = 14").fetchone()[0]
            if latest is not None:
                if type(latest) is not int:
                    raise ValueError("Invalid input step")
                last_input = max(last_input, latest)
        for table in ("gen_metadata", "executor_metadata"):
            if table not in tables:
                continue
            row = db.execute(
                f"SELECT rowid, length(data), typeof(data) FROM {table} ORDER BY idx DESC LIMIT 1"
            ).fetchone()
            if not row:
                continue
            rowid, size, kind = row
            if kind != "blob" or not size:
                raise ValueError("Invalid metadata")
            if hasattr(db, "blobopen"):
                with db.blobopen(table, "data", rowid, readonly=True) as blob:
                    return _model(lambda pos, n: blob[pos:pos + n], size, max(0, last_input), table == "gen_metadata")

            # Python 3.10 has no incremental SQLite BLOB API.
            def read(pos: int, n: int) -> bytes:
                return db.execute(f"SELECT substr(data, ?, ?) FROM {table} WHERE rowid = ?",
                                  (pos + 1, n, rowid)).fetchone()[0]

            return _model(read, size, max(0, last_input), table == "gen_metadata")
    raise ValueError("No current metadata")


def _timestamp(value: str) -> float:
    if not isinstance(value, str):
        raise ValueError("Invalid timestamp")
    # SQLite's Go timestamps can trim fractional seconds to 1–5 digits.
    # Python 3.10 accepts only 3 or 6.
    value = re.sub(r"\.(\d{1,9})(?=Z|[+-])", lambda m: "." + m[1][:6].ljust(6, "0"), value)
    stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("Missing time zone")
    return stamp.timestamp()


def collect_activity(*, home: Path | None = None, now_ts: float | None = None) -> dict[str, Any]:
    """Return transient provider sessions. The caller handles opt-in and role mapping."""
    base = (Path.home() if home is None else home) / ".gemini"
    now = time.time() if now_ts is None else now_ts
    records: dict[str, tuple[float, Path, int]] = {}
    available = partial = False
    for name in ("antigravity", "antigravity-cli"):
        directory = base / name
        path = directory / "conversation_summaries.db"
        try:
            if not path.exists():
                continue
            with closing(_open_readonly(path)) as db:
                rows = db.execute(
                    "SELECT conversation_id, status, killed, last_modified_time, last_user_input_step_index "
                    "FROM conversation_summaries WHERE status <> '' "
                    "ORDER BY (status='CASCADE_RUN_STATUS_RUNNING') DESC, last_modified_time DESC LIMIT 512"
                ).fetchall()
            available = True
        except _ERRORS:
            partial = True
            continue
        for sid, status, killed, modified, last_input in rows:
            if not isinstance(sid, str):
                partial = True
                continue
            # The desktop mirrors CLI conversations and can report them as
            # idle mid-turn. The CLI's own index and metadata win on overlap.
            records.pop(sid, None)
            if status == "CASCADE_RUN_STATUS_IDLE" or killed == 1:
                continue
            running = status == "CASCADE_RUN_STATUS_RUNNING" and killed == 0
            try:
                if running and isinstance(modified, str) and modified.startswith("0001-01-01"):
                    updated = _session_mtime(directory, sid)
                else:
                    updated = _timestamp(modified)
            except _ERRORS:
                partial |= running
                continue
            if running:
                records[sid] = (updated, directory, last_input)
            elif now - updated <= _FRESH_SECONDS:
                partial = True

    sessions = []
    counts = {"gemini": 0, "claude": 0}
    unknown = 0
    for sid, (updated, directory, last_input) in records.items():
        if not -5 <= now - updated <= _FRESH_SECONDS:
            partial = True
            continue
        if len(sessions) + unknown >= _MAX_ACTIVE:
            partial = True
            break
        try:
            role, model = _session_model(directory, sid, last_input)
        except _ERRORS:
            unknown += 1
            continue
        counts[role] += 1
        sessions.append({
            "session_id": f"COL-AG-{role.upper()}-{counts[role]:02d}",
            "role": role,
            "model": model,
            "label": f"Antigravity · {role.title()} #{counts[role]}",
            "status": "running",
            "task_id": None,
            "updated_at": dt.datetime.fromtimestamp(updated, dt.timezone.utc).isoformat(timespec="seconds"),
        })
    status = "unavailable" if not available else "partial" if partial or unknown else "ok"
    return {"sessions": sessions, "unattributed": unknown, "status": status}
