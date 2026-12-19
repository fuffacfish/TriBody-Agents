"""Workspace paths and customizable Three-Body role configuration."""

from __future__ import annotations

import copy
from contextlib import contextmanager
import json
import os
import random
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

# Serialize config reads and JSON writes; nested helpers require a reentrant lock.
_CONFIG_LOCK = threading.RLock()

ROLE_IDS = ("hub", "executor", "advisor")
HUB_PROVIDERS = ("Codex", "Gemini", "DeepSeek")


def hub_patch(config, provider):
    if provider not in HUB_PROVIDERS:
        raise ValueError("Unsupported Hub")
    options = config.get("hub_switch")
    if not isinstance(options, dict) or not options.get("gemini_model"):
        raise ValueError("hub_not_configured")
    model = {"Codex": "Codex Desktop", "Gemini": options["gemini_model"],
             "DeepSeek": "DeepSeek Harness Desktop"}[provider]
    return {"roles": {"hub": {"provider": provider, "model": model}}}

EXECUTOR_PROFILES = {
    "sol": {
        "model": "GPT-6.2 Sol",
        "interaction_mode": "micro_brief_62",
        "default_effort": "high",
        "reuse_rounds_limit": 4,
        "rollout_mb_limit": 1.5,
        "summary_en": "GPT-6.2 Sol for simple tasks. GPT-6.3 Astra for normal, complex and expert tasks.",
        "summary_zh": "简单任务用 GPT-6.2 Sol，常规、复杂与攻坚任务用 GPT-6.3 Astra。"
    },
    "astra63": {
        "model": "GPT-6.3 Astra",
        "interaction_mode": "contract_loop_63",
        "default_effort": "high",
        "visual_loop_effort": "persistent",
        "reuse_rounds_limit": 6,
        "rollout_mb_limit": 3.0,
        "summary_en": "Astra 6.3 (contract & visual-loop): the selected Hub locks intent/boundaries; <=2KB brief may link spec.md; 3D/UI/charts use capped persistent + view_image self-check; audio/video uses native frames+audio.",
        "summary_zh": "Astra 6.3（合约闭环模式）：由所选主控确认意图与禁区；<=2KB 报文可外链 spec.md；3D/UI/图表走限时 persistent + 强制看图自修；音视频直开原生帧与音轨理解。"
    }
}

DEFAULT_CONFIG: dict[str, Any] = {
    "schema_version": 1,
    "project_name": "TriBody 三体 Agent 监工台",
    "default_language": "zh",
    "default_theme": "dark",
    "lane": "auto",
    "server": {
        "host": "127.0.0.1",
        "port": 8765,
    },
    "roles": {
        "hub": {
            "id": "hub",
            "name": "Hub",
            "provider": "Gemini",
            "model": "Gemini 4 Neon",
            "role_en": "Coordinate & Verify",
            "role_zh": "中枢调度与验收",
            "color": "#3B82F6",
            "accent": "#7C3AED",
            "radius": 0.59,
        },
        "executor": {
            "id": "executor",
            "name": "Executor",
            "provider": "Codex",
            "model": "GPT-6.3 Astra",
            "role_en": "Execute & Deliver",
            "role_zh": "主力执行与交付",
            "color": "#10A37F",
            "accent": "#34D399",
            "radius": 0.31,
        },
        "advisor": {
            "id": "advisor",
            "name": "Advisor",
            "provider": "Claude",
            "model": "Claude Opus",
            "role_en": "Consult on Gates",
            "role_zh": "关键关口顾问",
            "color": "#D97757",
            "accent": "#FFB547",
            "radius": 0.34,
        },
    },
    "routing": {
        "executor_profile": "astra63",
        "hub_thin_threshold_pct": 30.0,
        "executor_recovery_threshold_pct": 20.0,
        "advisor_breaker_threshold_pct": 30.0,
        "advisor_no_source_read_pct": 40.0,
        "quota_stale_after_seconds": 21600,
        "rework_stop_limit": 3,
        "must_consult_projects": [],
    },
    "executors": {
        "codex": {
            "command": ["codex", "exec", "{prompt}"],
            "timeout_seconds": 600,
            "max_log_bytes": 16384,
        }
    },
    "collectors": {
        "antigravity": {"enabled": False},
        "codex_quota": {"enabled": True},
        "codex_sessions": {
            "enabled": False,
            "active_window_seconds": 600,
            "max_satellites": 6,
        }
    },
    "advisor_gates": {
        "window_seconds": 18000,
        "normal_limit": 3,
        "unknown_quota_limit": 2,
        "breaker_limit": 0,
        "allowed_gates": [
            "visual_or_tone",
            "major_plan_fork",
            "rework_arbitration",
        ],
    },
    "workflow_profile": {
        "subscriptions": {"codex": "unknown", "gemini": "unknown"},
        "interview_completed": False,
        "primary_domain": "",
        "approval_boundaries": [
            "Destructive deletes or force pushes",
            "Public publishing or external messages",
            "Credentials, secrets, or billing actions",
        ],
    },
}


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def resolve_data_dir(explicit: str | Path | None = None, *, create=True) -> Path:
    if explicit:
        path = Path(explicit).expanduser().resolve()
    elif os.environ.get("TRIBODY_HOME"):
        path = Path(os.environ["TRIBODY_HOME"]).expanduser().resolve()
    else:
        path = (repo_root() / "data").resolve()
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def load_config(data_dir: Path, *, strict: bool = False, private=False) -> dict[str, Any]:
    with _CONFIG_LOCK:
        cfg_path = data_dir / "config.json"
        if not cfg_path.exists():
            return copy.deepcopy(DEFAULT_CONFIG)
        try:
            user_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            if not isinstance(user_cfg, dict):
                raise ValueError("Expected a JSON object")
            if not private:
                user_cfg.pop("_handover", None)
            return deep_merge(DEFAULT_CONFIG, user_cfg)
        except (OSError, ValueError):
            if strict:
                raise
            return copy.deepcopy(DEFAULT_CONFIG)


def _configure_console_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _replace_with_retry(source: Path, destination: Path) -> None:
    with _CONFIG_LOCK:
        for attempt in range(10):
            try:
                source.replace(destination)
                return
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.015 * (1.5 ** attempt) + random.uniform(0, 0.01))


def _atomic_write_json(path: Path, payload: Any) -> None:
    with _CONFIG_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
        try:
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            _replace_with_retry(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


@contextmanager
def edit_config(data_dir, *, strict=True):
    """Serialize every settings writer, including desktop switches and CLI CAS."""
    from .quota_policy import writer
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "config.json"
    with _CONFIG_LOCK, writer(path, blocking=True):
        config = load_config(data_dir, strict=strict, private=True)
        state = config.pop("_handover", {})
        yield config, state
        config.pop("_handover", None)
        if state:
            state["version"] += 1
        _atomic_write_json(path, dict(config, _handover=state) if state else config)


def save_config(data_dir: Path, config: dict[str, Any]) -> Path:
    with edit_config(data_dir, strict=False) as (current, _):
        current.clear()
        current.update(deep_merge(DEFAULT_CONFIG, config))
    return data_dir / "config.json"


def ensure_initialized(data_dir: Path) -> Path:
    with _CONFIG_LOCK:
        cfg_path = data_dir / "config.json"
        if not cfg_path.exists():
            with edit_config(data_dir):
                pass
        return cfg_path


def update_config(data_dir: Path, patch: dict[str, Any], *, strict: bool = False) -> dict[str, Any]:
    """Merge a partial settings form without resetting other local preferences."""
    with edit_config(data_dir, strict=strict) as (config, _):
        config.update(deep_merge(config, patch))
    return config
