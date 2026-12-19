# 第五阶段静态审计（Codex 调档前快照）

审计对象为当前工作树，含未提交差异和未跟踪的正式模块、测试、文档及前端脚本。以仓库默认值和临时样例为准。未查真实配置、项目、账号、服务或客户端。高影响指可能阻断派单、复核或结单，中影响指日常选择或操作偏差，低影响指维护误读。

## 已确认的差异

| 影响 | 发现与核对方法 | 当前处理 |
| --- | --- | --- |
| 高 | [路由提示](../../tribody/routing.py) 的 `hub_instruction` 和 [执行方提示](../../tribody/providers.py) 建议预演后直接加 `--run`，把版本写成建议项。对照 [CLI](../../tribody/__main__.py) 的 `plan_context_required` 分支及[执行器](../../tribody/executor.py)的 `plan_context_required`、`plan_required` 分支，缺计划号或已有任务缺版本会被拒绝。 | 使用[预检流程](preflight.md)，先准备计划，再锁定执行方。 |
| 高 | [运营手册](../hub-runbook.md) 的 Python 和 Node 回执示例没有 `--evidence`。[attach](../../tribody/validation.py) 对缺失检查项补 PENDING。用 [Phase4Joint](../../tests/test_phase4_joint.py) 的简单前端样例，保留摘要、去掉逐项证据，实测校验为 PENDING。 | 带 `validation` 的任务按[维护手册](maintenance.md)补证。命令通过也要核对最终判定。 |
| 高（首次安装） | [默认配置](../../tribody/config.py) 的 Hub 为 Gemini，执行默认 Codex。默认模板为裸 `codex exec`，未提供 `hub_switch.gemini_model`。对照 [服务端](../../tribody/server.py) 的 `_hub_unavailable` 和 [复核模板校验](../../tribody/review.py) 的 `validate_template`，原样默认配置不具备三端切换和隔离复核条件。 | 分别查切换能力和复核模板。已安装环境是否满足待主控核对。 |
| 中 | [运营手册](../hub-runbook.md) 要求正式派单先建单。[CLI](../../tribody/__main__.py) 允许任务号和版本同时省略，[执行器](../../tribody/executor.py) 有按计划创建任务分支，[存储](../../tribody/store.py) 按 `creation_plan_id` 防重复。 | 日常先建单并核对范围，后续统一入口说明。 |
| 低 | [核心规则](../core/CORE_RULES.md) 仍写“3D 与第 4 阶段另行实施”。[索引](../INDEX.md) 已列顾问流程，第四阶段已有联合测试。核心规则的通道 L0–L2 与 [验收计划](../../tribody/acceptance.py) 的 L0–L3 同名但含义不同。 | 分开核对通道门槛和任务检查项。封版保留完整验收。 |

## Codex 默认档位（中影响，待另改）

离线调用 [scheduler.choose](../../tribody/scheduler.py)，传空提示、空额度和各档 `complexity`，不覆盖模型或强度。下表只核对选型，额度未知仍需审批。

| 复杂度 | 实测当前 | 用户目标 | 差异 |
| --- | --- | --- | --- |
| simple | Sol 6.2 low | Sol 6.2 medium | 提高强度 |
| normal | Sol 6.2 medium | Astra 6.3 low | 换模型并降低强度 |
| complex | Astra 6.3 medium | Astra 6.3 medium | 一致 |
| expert | Astra 6.3 high | Astra 6.3 high | 一致 |

后续同步检查 [routing.py](../../tribody/routing.py) 的提示、模型字段及 efforts、[调度测试](../../tests/test_scheduler.py)、[核心规则](../core/CORE_RULES.md) 和中英文 README。另测 [executor.py](../../tribody/executor.py) 的旧任务分支，缺 `policy_version` 且未指定复杂度、模型或强度时可走旧模型和 high。安装档案不能代替派单结果。

## 前四阶段集成与条件性风险

1. **运行与结单**（高）。[第一阶段测试](../../tests/test_phase_one.py) 覆盖旧回执、错版本、恢复和伪报完成。对照 [verify.py](../../tribody/verify.py) 的 `_check_binding` 与 [store.py](../../tribody/store.py) 的运行占用。恢复前须确认进程停止，单靠超时不能判断。
2. **身份、项目和交接**（高）。[启动](../../tribody/startup.py) 的 `command` 输出只读结果也返回 0。检查 `snapshot` 的只读原因、加载项和 [controller](../../tribody/handover.py)，入口仅为声明。切换默认后用旧任务号复查有效主控，缺 Hub 的旧任务回退 Gemini。复制目录可能改变文件系统身份，按 [项目测试](../../tests/test_projects.py) 核对同名复用和迁移冲突。执行提示不应含主控偏好。
3. **权限、计划、复核与顾问**（高）。[check_local](../../tribody/preflight.py) 检查声明，省略需求会使用空集合，不能据此证明运行时只读。[联合样例](../../tests/test_phase3_joint.py) 检查权限、记忆、交接变化后旧计划失效。顾问授权与验收独立。日常可用相同模型的独立会话，[independent](../../tribody/validation.py) 核对原执行与各次复核的不同运行号、报告、快照及逐项回应。复杂或攻坚任务即使初版也需一次独立盲审，对照可选。高风险（L3 或显式升档）须独立盲审一次，再用新会话对照一次。二进制成果无法直接满足[文本复核限制](review.md)时，应提前确认可验范围，禁止冒充通过。
4. **验收与监工台**（中）。[回执投影](../../tribody/cockpit.py) 与 [抽屉](../../web/supervision.js) 区分当前和历史。按[第四阶段样例](phase4-acceptance.md)核对 59/60/61 秒、改动后失效、交付副本和结单。预算为单次提示。浏览器呈现和运行中服务版本待实测。

## 更新和交付风险

- **高，条件性**。[pinned_cli](../../tribody/codex_path.py) 优先使用仍存在的固定文件。旧文件消失时，仅匹配规定 Store 根、包族、架构和布局，按版本降序找可用候选。[额度解析](../../tribody/codex_quota.py) 对固定绝对 codex.exe 共用该逻辑。自定义路径失效不会自动改用 PATH。计划摘要包含运行参数，更新后重做预检。路径样例没有验证真实升级或锁定计划跨升级运行。
- **中，条件性**。[agy_path](../../tribody/providers.py) 和 [dsh_path](../../tribody/deepseek.py) 各自查找启动器。桌面升级后仍需分别核对 CLI。未验证登录、模型供应、沙箱和费用。
- **高，打包风险**。当前 [startup.py](../../tribody/startup.py)、[validation.py](../../tribody/validation.py)、[supervision.js](../../web/supervision.js) 和核心规则等为未跟踪文件。仅取已提交版本或仅复制 `git diff` 会遗漏内容。交付前用 `git status --short --untracked-files=all` 对照包内清单。

## 离线证据

临时目录中运行以下三组定向测试，分别通过 4、4、3 项。另测四档选择和无逐项证据的回执。未运行全套、浏览器、真实派单、咨询或恢复演练。前两阶段仅静态核对。

```powershell
python -B -X utf8 -m unittest discover -s tests -p test_codex_path.py
python -B -X utf8 -m unittest discover -s tests -p test_phase3_joint.py
python -B -X utf8 -m unittest discover -s tests -p test_phase4_joint.py
```
