"""Backup configuration policy, instance selection, daily worker and CLI."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import threading

from . import handover
from .backup_store import (ERRORS, FILES, ID, PRIVATE, BackupError, BackupStore, allowed,
                           atomic, check, component, delivery_part, digest, error_code,
                           inventory, local, locked, mkdir, require, unique)
from .config import repo_root


class Archive(BackupStore):
    def __init__(self, data=None):
        repo = repo_root()
        super().__init__(repo, data or os.getenv("TRIBODY_HOME") or repo / "data", safe_config)

    def inventory(self):
        return inventory(self.data)


def safe_config(raw):
    try:
        config = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique)
    except ValueError:
        raise BackupError("invalid_config") from None
    require(isinstance(config, dict), "invalid_config")

    state = config.get("_handover")
    history = state.get("history") if isinstance(state, dict) else None

    def inspect(value, history_index=None):
        if isinstance(value, dict):
            for key, item in value.items():
                field = re.sub("[^a-z0-9]", "", key.lower())
                require(not re.search("apikey|secret|password|passwd|token|credential|privatekey|"
                                      "authorization|cookie|accesskey|authkey|passphrase|key$|^auth$|^pwd$", field)
                        and not re.search("密钥|密码|令牌", key), "sensitive_config")
                if key == "digest" and history_index is not None:
                    previous = history[history_index - 1] if history_index else None
                    require(value.get("action") in ("confirm", "cancel")
                            and isinstance(previous, dict) and previous.get("action") == "prepare"
                            and item == handover._digest(previous), "sensitive_config")
                    continue
                inspect(item)
        elif isinstance(value, list):
            # JSON decoding creates a distinct list for each path.
            for index, item in enumerate(value):
                inspect(item, index if value is history else None)
        elif isinstance(value, str):
            require(not re.search(r"\bsk[-_][\w-]{6,}|gh[pousr]_|github_pat_|AKIA[A-Z0-9]{16}|"
                                  r"bearer\s+\S+|-----BEGIN .*PRIVATE KEY|AIza[\w-]{20,}|"
                                  r"(?:api.?key|password|secret|token)\s*[:=]|://[^/\s]+:[^/\s]+@|"
                                  r"eyJ[\w-]+\.eyJ|[a-z0-9_+/=-]{40,}", value, re.I),
                    "sensitive_config")
    inspect(config)


def start_daily(app, data):
    stop = threading.Event()
    if app.demo_mode or os.getenv("TRIBODY_EXECUTOR_CHILD") == "1":
        return stop

    def worker():
        done = None
        while not stop.is_set():
            today = dt.date.today()
            if not app.demo_mode and today != done:
                try:
                    Archive(data).create(daily=True)
                    done = today
                except Exception as exc:
                    print("TriBody backup:", error_code(exc), flush=True)
            stop.wait(300)

    threading.Thread(target=worker, name="tribody-backup", daemon=True).start()
    return stop


def run(args):
    try:
        archive = Archive(args.data_dir)
        if args.action == "list":
            result = dict(snapshots=archive.ids())
        elif args.action == "status":
            result = archive.status()
        elif args.action == "create":
            result = archive.create()
        else:
            result = archive.verify(args.snapshot, getattr(args, "to", None))
        print(json.dumps(dict(ok=True, **result)))
        return 0
    except Exception as exc:
        print(json.dumps(dict(ok=False, error=error_code(exc))))
        return 1
