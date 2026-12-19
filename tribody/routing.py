"""Quota-aware routing and advisor gate ledger reporting."""

from __future__ import annotations

import datetime as dt
import math
from typing import Any

from .config import EXECUTOR_PROFILES
from .providers import DISPATCH_STEPS, QUOTA_GUIDANCE
from .scheduler import CODEX_TIERS
from .store import TriBodyStore, utc_now


def _parse_iso(stamp: str | None) -> dt.datetime | None:
    if not stamp:
        return None
    try:
        return dt.datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None


def _valid_pct(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(value) and 0.0 <= float(value) <= 100.0:
        return float(value)
    return None


def evaluate_gate_budget(
    quotas: dict[str, Any],
    gate_records: list[dict[str, Any]],
    config: dict[str, Any],
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Summarize ledger activity. Retain the quotas argument for API compatibility."""
    now = now or dt.datetime.now(dt.timezone.utc)
    window_sec = int(config.get("advisor_gates", {}).get("window_seconds", 18000))

    recent: list[dict[str, Any]] = []
    for row in gate_records:
        ts = _parse_iso(row.get("at"))
        if ts and ts.tzinfo and 0 <= (now - ts).total_seconds() < window_sec:
            recent.append(row)

    return {
        "limit": None,
        "used": len(recent),
        "remaining": None,
        "window_hours": round(window_sec / 3600, 1),
        "mode": "unlimited",
        "recent": list(reversed(recent[-10:])),
    }


def reserve_advisor_gate(
    store: TriBodyStore,
    event_id: str,
    gate: str,
    reason: str = "",
    override: bool = False,
) -> dict[str, Any]:
    """Record a consultation gate without calling the advisor."""
    config = store.get_config()
    allowed_gates = config.get("advisor_gates", {}).get(
        "allowed_gates",
        ["visual_or_tone", "major_plan_fork", "rework_arbitration"],
    )
    if gate not in allowed_gates:
        return {"allowed": False, "code": "invalid_gate", "allowed_gates": allowed_gates}
    event_id = event_id.strip()
    if not event_id:
        return {"allowed": False, "code": "missing_event_id"}

    record = {
        "event_id": event_id,
        "gate": gate,
        "reason": reason.strip(),
        "override": bool(override),
        "at": utc_now(),
    }
    records = store.append_gate_once(record)
    if records is None:
        return {"allowed": False, "code": "duplicate_event_id", "event_id": event_id}
    return {
        "allowed": True,
        "code": "reserved_override" if override else "reserved",
        "override": bool(override),
        "record": record,
        "budget": evaluate_gate_budget({}, records, config),
    }


def evaluate_routing(
    quotas: dict[str, Any],
    gate_records: list[dict[str, Any]],
    config: dict[str, Any],
    now: dt.datetime | None = None,
    priority: str = "normal",
    project: str | None = None,
) -> dict[str, Any]:
    now = now or dt.datetime.now(dt.timezone.utc)
    r_cfg = config.get("routing", {})
    profile = r_cfg.get("executor_profile", "astra63")
    if not isinstance(profile, str) or profile not in EXECUTOR_PROFILES:
        profile = "astra63"
    roles = config.get("roles", {})
    stale_after = int(r_cfg.get("quota_stale_after_seconds", 21600))

    hub_name = roles.get("hub", {}).get("name", "Hub")
    exec_name = roles.get("executor", {}).get("name", "Executor")
    adv_name = roles.get("advisor", {}).get("name", "Advisor")
    adv_provider = roles.get("advisor", {}).get("provider", "Claude")

    def fresh_pct(role: str) -> float | None:
        q = quotas.get(role, {})
        ts = _parse_iso(q.get("synced_at"))
        if ts is not None and abs((now - ts).total_seconds()) > stale_after:
            return None
        return _valid_pct(q.get("remaining_pct"))

    hub_pct = fresh_pct("hub")
    exec_pct = fresh_pct("executor")

    hub_thin = float(r_cfg.get("hub_thin_threshold_pct", 30.0))
    exec_rec = 5 if config.get("hub_switch") else float(r_cfg.get("executor_recovery_threshold_pct", 20.0))

    must_list = [str(p).strip().lower() for p in r_cfg.get("must_consult_projects", []) if str(p).strip()]
    project_hit = bool(project and project.strip().lower() in must_list)
    # Legacy installations retain their existing policy. Production hub-switch
    # installations only recommend a human-approved consultation.
    force_advisor = not bool(config.get("hub_switch")) and ((priority == "critical") or project_hit)

    budget = evaluate_gate_budget(quotas, gate_records, config, now=now)

    if exec_pct is not None and exec_pct < exec_rec:
        tier = "executor_recovery"
        recommended_hub = "hub"
        summary_en = f"Recommended Hub: {hub_name} · Executor recovery (<{exec_rec:.0f}%): handle small tasks directly, pause heavy dispatches."
        summary_zh = f"推荐中枢：{hub_name} · {exec_name} 额度回收（<{exec_rec:.0f}%）：轻量任务直做，重活暂缓派发。"
    elif hub_pct is not None and hub_pct >= hub_thin:
        tier = "standard_3track"
        recommended_hub = "hub"
        summary_en = f"Recommended Hub: {hub_name} · Standard 3-track routing: delegate heavy builds & verification to {exec_name}."
        summary_zh = f"推荐中枢：{hub_name} · 常规三轨路由：重型开发、数据处理与验收派给 {exec_name}。"
    elif hub_pct is not None and hub_pct < hub_thin:
        tier = "advisor_thin_hub"
        recommended_hub = "advisor"
        summary_en = f"Recommended Hub: {adv_name} (thin) · {hub_name} <{hub_thin:.0f}%: route multi-step reads/edits straight to {exec_name}."
        summary_zh = f"推荐中枢：{adv_name}（轻量模式）· {hub_name} <{hub_thin:.0f}%：多步读写与修改全部交 {exec_name}。"
    else:
        tier = "unknown_conservative"
        recommended_hub = "hub"
        summary_en = f"Quota unknown · Conservative routing: keep {hub_name} lean (intent, dispatch, receipts), let {exec_name} carry heavy work."
        summary_zh = f"额度未知 · 保守三轨：{hub_name} 仅做意图拆解、派单与读回执，重活交 {exec_name}。"

    if config.get("hub_switch") and recommended_hub == "advisor":
        recommended_hub = "hub"
        tier = "hub_thin"
        summary_en = "Keep the selected Hub. Limit work when quota is low."
        summary_zh = "保留所选主星。额度较低，减少非必要调用。"
    notes_en: list[str] = []
    notes_zh: list[str] = []
    if force_advisor:
        notes_en.append(
            f"Critical project: ask the user to authorize {adv_name} ({adv_provider}) consultation on major_plan_fork before building."
        )
        notes_zh.append(
            f"重要项目建议在开工前向用户申请授权，请 {adv_name}（{adv_provider}）在 major_plan_fork 关口把关。"
        )

    if config.get("hub_switch"):
        if priority == "critical" or project_hit:
            notes_en.append("Critical architecture: suggest asking the user to authorize Claude consultation; no automatic call.")
            notes_zh.append("关键架构建议向用户申请 Claude 咨询授权；不会自动调用。")
        else:
            notes_en.append("Claude consultation is available whenever the user authorizes it; no automatic call.")
            notes_zh.append("用户随时可授权咨询 Claude；不会自动调用。")

    gate_en = f"Advisor ledger: {budget['used']} recorded ({budget['window_hours']:g}h); user-authorized consultations have no call or quota cap."
    gate_zh = f"顾问近 {budget['window_hours']:g} 小时已记录 {budget['used']} 次；经用户授权即可咨询，无次数与额度限制。"
    if config.get("hub_switch"):
        tiers = ", ".join(f"{level} {model} {effort}" for level, (model, effort) in CODEX_TIERS.items())
        notes_en.append(f"Codex simple/normal/complex/expert: {tiers}. Preview uses normal. Confirm low or unknown quota. Pause after three unresolved corrections to the same issue.")
        notes_zh.append(f"Codex 档位：{tiers}。默认预览 normal，低于 5% 或额度未知先确认。")

    return {
        "hub_provider": roles.get("hub", {}).get("provider"),
        "executor_provider": roles.get("executor", {}).get("provider"),
        "tier": tier,
        "recommended_hub": recommended_hub,
        "priority": priority,
        "must_consult": force_advisor,
        "consult_target": "advisor" if force_advisor else None,
        "consult_provider": adv_provider if force_advisor else None,
        "override": force_advisor,
        "required_gate": "major_plan_fork" if force_advisor else None,
        "executor_profile": profile,
        "profile_summary_en": EXECUTOR_PROFILES[profile]["summary_en"],
        "profile_summary_zh": EXECUTOR_PROFILES[profile]["summary_zh"],
        "summary_en": " ".join([summary_en, *notes_en, gate_en]),
        "summary_zh": "".join([summary_zh, *notes_zh, gate_zh]),
        "gate_budget": budget,
        "dispatch_policy": {
            "hub_instruction": DISPATCH_STEPS + QUOTA_GUIDANCE + "Claude 仅在用户明确授权后咨询，禁止自动访问。两轮返工可建议咨询，三轮后停下复盘。",
            "complexities": list(CODEX_TIERS),
            "default_model": CODEX_TIERS["normal"][0],
            "attack_model": CODEX_TIERS["expert"][0],
            "codex_models": {level: model for level, (model, _) in CODEX_TIERS.items()},
            "efforts": {level: effort for level, (_, effort) in CODEX_TIERS.items()},
            "advisor_summary_below_pct": None,
            "advisor_breaker_below_pct": None,
            "advisor_requires_user_authorization": True,
            "rework_stop_limit": int(r_cfg.get("rework_stop_limit", 3)),
        },
    }
