"""Executor pools are separate from the Hub and from the two role cards."""
from pathlib import Path
import shutil
from . import deepseek
from .codex_path import codex_binary
from .lane import LANE_POLICY
from .scheduler import choose, estimate, infer_complexity, pending_cost

DISPATCH_STEPS = (
    "用 dispatch --exec configured --task-id <任务号> --client <实际入口> --expected-version <当前任务版本> "
    "--complexity <simple|normal|complex|expert> --wait 和简报预演。核对 preflight.executable、selection.allowed、"
    "provider 和 estimate_pct，完成必要审批。准备和运行必须保留任务号、入口、版本及相同参数。"
    "先加 --prepare-plan，核对计划成功及执行方、模型和强度，再去掉 --prepare-plan，"
    "加 --plan-id <plan_id> --expect-provider <selection.provider> --run。版本变化须重新准备。"
)
QUOTA_GUIDANCE = (
    "Codex 和 Gemini 的剩余额度在 5% 至 15% 时提示紧张但不降档。"
    "实际或预估剩余额度低于 5% 或额度未知时，先获用户同意再加 --confirm-low-quota。"
    "DeepSeek 执行器仅手动选择，按量计费，余额未知时须人工核实。"
)
MODES = ("Codex", "Gemini", "DeepSeek", "Auto")
AUTO_PROVIDERS = ("Codex", "Gemini")
GEMINI_EFFORTS = {"simple": "low", "normal": "medium", "complex": "high", "expert": "xhigh"}
GEMINI = {k: "gemini-4-neon-" + k for k in GEMINI_EFFORTS.values()}
DEEPSEEK_EFFORTS = {"simple": "low", "normal": "high", "complex": "max", "expert": "max"}
DEEPSEEK_REASONING_EFFORTS = ("low", "high", "max")
DEEPSEEK_MODELS = {
    "DeepSeek-V4.1-Flash": "DeepSeek-V4.1-Flash",
    "deepseek-flash": "DeepSeek-V4.1-Flash",
    "DeepSeek-V4-Pro": "DeepSeek-V4-Pro",
    "deepseek-v4-pro": "DeepSeek-V4-Pro",
}


def agy_path(*, probe=None):
    path = Path.home() / "AppData/Local/agy/bin/agy.exe"
    if probe:
        probe.check(path)
    which = probe.which if probe else shutil.which
    return str(path) if path.is_file() else which("agy")


def pools(store, config, quotas=None):
    from .antigravity import usage_snapshot, enabled
    quotas = store.get_quotas() if quotas is None else quotas
    gemini = {}
    if enabled(config):
        if config.get("roles", {}).get("hub", {}).get("provider") == "Gemini":
            gemini = quotas.get("hub", {})
        else:
            shadow = dict(config, roles={"hub": {"provider": "Gemini"}})
            gemini = usage_snapshot(store.data_dir, shadow, {})[0].get("hub", {})
    hub = quotas.get("hub", {})
    is_deepseek_hub = config.get("roles", {}).get("hub", {}).get("provider") == "DeepSeek"
    balance = (hub if is_deepseek_hub and hub.get("source") == "deepseek_api"
               else deepseek.balance_snapshot(store.data_dir, config))
    return {"Codex": quotas.get("executor", {}), "Gemini": gemini,
            "DeepSeek": balance}


def plan(config, readings, rows, brief, mode, complexity=None, model=None, effort=None, confirm=False):
    if mode not in MODES:
        raise ValueError("Unsupported executor mode")
    level = complexity or infer_complexity(brief)
    if mode == "Auto" and model:
        raise ValueError("Use a fixed executor for manual model selection")
    candidates = {}
    for provider in (AUTO_PROVIDERS if mode == "Auto" else [mode]):
        is_g = provider == "Gemini"
        q = readings[provider]
        if provider == "DeepSeek":
            if effort is not None and effort not in DEEPSEEK_REASONING_EFFORTS:
                raise ValueError("Unsupported DeepSeek reasoning effort")
            if model is not None and model not in DEEPSEEK_MODELS:
                raise ValueError("Unsupported DeepSeek model")
            pick = choose(brief, {}, complexity=level)
            ds_effort = effort or DEEPSEEK_EFFORTS[level]
            ds_model = DEEPSEEK_MODELS[model] if model is not None else "DeepSeek-V4.1-Flash"
            allowed = True
            reason = "DeepSeek DSH · " + (q.get("balance_display") or "ready")
            if not (q["dsh_found"] if "dsh_found" in q else deepseek.dsh_path(config)):
                pick["unavailable"] = True
                allowed, reason = False, "DSH CLI not found"
            elif not (q["key_configured"] if "key_configured" in q else deepseek.api_key_present()):
                allowed, reason = False, "DEEPSEEK_API_KEY not set"
            elif q.get("status") == "ok" and q.get("is_available") is False and not confirm:
                allowed, reason = False, "DeepSeek balance depleted; confirmation required"
            pick.update(provider=provider, mode=mode, allowed=allowed, reason=reason,
                        model=ds_model,
                        effort=ds_effort, estimate_pct={}, pending_pct={}, projected_pct=None,
                        cache_state=q.get("status", "pending"), warning=None)
            candidates[provider] = pick
            continue
        pick = choose(brief, q, complexity=level, model=None if is_g else model,
                      effort=None if is_g and effort == "xhigh" else effort,
                      confirmed_low_quota=confirm, stale_seconds=config.get("routing", {}).get("quota_stale_after_seconds", 21600))
        remain = pick["quota_remaining_pct"]
        if is_g:
            if model and model not in GEMINI.values():
                raise ValueError("Use a Gemini Neon model for the Gemini executor")
            if model and effort and model != GEMINI[effort]:
                raise ValueError("Gemini model and effort conflict")
            pick["effort"] = effort or GEMINI_EFFORTS[level]
            if model:
                pick["effort"] = model.rsplit("-", 1)[1]
            pick["model"] = GEMINI[pick["effort"]]
            pick["reason"] = "Gemini Neon · " + ("unknown quota" if remain is None else f"{remain:g}% remaining")
        elif model and model not in ("gpt-6-sol", "gpt-6.2-sol", "gpt-6.3-astra"):
            raise ValueError("Unsupported Codex model")
        binary = agy_path() if is_g else codex_binary(config)
        if not binary:
            pick.update(allowed=False, reason="CLI unavailable", unavailable=True)
        pick.update(provider=provider, mode=mode)
        pick["estimate_pct"] = estimate(rows, pick)
        pick["cache_state"] = q.get("cache_state", "fresh" if remain is not None else "unknown")
        pick["pending_pct"] = pending_cost(rows, provider, q, pick["estimate_pct"])
        pick["projected_pct"] = min((max(0, x["remaining_pct"] - pick["pending_pct"][k] - (pick["estimate_pct"][k] or 0))
                                      for k, x in pick["windows"].items()), default=None)
        if mode == "Auto" and pick["cache_state"] == "stale":
            pick["reason"] += "; stale reading, prefer current data"
        if binary and pick["projected_pct"] is not None and pick["projected_pct"] < 5 and not confirm:
            pick.update(allowed=False, reason="Estimated balance below 5%; confirmation required")
        balance = pick["projected_pct"]
        pick["warning"] = ("unknown" if balance is None else "critical" if balance < 5 else
                           "low" if balance < 15 else "prefer_alternative" if balance < 30 else None)
        candidates[provider] = pick
    def rank(p):
        left = p["projected_pct"]
        # Prefer known, usable balances. Preserve headroom on the Hub pool.
        score = (left if left is not None else -100) - 5 * (p["provider"] == config.get("roles", {}).get("hub", {}).get("provider"))
        if p["model"] == "gpt-6.3-astra" and level == "expert":
            score += 10
        band = 0 if left is None else 1 if left < 5 else 2 if left < 15 else 3 if left < 30 else 4
        return p["allowed"], not p.get("unavailable"), left is not None, p["cache_state"] != "stale", band, score
    selected = max(candidates.values(), key=rank).copy()
    selected["candidates"] = {k: {key: v[key] for key in ("allowed", "model", "effort", "quota_remaining_pct", "estimate_pct", "projected_pct", "cache_state", "warning", "reason")} for k,v in candidates.items()}
    return selected


def describe(store, cfg, quotas, routing):
    mode = cfg.get("executor_mode", "Codex")
    readings = pools(store, cfg, quotas)
    rows = store.scheduler_history()
    pick = plan(cfg, readings, rows, "", mode, "normal")
    provider = pick["provider"]
    routing.update(executor_mode=mode, executor_provider=provider, executor_preview=pick)
    policy = routing["dispatch_policy"]
    policy["gemini_models"] = GEMINI
    policy["hub_instruction"] = (
        "按任务创建时的 executor_mode 派单，旧任务默认 Codex。" + DISPATCH_STEPS
        + "Auto 只选择一次，不因失败跨服务重试。"
        "按 selection.provider、model、effort 和 allowed 执行。" + QUOTA_GUIDANCE
        + "同账号不叠加额度。Claude 须单独授权。两次返工可建议咨询，三次停止复盘。"
        + LANE_POLICY["instruction_zh"])
    if mode == "Auto":
        picks = {level: pick if level == "normal" else plan(cfg, readings, rows, "", mode, level)
                 for level in ("simple", "normal", "complex", "expert")}
        policy.update(default_model=pick["model"], attack_model=picks["expert"]["model"],
                      efforts={level: p["effort"] for level, p in picks.items()},
                      auto_providers={level: p["provider"] for level, p in picks.items()},
                      auto_models={level: p["model"] for level, p in picks.items()})
    elif provider == "Gemini":
        policy.update(default_model=GEMINI[GEMINI_EFFORTS["normal"]],
                      attack_model=GEMINI[GEMINI_EFFORTS["expert"]], efforts=dict(GEMINI_EFFORTS))
    if provider == "Gemini":
        routing.update(executor_profile="gemini", profile_summary_zh="Gemini 4 Neon，按任务复杂度和可用额度分档。",
                       profile_summary_en="Gemini 4 Neon with adaptive effort.")
    if mode != "Codex":
        routing["summary_zh"] = f"执行器 {mode} · 常规任务预计使用 {provider}。低于 30% 优先换池，低于 5% 或额度未知需确认。Claude 仅经授权咨询。"
        routing["summary_en"] = f"Executor {mode} · Normal task preview: {provider}. Claude requires authorization."
        if not pick["allowed"]:
            routing["tier"] = "quota_confirmation"
        elif routing.get("tier") not in ("hub_thin", "advisor_thin_hub"):
            routing["tier"] = "adaptive"
    if provider == "DeepSeek":
        policy.update(default_model="DeepSeek-V4.1-Flash", attack_model="DeepSeek-V4.1-Flash",
                      efforts=dict(DEEPSEEK_EFFORTS))
        routing.update(executor_profile="deepseek", profile_summary_zh="DeepSeek DSH · 按量 API",
                       profile_summary_en="DeepSeek DSH · Metered API",
                       summary_zh="执行 DeepSeek · 按量 API，仅手动切换。余额未知时须人工核实。自动选择仅使用 Codex 和 Gemini。",
                       summary_en="Executor DeepSeek · Metered API, manual only. Verify unknown balances manually. Auto uses Codex and Gemini only.")
    if pick["warning"] == "low":
        routing["summary_zh"] += " 当前额度紧张，保留任务需要的推理强度。"
    if routing.get("hub_provider") == "DeepSeek":
        routing["hub_entry"] = "DeepSeek Harness Desktop"
        routing["summary_zh"] = "主控 DeepSeek Harness 桌面版 · 新任务按量计费。 " + routing["summary_zh"]
        routing["summary_en"] = "DeepSeek Harness Desktop Hub · New tasks, metered. " + routing["summary_en"]
        routing["hub_api_balance"] = {k: readings["DeepSeek"].get(k) for k in
                                      ("source", "status", "balance_display", "synced_at")}
        policy["hub_instruction"] += "新任务在 DeepSeek Harness 桌面版手动选模，按量计费。本机 API 余额不代表桌面账户。"
    return readings
