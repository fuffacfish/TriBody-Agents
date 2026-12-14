"""Budget-aware routing and the five-hour advisor gate ledger."""

from __future__ import annotations

import datetime as dt
import math
from typing import Any

from .config import EXECUTOR_PROFILES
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
    now = now or dt.datetime.now(dt.timezone.utc)
    gate_cfg = config.get("advisor_gates", {})
    routing_cfg = config.get("routing", {})
    window_sec = int(gate_cfg.get("window_seconds", 18000))
    breaker_pct = float(routing_cfg.get("advisor_breaker_threshold_pct", 30.0))

    advisor_q = quotas.get("advisor", {})
    advisor_pct = _valid_pct(advisor_q.get("remaining_pct"))

    if config.get("hub_switch"):
        stamp = _parse_iso(advisor_q.get("synced_at"))
        if not stamp or not stamp.tzinfo or not 0 <= (now - stamp).total_seconds() <= routing_cfg.get("quota_stale_after_seconds", 21600):
            advisor_pct = None

    if advisor_pct is None:
        limit = int(gate_cfg.get("unknown_quota_limit", 2))
        mode = "unknown_quota"
    elif advisor_pct < breaker_pct:
        limit = int(gate_cfg.get("breaker_limit", 0))
        mode = "circuit_breaker"
    else:
        limit = int(gate_cfg.get("normal_limit", 3))
        mode = "normal"

    recent: list[dict[str, Any]] = []
    for row in gate_records:
        ts = _parse_iso(row.get("at"))
        if ts and 0 <= (now - ts).total_seconds() < window_sec:
            recent.append(row)

    used = len(recent)
    remaining = max(0, limit - used)
    return {
        "limit": limit,
        "used": used,
        "remaining": remaining,
        "window_hours": round(window_sec / 3600, 1),
        "mode": mode,
        "recent": list(reversed(recent[-10:])),
    }


def reserve_advisor_gate(
    store: TriBodyStore,
    event_id: str,
    gate: str,
    reason: str = "",
    override: bool = False,
) -> dict[str, Any]:
    """Reserve an advisor gate. Hub-switch installations cannot bypass limits."""
    config = store.get_config()
    if config.get("hub_switch") and override:
        return {"allowed": False, "code": "override_disabled"}
    allowed_gates = config.get("advisor_gates", {}).get(
        "allowed_gates",
        ["visual_or_tone", "major_plan_fork", "rework_arbitration"],
    )
    if gate not in allowed_gates:
        return {"allowed": False, "code": "invalid_gate", "allowed_gates": allowed_gates}
    event_id = event_id.strip()
    if not event_id:
        return {"allowed": False, "code": "missing_event_id"}

    existing = store.get_gates(limit=200)
    if any(r.get("event_id") == event_id for r in existing):
        return {"allowed": False, "code": "duplicate_event_id", "event_id": event_id}

    budget = evaluate_gate_budget(store.get_quotas(), existing, config)
    if budget["remaining"] <= 0 and not override:
        return {
            "allowed": False,
            "code": "budget_exhausted" if budget["mode"] != "circuit_breaker" else "advisor_circuit_breaker",
            "budget": budget,
        }

    record = {
        "event_id": event_id,
        "gate": gate,
        "reason": reason.strip(),
        "override": bool(override),
        "at": utc_now(),
    }
    store.append_gate(record)
    updated_budget = evaluate_gate_budget(store.get_quotas(), existing + [record], config)
    return {
        "allowed": True,
        "code": "reserved_override" if override else "reserved",
        "override": bool(override),
        "record": record,
        "budget": updated_budget,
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
    adv_pct = fresh_pct("advisor")

    hub_thin = float(r_cfg.get("hub_thin_threshold_pct", 30.0))
    exec_rec = 5 if config.get("hub_switch") else float(r_cfg.get("executor_recovery_threshold_pct", 20.0))
    adv_brk = float(r_cfg.get("advisor_breaker_threshold_pct", 30.0))
    adv_no_src = float(r_cfg.get("advisor_no_source_read_pct", 40.0))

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
    elif hub_pct is not None and hub_pct < hub_thin and (adv_pct is None or adv_pct >= adv_brk):
        tier = "advisor_thin_hub"
        recommended_hub = "advisor"
        summary_en = f"Recommended Hub: {adv_name} (thin) · {hub_name} <{hub_thin:.0f}%: route multi-step reads/edits straight to {exec_name}."
        summary_zh = f"推荐中枢：{adv_name}（轻量模式）· {hub_name} <{hub_thin:.0f}%：多步读写与修改全部交 {exec_name}。"
    elif hub_pct is None:
        tier = "unknown_conservative"
        recommended_hub = "hub"
        summary_en = f"Quota unknown · Conservative routing: keep {hub_name} lean (intent, dispatch, receipts), let {exec_name} carry heavy work."
        summary_zh = f"额度未知 · 保守三轨：{hub_name} 仅做意图拆解、派单与读回执，重活交 {exec_name}。"
    else:
        tier = "hub_thin_breaker"
        recommended_hub = "hub"
        summary_en = f"Recommended Hub: {hub_name} (thin) · {adv_name} circuit breaker (<{adv_brk:.0f}%): {exec_name} leads execution."
        summary_zh = f"推荐中枢：{hub_name}（轻量模式）· {adv_name} 熔断（<{adv_brk:.0f}%）：{exec_name} 主力执行。"

    if config.get("hub_switch") and recommended_hub == "advisor":
        recommended_hub = "hub"
        tier = "hub_thin"
        summary_en = "Keep the selected Hub. Limit work when quota is low."
        summary_zh = "保留所选主星。额度较低，减少非必要调用。"
    notes_en: list[str] = []
    notes_zh: list[str] = []
    if adv_pct is not None and adv_pct < adv_no_src and not force_advisor:
        notes_en.append(f"Keep {adv_name} off raw source reads (<{adv_no_src:.0f}%).")
        notes_zh.append(f"禁止 {adv_name} 直接翻大源码（<{adv_no_src:.0f}%）。")

    if force_advisor:
        notes_en.append(
            f"Critical-project override active: consult {adv_name} ({adv_provider}) on major_plan_fork before building (logged with override=true)."
        )
        notes_zh.append(
            f"重要项目直请顾问生效：开工前必须请示 {adv_name}（{adv_provider}）定方案/把关（绕过过度省额，账本记 override=true）。"
        )

    if config.get("hub_switch"):
        if priority == "critical" or project_hit:
            notes_en.append("Critical architecture: suggest asking the user to authorize Claude consultation; no automatic call.")
            notes_zh.append("关键架构建议向用户申请 Claude 咨询授权；不会自动调用。")
        else:
            notes_en.append("Claude consultation may be suggested after two rework rounds, subject to user authorization; no automatic call.")
            notes_zh.append("仅在两轮返工后可建议用户授权 Claude 咨询；不会自动调用。")

    gate_en = f"Advisor ledger: {budget['remaining']}/{budget['limit']} ({budget['window_hours']:g}h); <{adv_no_src:g}% summary only, <{adv_brk:g}% breaker."
    gate_zh = f"顾问账本剩余 {budget['remaining']}/{budget['limit']} 次（{budget['window_hours']:g}小时）；低于{adv_no_src:g}%仅摘要，低于{adv_brk:g}%熔断。"
    if config.get("hub_switch"):
        notes_en.append("Dispatch by complexity: simple/normal/complex/expert; Sol 6.2 low/medium/high, Astra 6.3 high. Preview and run use the same settings; low quota cannot be bypassed. Stop after three reworks.")
        notes_zh.append("默认 Sol 6.2，攻坚用 Astra 6.3。按难度决定推理强度，低于 5% 或额度未知先确认。")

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
            "hub_instruction": "主控先评估任务，给 dispatch 加 --complexity simple（小改）、normal（常规开发）、complex（跨模块调试）、expert（架构攻坚）。先去掉 --run 查看 selection 和各窗口 estimate_pct，再以同参数加 --run --wait 执行。低于 5% 或未知先提示，只有用户同意才可加 --confirm-low-quota。Claude 仅在用户明确授权后咨询，禁止自动访问。两轮返工可建议咨询，三轮后停下复盘。",
            "complexities": ["simple", "normal", "complex", "expert"],
            "default_model": "gpt-6.2-sol",
            "attack_model": "gpt-6.3-astra",
            "efforts": {"simple": "low", "normal": "medium", "complex": "high", "expert": "high"},
            "advisor_summary_below_pct": adv_no_src,
            "advisor_breaker_below_pct": adv_brk,
            "advisor_requires_user_authorization": bool(config.get("hub_switch")),
            "rework_stop_limit": int(r_cfg.get("rework_stop_limit", 3)),
        },
    }
