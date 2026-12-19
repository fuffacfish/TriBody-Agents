"""Acceptance planning only. No receipt or execution timeout authority."""
import json
import math
import re

from .config import _atomic_write_json
from .projects import bind_task
from .quota_policy import writer
from .scheduler import infer_complexity

LEVELS = {
    "L0": ("原型", "确认初版可供修改", [30, 60], ["核对文件", "排查明显错误", "列明未验项"]),
    "L1": ("基础", "确认主功能可用", [60, 180], ["实际运行主功能", "核对关键输入和输出"]),
    "L2": ("精细", "确认交付质量", [180, 600], ["核对交互和视觉", "验证边界条件", "回归测试"]),
    "L3": ("完整", "按计划验证正式交付", None, ["安全检查", "兼容性验证", "验证回滚方案", "核对交付清单"]),
}


def preference(store, *, project=None, delivery=None, action="get", level=None):
    if (project is None) == (delivery is None):
        raise ValueError("choose project or delivery")
    if project is not None:
        bound = bind_task(store, project.strip())
        if bound.get("project_id"):
            key = "id:" + bound["project_id"]
        else:
            key = "name:" + project.strip().casefold()
    else:
        key = "type:" + delivery.strip().casefold()
    if not key.split(":", 1)[1] or action not in ("get", "clear", "set"):
        raise ValueError("invalid preference")
    path = store.data_dir / "acceptance_preferences.json"

    def read():
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    if action == "get":
        return read().get(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    with writer(path, blocking=True):
        values = read()
        if action == "clear":
            values.pop(key, None)
        elif level in LEVELS:
            values[key] = level
        else:
            raise ValueError("expected L0-L3")
        _atomic_write_json(path, values)
        return values.get(key)


_RELEASE = (
    r"(?:发布|部署|推送|上线)\s*(?:到|至|上)?\s*(?:正式(?:环境|服务器|服|版)|线上|生产)|"
    r"发布上线|正式[^，。；,\n]{0,3}发布|正式(?:对外|公开|版本?|进行)?\s*(?:发布|部署|上线)|发布正式版|正式版上线|正式发版|封版|上线发布|"
    r"生产(?:环境)?(?:上线|部署|发布)|投产|公开发布|"
    r"\b(?:production[ -](?:release|deployment|deploy|rollout)|go[ -]live|official (?:release|deployment)|public release|"
    r"(?:deploy|ship|release|publish|roll out)(?: [\w-]+){0,4} (?:to|into|on) (?:the )?prod(?:uction)?)\b"
)
_SECURITY = (
    r"关键升级|安全|鉴权|身份(?:认证|验证)|访问控制|权限(?:变更|修改|调整|提升|控制|校验|管理|更改)|"
    r"(?:修改|更改|变更|调整|提升|授予|撤销|放宽|收紧|改)(?:用户|角色|访问|文件|管理员|系统|账户)?权限|"
    r"密钥|凭据|漏洞修复|修复漏洞|security|authentication|authori[sz]ation|access[ -]control|"
    r"auth(?:entication)?[ -]bypass|privilege escalation|permission changes?|(?:change|modify|grant|revoke|update) (?:\w+ ){0,2}permissions?"
)


def requires_full(text):
    # Only remove negated actions. A request to skip security checks remains risky.
    text = re.sub(r"(?:禁止|不要|不得|暂不|无需|不做|不需要|不|\bdo not |\bdon't |\bnever |\bno )"
                  r"(?:进行)?\s*(?:[把将](?:(?!" + _SECURITY + r")[^，。；,\n]){1,24}?)?(?:" + _RELEASE + r"|(?:修改|改|更改)(?:配置和)?权限|"
                  r"(?:change|modify) (?:configuration and )?permissions?)", "", text.casefold())
    return bool(re.search(_RELEASE, text) or re.search(_SECURITY, text))


def strengthen(store, task, *, project_changed=False):
    old = task.get("acceptance_plan")
    if not old:
        return
    level = old["level"]
    project = task.get("project_id") or task["project"]
    target = level
    if project_changed and old["source"] != "单次指定":
        target = max(level, preference(store, project=project) or level)
    text = task["title"] + "\n" + task.get("notes", "")
    fresh = plan(store, text, project, acceptance_level=target,
                 delivery_type=old.get("delivery_type") if old.get("delivery_override") else None,
                 review_version=old.get("review_version", 1), blind_review=old.get("blind_review", False))
    if fresh["source"] == "单次指定" and target > level:
        fresh.update(source="项目偏好", reason="沿用项目明确保存的等级")
    checks = list(dict.fromkeys(old["required_checks"] + fresh["required_checks"]))
    if fresh["level"] > level:
        fresh["delivery_type"] = old.get("delivery_type") or fresh["delivery_type"]
        # Older plans did not distinguish explicit budgets from defaults.
        if old.get("budget_override", True):
            fresh["budget_seconds"] = old["budget_seconds"]
        fresh["budget_override"] = old.get("budget_override", True)
        old.update(fresh)
    old["required_checks"] = checks


def review_policy(level, complexity, high_risk=False, *, version=2, blind_review=False):
    high = level == "L3" or high_risk
    count = int(high or blind_review or (version != 2 and complexity.lower() in ("complex", "expert")))
    return dict(required_blind=count, required_compare=bool(high))


def review_hint(policy):
    if policy["required_compare"]:
        return "一次独立盲审后在新会话对照一次"
    return "独立盲审，可另加对照" if policy["required_blind"] else "按需复核"


def plan(store, text, project="default", *, acceptance_level="auto", budget_minutes=None,
         delivery_type=None, complexity=None, review_version=2, blind_review=False):
    if not isinstance(acceptance_level, str) or acceptance_level not in (*LEVELS, "auto"):
        raise ValueError("invalid acceptance level")
    if budget_minutes is not None and (type(budget_minutes) is not int or not 1 <= budget_minutes <= 60):
        raise ValueError("expected 1-60 minutes")
    if delivery_type is not None and (not isinstance(delivery_type, str) or not delivery_type.strip()):
        raise ValueError("invalid delivery type")
    text = text.casefold()
    subject = (delivery_type or text).casefold()
    if not delivery_type:
        # In “制作介绍…的网站/课件”, classify the object after the topic.
        subject = re.sub(r"(?:介绍|关于|讲解)[^，。；,\n]*?的(?=网站|网页|课件|幻灯片|ppt|机械)", "", subject)
    slides = re.search(r"课件|幻灯片|ppt", subject)
    front = not slides and re.search(r"前端|网站|网页|浏览器|界面|页面|front[ -]?end|\bweb\b|website|dashboard|\bui\b", subject)
    mechanical = not slides and re.search(r"机械|机构设计|装配体|零件图|工程图|solidworks|mechanical|\bcad\b", subject)
    kind = delivery_type or ("网站" if front else "课件" if slides else "机械" if mechanical else None)
    if requires_full(text) or requires_full(delivery_type or "") or (delivery_type or "").strip().casefold() == "release":
        level, source, reason = "L3", "底线", "发布或安全风险要求完整验证"
    elif acceptance_level != "auto":
        level, source, reason = acceptance_level, "单次指定", "本次明确指定验收深度"
    elif saved := preference(store, project=project):
        level, source, reason = saved, "项目偏好", "沿用项目明确保存的等级"
    elif kind and (saved := preference(store, delivery=kind)):
        level, source, reason = saved, "交付类型偏好", "沿用交付类型明确保存的等级"
    elif re.search("初版|原型|草稿|我自己改|雏形", text):
        level, source, reason = "L0", "自动", "当前只需初版供后续修改"
    elif re.search("跑起来|能跑就行|先跑通", text):
        level, source, reason = "L1", "自动", "当前先验证可运行性"
    elif front or slides or mechanical or re.search("精修|精细|正式交付", text):
        level, source, reason = "L2", "自动", "需要核对呈现效果和细节"
    else:
        level, source, reason = "L1", "自动", "常规功能验证"
    name, goal, seconds, _ = LEVELS[level]
    checks = [check for k, row in LEVELS.items() if k <= level for check in row[3]]
    if front:
        checks.append("浏览器实际操作验证")
    if mechanical:
        checks.append("核对尺寸和装配干涉")
    policy = review_policy(level, complexity or infer_complexity(text), version=review_version, blind_review=blind_review)
    budget = budget_minutes * 60 if budget_minutes else (seconds[1] if seconds else None)
    return dict(review_version=review_version, blind_review=blind_review, level=level, name=name, goal=goal, source=source, reason=reason, delivery_type=kind,
                delivery_override=delivery_type is not None,
                suggested_seconds=seconds, budget_seconds=budget, budget_override=budget_minutes is not None,
                auto_rework_limit=int(level[1]), required_checks=checks,
                review_hint=review_hint(policy))


def progress(plan, elapsed_seconds, remaining):
    if type(elapsed_seconds) not in (int, float) or not math.isfinite(elapsed_seconds) or elapsed_seconds < 0:
        raise ValueError("invalid elapsed seconds")
    if type(remaining) is not int or remaining < 0:
        raise ValueError("invalid remaining count")
    if not remaining:
        return "检查已完成，待主控判断"
    limit = plan["budget_seconds"]
    return "待补验" if limit is not None and elapsed_seconds >= limit else "继续验收"


def check_retry(task, version):
    if type(version) is not int or task.get("version") != version:
        raise ValueError("stale_task_version")
    if not task.get("run_id"):
        raise ValueError("automatic_retry_requires_prior_run")
    limit = task.get("acceptance_plan", {}).get("auto_rework_limit", 3)
    if task.get("auto_rework_count", 0) >= min(3, limit):
        raise ValueError("automatic_retry_limit")
    if task.get("run_result") != "done_unverified":
        raise ValueError("automatic_retry_requires_delivery")
