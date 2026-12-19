"""Command-line interface for TriBody Agents."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from pathlib import Path

from .collectors import collect_local_sessions_metadata
from .config import (
    EXECUTOR_PROFILES, ROLE_IDS, _configure_console_utf8, ensure_initialized,
    load_config, resolve_data_dir, update_config,
)
from .lane import DEFAULT_LANE, LANES, LANE_POLICY, quick_ratio_stats, record_quick_check, run_quick_check
from .probe import probe_environment, recommend_executor_profile
from .executor import dispatch_to_executor, extract_token_company, extract_tokens_used
from .preflight import Requirements, denied, private_path, read_brief
from .routing import evaluate_routing, reserve_advisor_gate
from .server import run_server
from .store import COMPANY_IDS, TriBodyStore, classify_company
from . import advisor, handover, memory, projects, startup
from .verify import create_receipt, verify_receipt


def _configure(args: argparse.Namespace) -> int:
    decision = recommend_executor_profile(args.codex_tier, args.gemini_tier, args.executor_profile)
    if decision["needs_choice"]:
        prompt = "Choose --executor-profile sol (save quota) or astra63 (contract, 3D and media checks)."
        print(json.dumps({"ok": False, **decision, "message": prompt}) if args.json else prompt)
        return 2

    profile = decision["executor_profile"]
    patch = {
        "roles": {"executor": {"model": EXECUTOR_PROFILES[profile]["model"]}},
        "routing": {"executor_profile": profile},
        "workflow_profile": {
            "subscriptions": {"codex": args.codex_tier, "gemini": args.gemini_tier},
            "interview_completed": True,
        },
    }
    if args.enable_antigravity:
        patch["collectors"] = {"antigravity": {"enabled": True}}
    try:
        merged = update_config(resolve_data_dir(args.data_dir), patch, strict=True)
        models = {role: merged["roles"][role]["model"] for role in ROLE_IDS}
    except (OSError, ValueError):
        error = "Cannot read or update config.json. Check permissions and JSON format."
        print(json.dumps({"ok": False, "error": error}) if args.json else error)
        return 1

    tips = [
        "Check the selected Hub and executor mode with python -m tribody status --json.",
        "Prepare with --prepare-plan and task, version, client. Run with --plan-id and --expect-provider.",
        "Consult Claude only with explicit user authorization and record the event.",
    ]
    if args.json:
        print(json.dumps({"ok": True, **decision, "models": models, "tips": tips}))
    else:
        print(f"Configured {profile} · {models['executor']}")
        for index, tip in enumerate(tips, 1):
            print(f"{index}. {tip}")
    return 0


def _backfill_tokens(store: TriBodyStore) -> dict[str, int]:
    result = dict(scanned=0, recorded=0, skipped=0, total_tokens=0)
    for path in sorted((store.data_dir / "runs").glob("RUN-*.log")):
        result["scanned"] += 1
        company = "unknown"
        try:
            date_str = dt.datetime.fromtimestamp(path.stat().st_mtime).date().isoformat()
            text = path.read_text(encoding="utf-8", errors="replace")
            tokens = extract_tokens_used(text)
            company = extract_token_company(text)
        except OSError:
            tokens = None
        if tokens is not None and store.add_tokens(
            date_str, "executor", tokens, event_key=path.stem, company=company,
        )["recorded"]:
            result["recorded"] += 1
            result["total_tokens"] += tokens
        else:
            result["skipped"] += 1
    return result


def main(argv: list[str] | None = None) -> int:
    _configure_console_utf8()
    try:
        return _main(argv)
    except (KeyError, ValueError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1


def _register_backup(sub):
    parser = sub.add_parser("backup", help="Local state snapshots (JSON)")
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("status", "list", "create", "verify", "restore"):
        cmd = actions.add_parser(action)
        cmd.add_argument("--json", action="store_true")
        if action in ("verify", "restore"):
            cmd.add_argument("snapshot", nargs="?", default="latest")
        if action == "restore":
            cmd.add_argument("--to", required=True)


def _main(argv: list[str] | None) -> int:
    parser = argparse.ArgumentParser(
        prog="tribody",
        description="TriBody Agents: Three-body multi-agent orchestration cockpit & 3D orbital telemetry CLI.",
    )
    parser.add_argument("--data-dir", default=None, help="Workspace data directory (default: $TRIBODY_HOME or ./data)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    _register_backup(sub)

    p_tokens = sub.add_parser("tokens", help="Record measured token usage")
    token_sub = p_tokens.add_subparsers(dest="token_cmd", required=True)
    token_add = token_sub.add_parser("add", help="Add a measured token count")
    token_add.add_argument("--role", choices=ROLE_IDS, required=True)
    token_add.add_argument("--tokens", type=int, required=True)
    token_add.add_argument("--date", default=dt.date.today().isoformat())
    token_add.add_argument("--key")
    token_add.add_argument("--company", choices=COMPANY_IDS)
    token_add.add_argument("--provider")
    token_add.add_argument("--model")
    token_sub.add_parser("backfill", help="Record measured counts from local Executor run logs")
    token_sub.add_parser(
        "migrate-companies",
        help="Idempotently attribute historical daily token rows to model companies",
    )

    probe = sub.add_parser("probe", help="Check CLI availability and sign-in hints without writing")
    probe.add_argument("--json", action="store_true")
    configure = sub.add_parser("configure", help="Apply a subscription-based executor profile")
    configure.add_argument("--codex-tier", choices=("plus", "pro"), required=True)
    configure.add_argument("--gemini-tier", choices=("plus", "pro"), default="unknown")
    configure.add_argument("--executor-profile", choices=tuple(EXECUTOR_PROFILES))
    configure.add_argument("--enable-antigravity", action="store_true")
    configure.add_argument("--json", action="store_true")

    p_init = sub.add_parser("init", help="Initialize an empty TriBody workspace")
    p_init.set_defaults(cmd="init")

    p_serve = sub.add_parser("serve", help="Start the local Cockpit & 3D Orbital Web App server")
    p_serve.add_argument("--host", default=None)
    p_serve.add_argument("--port", type=int, default=None)
    p_serve.add_argument("--demo", action="store_true", help="Start in synthetic Demo mode")
    p_serve.add_argument("--lan", action="store_true", help="Bind 0.0.0.0 for iPad / LAN supervision")
    p_serve.add_argument("--read-only-lan", action="store_true", help="Make non-localhost LAN viewers read-only")

    p_status = sub.add_parser("status", help="Evaluate dynamic routing recommendation and gate budget")
    p_status.add_argument("--lang", choices=("en", "zh"), default="zh")
    p_status.add_argument("--priority", choices=("normal", "critical"), default="normal", help="Set critical for important projects that must consult Advisor")
    p_status.add_argument("--project", default=None, help="Project name to match against routing.must_consult_projects")
    p_status.add_argument("--hook", action="store_true", help="Output SessionStart hook JSON")
    p_status.add_argument("--json", action="store_true", help="Output structured JSON")

    p_quick = sub.add_parser("quick-check", help="Enforce quick-fix limits against Git changes")
    p_quick.add_argument("--workspace", type=Path, default=Path.cwd())
    p_quick.add_argument("--tests", nargs="+", action="extend", default=[], metavar="CMD",
                         help="Record the smoke or regression checks already run")
    p_quick.add_argument("--note", default="")
    p_quick.add_argument("--record", action="store_true", help="Append a passing check to the local ledger")
    p_quick.add_argument("--git-bin", help="Override the Git executable")

    p_lane = sub.add_parser("lane", help="Show or change the work lane, or install the release check hook")
    lane_sub = p_lane.add_subparsers(dest="lane_cmd")
    lane_sub.add_parser("show")
    lane_sub.add_parser("set").add_argument("lane", choices=LANES)
    lane_sub.add_parser("install-hook").add_argument("--workspace", type=Path, default=Path.cwd())

    p_quota = sub.add_parser("quota", help="Update observed quota telemetry for a role")
    p_quota.add_argument("role", choices=("hub", "executor", "advisor"))
    p_quota.add_argument("--remaining", type=float, required=True, help="Remaining quota percentage (0-100)")
    p_quota.add_argument("--burn", type=float, default=None, help="Estimated burn rate (pct/hour)")
    p_quota.add_argument("--window", default="5h window")
    p_quota.add_argument("--resets-at", default=None, help="ISO-8601 reset timestamp (optional)")
    p_quota.add_argument("--source", default="cli")

    from . import workflow
    workflow.register(sub)
    p_task = sub.add_parser("task", help="Create, update, archive or recover tasks")
    task_sub = p_task.add_subparsers(dest="task_cmd", required=True)
    progress = task_sub.add_parser("progress")
    progress.add_argument("--task-id", required=True)
    progress.add_argument("--elapsed-seconds", required=True, type=float)
    progress.add_argument("--remaining", required=True, type=int)
    pt_new = task_sub.add_parser("create")
    pt_new.add_argument("title")
    pt_new.add_argument("--owner", choices=("hub", "executor", "advisor"), default="hub")
    pt_new.add_argument("--project", default="default")
    pt_new.add_argument("--track", default="track2")
    pt_new.add_argument("--stage", choices=("intake", "plan", "execute", "review", "done"), default="execute")
    pt_new.add_argument("--progress", type=int, default=None)
    pt_new.add_argument("--notes", default="")
    recover = task_sub.add_parser("recover")
    recover.add_argument("task_id")
    recover.add_argument("--expected-version", type=int, required=True)
    recover.add_argument("--run-id", required=True)
    recover.add_argument("--reason", required=True)
    recover.add_argument("--confirm-stopped", action="store_true", required=True)
    archive = task_sub.add_parser("archive")
    archive.add_argument("task_id")
    archive.add_argument("--client", choices=handover.HUB_PROVIDERS, required=True)
    archive.add_argument("--expected-version", type=int, required=True)
    archive.add_argument("--successor", required=True)
    archive.add_argument("--reason", required=True)

    pt_upd = task_sub.add_parser("update")
    pt_upd.add_argument("task_id")
    pt_upd.add_argument("--expected-version", type=int)
    pt_upd.add_argument("--status", choices=("in_progress", "review", "done", "blocked"), default=None)
    pt_upd.add_argument("--stage", choices=("intake", "plan", "execute", "review", "done"), default=None)
    pt_upd.add_argument("--progress", type=int, default=None)
    pt_upd.add_argument("--owner", choices=("hub", "executor", "advisor"), default=None)
    pt_upd.add_argument("--notes", default=None)

    show = sub.add_parser("review-show")
    show.add_argument("task_id")
    show.add_argument("--attempt-id", help="Inspect an earlier review attempt within this run")
    show.add_argument("--run-id", help="Original execution run (defaults to current)")
    p_disp = sub.add_parser("dispatch", help="Log a directed handoff or dispatch a real Executor command")
    p_disp.add_argument("--from", dest="source", choices=("hub", "executor", "advisor"), default="hub")
    p_disp.add_argument("--to", dest="target", choices=("hub", "executor", "advisor"), default="executor")
    p_disp.add_argument("--kind", choices=("dispatch", "receipt", "consult"), default="dispatch")
    p_disp.add_argument("--status", default="active")
    p_disp.add_argument("--task-id", default=None)
    p_disp.add_argument("--auto-rework", action="store_true", help="仅用于上一次已交付结果需要技术修正时，未交付的重试请省略")
    p_disp.add_argument("--issue", help="Stable correction issue ID")
    p_disp.add_argument("--creative", help="Reason for a new creative iteration")
    preview = task_sub.add_parser("preview")
    preview.add_argument("title")
    preview.add_argument("--project", default="default")
    for target in (preview, pt_new, p_disp):
        target.add_argument("--blind-review", action="store_true", help="Require an independent blind review")
        target.add_argument("--acceptance-level", choices=("auto", "L0", "L1", "L2", "L3"), default="auto")
        target.add_argument("--budget-minutes", type=int, choices=range(1, 61), metavar="1-60")
        target.add_argument("--delivery-type")
    pref = task_sub.add_parser("preference")
    pref.add_argument("action", choices=("get", "set", "clear"))
    scope = pref.add_mutually_exclusive_group(required=True)
    scope.add_argument("--project")
    scope.add_argument("--delivery-type")
    pref.add_argument("--level", choices=("L0", "L1", "L2", "L3"))
    p_disp.add_argument("--expected-version", type=int)
    p_disp.add_argument("--exec", dest="exec_name", default=None, help="Executor: configured, codex, gemini, deepseek or auto. Dry-run unless --run is set.")
    p_disp.add_argument("--run", action="store_true", help="Actually spawn the configured executor (otherwise prints dry-run command)")
    p_disp.add_argument("--prepare-plan", action="store_true")
    p_disp.add_argument("--plan-id")
    p_disp.add_argument("--expect-provider", help="Stop if the previewed provider changed")
    p_disp.add_argument("--complexity", choices=("simple", "normal", "complex", "expert"))
    p_disp.add_argument("--model", default=None, help="Override the Codex model")
    p_disp.add_argument("--effort", choices=("low", "medium", "high", "xhigh", "max"), help="Override model reasoning effort")
    p_disp.add_argument("--confirm-low-quota", action="store_true", help="Confirm dispatch below 5 percent or with unknown quota")
    p_disp.add_argument("--wait", action="store_true", help="Wait for executor completion and collect logs/receipt")
    p_disp.add_argument("--timeout", type=int, default=None, help="Execution timeout in seconds")
    p_disp.add_argument("--workspace", default=".", help="Working directory for --exec")
    p_disp.add_argument("--require-tool", action="append", help="Required PATH command name (repeatable)")
    p_disp.add_argument("--read-path", action="append", help="Required workspace input (repeatable)")
    p_disp.add_argument("--write-path", action="append", help="Required workspace output (repeatable)")
    p_disp.add_argument("--operation", action="append", help="Requested operation, never an authorization (repeatable)")
    p_disp.add_argument("--high-risk", action="store_true", help="Require one blind review followed by one comparison in a fresh session")
    p_disp.add_argument("--review-phase", choices=("blind", "compare"))
    p_disp.add_argument("--review-file", action="append")
    p_disp.add_argument("--review-evidence")
    p_disp.add_argument("--role", choices=("executor", "reviewer"), help="Requested execution role")
    p_disp.add_argument("--prompt-file", default=None, help="Read task brief from file instead of positional summary")
    p_disp.add_argument("--verify-cmd", action="append", default=[], help="Allowlisted verification command to run after --exec --run --wait")
    p_disp.add_argument("summary", nargs="?", default="")

    p_col = sub.add_parser("collect", help="Opt-in metadata-only local session collector (no transcript reads)")
    p_col.add_argument("--once", action="store_true", help="Run one metadata scan and exit")
    p_col.add_argument("--watch", action="store_true", help="Continuously poll session metadata")
    p_col.add_argument("--interval", type=float, default=10.0, help="Polling interval in seconds for --watch")
    p_col.add_argument("--enable", action="store_true", help="Explicitly opt in for this invocation even if disabled in config.json")
    p_col.add_argument("--sessions-dir", default=None, help="Override sessions directory (default: $CODEX_HOME/sessions or ~/.codex/sessions)")

    p_sess = sub.add_parser("session", help="Register or update an active session satellite")
    p_sess.add_argument("session_id")
    p_sess.add_argument("--role", choices=("hub", "executor", "advisor"), required=True)
    p_sess.add_argument("--label", required=True)
    p_sess.add_argument("--status", choices=("running", "idle", "done"), default="running")
    p_sess.add_argument("--task-id", default=None)

    p_gate = sub.add_parser("gate", help="Record an Advisor consultation gate")
    p_gate.add_argument("--event-id", required=True)
    p_gate.add_argument("--gate", required=True)
    p_gate.add_argument("--reason", default="")
    p_gate.add_argument("--override", action="store_true", help="Record the consultation with override=true")

    p_ver = sub.add_parser("verify", help="Create or verify deterministic SHA-256 receipts")
    ver_sub = p_ver.add_subparsers(dest="ver_cmd", required=True)
    pv_mk = ver_sub.add_parser("create")
    pv_mk.add_argument("--workspace", required=True)
    pv_mk.add_argument("--task-id", required=True)
    pv_mk.add_argument("--expected-version", type=int)
    pv_mk.add_argument("--out", required=True)
    pv_mk.add_argument("--command", action="append", default=[])
    pv_mk.add_argument("--summary", default="")
    pv_mk.add_argument("--evidence", help="UTF-8 JSON with items keyed by required check, each with status and evidence")
    pv_mk.add_argument("--delivery")
    pv_mk.add_argument("--standalone", action="store_true", help="Create an unbound receipt that cannot close a task")
    for command in (p_disp, pv_mk):
        command.add_argument("--snapshot-dependency", action="append", metavar="PATH",
                             help="Hash this project with the system workspace (repeatable, grants no access). "
                                  "Declare before execution or on a standalone receipt. Bound runs inherit their scope.")
    pv_mk.add_argument("--user-authorized-waiver", action="store_true")
    for verb in ("history", "deliver"):
        pv = ver_sub.add_parser(verb)
        pv.add_argument("--task-id", required=True)
        if verb == "deliver":
            pv.add_argument("--client", choices=handover.HUB_PROVIDERS)
            pv.add_argument("--expected-version", type=int, required=True)
            pv.add_argument("--file", action="append", required=True)
            pv.add_argument("--dependency", action="append", default=[])
    pv_ck = ver_sub.add_parser("check")
    pv_ck.add_argument("receipt_path")
    pv_ck.add_argument("--expected-version", type=int)

    memory.register(sub)
    projects.register(sub)
    advisor.register(sub)
    startup.register(sub)
    handover.register(sub)
    for command in (pt_upd, recover, p_disp, pv_mk, pv_ck):
        command.add_argument("--client", choices=handover.HUB_PROVIDERS)
    args = parser.parse_args(argv)
    if args.cmd == "backup":
        try:
            from .backup import run as run_backup
        except Exception:
            print(json.dumps({"ok": False, "error": "backup_unavailable"}))
            return 1
        return run_backup(args)
    if args.cmd in ("startup", "handover"):
        module = startup if args.cmd == "startup" else handover
        return module.command(TriBodyStore(resolve_data_dir(args.data_dir, create=False), initialize=False), args)
    if args.cmd == "probe":
        result = probe_environment(load_config(resolve_data_dir(args.data_dir, create=False)))
        if args.json:
            print(json.dumps(result))
        else:
            for name in ("gemini", "codex"):
                print(name, " ".join(f"{key}={value}" for key, value in result[name].items()))
            print("Ask the user for Gemini and Codex tiers (Plus or Pro).")
        return 0
    if args.cmd == "configure":
        return _configure(args)

    if args.cmd == "quick-check":
        result = run_quick_check(args.workspace, args.git_bin)
        if args.record and result["allowed"]:
            try:
                record_quick_check(resolve_data_dir(args.data_dir), args.workspace, result["stats"],
                                   args.tests, args.note)
            except OSError:
                result.update(ok=False, violations=["Could not append the passing check to the local ledger."])
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0 if result["ok"] and result["allowed"] else 1

    if args.cmd == "lane":
        try:
            if args.lane_cmd == "install-hook":
                from scripts.pre_push_check import install_hook
                print(f"Installed pre-push hook for release checks: {install_hook(args.workspace)}")
            else:
                lane_dir = resolve_data_dir(args.data_dir)
                config = (update_config(lane_dir, {"lane": args.lane}, strict=True)
                          if args.lane_cmd == "set" else load_config(lane_dir))
                print(json.dumps({"ok": True, "lane": config.get("lane", DEFAULT_LANE)}))
        except (OSError, ValueError) as exc:
            print(f"Lane: {exc}", file=sys.stderr)
            return 1
        return 0

    if args.cmd in ("project", "memory", "advisor"):
        module = {"project": projects, "memory": memory, "advisor": advisor}[args.cmd]
        return module.command(TriBodyStore(resolve_data_dir(args.data_dir, create=False), initialize=False), args)
    declared = args.cmd == "dispatch" and any(
        (args.require_tool, args.read_path, args.write_path, args.operation, args.role, args.high_risk, args.blind_review, args.issue is not None, args.creative is not None, args.review_phase,
         args.review_file, args.review_evidence, args.snapshot_dependency))
    defer_init = args.cmd in ("review-show", "workflow") or declared or (args.cmd == "dispatch" and (args.exec_name or args.run or args.prepare_plan or args.plan_id is not None))
    if args.cmd == "task" and (args.task_cmd in ("preview", "progress", "recover", "archive") or
                               (args.task_cmd == "preference" and args.action == "get")):
        defer_init = True
    data_dir = resolve_data_dir(args.data_dir, create=not defer_init)

    if args.cmd == "init":
        cfg_path = ensure_initialized(data_dir)
        (data_dir / "inbox").mkdir(parents=True, exist_ok=True)
        print(json.dumps({"ok": True, "data_dir": str(data_dir), "config": str(cfg_path)}, ensure_ascii=False))
        return 0

    store = TriBodyStore(data_dir, initialize=not defer_init)

    if args.cmd == "workflow":
        return workflow.cli(store, args)

    if args.cmd == "review-show":
        from . import review
        try:
            row, = [t for t in store.get_tasks() if t["task_id"] == args.task_id]
            result = review.show(store, row, args.run_id, args.attempt_id)
        except (KeyError, ValueError, OSError, TypeError, RuntimeError):
            result = denied("review_unavailable")
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result.get("ok", True) else 1

    if args.cmd == "tokens":
        try:
            if args.token_cmd == "add":
                company = classify_company(
                    provider=args.provider, model=args.model, company=args.company,
                )
                result = store.add_tokens(
                    args.date, args.role, args.tokens, event_key=args.key, company=company,
                )
            elif args.token_cmd == "backfill":
                result = _backfill_tokens(store)
            else:
                result = store.migrate_token_companies()
        except (OSError, ValueError) as exc:
            print(f"Tokens: {exc}" if isinstance(exc, ValueError) else "Tokens: could not update ledger", file=sys.stderr)
            return 1
        print(json.dumps(result, ensure_ascii=False))
        return 0

    if args.cmd == "serve":
        cfg = load_config(data_dir)
        host = "0.0.0.0" if args.lan else (args.host or cfg["server"]["host"])
        port = args.port or int(cfg["server"]["port"])
        run_server(
            host=host,
            port=port,
            data_dir=data_dir,
            demo_mode=args.demo,
            read_only_lan=args.read_only_lan,
        )
        return 0

    if args.cmd == "status":
        config = store.get_config()
        quotas = store.get_quotas()
        routing = evaluate_routing(
            quotas,
            store.get_gates(limit=None),
            config,
            priority=args.priority,
            project=args.project,
        )
        from .providers import describe
        describe(store, config, quotas, routing)
        routing.update(
            executor_mode=config.get("executor_mode", "Codex"),
            lane=config.get("lane", DEFAULT_LANE),
            lane_stats=quick_ratio_stats(store),
            lane_policy=LANE_POLICY,
        )
        if args.json:
            print(json.dumps(routing, indent=2, ensure_ascii=False))
        elif args.hook:
            msg = routing["summary_zh"] if args.lang == "zh" else routing["summary_en"]
            print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}, ensure_ascii=False))
        else:
            print(routing["summary_zh"] if args.lang == "zh" else routing["summary_en"])
        return 0

    if args.cmd == "quota":
        out = store.set_quota(
            role=args.role,
            remaining_pct=args.remaining,
            burn_rate_pct_per_h=args.burn,
            window_label=args.window,
            resets_at=args.resets_at,
            source=args.source,
        )
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "task":
        from . import acceptance
        if args.task_cmd == "progress":
            try:
                row, = [t for t in store.get_tasks() if t["task_id"] == args.task_id]
                out = {"task_id": args.task_id, "progress": acceptance.progress(
                    row["acceptance_plan"], args.elapsed_seconds, args.remaining)}
            except (ValueError, KeyError):
                print(json.dumps({"error": "invalid task, acceptance plan or progress input"}))
                return 1
        elif args.task_cmd == "preference":
            out = {"level": acceptance.preference(store, project=args.project, delivery=args.delivery_type,
                                                   action=args.action, level=args.level)}
        elif args.task_cmd == "preview":
            out = acceptance.plan(store, args.title, args.project, blind_review=args.blind_review, acceptance_level=args.acceptance_level,
                                  budget_minutes=args.budget_minutes, delivery_type=args.delivery_type)
        elif args.task_cmd == "create":
            out = store.create_task(
                title=args.title, blind_review=args.blind_review,
                acceptance_level=args.acceptance_level, budget_minutes=args.budget_minutes,
                delivery_type=args.delivery_type,
                owner=args.owner,
                project=args.project,
                track=args.track,
                stage=args.stage,
                progress=args.progress,
                notes=args.notes,
            )
        elif args.task_cmd == "archive":
            out = store.archive_task(args.task_id, client=args.client, expected_version=args.expected_version,
                                     successor=args.successor, reason=args.reason)
            out = {key: out[key] for key in ("task_id", "version", "status", "archive")}
        elif args.task_cmd == "recover":
            try:
                out = store.recover_run(args.task_id, args.expected_version, args.run_id, args.reason,
                                        confirmed_stopped=args.confirm_stopped, client=args.client)
            except OSError:
                from . import review
                out = review.recovery_required(args.task_id, args.run_id, args.expected_version)
            if out.get("ok") is False:
                print(json.dumps(out, ensure_ascii=False))
                return 1
        else:
            out = store.update_task(
                args.task_id,
                client=args.client,
                expected_version=args.expected_version,
                status=args.status,
                stage=args.stage,
                progress=args.progress,
                owner=args.owner,
                notes=args.notes,
            )
        if "handover" in out:
            out["controller"] = handover.controller(out)
            out.pop("handover")
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "dispatch":
        if (args.run or args.prepare_plan or args.plan_id is not None) and (
                not args.exec_name or not args.client or (bool(args.task_id) != (args.expected_version is not None))
                or args.target != "executor" or (args.run and (not args.plan_id or not args.expect_provider))
                or (args.prepare_plan and args.run) or (not args.run and args.plan_id is not None)):
            print(json.dumps(denied("plan_context_required")))
            return 1
        requirements = None
        if declared:
            if not args.exec_name:
                print(json.dumps(denied("executor_required"), ensure_ascii=False))
                return 1
            requirements = Requirements(tuple(args.require_tool or ()), tuple(args.read_path or ()),
                                        tuple(args.write_path or ()), tuple(args.operation or ()),
                                        args.role or "executor")
        if args.exec_name:
            try:
                if private_path(Path(args.workspace).resolve(), data_dir):
                    print(json.dumps(denied("path_denied"), ensure_ascii=False))
                    return 1
            except (OSError, ValueError, RuntimeError):
                print(json.dumps(denied("invalid_workspace"), ensure_ascii=False))
                return 1
            try:
                prompt_text = read_brief(Path(args.prompt_file), data_dir) if args.prompt_file else args.summary
            except (OSError, ValueError, RuntimeError):
                print(json.dumps(denied("brief_unavailable"), ensure_ascii=False))
                return 1
            try:
                out = dispatch_to_executor(
                    store=store,
                    client=args.client,
                    executor_name=args.exec_name,
                    blind_review=args.blind_review, issue=args.issue, creative=args.creative,
                    high_risk=args.high_risk, review_phase=args.review_phase,
                    review_files=args.review_file, review_evidence=args.review_evidence,
                    requirements=requirements,
                    prompt=prompt_text,
                    acceptance_level=args.acceptance_level, budget_minutes=args.budget_minutes,
                    delivery_type=args.delivery_type, auto_rework=args.auto_rework,
                    workspace=Path(args.workspace),
                    execute=args.run, prepare_plan=args.prepare_plan, plan_id=args.plan_id,
                    wait=bool(args.wait or args.verify_cmd),
                    timeout=args.timeout,
                    task_id=args.task_id,
                    verify_commands=args.verify_cmd or None,
                    snapshot_dependencies=args.snapshot_dependency,
                    complexity=args.complexity,
                    model=args.model,
                    effort=args.effort,
                    confirm_low_quota=args.confirm_low_quota,
                    expect_provider=args.expect_provider,
                    expected_version=args.expected_version,
                )
            except (KeyError, ValueError, OSError, TypeError, AttributeError):
                if not (args.prepare_plan or args.run):
                    raise
                out = denied("dispatch_unavailable")
            print(json.dumps(out, indent=2, ensure_ascii=False))
            return 0 if out.get("ok") else 1
        if args.acceptance_level != "auto" or args.budget_minutes is not None or args.delivery_type is not None:
            print(json.dumps(denied("acceptance_create_only", error="验收等级、预算和交付类型仅在建单时指定"), ensure_ascii=False))
            return 1
        if args.auto_rework:
            print(json.dumps(denied("executor_required")))
            return 1
        prompt_text = Path(args.prompt_file).read_text(encoding="utf-8") if args.prompt_file else args.summary
        out = store.record_dispatch(
            client=args.client, expected_version=args.expected_version,
            source=args.source,
            target=args.target,
            summary=prompt_text,
            kind=args.kind,
            status=args.status,
            task_id=args.task_id,
        )
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "collect":
        sdir = Path(args.sessions_dir) if args.sessions_dir else None
        enabled_ov = True if args.enable else None
        if args.watch:
            try:
                while True:
                    res = collect_local_sessions_metadata(store, enabled_override=enabled_ov, sessions_dir=sdir)
                    print(json.dumps(res, ensure_ascii=False), flush=True)
                    time.sleep(max(2.0, args.interval))
            except KeyboardInterrupt:
                return 0
        res = collect_local_sessions_metadata(store, enabled_override=enabled_ov, sessions_dir=sdir)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "session":
        out = store.upsert_session(
            session_id=args.session_id,
            role=args.role,
            label=args.label,
            status=args.status,
            task_id=args.task_id,
        )
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "gate":
        out = reserve_advisor_gate(
            store,
            event_id=args.event_id,
            gate=args.gate,
            reason=args.reason,
            override=args.override,
        )
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0 if out.get("allowed") else 2

    if args.cmd == "verify":
        if args.ver_cmd in ("history", "deliver"):
            from . import validation
            out = (validation.history(store, args.task_id) if args.ver_cmd == "history" else
                   validation.deliver(store, args.task_id, args.expected_version, args.file, args.dependency, args.client))
            print(json.dumps(out, indent=2, ensure_ascii=False))
            return 0
        if args.ver_cmd == "create":
            out = create_receipt(
                workspace=Path(args.workspace),
                task_id=args.task_id,
                commands=args.command,
                standalone=args.standalone, snapshot_dependencies=args.snapshot_dependency,
                summary=args.summary, delivery=args.delivery, authorize=args.user_authorized_waiver,
                evidence=json.loads(Path(args.evidence).read_text(encoding="utf-8")) if args.evidence else None,
                output_path=Path(args.out), store=store, expected_version=args.expected_version, client=args.client,
            )
            print(json.dumps(out, indent=2, ensure_ascii=False))
            return 0
        out = verify_receipt(Path(args.receipt_path), store=store, expected_version=args.expected_version,
                             client=args.client)
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0 if out.get("verdict") == "PASS" and out.get("applicability") != "STALE" else 1

    return 1


if __name__ == "__main__":
    sys.exit(main())
