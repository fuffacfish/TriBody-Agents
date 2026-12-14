"""Synthetic Antigravity summaries and executor headers. Never opens the user's data."""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import tempfile
import unittest
import uuid
from contextlib import closing
from pathlib import Path

from tribody.activity import _model, collect_activity

_RUNNING = "CASCADE_RUN_STATUS_RUNNING"
_IDLE = "CASCADE_RUN_STATUS_IDLE"
_ZERO = "0001-01-01 00:00:00+00:00"
_NOW = 1_800_000_000


def _varint(n: int) -> bytes:
    return bytes([n]) if n < 128 else bytes([128 | n & 127]) + _varint(n >> 7)


def _blob(tag: int, body: bytes) -> bytes:
    return _varint(tag * 8 + 2) + _varint(len(body)) + body


def _executor(model: bytes, step: int = 10) -> bytes:
    # A model name also occurs in unrelated configuration. Only 10/1/28 counts.
    planner = _blob(13, b"gemini-unrelated" + bytes(3000)) + _blob(28, model) + _blob(41, bytes(9000))
    return b"\x18" + _varint(step) + _blob(10, _blob(1, planner))


class ActivityTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "用户 #1"
        self.desktop = self.home / ".gemini" / "antigravity"
        self.cli = self.home / ".gemini" / "antigravity-cli"

    def snapshot(self) -> dict:
        return collect_activity(home=self.home, now_ts=_NOW)

    def summary(self, root: Path, *, sid: str = "", status: str = _RUNNING, age: int = 1,
                killed: int = 0, step: int = 2, modified: str | None = None) -> str:
        root.mkdir(parents=True, exist_ok=True)
        sid = sid or str(uuid.uuid4())
        stamp = modified or dt.datetime.fromtimestamp(_NOW - age, dt.timezone.utc).isoformat()
        with closing(sqlite3.connect(root / "conversation_summaries.db")) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS conversation_summaries (conversation_id TEXT PRIMARY KEY, "
                       "status, killed, last_modified_time, last_user_input_step_index, title)")
            db.execute("INSERT OR REPLACE INTO conversation_summaries VALUES (?, ?, ?, ?, ?, 'PRIVATE TITLE')",
                       (sid, status, killed, stamp, step))
        return sid

    def session(self, root: Path, sid: str, header: bytes | None, input_step: int = 0) -> Path:
        path = root / "conversations" / f"{sid}.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE executor_metadata (idx INTEGER PRIMARY KEY, data BLOB)")
            db.execute("CREATE TABLE steps (idx INTEGER PRIMARY KEY, step_type INTEGER)")
            db.execute("INSERT INTO steps VALUES (?, 14)", (input_step,))
            if header is not None:
                db.execute("INSERT INTO executor_metadata VALUES (0, ?)", (header,))
        return path

    def test_missing_or_bad_database_is_unavailable(self) -> None:
        self.assertEqual(self.snapshot(), {"sessions": [], "unattributed": 0, "status": "unavailable"})
        self.assertFalse(self.home.exists())
        self.desktop.mkdir(parents=True)
        (self.desktop / "conversation_summaries.db").write_bytes(b"wrong format")
        self.assertEqual(self.snapshot()["status"], "unavailable")
        self.summary(self.cli, status=_IDLE)
        self.assertEqual(self.snapshot()["status"], "partial")

    def test_anonymous_roles_and_cli_authority_over_desktop_mirror(self) -> None:
        first = self.summary(self.desktop)
        self.session(self.desktop, first, _executor(b"gemini-4-neon-medium"))
        second = self.summary(self.cli, step=-1, modified="2027-01-15 07:59:59.12345+00:00")
        self.session(self.cli, second, _executor(b"claude-opus-5-5-medium"))
        self.summary(self.desktop, sid=second, status=_IDLE, age=0)
        before = sorted(self.home.rglob("*"))
        snapshot = self.snapshot()
        self.assertEqual(snapshot["status"], "ok")
        self.assertEqual({s["role"]: s["model"] for s in snapshot["sessions"]}, {
            "gemini": "gemini-4-neon-medium", "claude": "claude-opus-5-5-medium",
        })
        self.assertEqual(sorted(self.home.rglob("*")), before)
        for private in (str(self.home), first, second, "PRIVATE TITLE", "gemini-unrelated"):
            self.assertNotIn(private, json.dumps(snapshot, ensure_ascii=False))
        self.summary(self.desktop, sid=second)
        self.assertEqual(len(self.snapshot()["sessions"]), 2)
        self.summary(self.cli, sid=second, status=_IDLE)
        self.summary(self.desktop, sid=first, status=_IDLE)
        self.assertEqual(self.snapshot(), {"sessions": [], "unattributed": 0, "status": "ok"})

    def test_idle_killed_unknown_stale_and_future(self) -> None:
        self.summary(self.desktop, status="")
        self.summary(self.desktop, status=_IDLE, modified=_ZERO)
        self.summary(self.desktop, killed=1)
        self.assertEqual(self.snapshot()["status"], "ok")
        for age in (301, -10):
            sid = self.summary(self.desktop, age=age)
            self.session(self.desktop, sid, _executor(b"claude-opus"))
        self.summary(self.desktop, status="NEW_STATUS")
        self.summary(self.desktop, modified="bad timestamp")
        self.assertEqual(self.snapshot(), {"sessions": [], "unattributed": 0, "status": "partial"})

    def test_missing_unsupported_stale_and_unsafe_models_stay_unattributed(self) -> None:
        self.summary(self.cli, sid="../invalid")
        self.summary(self.cli)
        for data in (None, b"\x80", b"\x18\x01\x52\x7f", _executor(b"other"), _executor(b"claude-old", step=1)):
            self.session(self.cli, self.summary(self.cli), data)
        self.session(self.cli, self.summary(self.cli, step=-1), _executor(b"claude-old"), input_step=12)
        self.assertEqual(self.snapshot(), {"sessions": [], "unattributed": 8, "status": "partial"})

    def test_zero_cli_date_uses_fresh_session_file_only_with_running_signal(self) -> None:
        sid = self.summary(self.cli, modified=_ZERO, step=-1)
        path = self.session(self.cli, sid, None)
        os.utime(path, (_NOW, _NOW))
        self.assertEqual(self.snapshot(), {"sessions": [], "unattributed": 1, "status": "partial"})
        os.utime(path, (_NOW - 600, _NOW - 600))
        self.assertEqual(self.snapshot(), {"sessions": [], "unattributed": 0, "status": "partial"})
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("INSERT INTO executor_metadata VALUES (1, ?)", (_executor(b"claude-sonnet"),))
            db.commit()
            wal = Path(str(path) + "-wal")
            os.utime(path, (_NOW - 600, _NOW - 600))
            os.utime(wal, (_NOW, _NOW))
            self.assertEqual([s["role"] for s in self.snapshot()["sessions"]], ["claude"])
            self.summary(self.cli, sid=sid, status=_IDLE, modified=_ZERO)
            self.assertEqual(self.snapshot()["sessions"], [])

    def test_model_change_visible_in_wal_and_no_previous_turn_fallback(self) -> None:
        sid = self.summary(self.desktop)
        path = self.session(self.desktop, sid, _executor(b"gemini-pro"))
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            self.summary(self.desktop, sid=sid, step=11)
            self.assertEqual(self.snapshot()["unattributed"], 1)
            db.execute("INSERT INTO executor_metadata VALUES (1, ?)", (_executor(b"claude-sonnet", 13),))
            db.commit()
            self.assertEqual(self.snapshot()["sessions"][0]["role"], "claude")
            db.execute("INSERT INTO executor_metadata VALUES (2, ?)", (b"unsupported",))
            db.commit()
            self.assertEqual(self.snapshot()["unattributed"], 1)

    def test_live_generation_uses_current_turn_and_never_reuses_older_metadata(self) -> None:
        sid = self.summary(self.cli, step=-1)
        path = self.session(self.cli, sid, _executor(b"gemini-old", 181), input_step=180)
        indexes = _blob(2, _varint(181) + _varint(182))
        compact = indexes + _blob(1, _blob(19, b"claude-sonnet"))
        expanded = indexes + _blob(3, _blob(28, b"gemini-pro")) + _blob(1, bytes(100000))
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE gen_metadata (idx INTEGER PRIMARY KEY, data BLOB)")
            for i, (payload, role) in enumerate([
                (compact, "claude"),
                (expanded, "gemini"),
                (_blob(2, _varint(179)) + _blob(3, _blob(28, b"claude-old")), None),
                (_blob(2, b"\x80") + _blob(3, _blob(28, b"gemini-example")), None),
                (indexes + _blob(3, _blob(28, b"other-model")), None),
            ]):
                db.execute("INSERT INTO gen_metadata VALUES (?, ?)", (i, payload))
                db.commit()
                result = self.snapshot()
                self.assertEqual([s["role"] for s in result["sessions"]], [role] if role else [])
                self.assertEqual(result["unattributed"], int(role is None))

    def test_generation_skips_payload_and_unrelated_fields_by_offset(self) -> None:
        hidden = b"PRIVATE CONTENT" * 128
        wire = (_blob(2, _varint(3)) + _blob(3, _blob(13, hidden) + _blob(28, b"claude-sonnet"))
                + _blob(1, hidden * 100))
        first = wire.index(hidden)
        last = wire.index(hidden, first + len(hidden))

        def read(offset: int, size: int) -> bytes:
            self.assertTrue(offset + size <= first or first + len(hidden) <= offset < offset + size <= last)
            return wire[offset:offset + size]

        self.assertEqual(_model(read, len(wire), 0, True), ("claude", "claude-sonnet"))
