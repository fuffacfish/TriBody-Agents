"""Local dispatch checks. Requirements can narrow, never grant, authority."""
from __future__ import annotations

from dataclasses import dataclass
import ntpath
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat

from . import handover, memory, startup
from .config import HUB_PROVIDERS


@dataclass(frozen=True)
class Requirements:
    tools: tuple[str, ...] = ()
    reads: tuple[str, ...] = ()
    writes: tuple[str, ...] = ()
    operations: tuple[str, ...] = ()
    role: str = "executor"


_LOCAL = frozenset({"read", "write", "test", "execute"})
_SENSITIVE = {"external", "send", "publish", "delete", "force-push", "credentials",
              "secrets", "billing", "network", "external-send"}
_HINTS = {
    "invalid_workspace": ("workspace", "选择已存在的项目目录。"),
    "task_workspace_mismatch": ("workspace", "核对任务绑定、项目身份和实际目录。"),
    "core_rules_unavailable": ("rules", "恢复核心规则后重新启动检查。"),
    "binary_not_found": ("executor", "检查执行器安装、配置和启动宿主。"),
    "tool_not_found": ("tool", "检查必要工具名称和 PATH。"),
    "read_target_missing": ("read", "核对输入文件或先生成输入。"),
    "permission_denied": ("permission", "检查主控权限、目录权限和任务范围。"),
    "path_denied": ("scope", "使用项目内普通相对路径，避开链接和保护目录。"),
    "review_isolation_required": ("isolation", "当前没有只读复核执行环境，停止派单。"),
    "role_denied": ("role", "核对执行角色和操作限制，禁止桌面自动化。"),
    "authorization_required": ("authorization", "请主控单独取得用户明确授权，当前入口不代为授权。"),
    "unsupported_operation": ("operation", "仅声明支持的本地操作，读写须提供目标。"),
    "quota_confirmation_required": ("quota", "核对额度，按核心规则取得确认后再预估。"),
    "missing_key": ("credentials", "请主控检查服务凭据，不要将密钥放入简报。"),
    "auth_required": ("credentials", "请主控核对登录和凭据状态。"),
}


def report(reason=None, *, unknown=("quota", "credentials"), index=None):
    result = dict(executable=not reason, reasons=[], missing=[], suggestions=[], unknown=list(unknown))
    if reason:
        capability, hint = _HINTS.get(reason, ("dispatch", "核对主控、任务状态、版本和执行方后重新预估。"))
        result.update(reasons=[reason], missing=[capability], suggestions=[hint])
        if index is not None:
            result["requirement_index"] = index
    return result


def denied(state, *, check=None, **details):
    return dict(ok=False, state=state, preflight=check or report(state), **details)


def private_path(path, data_dir):
    return (path.is_relative_to(data_dir.resolve()) or path.is_relative_to(memory.ROOT / "data")
            or any(p.casefold() in {".git", ".tribody", ".codex", ".aws", ".ssh"} for p in path.parts))


def _protected(workspace, private, *, target=None, write=True):
    # The workspace is canonical. Target components are validated before joining
    # and checked for links below, so missing outputs need no filesystem lookup.
    path = workspace if target is None else target
    parts = tuple(p.casefold() for p in path.parts)
    if private_path(path, private):
        return True
    projects = memory.ROOT / "projects"
    # Managed projects retain their top-level data boundary even when a
    # descendant is selected as the workspace. External projects use the
    # supplied workspace root because their ancestors need not be project roots.
    if path.is_relative_to(projects):
        relative = path.relative_to(projects).parts
        if len(relative) >= 2 and relative[1].casefold() == "data":
            return True
    if path.is_relative_to(memory.ROOT):
        relative = path.relative_to(memory.ROOT).parts
        if relative and relative[0].casefold() == "data":
            return True
    if target is not None and not workspace.is_relative_to(projects):
        relative = target.relative_to(workspace).parts
        if relative and relative[0].casefold() == "data":
            return True
    if path == projects or (path.is_relative_to(projects) and not workspace.is_relative_to(projects)):
        return True
    return write and (".agents" in parts or "agents.md" in parts
                      or ("docs", "core") in zip(parts, parts[1:]))


def read_brief(path, data_dir):
    # Hub briefs can be outside the project, but never use runtime state as a brief.
    resolved = path.resolve(strict=True)
    if (private_path(resolved, data_dir) or not resolved.is_file() or resolved.stat().st_nlink > 1
            or resolved.name.casefold().startswith(".env") or resolved.suffix.casefold() in (".pem", ".key")):
        raise ValueError("brief_unavailable")
    return resolved.read_text(encoding="utf-8")


def _target(root, private, value, write):
    # Reject Windows drive-relative paths, ADS, device names and aliases on all hosts.
    path = PureWindowsPath(value)
    reserved = getattr(ntpath, "isreserved", None)
    if (path.anchor or not path.parts or ".." in path.parts or
            any(reserved(p) if reserved else PureWindowsPath(p).is_reserved() for p in path.parts) or
            any(p.endswith((" ", ".")) or re.search(r'[<>:"|?*\x00-\x1f]', p) for p in path.parts)):
        return "path_denied"
    parts = tuple(p.casefold() for p in path.parts)
    target = root.joinpath(*path.parts)
    if _protected(root, private, target=target, write=write):
        return "path_denied"
    if any(p == ".env" or p.startswith(".env.") or p.endswith((".pem", ".key")) for p in parts):
        return "authorization_required"
    current = root
    for part in path.parts:
        current /= part
        try:
            info = current.lstat()
        except FileNotFoundError:
            if not write:
                return "read_target_missing"
            return None if os.access(current.parent, os.W_OK | os.X_OK) else "permission_denied"
        if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or current.resolve(strict=True) != current):
            return "path_denied"
        if not stat.S_ISDIR(info.st_mode):
            if current != target or not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
                return "path_denied"
    if not os.access(target, os.W_OK if write else os.R_OK):
        return "permission_denied"
    return None


def check_local(store, workspace, task, config, request, hub_permissions):
    """Caller has already checked controller/version and canonical project binding."""
    try:
        startup.require_rules()
    except ValueError:
        return report("core_rules_unavailable")
    controller = handover.controller(task) if task else config.get("roles", {}).get("hub", {}).get("provider")
    if controller not in HUB_PROVIDERS and (controller is not None or request is not None):
        return report("permission_denied")
    request = request or Requirements()
    if request.role != "executor" or (task and task.get("role", "executor") != "executor"):
        return report("review_isolation_required")
    # All current launchers can write. Even a read-only request must not select
    # one for a controller whose rights exclude workspace writes.
    ceiling = _LOCAL if hub_permissions is None else _LOCAL.intersection(hub_permissions)
    if not {"read", "write", "execute"} <= ceiling:
        return report("permission_denied")
    for i, op in enumerate(request.operations, 1):
        if op in _SENSITIVE:
            return report("authorization_required", index=i)
        if op == "gui":
            return report("role_denied", index=i)
        if op not in _LOCAL or (op == "write" and not request.writes) or (op == "read" and not request.reads):
            return report("unsupported_operation", index=i)
        if op not in ceiling:
            return report("permission_denied", index=i)
    try:
        if _protected(workspace, store.data_dir):
            return report("path_denied")
        if not os.access(workspace, os.R_OK | os.X_OK):
            return report("permission_denied")
        for write, values in ((False, request.reads), (True, request.writes)):
            for i, value in enumerate(values, 1):
                reason = _target(workspace, store.data_dir, value, write)
                if reason:
                    return report(reason, index=i)
        for i, tool in enumerate(request.tools, 1):
            if not re.fullmatch(r"[\w][\w.+-]*", tool) or not shutil.which(tool):
                return report("tool_not_found", index=i)
    except (OSError, RuntimeError, ValueError, TypeError):
        return report("permission_denied")
    return report()


def readiness(selection, quota, binary):
    unknown = ["credentials"]
    available = (quota.get("is_available") if selection and selection["provider"] == "DeepSeek"
                 else (selection or {}).get("projected_pct"))
    if available is None:
        unknown.append("quota")
    reason = None
    if not binary or (selection and selection.get("unavailable")):
        reason = "binary_not_found"
    elif quota.get("key_configured") is False or quota.get("status") == "missing_key":
        reason = "missing_key"
    elif quota.get("status") == "auth_required":
        reason = "auth_required"
    elif selection and not selection["allowed"]:
        reason = "quota_confirmation_required"
    if reason in ("missing_key", "auth_required"):
        unknown.remove("credentials")
    return report(reason, unknown=unknown)
