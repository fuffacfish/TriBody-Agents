"""Read-only bootstrap for the three desktop Hubs. Never start a monitor."""
from __future__ import annotations

import hashlib
import json
import os
import re
from functools import partial

from scripts.privacy_audit import FORBIDDEN_PATTERNS
from . import deepseek, handover, memory, projects, providers, review
from .config import HUB_PROVIDERS, hub_patch, load_config, repo_root
from .lane import LANES
from .local_probe import LocalProbe, NetworkPath

DOCS = repo_root() / "docs"
ERRORS = (ValueError, OSError, RuntimeError, KeyError, TypeError, AttributeError, IndexError)
PRIVATE = re.compile(r"(?i)(?:[a-z]:[\\/]|\\\\|(?:^|[\s\"'])(?:/[\w.-]+/|~/)|"
                     r"\b(?:api[_-]?key|token|password|secret|authorization)\s*[:=]|"
                     r"[\w.+-]+@[\w.-]+\.[a-z]{2,})")


def redact(value):
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return "".join("[已隐藏]\n" if PRIVATE.search(line) or any(
            p.search(line) for _, p in FORBIDDEN_PATTERNS) else line
            for line in value.splitlines(keepends=True))
    return value


def require_rules():
    try:
        body = (DOCS / "core" / "CORE_RULES.md").read_text(encoding="utf-8")
        if all(mark in body for mark in ("TRIBODY_EXECUTOR_CHILD=1", "startup --json", "禁止递归派单",
                                         "handover preview", "dispatch --exec configured", "Claude",
                                         "最多改 2 个文件", "最多 30 行", "quick-check --record",
                                         "L2", "verify create", "verify check", "--status done",
                                         "统一记忆", "数据与人工审批", "用户明确授权")):
            return body
    except (OSError, UnicodeError):
        pass
    raise ValueError("core_rules_unavailable")


def register(sub):
    cmd = sub.add_parser("startup", help="Read local rules and scoped Hub context without polling")
    cmd.add_argument("--client", choices=HUB_PROVIDERS)
    cmd.add_argument("--scope")
    cmd.add_argument("--task-id")
    cmd.add_argument("--json", action="store_true")


def _scoped(store, selector, task_id):
    rows = [row for row in store.get_tasks() if row.get("status") != "archived"]
    target = None
    if task_id is not None:
        matches = [row for row in rows if row.get("task_id") == task_id]
        if len(matches) != 1:
            raise ValueError("unknown_or_duplicate_task")
        target = matches[0]
    unscoped = not target or (target.get("project", "default") == "default" and not target.get("project_id"))
    if selector is None and unscoped:
        selector = memory.GLOBAL
    # A damaged project registry must not block an unrelated global inquiry.
    records = {} if selector == memory.GLOBAL else projects.load(store)
    if selector is None:
        item = projects.task_record(records, target)
        selector = item["project_id"] if item else target["project"]
    scope = memory.require_scope(selector, store, records)
    project = projects.resolve(store, scope, records=records) if scope != memory.GLOBAL else None
    tasks = []
    for row in rows:
        if scope == memory.GLOBAL:
            if row is not target or not unscoped:
                continue
        else:
            try:
                item = projects.task_record(records, row)
                if item != project or (not item and memory.project_id(row["project"]) != scope):
                    continue
                if not item and row.get("workspace") and row["workspace"] != str(projects.directory(scope)):
                    continue
            except ERRORS:
                continue
        if row.get("status") != "done" or row is target:
            view = handover.task_view(row)
            view.update(handover=handover.active(row),
                        pending=handover.pending(row.get("handover", []), view["version"]))
            from .workflow import view as workflow_view
            if summary := workflow_view(row):
                view["workflow"] = summary
            tasks.append(view)
    focus = next((t for t in tasks if t["task_id"] == task_id), None) if target else None
    if task_id is not None and not focus:
        raise ValueError("task_scope_mismatch")
    return scope, project, tasks, focus


def client_health(config):
    """Report local discovery only. Never expose resolver output or exceptions."""
    health = {}
    binary = None
    for name, resolve, hint in (
        ("Codex", partial(providers.codex_binary, config), "检查 Codex 安装和固定路径"),
        ("Gemini", providers.agy_path, "检查 agy 安装和 PATH"),
        ("DeepSeek", partial(deepseek.dsh_path, config), "检查 DSH 安装和启动器设置"),
    ):
        try:
            probe = LocalProbe()
            found = resolve(probe=probe)
            if found:
                probe.check(found)
            if name == "Codex":
                binary = found
            health[name] = "可发现，未验证登录" if found else "缺客户端，" + hint
            if probe.skipped:
                health[name] += "，已跳过 PATH 中的网络路径"
        except NetworkPath:
            health[name] = "已跳过网络路径，" + hint
        except Exception:
            health[name] = "发现异常，" + hint
    try:
        hub_patch(config, "Gemini")
        health["hub_switch"] = "切换配置就绪"
    except ValueError:
        health["hub_switch"] = "未配置，请核对 hub_switch.gemini_model"
    try:
        template = config["executors"]["codex"]["command"]
        review.validate_template_shape(template)
    except ERRORS:
        health["codex_review"] = "模板不符，请核对独立复核模板"
    else:
        if not binary:
            health["codex_review"] = "模板匹配，待定位 Codex"
        else:
            try:
                review.validate_template(template, binary, repo_root())
                health["codex_review"] = "模板就绪"
            except ERRORS:
                health["codex_review"] = "请检查 Windows 环境和复核程序位置"
    return health


def snapshot(store, client=None, scope=None, task_id=None):
    if os.getenv("TRIBODY_EXECUTOR_CHILD") == "1":
        return dict(ok=True, read_only=True, executor_child=True, loaded=[],
                    warnings=["executor_child"], summary="执行子会话只执行简报，禁止递归派单或交接。")

    loaded, warnings, blocks = [], [], []
    out = dict(client=client, identity="declared" if client else "unspecified", authenticated=False,
               hub_provider=None, executor_mode=None, lane=None, loaded=loaded, warnings=warnings,
               read_only_reasons=blocks, tasks=[])
    try:
        config = load_config(store.data_dir, strict=True)
        hub, mode, lane = config["roles"]["hub"]["provider"], config.get("executor_mode", "Codex"), config["lane"]
        if hub not in HUB_PROVIDERS or mode not in (*HUB_PROVIDERS, "Auto") or lane not in LANES:
            raise ValueError()
        out.update(hub_provider=hub, executor_mode=mode, lane=lane)
        loaded.append("configuration")
    except ERRORS:
        blocks.append("configuration_unavailable")
    else:
        out["client_health"] = client_health(config)
    try:
        body = require_rules()
        out.update(rules=body, rules_sha256=hashlib.sha256(body.encode()).hexdigest())
        loaded.append("rules")
    except ERRORS:
        blocks.append("core_rules_unavailable")
    try:
        index = (DOCS / "INDEX.md").read_text(encoding="utf-8")
        if not index.strip():
            raise ValueError()
        out["index"] = index
        loaded.append("index")
    except ERRORS:
        warnings.append("index_unavailable")

    focus = None
    try:
        resolved, project, tasks, focus = _scoped(store, scope, task_id)
        out.update(scope=resolved, project_id=project and project["project_id"],
                   profile=redact(project and project["profile"]), tasks=redact(tasks))
        loaded.append("tasks")
        if project:
            loaded.append("profile")
        if focus:
            out["task"] = redact(focus)
            if focus["status"] == "done":
                blocks.append("task_done")
        try:
            card = memory.context(store, resolved, preferences=False)
            if card["project_id"] != out["project_id"]:
                raise ValueError()
            out["memory"] = redact(card)
            loaded.append("memory")
        except ERRORS:
            warnings.append("memory_unavailable")
    except ERRORS:
        blocks.append("scope_or_tasks_unavailable")
    try:
        prefs = memory.load_preferences(store)
        if "preferences" in prefs:
            out["preferences"] = redact(prefs["preferences"])
            loaded.append("preferences")
        if "warning" in prefs:
            warnings.append(prefs["warning"])
    except ERRORS:
        warnings.append("preferences unavailable")
    controller = focus["controller"] if focus else out["hub_provider"]
    if not client:
        blocks.append("client_unspecified")
    elif client != controller:
        blocks.append("client_mismatch")
    out.update(controller=controller, read_only=bool(blocks), ok=not blocks,
               access="read_only" if blocks else "task" if focus else "hub")
    detail = f"任务 {task_id} 主控 {controller} 执行 {focus['executor_mode']}" if focus else "默认设置"
    detail = " ".join(redact(detail).splitlines())
    out["summary"] = (f"Hub {out['hub_provider']} · 执行 {out['executor_mode']} · 通道 {out['lane']} · "
                      f"{detail} · {'只读' if blocks else '就绪'}" +
                      (" · " + ", ".join(blocks + warnings) if blocks or warnings else ""))
    return out


def command(store, args):
    out = snapshot(store, args.client, args.scope, args.task_id)
    if args.json:
        print(json.dumps(out, ensure_ascii=False))
    else:
        print(out["summary"], *(f"{k} {v}" for k, v in out.get("client_health", {}).items()), sep=" · ")
    return 0
