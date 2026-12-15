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
    DEFAULT_CONFIG, EXECUTOR_PROFILES, ROLE_IDS, _configure_console_utf8, ensure_initialized,
    load_config, resolve_data_dir, update_config,
)
from .lane import DEFAULT_LANE, LANES, LANE_POLICY, quick_ratio_stats, record_quick_check, run_quick_check
from .probe import probe_environment, recommend_executor_profile
from .executor import dispatch_to_executor, extract_token_company, extract_tokens_used
from .routing import evaluate_routing, reserve_advisor_gate
from .server import run_server
from .store import COMPANY_IDS, TriBodyStore, classify_company
from . import memory
from .verify import create_receipt, verify_receipt


def _configure(args: argparse.Namespace) -> int:
    decision = recommend_executor_profile(args.codex_tier, args.gemini_tier, args.executor_profile)
    if decision["needs_choice"]:
        prompt = "Choose --executor-profile sol (save quota) or astra63 (contract, 3D and media checks)."
        print(json.dumps({"ok": False, **decision, "message": prompt}) if args.json else prompt)
        return 2

    profile = decision["executor_profile"]
    models = {role: settings["model"] for role, settings in DEFAULT_CONFIG["roles"].items()}
    models["executor"] = EXECUTOR_PROFILES[profile]["model"]
    patch = {
        "roles": {role: {"model": model} for role, model in models.items()},
        "routing": {"executor_profile": profile},
        "workflow_profile": {
            "subscriptions": {"codex": args.codex_tier, "gemini": args.gemini_tier},
            "interview_completed": True,
        },
    }
    if args.enable_antigravity:
        patch["collectors"] = {"antigravity": {"enabled": True}}
    try:
        update_config(resolve_data_dir(args.data_dir), patch, strict=True)
    except (OSError, ValueError):
        error = "Cannot read or update config.json. Check permissions and JSON format."
        print(json.dumps({"ok": False, "error": error}) if args.json else error)
        return 1

    tips = [
        "With the rules installed, give Gemini 4 Neon complex tasks in Antigravity for automatic TriBody routing.",
        "Ask Neo explicitly: Use TriBody multi-agent collaboration.",
        "Name the stage for Claude Opus review upfront or use --priority critical.",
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
    parser = argparse.ArgumentParser(
        prog="tribody",
        description="TriBody Agents: Three-body multi-agent orchestration cockpit & 3D orbital telemetry CLI.",
    )
    parser.add_argument("--data-dir", default=None, help="Workspace data directory (default: $TRIBODY_HOME or ./data)")
    sub = parser.add_subparsers(dest="cmd", required=True)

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

    p_quick = sub.add_parser("quick-check", help="Enforce the L0 quick-lane limits against Git changes")
    p_quick.add_argument("--workspace", type=Path, default=Path.cwd())
    p_quick.add_argument("--tests", nargs="+", action="extend", default=[], metavar="CMD",
                         help="Record the smoke or regression checks already run")
    p_quick.add_argument("--note", default="")
    p_quick.add_argument("--record", action="store_true", help="Append a passing check to the local ledger")
    p_quick.add_argument("--git-bin", help="Override the Git executable")

    p_lane = sub.add_parser("lane", help="Show or change the work lane, or install the L2 hook")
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

    p_task = sub.add_parser("task", help="Create or update tasks")
    task_sub = p_task.add_subparsers(dest="task_cmd", required=True)
    pt_new = task_sub.add_parser("create")
    pt_new.add_argument("title")
    pt_new.add_argument("--owner", choices=("hub", "executor", "advisor"), default="hub")
    pt_new.add_argument("--project", default="default")
    pt_new.add_argument("--track", default="track2")
    pt_new.add_argument("--stage", choices=("intake", "plan", "execute", "review", "done"), default="execute")
    pt_new.add_argument("--progress", type=int, default=None)
    pt_new.add_argument("--notes", default="")
    pt_upd = task_sub.add_parser("update")
    pt_upd.add_argument("task_id")
    pt_upd.add_argument("--status", choices=("in_progress", "review", "done", "blocked"), default=None)
    pt_upd.add_argument("--stage", choices=("intake", "plan", "execute", "review", "done"), default=None)
    pt_upd.add_argument("--progress", type=int, default=None)
    pt_upd.add_argument("--owner", choices=("hub", "executor", "advisor"), default=None)
    pt_upd.add_argument("--notes", default=None)

    p_disp = sub.add_parser("dispatch", help="Log a directed handoff or dispatch a real Executor command")
    p_disp.add_argument("--from", dest="source", choices=("hub", "executor", "advisor"), default="hub")
    p_disp.add_argument("--to", dest="target", choices=("hub", "executor", "advisor"), default="executor")
    p_disp.add_argument("--kind", choices=("dispatch", "receipt", "consult"), default="dispatch")
    p_disp.add_argument("--status", default="active")
    p_disp.add_argument("--task-id", default=None)
    p_disp.add_argument("--exec", dest="exec_name", default=None, help="Executor: configured, codex, gemini, deepseek or auto. Dry-run unless --run is set.")
    p_disp.add_argument("--run", action="store_true", help="Actually spawn the configured executor (otherwise prints dry-run command)")
    p_disp.add_argument("--expect-provider", choices=("Gemini", "Codex", "DeepSeek"), help="Stop if the previewed provider changed")
    p_disp.add_argument("--complexity", choices=("simple", "normal", "complex", "expert"))
    p_disp.add_argument("--model", default=None, help="Override the Codex model")
    p_disp.add_argument("--effort", choices=("low", "medium", "high", "xhigh", "max"), help="Override model reasoning effort")
    p_disp.add_argument("--confirm-low-quota", action="store_true", help="Confirm dispatch below 5 percent or with unknown quota")
    p_disp.add_argument("--wait", action="store_true", help="Wait for executor completion and collect logs/receipt")
    p_disp.add_argument("--timeout", type=int, default=None, help="Execution timeout in seconds")
    p_disp.add_argument("--workspace", default=".", help="Working directory for --exec")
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
    pv_mk.add_argument("--out", required=True)
    pv_mk.add_argument("--command", action="append", default=[])
    pv_mk.add_argument("--summary", default="")
    pv_ck = ver_sub.add_parser("check")
    pv_ck.add_argument("receipt_path")

    memory.register(sub)
    args = parser.parse_args(argv)
    if args.cmd == "probe":
        result = probe_environment()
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
                print(f"Installed L2 pre-push hook: {install_hook(args.workspace)}")
            else:
                lane_dir = resolve_data_dir(args.data_dir)
                config = (update_config(lane_dir, {"lane": args.lane}, strict=True)
                          if args.lane_cmd == "set" else load_config(lane_dir))
                print(json.dumps({"ok": True, "lane": config.get("lane", DEFAULT_LANE)}))
        except (OSError, ValueError) as exc:
            print(f"Lane: {exc}", file=sys.stderr)
            return 1
        return 0

    data_dir = resolve_data_dir(args.data_dir)
    if args.cmd == "memory":
        return memory.command(TriBodyStore(data_dir, initialize=False), args)

    if args.cmd == "init":
        cfg_path = ensure_initialized(data_dir)
        (data_dir / "inbox").mkdir(parents=True, exist_ok=True)
        print(json.dumps({"ok": True, "data_dir": str(data_dir), "config": str(cfg_path)}, ensure_ascii=False))
        return 0

    store = TriBodyStore(data_dir, initialize=not (args.cmd == "dispatch" and args.exec_name and not args.run))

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
        if config.get("hub_switch"):
            from .providers import describe
            describe(store, config, quotas, routing)
        else:
            routing["dispatch_policy"]["hub_instruction"] += LANE_POLICY["instruction_zh"]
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
        if args.task_cmd == "create":
            out = store.create_task(
                title=args.title,
                owner=args.owner,
                project=args.project,
                track=args.track,
                stage=args.stage,
                progress=args.progress,
                notes=args.notes,
            )
        else:
            out = store.update_task(
                args.task_id,
                status=args.status,
                stage=args.stage,
                progress=args.progress,
                owner=args.owner,
                notes=args.notes,
            )
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "dispatch":
        prompt_text = Path(args.prompt_file).read_text(encoding="utf-8") if args.prompt_file else args.summary
        if args.exec_name:
            out = dispatch_to_executor(
                store=store,
                executor_name=args.exec_name,
                prompt=prompt_text,
                workspace=Path(args.workspace),
                execute=args.run,
                wait=bool(args.wait or args.verify_cmd),
                timeout=args.timeout,
                task_id=args.task_id,
                verify_commands=args.verify_cmd or None,
                complexity=args.complexity,
                model=args.model,
                effort=args.effort,
                confirm_low_quota=args.confirm_low_quota,
                expect_provider=args.expect_provider,
            )
            print(json.dumps(out, indent=2, ensure_ascii=False))
            return 0 if out.get("ok") else 1
        out = store.record_dispatch(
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
        if args.ver_cmd == "create":
            out = create_receipt(
                workspace=Path(args.workspace),
                task_id=args.task_id,
                commands=args.command,
                summary=args.summary,
                output_path=Path(args.out),
            )
            print(json.dumps(out, indent=2, ensure_ascii=False))
            return 0
        out = verify_receipt(Path(args.receipt_path))
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0 if out.get("verdict") == "PASS" else 1

    return 1


if __name__ == "__main__":
    sys.exit(main())
