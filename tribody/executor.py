"""Configurable, zero-shell real Executor dispatcher with state chain & receipt verification."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

from . import deepseek, memory
from .store import TriBodyStore, utc_now
from .providers import agy_path, plan, pools
from .scheduler import infer_complexity, quota_windows, window_cost
from .verify import create_receipt, verify_receipt

DEFAULT_EXECUTOR_CFG: dict[str, Any] = {
    "command": ["codex", "exec", "{prompt}"],
    "timeout_seconds": 600,
    "max_log_bytes": 16384,
}


def resolve_executor_argv(config: dict[str, Any], executor_name: str, prompt: str,
                          model: str | None = None, effort: str | None = None) -> list[str]:
    executors = config.get("executors", {})
    spec = executors.get(executor_name) or DEFAULT_EXECUTOR_CFG
    template = spec.get("command")
    if not isinstance(template, list) or not template:
        raise ValueError(f"Invalid executor command template for '{executor_name}'")
    argv = [str(part).replace("{prompt}", prompt) for part in template]
    if model is not None and executor_name == "codex" and "exec" in argv:
        # Rewrite the actual CLI flags, including production's preconfigured -m.
        if "-m" in argv:
            index = argv.index("-m")
            if index + 1 >= len(argv):
                raise ValueError("-m requires a model")
            argv[index + 1] = model
        else:
            argv[argv.index("exec"):argv.index("exec")] = ["-m", model]
        setting = "model_reasoning_effort="
        for index, part in enumerate(argv[:-1]):
            if part == "-c" and argv[index + 1].startswith(setting):
                argv[index + 1] = setting + effort
                break
        else:
            argv[argv.index("exec"):argv.index("exec")] = ["-c", setting + effort]
    return argv


def _truncate_bytes(text: str, max_bytes: int) -> str:
    raw = text.encode("utf-8", errors="replace")
    if len(raw) <= max_bytes:
        return text
    return raw[-max_bytes:].decode("utf-8", errors="replace")


def extract_tokens_used(text: str) -> int | None:
    codex = list(re.finditer(
        r"(?m)^[ \t]*tokens used\s*\r?\n\s*([0-9]+(?:,[0-9]{3})*)\s*(?=\Z|^--- STDERR ---$)", text
    ))
    if codex:
        try:
            value = int(codex[-1].group(1).replace(",", ""))
        except ValueError:
            return None
        return value if value > 0 else None
    dsh = [int(match.group(1)) for match in re.finditer(
        r'(?<!\\)"totalTokens"\s*:\s*([0-9]+)(?=\s*(?:[,}]|\Z))', text
    )]
    if dsh:
        positive = [value for value in dsh if value > 0]
        return sum(positive) if positive else None
    generic = list(re.finditer(r'(?<!\\)"total_tokens"\s*:\s*([0-9]+)(?=\s*(?:[,}]|\Z))', text))
    if generic:
        try:
            value = int(generic[-1].group(1))
        except ValueError:
            return None
        return value if value > 0 else None
    totals = []

    def usage(obj):
        a, b = obj.get("input_tokens"), obj.get("output_tokens")
        if type(a) is int and type(b) is int and min(a, b) >= 0:
            totals.append(a + b)
        return obj

    for line in text.splitlines():
        try:
            json.loads(line, object_hook=usage)
        except (ValueError, RecursionError):
            continue
    return sum(totals) or None


def dispatch_to_executor(
    store: TriBodyStore,
    executor_name: str,
    prompt: str,
    workspace: Path,
    execute: bool = False,
    wait: bool = True,
    timeout: int | None = None,
    task_id: str | None = None,
    verify_commands: list[str] | None = None,
    complexity: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    confirm_low_quota: bool = False,
    expect_provider: str | None = None,
) -> dict[str, Any]:
    """Build or run a configured Executor command without shell=True or credential forwarding.

    Safety defaults:
    - `execute=False` (default): resolves and prints the exact command without spawning anything.
    - `execute=True`: verifies binary on PATH, drives `queued -> running -> done_unverified/failed/timeout`,
      writes bounded run logs under `data/runs/`, and optionally runs SHA-256 `verify_receipt`.
    """
    if execute and os.environ.get("TRIBODY_EXECUTOR_CHILD") == "1":
        raise ValueError("Nested dispatch is disabled")
    config = store.get_config()
    brief = prompt
    requested = "DeepSeek" if executor_name == "deepseek" else executor_name.title()
    mode = None
    task = None
    if config.get("hub_switch") or executor_name == "deepseek":
        if executor_name not in ("codex", "gemini", "deepseek", "auto", "configured"):
            raise ValueError("Unsupported executor")
        task = next((t for t in store.get_tasks() if t["task_id"] == task_id), None) if task_id else None
        if task_id and not task:
            return {"ok": False, "state": "unknown_task"}
        mode = (task.get("executor_mode", "Codex") if task else
                config.get("executor_mode", "Codex") if executor_name == "configured" else requested)
        # Older Hub prompts hard-code --exec codex. A recorded task always wins.
        if executor_name in ("gemini", "deepseek", "auto") and requested != mode:
            return {"ok": False, "state": "task_executor_mismatch"}
        executor_name = "codex"
        if "exec" not in config.get("executors", {}).get("codex", {}).get("command", []) and mode not in ("Codex", "DeepSeek"):
            raise ValueError("Unsupported executor template")
        if execute:
            prompt = "[TriBody Executor] 你是独立执行会话。直接完成下方任务并报告结果，禁止再次派单或启动子代理。\n" + prompt
    spec = config.get("executors", {}).get(executor_name) or DEFAULT_EXECUTOR_CFG
    template = spec.get("command", [])
    managed = mode == "DeepSeek" or (config.get("hub_switch") and executor_name == "codex"
               and isinstance(template, list) and "exec" in template)
    selection = None
    card, memory_meta = ("", {})
    if mode != "DeepSeek" and executor_name in ("codex", "gemini"):
        card, memory_meta = memory.background(store, task, workspace, task_id)
        if card and os.name == "nt" and len(subprocess.list2cmdline([prompt + card]).encode("utf-16-le")) > 60000:
            card, memory_meta = "", {"memory_warning": "memory skipped (command length)"}
        prompt += card
    if managed:
        if task:
            brief = task["title"] + "\n" + brief
            if task.get("rework_count", 0) >= 3:
                return {"ok": False, "state": "rework_review_required"}
            if task.get("rework_count", 0) and not complexity:
                complexity = "complex"
            if not task.get("policy_version") and not any((complexity, model, effort)):
                model = config.get("routing", {}).get("legacy_executor_model", "gpt-6-sol")
                effort = "high"
        readings = pools(store, config)
        if execute and mode == "DeepSeek":
            if readings[mode]["dsh_found"] and expect_provider in (None, mode):
                readings[mode] = deepseek.balance_snapshot(store.data_dir, config, refresh=True)
        elif execute:
            from .quota_policy import refresh_for_dispatch
            if refresh_for_dispatch(store, config, mode, readings):
                readings = pools(store, config)
        if card and not complexity:
            complexity = infer_complexity(brief)
        selection = plan(config, readings, store.scheduler_history(), brief + card, mode, complexity, model, effort, confirm_low_quota)
        provider = selection["provider"]
        executor_name = provider.lower()
        quota = readings[provider]
        wait = True
    if executor_name == "deepseek":
        spec = config.get("executors", {}).get("deepseek", {})
        argv = [deepseek.dsh_path(config) or "dsh", "--profile", "headless", "--permission-mode",
                "workspace-write", "--approval-policy", "never", "--json", "-"]
    elif selection and executor_name == "gemini":
        argv = [agy_path() or "agy", "--sandbox", "--model", selection["model"],
                "--output-format", "json", "--print", prompt]
    else:
        argv = resolve_executor_argv(config, executor_name, prompt,
                                     selection["model"] if selection else None,
                                     selection["effort"] if selection else None)
    eff_timeout = int(timeout if timeout is not None else spec.get("timeout_seconds", 600))
    max_log = int(spec.get("max_log_bytes", 16384))
    workspace = workspace.resolve()

    if not execute:
        return {
            "ok": True,
            "dry_run": True,
            "executor": executor_name,
            "workspace": str(workspace),
            "argv": [part.replace(card, "[memory redacted]") for part in argv] if card else argv,
            **memory_meta,
            "selection": selection,
            "hint": "Dry-run only. Add --run to actually execute this command.",
        }

    if selection and expect_provider and provider != expect_provider:
        return {"ok": False, "state": "provider_changed", "selection": selection, **memory_meta}
    if selection and not selection["allowed"]:
        return {"ok": False, "state": "quota_confirmation_required", "selection": selection,
                "error": selection["reason"], **memory_meta}

    key = deepseek.read_api_key() if executor_name == "deepseek" else None
    if executor_name == "deepseek" and not key:
        return {"ok": False, "state": "missing_key"}
    binary = shutil.which(argv[0])
    if not binary and Path(argv[0]).suffix.lower() == ".ps1" and Path(argv[0]).is_file():
        binary = str(Path(argv[0]).resolve())
    if not binary:
        return {
            "ok": False,
            "state": "binary_not_found",
            "executor": executor_name,
            "binary": argv[0],
            "error": f"Executable '{argv[0]}' not found in PATH. Install it or update executors.{executor_name}.command in data/config.json.",
        }

    run_argv = [binary, *argv[1:]]
    if Path(binary).suffix.lower() == ".ps1":
        powershell = shutil.which("pwsh") or shutil.which("powershell")
        if not powershell:
            return {"ok": False, "state": "binary_not_found", "binary": "pwsh/powershell",
                    "error": "PowerShell is required to run .ps1 executor scripts."}
        run_argv = [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", *run_argv]
    # Windows CreateProcess supports .cmd/.bat launchers without shell=True.

    run_id = f"RUN-{uuid.uuid4().hex[:8].upper()}"
    runs_dir = store.data_dir / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    log_path = runs_dir / f"{run_id}.log"
    patch_path = None
    if executor_name == "deepseek" and selection:
        patch_path = deepseek.write_effort_patch(runs_dir, run_id, selection["model"],
                                                 selection["effort"] or "high")
        at = run_argv.index("--profile") + 2
        run_argv[at:at] = ["--patch", str(patch_path)]

    # Ensure linked task exists if not provided
    if not task_id:
        task = store.create_task(
            title=brief.splitlines()[0][:80] or f"Dispatch {executor_name}",
            owner="executor",
            project=workspace.name,
            track="track2",
            stage="execute",
            progress=20,
            policy_version=selection["policy_version"] if selection else None,
            executor_mode=mode if selection else None,
        )
        task_id = task["task_id"]

    if selection:
        started = utc_now()
        overlap = any(s.get("status") == "running" and s["session_id"].startswith("RUN-")
                      for s in store.get_sessions())
        for window, sample in (selection["windows"] or {"unknown": {}}).items():
            store.record_scheduler({"run_id": run_id, "task_id": task_id, "phase": "before", "provider": provider, "mode": mode,
                                    "at": utc_now(), "policy_version": selection["policy_version"],
                                    "complexity": selection["complexity"], "model": selection["model"],
                                    "effort": selection["effort"], "window": window,
                                    "estimate_pct": selection["estimate_pct"].get(window), **sample, **memory_meta})

    # State 1: queued -> running
    states = ["queued", "running"]
    store.upsert_session(run_id, role="executor", label=f"{executor_name}: {brief[:48]}", status="running", task_id=task_id)
    store.record_dispatch(
        source="hub",
        target="executor",
        kind="dispatch",
        status="active",
        summary=f"[{run_id}] {executor_name} · {brief[:75]}",
        task_id=task_id,
    )

    # Clean environment: do not inject or copy custom tokens; only ensure UTF-8
    env = dict(os.environ)
    env.pop(deepseek.KEY, None)
    if key:
        env[deepseek.KEY] = key
    env["PYTHONUTF8"] = "1"
    env["TRIBODY_EXECUTOR_CHILD"] = "1"
    if not wait:
        with log_path.open("w", encoding="utf-8") as log_file:
            proc = subprocess.Popen(
                run_argv,
                cwd=str(workspace),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        return {
            "ok": True,
            "run_id": run_id,
            "task_id": task_id,
            "pid": proc.pid,
            **memory_meta,
            "state": "running",
            "states": states,
            "log_file": f"runs/{log_path.name}",
            "selection": selection,
        }

    returncode: int | None = None
    final_state = "failed"
    log_body = ""
    tokens = None
    try:
        proc = subprocess.run(
            run_argv,
            cwd=str(workspace),
            env=env,
            **({"input": prompt} if key else {"stdin": subprocess.DEVNULL}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=eff_timeout,
        )
        returncode = proc.returncode
        combined = f"--- STDOUT ---\n{proc.stdout}\n--- STDERR ---\n{proc.stderr}\n"
        if key:
            combined = combined.replace(key, "[REDACTED]")
        tokens = extract_tokens_used(combined)
        log_body = _truncate_bytes(memory.redact_echo(combined, card), max_log)
        final_state = "done_unverified" if proc.returncode == 0 else "failed"
    except OSError as exc:
        log_body = "DSH launch failed" if key else str(exc)
    except subprocess.TimeoutExpired as exc:
        final_state = "timeout"
        out_s = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err_s = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        if key:
            out_s, err_s = out_s.replace(key, "[REDACTED]"), err_s.replace(key, "[REDACTED]")
        combined = f"TIMEOUT after {eff_timeout}s\n{out_s}\n{err_s}"
        log_body = _truncate_bytes(memory.redact_echo(combined, card), max_log)
    finally:
        if patch_path is not None:
            patch_path.unlink(missing_ok=True)

    log_path.write_text(log_body, encoding="utf-8")
    token_warning = {}
    if tokens is not None:
        try:
            store.add_tokens(dt.date.today().isoformat(), "executor", tokens, event_key=run_id)
        except OSError:
            token_warning["token_warning"] = "Could not record usage. Run tokens backfill to retry."
    if selection:
        if provider == "DeepSeek":
            after_quota = deepseek.refresh_balance(store.data_dir)
        else:
            after_quota = pools(store, config)[provider]
        after_windows = quota_windows(after_quota, int(config.get("routing", {}).get("quota_stale_after_seconds", 21600)))
        cost_amount = None
        cost_currency = None
        if (provider == "DeepSeek" and quota.get("status") == "ok"
                and after_quota.get("status") == "ok"
                and quota.get("currency") == after_quota.get("currency")):
            try:
                delta = Decimal(quota["total_balance"]) - Decimal(after_quota["total_balance"])
            except (KeyError, TypeError, ValueError, ArithmeticError):
                delta = None
            if delta is not None and delta >= 0:
                cost_amount = f"{delta:.2f}"
                cost_currency = after_quota["currency"]
        overlap |= any(s["session_id"].startswith("RUN-") and s["session_id"] != run_id
                       and s.get("updated_at", "") >= started for s in store.get_sessions())
        shared = bool(overlap or after_quota.get("shared_with") or quota.get("shared_with") or
                      config["roles"]["hub"]["provider"] == provider or (task and task.get("hub_provider") == provider))
        refreshed = (after_quota.get("synced_at") or "") > (quota.get("synced_at") or "")
        for window, before in (selection["windows"] or {"unknown": {}}).items():
            after = after_windows.get(window)
            observed = window_cost(before, after) if refreshed and before and after else None
            record = {"run_id": run_id, "task_id": task_id, "phase": "after", "provider": provider, "mode": mode,
                      "at": utc_now(), "policy_version": selection["policy_version"],
                      "complexity": selection["complexity"], "model": selection["model"],
                      "effort": selection["effort"], "window": window,
                      "before_remaining_pct": before.get("remaining_pct"),
                      "estimate_pct": selection["estimate_pct"].get(window),
                      "remaining_pct": after["remaining_pct"] if after else None,
                      "resets_at": after["resets_at"] if after else None,
                      "observed_change_pct": observed,
                      "cost_pct": observed if not shared else None,
                      "attribution": "shared_account" if shared else "isolated" if observed is not None else "unavailable",
                      "result": final_state, "tokens": tokens}
            if cost_amount is not None:
                record["cost_amount"] = cost_amount
                record["currency"] = cost_currency
            store.record_scheduler(record)
    states.append(final_state)

    # Close active satellite & record receipt / failure back to orbit
    store.upsert_session(run_id, role="executor", label=f"{executor_name} ({final_state})", status="done", task_id=task_id)

    verification: dict[str, Any] | None = None
    receipt_hash: str | None = None
    if final_state == "done_unverified" and verify_commands:
        receipt_path = runs_dir / f"{run_id}-receipt.json"
        receipt = create_receipt(
            workspace=workspace,
            task_id=task_id,
            commands=verify_commands,
            summary=f"Auto-receipt for {run_id}",
            output_path=receipt_path,
        )
        verification = verify_receipt(receipt_path)
        receipt_hash = receipt["snapshot_hash"]
        passed = verification["verdict"] == "PASS"
        states.append("verified" if passed else "verification_failed")
        store.update_task(
            task_id,
            status="done" if passed else "review",
            stage="done" if passed else "review",
            progress=100 if passed else 88,
            receipt_verified=passed,
        )
        store.record_dispatch(
            source="executor",
            target="hub",
            kind="receipt",
            status="verified" if passed else "failed",
            summary=f"[{run_id}] Receipt {verification['verdict']} ({receipt_hash[:18]})",
            task_id=task_id,
            receipt_hash=receipt_hash,
        )
    else:
        store.update_task(
            task_id,
            status="review" if final_state == "done_unverified" else "blocked",
            stage="review" if final_state == "done_unverified" else "execute",
            progress=85 if final_state == "done_unverified" else 40,
        )
        store.record_dispatch(
            source="executor",
            target="hub",
            kind="receipt",
            status=final_state,
            summary=f"[{run_id}] Executor finished: {final_state}",
            task_id=task_id,
        )

    ok = (final_state == "done_unverified") and (verification is None or verification.get("verdict") == "PASS")
    return {
        "ok": ok,
        "run_id": run_id,
        "task_id": task_id,
        "executor": executor_name,
        "returncode": returncode,
        "state": states[-1],
        "states": states,
        "log_file": f"runs/{log_path.name}",
        "verification": verification,
        "selection": selection,
        "at": utc_now(),
        **token_warning,
        **memory_meta,
    }
