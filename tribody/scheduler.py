"""Local dispatch policy and quota-window accounting (versioned for new runs)."""

from __future__ import annotations

import datetime as dt
import statistics
from .quota_policy import MIN_SAMPLES, EXPIRE, stamp
from typing import Any

POLICY_VERSION = 2
MODELS = {"sol": "gpt-6.2-sol", "astra63": "gpt-6.3-astra"}
EFFORTS = ("low", "medium", "high")
CODEX_TIERS = {
    "simple": (MODELS["sol"], "medium"),
    "normal": (MODELS["astra63"], "low"),
    "complex": (MODELS["astra63"], "medium"),
    "expert": (MODELS["astra63"], "high"),
}
COMPLEXITIES = tuple(CODEX_TIERS)
_WINDOW_ALIASES = {"5h": "300", "7d": "10080"}


def _time(value: Any) -> dt.datetime | None:
    try:
        if isinstance(value, (int, float)):
            return dt.datetime.fromtimestamp(value, dt.timezone.utc)
        if isinstance(value, str):
            return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(dt.timezone.utc)
    except (ValueError, TypeError, OverflowError):
        pass
    return None


def infer_complexity(prompt: str) -> str:
    brief = prompt[:3000].casefold()
    if any(term in brief for term in ("攻坚", "重大架构", "架构重构", "hard problem", "architecture redesign")):
        return "expert"
    if any(term in brief for term in ("返工", "rework", "第三轮", "third revision")):
        return "complex"
    if any(term in brief for term in ("架构", "跨模块", "系统设计", "architecture", "migration", "攻坚")):
        return "complex"
    if len(brief) < 240 and not any(term in brief for term in ("实现", "开发", "重构", "implement", "refactor")):
        return "simple"
    return "normal"


def quota_windows(quota: dict[str, Any], stale_seconds: int = 21600) -> dict[str, dict[str, Any]]:
    """Discard reset or unsynchronised readings; never use stale percentages."""
    now = dt.datetime.now(dt.timezone.utc)
    synced = _time(quota.get("synced_at"))
    if quota.get("source") in ("agy_usage", "codex_app_server"):
        stale_seconds = min(stale_seconds, EXPIRE)
    if not synced or not 0 <= (now - synced).total_seconds() < stale_seconds:
        return {}
    raw = quota.get("windows")
    if not isinstance(raw, dict) or not raw:
        raw = {str(quota.get("window_label", "unknown")): quota}
    result = {}
    for name, row in raw.items():
        if not isinstance(row, dict):
            continue
        pct, reset = row.get("remaining_pct"), _time(row.get("resets_at"))
        if type(pct) not in (int, float) or not 0 <= pct <= 100:
            continue
        if reset is not None and reset <= now:
            continue
        result[str(name)] = {"remaining_pct": float(pct), "resets_at": reset.isoformat() if reset else None}
    return result


def choose(prompt: str, quota: dict[str, Any], *, complexity: str | None = None,
           model: str | None = None, effort: str | None = None,
           confirmed_low_quota: bool = False, stale_seconds: int = 21600) -> dict[str, Any]:
    if complexity is not None and complexity not in COMPLEXITIES:
        raise ValueError("Invalid complexity")
    if effort is not None and effort not in EFFORTS:
        raise ValueError("Invalid reasoning effort")
    if model is not None and (not model or any(c.isspace() for c in model)):
        raise ValueError("Invalid model")
    task_class = complexity or infer_complexity(prompt)
    windows = quota_windows(quota, stale_seconds)
    remaining = min((w["remaining_pct"] for w in windows.values()), default=None)
    default_model, default_effort = CODEX_TIERS[task_class]
    chosen_model = model or default_model
    chosen_effort = effort or default_effort
    allowed = confirmed_low_quota or (remaining is not None and remaining >= 5)
    why = "Model and effort selected by complexity"
    if remaining is None:
        why = "Quota unknown"
    elif remaining < 5:
        why = "Below 5%"
    elif remaining < 15:
        why = "Low quota; prefer another pool"
    elif remaining < 30:
        why = "Prefer a healthier pool; retain requested effort"
    return {"policy_version": POLICY_VERSION, "complexity": task_class,
            "model": chosen_model, "effort": chosen_effort, "quota_remaining_pct": remaining,
            "windows": windows, "allowed": allowed, "reason": why if allowed else why + "; execution blocked until fresh quota or confirmation"}


def estimate(rows: list[dict[str, Any]], choice: dict[str, Any]) -> dict[str, float | None]:
    """Median observed percentage-point cost per matching window and task class."""
    out = {}
    for window in choice["windows"]:
        duration = _WINDOW_ALIASES.get(window, window)
        costs = {row["run_id"]: row["cost_pct"] for row in rows
                 if row.get("phase") == "after" and row.get("run_id")
                 and _WINDOW_ALIASES.get(row.get("window"), row.get("window")) == duration
                 and row.get("result", "done_unverified") == "done_unverified"
                 and row.get("complexity") == choice["complexity"]
                 and row.get("model") == choice["model"] and row.get("effort") == choice["effort"]
                 and row.get("attribution") == "isolated" and type(row.get("cost_pct")) in (int, float)
                 and 0 <= row["cost_pct"] <= 100}
        out[window] = statistics.median(costs.values()) if len(costs) >= MIN_SAMPLES else None
    return out


def window_cost(before: dict[str, Any], after: dict[str, Any]) -> float | None:
    if before.get("resets_at") != after.get("resets_at"):
        return None
    delta = before["remaining_pct"] - after["remaining_pct"]
    return round(delta, 4) if delta >= 0 else None


def pending_cost(rows, provider, quota, forecast):
    """Account for work started since the reading without debiting it twice."""
    result = {w:0.0 for w in forecast}
    if quota.get("cache_state") not in ("estimate","stale"):
        return result
    windows = {_WINDOW_ALIASES.get(window, window): window for window in result}
    seen = set()
    for row in rows:
        window = row.get("window")
        key = (row.get("run_id"), windows.get(_WINDOW_ALIASES.get(window, window)))
        if (row.get("phase") != "before" or row.get("provider") != provider or not key[0]
                or key in seen or key[1] not in result
                or stamp(row.get("at")) <= stamp(quota.get("synced_at"))):
            continue
        seen.add(key)
        value = row.get("estimate_pct")
        if type(value) in (float, int) and 0 <= value <= 100:
            result[key[1]] += value
    return result
