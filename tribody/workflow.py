"""Optional, local Hub notes and task-locked iteration accounting."""
from copy import deepcopy
import json
import os
import re

from . import handover, review, startup
from .store import utc_now


def clean(value, limit=4000):
    if (not isinstance(value, str) or not value.strip() or len(value) > limit
            or startup.redact(value) != value or "://" in value):
        raise ValueError("use_short_shareable_text")
    return review.scan(value)


def issue_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[\w.-]{1,64}", value):
        raise ValueError("invalid_issue")
    return value.casefold()


def counts(task):
    result = dict(task.get("issue_counts", {}))
    # Imported/manual totals carry forward until explicitly resolved.
    extra = task.get("rework_count", 0) - task.get("counted_reworks", 0)
    if extra > 0:
        result["default"] = result.get("default", 0) + extra
    return result


def classify(task, automatic, issue, creative):
    if task.get("workflow", {}).get("paused"):
        raise ValueError("workflow_decision_required")
    delivered = task.get("run_result") == "done_unverified" or task.get("last_delivery")
    # A pre-upgrade stop has no issue identity. Resolve it explicitly first.
    if task.get("rework_count", 0) >= 3 and "counted_reworks" not in task:
        raise ValueError("rework_review_required")
    if creative is not None:
        if automatic or issue is not None or not delivered:
            raise ValueError("invalid_creative_iteration")
        return dict(kind="creative", reason=clean(creative, 500))
    key = issue_id(issue if issue is not None else task.get("current_issue", "default"))
    if counts(task).get(key, 0) >= 3:
        raise ValueError("rework_review_required")
    if not delivered:
        if issue is not None:
            raise ValueError("correction_requires_delivery")
        return dict(kind="first")
    return dict(kind="correction", issue=key, automatic=automatic)


def hint(code):
    return {"workflow_decision_required": "先记录用户决定或明确授权的小样范围，再准备新计划。",
            "rework_review_required": "同一问题已纠错三轮，请复盘。仍可复核、验收，确认解决后用 workflow --resolve 记录依据。"}.get(code, code)


def begin(task, run, automatic, issue, creative):
    step = classify(task, automatic, issue, creative)
    if task.get("run_result") == "done_unverified":
        task["last_delivery"] = task["run_id"]
    if step["kind"] != "first":
        task["active_iteration"] = dict(step, run=run, prior=task["last_delivery"])
    flow = task.get("workflow", {})
    flow.pop("awaiting_sample_run", None)
    if "result" in flow:
        task.setdefault("workflow_history", []).append(deepcopy(flow))
        flow.pop("result")


def finish(task, run, result):
    step = task.pop("active_iteration", None)
    if step:
        if step["run"] != run:
            raise ValueError("stale_iteration")
        task.setdefault("iterations", []).append(dict(step, result=result))
    if result != "done_unverified":
        return
    if step and step["kind"] == "correction":
        key = task["current_issue"] = step["issue"]
        issues = task["issue_counts"] = counts(task)
        issues[key] = issues.get(key, 0) + 1
        task["counted_reworks"] = task["rework_count"] = task.get("rework_count", 0) + 1
    flow = task.get("workflow", {})
    if flow.pop("sample", False):
        flow.update(awaiting_sample_run=run, paused=True,
                    pending=flow.get("pending") or "请体验样例，决定是否继续")


def direction(task):
    flow = task.get("workflow", {})
    extra = ""
    if flow.get("status") in ("confirmed", "delegated"):
        extra = "\n已定方向（仅限本阶段）：" + clean(flow["decision"], 800)
        if flow["status"] == "delegated":
            extra += "\n委托范围：" + clean(flow["scope"], 500)
    if flow.get("sample"):
        extra += "\n仅交付可体验的小样，随后停下等用户决定，禁止扩做。"
    return extra


def view(task):
    flow = deepcopy(task.get("workflow", {}))
    if (task.get("run_result") != "done_unverified"
            or flow.get("result", {}).get("run") != task.get("run_id")):
        flow.pop("result", None)
    if flow or task.get("rework_count"):
        flow.update(issues=counts(task), current_issue=task.get("current_issue", "default"))
    return flow


def _reset_direction(flow, paused):
    fresh = dict(status="unselected", paused=paused)
    if paused:
        fresh["pending"] = "需求发生变化，请核对方向"
    if flow.get("sample"):
        fresh["sample"] = True
    if flow.get("awaiting_sample_run"):
        fresh["awaiting_sample_run"] = flow["awaiting_sample_run"]
    return fresh


def supersede(task):
    if flow := task.pop("workflow", None):
        task.setdefault("workflow_history", []).append(flow)
        task["workflow"] = _reset_direction(flow, True)


def update(task, options):
    opts = dict(options)
    run = opts.pop("run_id", None)
    if task.get("status") == "done":
        raise ValueError("task_done")
    if run is not None and run != task.get("run_id"):
        raise ValueError("stale_workflow_run")
    if "resolve" in opts:
        if set(opts) != {"resolve", "basis"}:
            raise ValueError("resolution_requires_basis")
        key = issue_id(opts["resolve"])
        issues = counts(task)
        if not issues.get(key):
            raise ValueError("unknown_issue")
        task.setdefault("iterations", []).append(dict(kind="resolved", issue=key,
            basis=clean(opts["basis"]), run=task.get("run_id"), at=utc_now()))
        issues[key] = 0
        task.update(issue_counts=issues, counted_reworks=task["rework_count"])
        return
    if not opts:
        raise ValueError("empty_update")
    for v in opts.values():
        if isinstance(v, str):
            clean(v)
    flow = task.get("workflow", {})
    if (flow.get("paused") and (opts.get("direct") or opts.get("sample"))
            and task.get("run_id") and not run):
        raise ValueError("specify_current_run")
    if flow:
        task.setdefault("workflow_history", []).append(deepcopy(flow))
    if "request" in opts and opts["request"] != flow.get("request"):
        # Rewording a request must not silently unlock a pending decision.
        flow = _reset_direction(flow, bool(flow.get("paused")))
        flow["request"] = opts["request"]
    if "request" not in flow:
        flow["request"] = clean(task["title"])
    flow.setdefault("status", "unselected")
    if {"proposal", "original", "origin", "reason"} & opts.keys():
        if not all(k in opts for k in ("proposal", "original", "origin", "reason")):
            raise ValueError("proposal_requires_origin_original_reason")
        flow.setdefault("proposals", {})[opts["proposal"]] = {k: opts[k] for k in ("original", "origin", "reason")}
    for name in ("difference", "recommend"):
        if name in opts:
            flow[name] = opts[name]
    if {"decision", "basis", "source", "scope", "status"} & opts.keys():
        status = opts.get("status")
        if not status or not all(k in opts for k in ("decision", "basis", "source")):
            raise ValueError("decision_requires_status_basis_source")
        if (status == "delegated") != ("scope" in opts):
            raise ValueError("delegation_requires_scope")
        if task.get("run_id") and not run:
            raise ValueError("specify_current_run")
        flow.pop("scope", None)
        flow.update(status=status, decision=clean(opts["decision"], 800), basis=opts["basis"],
                    source=opts["source"], decided_on=run)
        if status == "delegated":
            flow["scope"] = clean(opts["scope"], 500)
        if status == "suggested":
            flow.update(paused=True, pending="请确认方向")
        else:
            flow.update(paused=False, discussion=False)
            flow.pop("pending", None)
    chosen = flow["status"] in ("confirmed", "delegated")
    if opts.get("direct"):
        flow.update(discussion=False, paused=False)
        flow.pop("pending", None)
    elif opts.get("discuss") or (opts.get("multiple") and opts.get("impact") and not chosen):
        flow.update(discussion=True, paused=True, pending="请选择方向")
    if "pending" in opts:
        flow.update(pending=opts["pending"], paused=True)
    if opts.get("sample"):
        flow.update(sample=True, paused=False)
        if "pending" not in opts:
            flow.pop("pending", None)
    # Only a fresh confirmation can settle this delivery. A new sample
    # request authorizes another run, not closure of the previous one.
    if (run and run == flow.get("awaiting_sample_run") and opts.get("status") == "confirmed"
            and not flow.get("sample") and not flow.get("paused")):
        flow.pop("awaiting_sample_run")
    if {"entry", "how", "verified"} & opts.keys():
        if (not run or task.get("run_result") != "done_unverified"
                or not all(k in opts for k in ("entry", "how", "verified"))):
            raise ValueError("result_requires_delivery_entry_how_verified")
        flow["result"] = dict(run=run, entry=opts["entry"], how=opts["how"], verified=opts["verified"])
    flow.update(version=task.get("version", 0) + 1, at=utc_now())
    task["workflow"] = flow


def register(sub):
    cmd = sub.add_parser("workflow", help="Read or update the Hub's local stage summary",
        description="仅传任务号可只读查看。主控更新带 --client 和 --expected-version。"
                    "方案附 --origin --original --reason，决定附 --status --decision --source --basis。"
                    "已有运行时决定和体验均带 --run-id。详见 docs/operations/workflow.md。")
    cmd.add_argument("task_id")
    cmd.add_argument("--client", choices=handover.HUB_PROVIDERS)
    cmd.add_argument("--expected-version", type=int)
    cmd.add_argument("--status", choices=("suggested", "confirmed", "delegated"))
    cmd.add_argument("--proposal", choices=("A", "B"))
    for name in ("request", "origin", "original", "reason", "difference", "recommend",
                 "decision", "basis", "source", "scope", "pending", "entry", "how", "verified",
                 "run-id", "resolve"):
        cmd.add_argument("--" + name)
    for flag, help_text in (("direct", "用户明确要求直接执行，优先于讨论"),
                            ("discuss", "用户明确要求比较，生成两份文字简报"),
                            ("multiple", "有多条可行路线，配合 --impact 且方向未选才讨论"),
                            ("impact", "取舍影响大"), ("sample", "只授权一个小样，交付即暂停扩做")):
        cmd.add_argument("--" + flag, action="store_true", help=help_text)


def cli(store, args):
    try:
        if os.getenv("TRIBODY_EXECUTOR_CHILD") == "1":
            raise ValueError("hub_only")
        opts = {k: v for k, v in vars(args).items()
                if k not in ("cmd", "client", "expected_version", "task_id", "data_dir")
                and v is not None and v is not False}
        if opts:
            if not args.client or args.expected_version is None:
                raise ValueError("client_and_version_required")
            with store._edit_task(args.task_id, args.expected_version, client=args.client) as task:
                update(task, opts)
                # Notes cannot certify anything. Carry only an already-current binding
                # across a metadata edit. Closing still rechecks the signed files.
                binding = task.get("receipt_binding")
                if binding and binding.get("task_version") == args.expected_version:
                    binding["task_version"] += 1
        else:
            matches = [row for row in store.get_tasks() if row["task_id"] == args.task_id]
            if len(matches) != 1:
                raise ValueError("unknown_or_duplicate_task")
            task = matches[0]
        flow = view(task)
        out = dict(task_id=args.task_id, version=task.get("version", 0), controller=handover.controller(task),
                   run_id=task.get("run_id"), workflow=flow)
        if flow.get("discussion"):
            out["briefs"] = {side: f"{side} · 请独立提出一种可体验的方案，写出理由、代价、风险和停止点。需求原话：{flow['request']}"
                             for side in ("A", "B")}
        print(json.dumps(startup.redact(out), ensure_ascii=False))
        return 0
    except (KeyError, ValueError, OSError, RuntimeError) as exc:
        print(json.dumps(dict(error=str(exc) if isinstance(exc, ValueError) else "workflow_unavailable")))
        return 1
