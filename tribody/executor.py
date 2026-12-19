"""Configurable, zero-shell real Executor dispatcher with state chain & receipt verification."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import replace
from . import review
import sys
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

from . import projects, dispatch_plan, deepseek, handover, memory, preflight, snapshots
from .preflight import denied
from .codex_path import codex_binary
from .store import COMPANY_IDS, TriBodyStore, classify_company, utc_now
from .providers import agy_path, plan, pools
from .scheduler import infer_complexity, quota_windows, window_cost
from .verify import create_receipt, project_matches, verify_receipt

DEFAULT_EXECUTOR_CFG: dict[str, Any] = {
    "command": ["codex", "exec", "{prompt}"],
    "timeout_seconds": 600,
    "max_log_bytes": 16384,
}


def _review_tokens(stderr: str) -> int | None:
    # Codex echoes the answer on stdout. Only its final stderr summary is usage.
    match = re.search(r"(?m)^[ \t]*tokens used[ \t]*\r?\n[ \t]*([0-9]+(?:,[0-9]{3})*)\s*\Z", stderr)
    if match:
        try:
            return int(match[1].replace(",", "")) or None
        except ValueError:
            pass
    return None


def _publish_review(path: Path, body: str) -> os.stat_result:
    pending = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    stream = pending.open("x", encoding="utf8")
    moved = False
    try:
        with stream:
            if stream.write(body) != len(body):
                raise OSError("Incomplete review")
        identity = pending.stat()
        # Windows rename rejects existing destinations. POSIX rename replaces them.
        if os.name == "nt":
            pending.rename(path)
            moved = True
        else:
            os.link(pending, path)
        return identity
    finally:
        if not moved:
            pending.unlink(missing_ok=True)


def _review_start_error(store, task, candidate, run_id, client):
    task_id, version = task["task_id"], task["version"] + 1
    if candidate is None or candidate.get("active_run_id") != run_id:
        return denied("plan_unavailable")
    try:
        with store._edit_task(task_id, version, finishing=run_id, client=client) as row:
            review.check(row == candidate)
            review.finish(row, run_id, "failed", "launch_failed")
    except (OSError, ValueError, KeyError, RuntimeError, TypeError):
        # Either the start or the compensating write may have committed.
        uncertain = review.recovery_required(task_id, run_id, version)
        try:
            with store._locked_tasks() as rows:
                current, = [r for r in rows if r["task_id"] == task_id]
                if current == task:
                    return denied("plan_unavailable")
                last = review.attempts(current)[-1]
                if (current["version"] != version + 1 or current.get("active_run_id")
                        or last["run_id"] != run_id or last["result"] != "failed"):
                    return uncertain
        except Exception:
            return uncertain
    return dict(ok=False, state="review_failed", run_result="failed",
                task_id=task_id, run_id=run_id, version=version + 1)


def _review_after_error(store, task_id, version, run_id, phase, path, identity):
    from . import review
    result = review.recovery_required(task_id, run_id, version)
    try:
        with store._locked_tasks() as rows:
            row, = [r for r in rows if r["task_id"] == task_id]
            last = review.attempts(row)[-1]
            review.check(last["run_id"] == run_id and last["phase"] == phase)
            state = last["result"]
            if state == "running":
                review.check(row["active_run_id"] == run_id and row["version"] == version)
            else:
                review.check(not row.get("active_run_id") and row["version"] == version + 1)
                if state == "done_unverified":
                    review.report(store, last)
                else:
                    review.check(state in ("failed", "timeout", "interrupted"))
                result = dict(ok=state == "done_unverified", state="review_failed" if state == "failed" else state,
                              run_result=state,
                              task_id=task_id, run_id=run_id, version=row["version"])
            if identity is None or not identity.st_ino or state == "done_unverified":
                return result
            for other in rows:
                if other is not row and run_id in (other.get("run_id"), other.get("active_run_id")):
                    return result
                if any(e["run_id"] == run_id and e.get("sha256")
                       for run in other.get("validation", {}).values() for e in run.get("review_attempts", [])):
                    return result
                if any(entry["run_id"].casefold() == run_id.casefold() for entry in other.get("reviews", {}).values()):
                    return result
            current = path.lstat()
            if (os.path.samestat(identity, current) and current.st_nlink == 1
                    and identity.st_size == current.st_size and identity.st_mtime_ns == current.st_mtime_ns):
                path.unlink()
    except Exception:
        # An uncertain ledger or file identity must never authorize deletion.
        pass
    return result


def resolve_executor_argv(config: dict[str, Any], executor_name: str, prompt: str,
                          model: str | None = None, effort: str | None = None) -> list[str]:
    executors = config.get("executors", {})
    spec = executors.get(executor_name, DEFAULT_EXECUTOR_CFG if executor_name == "codex" else {})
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


_DSH_TOKEN_KEYS = ("inputTokens", "outputTokens", "cacheReadTokens", "cacheWriteTokens", "totalTokens")
_JSON_VALUE_START_RE = re.compile(r"[\[{]")
_GENERIC_CACHE_KEYS = (
    "cached_input_tokens",
    "cached_tokens",
    "cache_read_input_tokens",
    "cache_read_tokens",
)


def _cached_tokens(obj: dict[str, Any]) -> int:
    for key in _GENERIC_CACHE_KEYS:
        value = obj.get(key)
        if type(value) is int and value >= 0:
            return value
    return 0


def _dsh_usage_tokens(obj: dict[str, Any]) -> int:
    # Codex/GPT baseline: uncached input + output + cache writes; cache reads are excluded.
    inp, out = obj.get("inputTokens"), obj.get("outputTokens")
    if type(inp) is int and type(out) is int and min(inp, out) >= 0:
        write = obj.get("cacheWriteTokens")
        if not (type(write) is int and write >= 0):
            write = 0
        return inp + out + write
    total = obj.get("totalTokens")
    if type(total) is int and total >= 0:
        return total
    return 0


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

    # Parse real JSON values once so nested fields or repeated plain text never double-count.
    payloads: list[Any] = []
    decoder = json.JSONDecoder()
    pos = 0
    while True:
        match = _JSON_VALUE_START_RE.search(text, pos)
        if not match:
            break
        start = match.start()
        try:
            obj, end = decoder.raw_decode(text, start)
        except (ValueError, RecursionError):
            pos = start + 1
            continue
        payloads.append(obj)
        pos = end

    dsh_seen = False
    dsh_totals: list[int] = []
    generic_total_tokens: list[int] = []
    generic_io_totals: list[int] = []
    stack: list[Any] = [payloads[i] for i in range(len(payloads) - 1, -1, -1)]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if any(key in node for key in _DSH_TOKEN_KEYS):
                dsh_seen = True
                value = _dsh_usage_tokens(node)
                if value > 0:
                    dsh_totals.append(value)
                continue
            total = node.get("total_tokens")
            if type(total) is int and total >= 0:
                generic_total_tokens.append(max(0, total - _cached_tokens(node)))
                continue
            a, b = node.get("input_tokens"), node.get("output_tokens")
            if type(a) is int and type(b) is int and min(a, b) >= 0:
                a = max(0, a - _cached_tokens(node))
                generic_io_totals.append(a + b)
                continue
            stack.extend(
                value for value in reversed(list(node.values()))
                if isinstance(value, (dict, list))
            )
        elif isinstance(node, list):
            stack.extend(reversed(node))

    if dsh_seen:
        return sum(dsh_totals) if dsh_totals else None

    # Compatibility for truncated/unparseable DSH logs: fall back to totalTokens only.
    dsh = [int(match.group(1)) for match in re.finditer(
        r'(?<!\\)"totalTokens"\s*:\s*([0-9]+)(?=\s*(?:[,}]|\Z))', text
    )]
    if dsh:
        positive = [value for value in dsh if value > 0]
        return sum(positive) if positive else None

    if generic_total_tokens:
        value = generic_total_tokens[-1]
        return value if value > 0 else None

    generic = list(re.finditer(r'(?<!\\)"total_tokens"\s*:\s*([0-9]+)(?=\s*(?:[,}]|\Z))', text))
    if generic:
        try:
            value = int(generic[-1].group(1))
        except ValueError:
            return None
        return value if value > 0 else None

    return sum(generic_io_totals) or None


_CODEX_BANNER_RE = re.compile(r"(?im)^[ \t]*OpenAI Codex v")
_MARKER_LINE_RE = re.compile(
    r"(?im)^[ \t]*(provider|model|company)[ \t]*[:=][ \t]*([^\r\n]{1,120}?)[ \t]*\r?$"
)


def _collect_structured_markers(obj: Any, found: list[tuple[str, str]], depth: int = 0) -> None:
    if depth > 4:
        return
    if isinstance(obj, dict):
        for key, value in obj.items():
            label = str(key).strip().lower()
            if label in ("provider", "model", "company") and isinstance(value, str):
                text = value.strip()
                if 0 < len(text) <= 120:
                    found.append((label, text))
            elif isinstance(value, (dict, list)):
                _collect_structured_markers(value, found, depth + 1)
    elif isinstance(obj, list):
        for item in obj[:64]:
            if isinstance(item, (dict, list)):
                _collect_structured_markers(item, found, depth + 1)


def extract_token_company(text: str) -> str:
    """Read structured provider/model/company markers from a run log; never reads chat semantics."""
    if not isinstance(text, str) or not text:
        return "unknown"
    markers: list[tuple[str, str]] = []
    if _CODEX_BANNER_RE.search(text):
        markers.append(("provider", "OpenAI Codex"))
    for match in _MARKER_LINE_RE.finditer(text):
        value = match.group(2).strip().strip("\"'")
        markers.append((match.group(1).lower(), value))
    for line in text.splitlines():
        stripped = line.strip()
        if len(stripped) > 20000 or not stripped.startswith("{"):
            continue
        try:
            payload = json.loads(stripped)
        except (ValueError, RecursionError):
            continue
        if isinstance(payload, dict):
            _collect_structured_markers(payload, markers)
    found: set[str] = set()
    for kind, value in markers:
        if not value or len(value) > 120:
            continue
        if kind == "company":
            explicit = value.strip().lower()
            mapped = explicit if explicit in COMPANY_IDS else classify_company(provider=value)
        elif kind == "provider":
            mapped = classify_company(provider=value)
        else:
            mapped = classify_company(model=value)
        if mapped != "unknown":
            found.add(mapped)
    return next(iter(found)) if len(found) == 1 else "unknown"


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
    expected_version: int | None = None,
    client: str | None = None,
    *,
    acceptance_level="auto", budget_minutes=None, delivery_type=None, auto_rework=False,
    blind_review=False, issue=None, creative=None, high_risk=False, review_phase=None, review_files=None, review_evidence=None,
    snapshot_dependencies=None,
    prepare_plan: bool = False,
    plan_id: str | None = None,
    requirements: preflight.Requirements | None = None,
    hub_permissions: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Build or run a configured Executor command without shell=True or credential forwarding.

    Safety defaults:
    - `execute=False` (default): check without spawning. Only legacy previews include argv.
    - `execute=True`: verifies binary on PATH, drives `queued -> running -> done_unverified/failed/timeout`,
      writes bounded run logs under `data/runs/`, and optionally runs SHA-256 `verify_receipt`.
    """
    if execute and os.environ.get("TRIBODY_EXECUTOR_CHILD") == "1":
        raise ValueError("Nested dispatch is disabled")
    config = store.get_config()
    requested = (executor_name, complexity, model, effort, timeout, wait, confirm_low_quota)
    if (prepare_plan and execute) or (plan_id is not None and not execute):
        return denied("invalid_plan_request")
    brief = prompt
    original_workspace = workspace
    try:
        workspace = workspace.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return denied("invalid_workspace")
    if not workspace.is_dir():
        return denied("invalid_workspace")
    task = None
    if task_id is None:
        if client is not None and client != config["roles"]["hub"]["provider"]:
            return denied("wrong_default_controller")
        from .projects import bind_task
        try:
            context = bind_task(store, workspace.name)
        except (ValueError, OSError, RuntimeError):
            return denied("task_workspace_mismatch")
        if not project_matches(context, original_workspace, store):
            return denied("task_workspace_mismatch")
    reviewing = any(x is not None for x in (review_phase, review_files, review_evidence))
    from . import workflow
    if (issue is not None or creative is not None) and (not task_id or reviewing):
        return denied("iteration_requires_execution_task")
    if blind_review and reviewing:
        return denied("blind_flag_execution_only")
    if auto_rework and (not task_id or reviewing):
        return denied("automatic_retry_requires_task")
    if expected_version is not None and task_id is None:
        return denied("unknown_task")
    if task_id is not None:
        if acceptance_level != "auto" or budget_minutes is not None or delivery_type is not None:
            return denied("acceptance_create_only", error="验收等级、预算和交付类型仅在建单时指定")
        matches = [t for t in store.get_tasks() if t.get("task_id") == task_id]
        if len(matches) != 1:
            return denied("unknown_task")
        task = matches[0]
        try:
            handover.require_control(task, client, expected_version)
            if auto_rework:
                from .acceptance import check_retry
                check_retry(task, expected_version)
        except ValueError as exc:
            return denied(str(exc))
        if expected_version is not None and (type(expected_version) is not int or expected_version != task["version"]):
            return denied("stale_task_version")
        if task.get("active_run_id"):
            return denied("task_running")
        if task.get("status") == "done":
            return denied("task_done")
        if not project_matches(task, original_workspace, store):
            return denied("task_workspace_mismatch")
        if not reviewing:
            try:
                workflow.classify(task, auto_rework, issue, creative)
                prompt += workflow.direction(task)
            except ValueError as exc:
                return denied(str(exc), error=workflow.hint(str(exc)))

        high_risk = high_risk or any(run.get("high_risk", False) for run in task.get("validation", {}).values())
        existing = task.get("acceptance_plan")
        if not reviewing and existing and existing["level"] != "L3":
            from .acceptance import requires_full
            if requires_full(prompt):
                return denied("acceptance_upgrade_required", error="简报涉及发布或安全风险，请升级至 L3 或重建任务")

    executors = config.get("executors", {})
    native = {"codex": "Codex", "gemini": "Gemini", "deepseek": "DeepSeek", "auto": "Auto"}
    name = executor_name.lower()
    recorded = task.get("executor_mode", "Codex") if task else None
    if reviewing:
        if name not in ("configured", "codex"):
            return denied("review_isolation_required")
        recorded = "Codex"
    if name == "configured" or name in native:
        mode = recorded if task else native.get(name, config.get("executor_mode", "Codex"))
        if mode not in native.values():
            return denied("unsupported_executor")
        if name in native and native[name] != mode:
            return denied("task_executor_mismatch")
        executor_name = mode.lower()
        template = executors.get("codex", DEFAULT_EXECUTOR_CFG).get("command", [])
        if mode in ("Codex", "Auto") and (not isinstance(template, list) or not template):
            if reviewing:
                return denied("review_isolation_required")
            raise ValueError("Invalid Codex template")
        managed = mode != "Codex" or "exec" in template
        if mode == "Auto" and "exec" not in template:
            raise ValueError("Auto requires a native Codex template")
    elif executor_name in executors:
        if recorded and recorded != "Codex":
            return denied("task_executor_mismatch")
        mode, managed = None, False
    else:
        return denied("unsupported_executor")
    if not managed and expect_provider and (mode or executor_name) != expect_provider:
        return denied("provider_changed")

    binding = None
    if reviewing:
        if snapshot_dependencies is not None:
            return denied("snapshot_dependencies_frozen")
        if (not requirements or requirements.role != "reviewer" or requirements.writes
                or requirements.reads or verify_commands or not task or not client or expected_version is None
                or mode != "Codex" or not managed or not review_files):
            return denied("review_isolation_required")
        requirements = replace(requirements, role="executor")
        try:
            review.validate_template(template, codex_binary(config), workspace)
        except (ValueError, OSError, TypeError, KeyError):
            return denied("review_isolation_required")

        def snapshot():
            return review.prepare(store, workspace, task, review_phase, review_files, brief_input,
                                  review_evidence, client, high_risk)
        brief_input = brief
        try:
            expected_review = snapshot()
            binding, files, prompt = expected_review
        except snapshots.SnapshotError as exc:
            return denied("snapshot_unavailable", error=str(exc))
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            return denied("review_input_invalid")
    elif task and (task.get("review_binding") or "review_retry_of" in task):
        return denied("review_isolation_required")

    def local_check():
        return preflight.check_local(store, workspace, task, config, requirements, hub_permissions)

    check = local_check()
    if not check["executable"]:
        return denied(check["reasons"][0], check=check)
    controlled = prepare_plan or plan_id is not None or (execute and task is not None)
    if controlled:
        if not client or (task is not None and expected_version is None) or not prompt.strip():
            return denied("plan_context_required")
        if execute:
            if not plan_id or not expect_provider:
                return denied("plan_required")
            try:
                dispatch_plan.validate(store, plan_id)
            except ValueError as exc:
                return denied(str(exc))
    scope = binding.get("snapshot") if reviewing else None
    dependency_hash = None
    if not reviewing:
        try:
            scope = snapshots.policy(workspace, snapshot_dependencies, store)
            if scope["system"] or workspace.parent == memory.ROOT / "projects":
                manifest = {}
                snapshots.capture(workspace, scope, store, manifest)
                dependency_hash = snapshots.dependency_hash(scope, manifest)
        except snapshots.SnapshotError as exc:
            return denied("snapshot_unavailable", error=str(exc))
    if managed and (execute or prepare_plan):
        prompt = "[TriBody Executor] 你是独立执行会话。直接完成下方任务并报告结果，禁止再次派单或启动子代理。\n" + prompt
    selection = None
    quota = {}
    if task:
        context = task
    card, memory_meta = ("", {}) if reviewing else memory.background(store, context, original_workspace, task_id)
    planned_background = card, memory_meta
    # DSH receives the prompt over stdin, outside Windows' command-line limit.
    prompt_via_stdin = mode == "DeepSeek"
    if card and not prompt_via_stdin and os.name == "nt":
        command_prompt = subprocess.list2cmdline([prompt + card])
        if len(command_prompt.encode("utf-16-le")) > 60000:
            card, memory_meta = "", {"memory_warning": "memory skipped (command length)"}
    prompt += card
    if managed:
        if task:
            brief = task["title"] + "\n" + brief
            if task.get("rework_count", 0) and not complexity:
                complexity = "complex"
            if mode == "Codex" and not task.get("policy_version") and not any((complexity, model, effort)):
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
    spec = executors.get(executor_name, {})
    if reviewing:
        try:
            binary = codex_binary(config)
            argv = review.command(template, binary, selection, workspace)
        except (ValueError, OSError, TypeError, KeyError):
            return denied("review_isolation_required")
    elif executor_name == "deepseek":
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
    if selection and expect_provider and provider != expect_provider:
        return denied("provider_changed", selection=selection, **memory_meta)
    pinned = executor_name == "codex" and Path(argv[0]).is_absolute()
    if pinned:
        if not reviewing:
            binary = codex_binary(config)
        if binary:
            argv[0] = binary
    else:
        binary = shutil.which(argv[0])
        if not binary and Path(argv[0]).suffix.lower() == ".ps1" and Path(argv[0]).is_file():
            binary = str(Path(argv[0]).resolve())
    run_argv = [binary, *argv[1:]]
    if binary and Path(binary).suffix.lower() == ".ps1":
        powershell = shutil.which("pwsh") or shutil.which("powershell")
        if not powershell:
            binary = None
        else:
            run_argv = [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", *run_argv]

    check = preflight.readiness(selection, quota, binary)
    # Legacy previews report whether a plan was built, even if quota blocks it
    # or an unmanaged command cannot yet be found.
    if not check["executable"]:
        reason = check["reasons"][0]
        unavailable = selection and selection.get("unavailable")
        if execute or prepare_plan or requirements is not None or (pinned and not binary) or unavailable:
            blocked = selection and not selection["allowed"] and not unavailable
            state = "quota_confirmation_required" if blocked else reason
            return denied(state, check=check, executor=executor_name, dry_run=not execute,
                          selection=selection, error=check["suggestions"][0], **memory_meta)
    if task is None:
        from .acceptance import plan as acceptance_plan
        try:
            resolved = acceptance_plan(store, brief, context.get("project_id", context["project"]),
                                       acceptance_level=acceptance_level, budget_minutes=budget_minutes,
                                       delivery_type=delivery_type, complexity=complexity, blind_review=blind_review)
        except (ValueError, OSError):
            return denied("invalid_acceptance_plan")
    else:
        resolved = task.get("acceptance_plan")
    fingerprint = None
    if controlled:
        try:
            identity = projects.directory_identity(workspace)
            rules = preflight.startup.require_rules()
            chosen = {k: selection.get(k) for k in ("provider", "model", "effort", "complexity",
                                                     "policy_version", "mode")} if selection else None
            fingerprint = dispatch_plan.digest([
                task, client, str(workspace), identity, config, rules,
                requested, mode, executor_name, chosen, run_argv, prompt, card, memory_meta,
                vars(requirements) if requirements else None,
                sorted(hub_permissions) if hub_permissions is not None else None,
                verify_commands, eff_timeout, wait, binding, review_phase, scope, dependency_hash,
                auto_rework, issue, creative, blind_review, high_risk, acceptance_level, budget_minutes, delivery_type, resolved,
            ])
            if execute:
                dispatch_plan.validate(store, plan_id, fingerprint)
        except (OSError, TypeError, ValueError) as exc:
            return denied(str(exc) if str(exc) in ("plan_mismatch", "plan_expired", "invalid_plan")
                          else "plan_unavailable")
    policy = None
    if resolved:
        state = task["validation"][task["run_id"]] if reviewing else dict(
            plan=resolved, blind_review=blind_review,
            complexity=(selection or {}).get("complexity") or complexity or infer_complexity(brief))
        policy = review.policy(state, high_risk)
    if not execute:
        result = dict(ok=True, dry_run=True, acceptance_plan=resolved, snapshot=scope, executor=executor_name, preflight=check,
                      selection=selection, task_version=task["version"] if task else None, **memory_meta)
        if resolved:
            from .acceptance import review_hint
            result["review_policy"] = policy
            result["acceptance_plan"] = dict(resolved, review_hint=review_hint(policy))
        if prepare_plan:
            try:
                store.data_dir.mkdir(parents=True, exist_ok=True)
                result.update(dispatch_plan.issue(store, fingerprint))
            except OSError:
                return denied("plan_unavailable")
        elif requirements is None:
            result.update(workspace=str(workspace), project=context["project"],
                          argv=[part.replace(card, "[memory redacted]") for part in argv] if card else argv,
                          hint="Prepare with --prepare-plan, --task-id, --client and --expected-version before running.")
        return result

    key = deepseek.read_api_key() if executor_name == "deepseek" else None
    if executor_name == "deepseek" and not key:
        return denied("missing_key")
    # Quota refresh may have taken time. Recheck before any task/run mutation.
    if not project_matches(context, original_workspace, store) or original_workspace.resolve() != workspace:
        return denied("task_workspace_mismatch")
    local = local_check()
    if not local["executable"]:
        return denied(local["reasons"][0], check=local)
    # Windows CreateProcess supports .cmd/.bat launchers without shell=True.

    run_id = f"RUN-{uuid.uuid4().hex[:8].upper()}"
    # Ensure linked task exists if not provided
    if not task_id:
        try:
            task = store.create_task(
                creation_plan_id=plan_id, expected_acceptance=resolved,
                acceptance_brief=brief, complexity=complexity, blind_review=blind_review, acceptance_level=acceptance_level,
                budget_minutes=budget_minutes, delivery_type=delivery_type,
                title=brief.partition("\n")[0][:80].strip() or f"Dispatch {executor_name}",
                owner="executor",
                project=workspace.name,
                track="track2",
                stage="execute",
                progress=20,
                policy_version=selection["policy_version"] if selection else None,
                executor_mode=mode or "Codex",
            )
        except ValueError as exc:
            if str(exc) == "plan_mismatch":
                return denied("plan_mismatch")
            raise
        task_id = task["task_id"]
        actual_card, actual_meta = memory.background(store, task, original_workspace, task_id)
        if ((actual_card, actual_meta) != planned_background or task["project"] != context["project"]
                or task.get("project_id") != context.get("project_id")):
            return denied("background_changed", task_id=task_id)

    review_candidate = None

    def recheck(locked_task):
        nonlocal review_candidate
        # Already inside _edit_task. Use the locked row and read-only local inputs.
        if (original_workspace.resolve() != workspace or projects.directory_identity(workspace) != identity
                or store.get_config() != config or preflight.startup.require_rules() != rules
                or (not reviewing and memory.background(store, locked_task, original_workspace) != planned_background)):
            raise ValueError("plan_mismatch")
        if reviewing:
            if (locked_task != task or snapshot() != expected_review or
                    review.command(template, codex_binary(config), selection, workspace) != run_argv):
                raise ValueError("plan_mismatch")
            review_candidate = locked_task
        current = preflight.check_local(store, workspace, locked_task, config, requirements, hub_permissions)
        if not current["executable"]:
            raise ValueError(current["reasons"][0])

    try:
        store._start_run(task_id, task["version"], run_id, workspace, client=client,
                         plan_id=plan_id, fingerprint=fingerprint, recheck=recheck, auto_rework=auto_rework, issue=issue, creative=creative,
                         review_request=dict(binding=binding, phase=review_phase, high_risk=high_risk,
                                             evidence=review_evidence) if reviewing else None,
                         execution=None if reviewing else dict(snapshot=scope, dependency_hash=dependency_hash,
                             blind_review=blind_review, high_risk=high_risk, role=getattr(requirements, "role", "executor"), executor=executor_name,
                             provider=(selection or {}).get("provider", mode),
                             complexity=(selection or {}).get("complexity") or complexity or infer_complexity(brief)))
    except (OSError, KeyError):
        if reviewing:
            return _review_start_error(store, task, review_candidate, run_id, client)
        return denied("plan_unavailable")
    except ValueError as exc:
        return denied(str(exc), task_id=task_id)

    launch_task = dict(task, plan_id=plan_id, snapshot=scope)
    result = None
    committed_review = None
    published_identity = None
    report_path = store.data_dir / "runs" / (run_id + ".review")
    fallback_reason = "launch_failed"

    def finish_review(state, body, reason, exit_code):
        nonlocal fallback_reason, committed_review
        fallback_reason = "save_failed"

        def complete(locked_task):
            nonlocal published_identity
            review.check(locked_task == review_candidate and snapshot() == expected_review)
            try:
                published_identity = _publish_review(report_path, body)
            except OSError:
                raise review.SaveError from None
            return dispatch_plan.digest(body)

        state = store._finish_run(task_id, run_id, state, review_completion=complete,
                                  review_phase=review_phase, reason=reason, exit_code=exit_code)
        committed_review = dict(ok=state == "done_unverified", state=state, run_result=state,
                                task_id=task_id, run_id=run_id, returncode=exit_code,
                                states=["queued", "running", state], executor=executor_name,
                                selection=selection, verification=None)
        return state
    try:
        if reviewing:
            with tempfile.TemporaryDirectory(prefix="tb-review-") as directory:
                temp = Path(directory).resolve()
                review.check(not temp.is_relative_to(workspace))
                isolated = temp / "work"
                isolated.mkdir()
                for rel, raw in files.items():
                    path = isolated / rel
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with path.open("xb") as stream:
                        stream.write(raw)
                fallback_reason = "binding_changed"
                live, = [r for r in store.get_tasks() if r["task_id"] == task_id]
                review.check(live == review_candidate and snapshot() == expected_review)
                fallback_reason = "launch_failed"
                args = review.command(template, codex_binary(config), selection, workspace)
                review.check(args == run_argv)
                args[-2] = str(temp / "answer")
                result = _launch(store, config, launch_task, run_id, isolated, executor_name, mode, selection,
                                 quota, args, eff_timeout, max_log, None, "review " + review_phase,
                                 prompt, "", {}, True, None, review_temp=temp, review_finish=finish_review,
                                 review_phase=review_phase)
            return store._close_review_session(task_id, run_id, dict(result, preflight=check, plan_id=plan_id,
                version=task["version"] + 2, execution_run=task["run_id"]))
        result = _launch(store, config, launch_task, run_id, workspace, executor_name, mode, selection,
                         quota if selection else None, run_argv, eff_timeout, max_log, key, brief,
                         prompt, card, memory_meta, wait, verify_commands)
        return dict(result, preflight=check, plan_id=plan_id, review_policy=policy)
    except Exception as exc:
        if committed_review is not None:
            outcome = dict(result or committed_review, preflight=check, plan_id=plan_id,
                        review_warning="Review recorded. Follow-up processing incomplete.")
            return store._close_review_session(task_id, run_id, outcome)
        if not reviewing or not isinstance(exc, (ValueError, OSError, KeyError, RuntimeError)):
            raise
        try:
            store._finish_run(task_id, run_id, "failed", review_phase=review_phase, reason=fallback_reason)
        except (OSError, ValueError, KeyError, RuntimeError):
            pass  # Either write may have committed before raising.
        outcome = _review_after_error(store, task_id, task["version"] + 1, run_id, review_phase,
                                      report_path, published_identity)
        return store._close_review_session(task_id, run_id, outcome)
    finally:
        if not reviewing and (not result or result.get("state") != "running"):
            outcome = result["run_result"] if result else "failed"
            store._finish_run(task_id, run_id, outcome)


def _launch(store, config, task, run_id, workspace, executor_name, mode, selection,
            quota, run_argv, eff_timeout, max_log, key, brief, prompt, card, memory_meta,
            wait, verify_commands, review_temp=None, review_finish=None, review_phase=None):
    task_id = task["task_id"]
    provider = selection["provider"] if selection else None
    prompt_via_stdin = mode == "DeepSeek"
    runs_dir = store.data_dir / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    log_path = runs_dir / f"{run_id}.log"
    patch_path = None
    if executor_name == "deepseek" and selection:
        patch_path = deepseek.write_effort_patch(runs_dir, run_id, selection["model"],
                                                 selection["effort"] or "high")
        at = run_argv.index("--profile") + 2
        run_argv[at:at] = ["--patch", str(patch_path)]

    review_meta = dict(role="reviewer", review_phase=review_phase,
                       execution_run=task["run_id"]) if review_temp else {}
    if selection:
        started = utc_now()
        overlap = any(s.get("status") == "running" and s["session_id"].startswith("RUN-")
                      for s in store.get_sessions())
        for window, sample in (selection["windows"] or {"unknown": {}}).items():
            store.record_scheduler({**review_meta, "run_id": run_id, "plan_id": task.get("plan_id"), "task_id": task_id, "phase": "before", "provider": provider, "mode": mode,
                                    "at": utc_now(), "policy_version": selection["policy_version"],
                                    "complexity": selection["complexity"], "model": selection["model"],
                                    "effort": selection["effort"], "window": window,
                                    "estimate_pct": selection["estimate_pct"].get(window), **sample, **memory_meta})

    # State 1: queued -> running
    states = ["queued", "running"]
    session_warning = {}
    try:
        store.upsert_session(run_id, role="executor", label=f"{executor_name}: {brief[:48]}",
                             status="running", task_id=task_id, **({"review_start": True} if review_finish else {}))
    except Exception:
        if not review_finish:
            raise
        session_warning["session_warning"] = "Could not confirm review session start."
    store._record_event(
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
    if review_temp:
        env = review.environment(review_temp)
        prompt_via_stdin = True
    # Detached runs write directly to disk and cannot redact echoed background.
    if not wait and not card and not verify_commands:
        # A detached supervisor owns the run until the process exits, even after CLI exit.
        supervisor = Path(__file__).with_name("detached.py")
        run_argv = [sys.executable, "-I", str(supervisor), str(store.data_dir.resolve()),
                    task_id, run_id, *run_argv]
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
            **({"input": prompt} if prompt_via_stdin else {"stdin": subprocess.DEVNULL}),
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
        tokens = _review_tokens(proc.stderr or "") if review_temp else extract_tokens_used(combined)
        log_body = _truncate_bytes(memory.redact_echo(combined, card), max_log)
        final_state = "done_unverified" if proc.returncode == 0 else "failed"
    except OSError as exc:
        log_body = "DSH launch failed" if key else memory.redact_echo(str(exc), card)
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

    report_body = None
    reason = None
    if review_temp:
        log_body = "Independent review"
        if final_state == "done_unverified":
            try:
                report_body = review.collect(review_temp)
            except FileNotFoundError:
                reason = "report_missing"
            except review.EmptyReport:
                reason = "report_empty"
            except (OSError, ValueError):
                reason = "report_unsafe"
            if reason:
                final_state = "failed"
        elif final_state == "timeout":
            reason = "timeout"
        else:
            reason = "launch_failed" if returncode is None else "nonzero_exit"
    if review_finish:
        final_state = review_finish(final_state, report_body, reason, returncode)
        report_body = None
    token_warning = {}
    try:
        log_path.write_text(log_body, encoding="utf-8")
    except Exception:
        if not review_finish:
            raise
        token_warning["log_warning"] = "Could not write independent review log."
    if tokens is not None:
        token_provider = selection["provider"] if selection else (
            config.get("executor_mode") if executor_name == "configured" else executor_name
        )
        token_model = selection["model"] if selection else None
        token_company = classify_company(provider=token_provider, model=token_model)
        try:
            store.add_tokens(
                dt.date.today().isoformat(), "executor", tokens,
                event_key=run_id, company=token_company,
            )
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
                      config["roles"]["hub"]["provider"] == provider or (task and handover.controller(task) == provider))
        refreshed = (after_quota.get("synced_at") or "") > (quota.get("synced_at") or "")
        for window, before in (selection["windows"] or {"unknown": {}}).items():
            after = after_windows.get(window)
            observed = window_cost(before, after) if refreshed and before and after else None
            record = {**review_meta, "run_id": run_id, "plan_id": task.get("plan_id"), "task_id": task_id, "phase": "after", "provider": provider, "mode": mode,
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
    if not review_finish:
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
            store=store, standalone=True, snapshot_dependencies=task["snapshot"]["dependencies"],
        )
        verification = verify_receipt(receipt_path, store=store)
        receipt_hash = receipt["snapshot_hash"]
        passed = verification["verdict"] == "PASS"
        states.append("verified" if passed else "verification_failed")
        store._record_event(
            source="executor",
            target="hub",
            kind="receipt",
            status="verified" if passed else "failed",
            summary=f"[{run_id}] Receipt {verification['verdict']} ({receipt_hash[:18]})",
            task_id=task_id,
            receipt_hash=receipt_hash,
        )
    else:
        store._record_event(
            source="executor",
            target="hub",
            kind="receipt",
            status=final_state,
            summary=f"[{run_id}] Executor finished: {final_state}",
            task_id=task_id,
        )

    ok = (final_state == "done_unverified") and (verification is None or verification.get("verdict") == "PASS")
    return {
        **({"_report": report_body} if report_body else {}),
        "ok": ok,
        "run_id": run_id,
        "task_id": task_id,
        "executor": executor_name,
        "returncode": returncode,
        "run_result": final_state,
        "state": states[-1],
        "states": states,
        "log_file": None if "log_warning" in token_warning else f"runs/{log_path.name}",
        "verification": verification,
        "selection": selection,
        "at": utc_now(),
        **token_warning,
        **session_warning,
        **memory_meta,
    }
