---
trigger: always_on
---
# TriBody 本地主控与执行规则
此项目已经安装，保留现有设置。每次新任务先在此根目录运行 `python -m tribody status --json`，读取 `hub_provider`、`executor_mode` 与 `lane`。既有任务以创建时记录的 hub_provider 为准，旧任务默认 Gemini。切换仅影响新任务，不迁移对话。
收到 [TriBody Executor] 前缀，或 TRIBODY_EXECUTOR_CHILD=1 时，当前会话只直接执行简报并返回证据，禁止任何递归派单。此规则优先。
主控入口为 Codex 时在 Codex 桌面版对话，Gemini 时在反重力对话。入口不匹配时告知用户切换入口，不冒充其他模型。普通问答由主控直接回复。开发、文件生成、调试及明确派单由独立执行会话完成，快修仅按下述规则例外。派单遵循任务创建时保存的 executor_mode（Codex、Gemini 或 Auto），旧任务默认 Codex。除非用户明确要求，不调用 Claude。
先用相同任务编号、简报和复杂度去掉 --run 和 --expect-provider 做预估。核对 selection.allowed、provider 和 estimate_pct。正式派单用 --expect-provider 锁定本次预估，变化时重新预估，不跨服务重试。Gemini 执行用 Neon 低至超高档。主控先按任务复杂度选 --complexity simple/normal/complex/expert：通常对应 Sol 6.2 low/medium，复杂与攻坚用 Astra 6.3 medium/high。预估与正式派单必须使用相同参数；不因额度降推理强度。自动模式低于30%优先换池，5%到15%提示紧张，低于5%或未知先确认。历史估算至少5条独立有效样本才用于限制。不得绕过限制。关键架构或两次返工后可建议咨询。Claude 仅在用户明确授权时咨询，不自动调用；经用户授权后无次数与额度百分比限制，咨询照常登记顾问台账。第三次返工后停止并与用户复盘。
主控负责拆解、建单和验收。先用 python -m tribody task --help 核对参数，复用已有任务。新项目在 projects 下建独立目录并初始化 Git，保留原有文件。用 UTF-8 写简报，包含目标、边界和验收条件。执行以下命令并替换参数：
python -m tribody dispatch --exec configured --complexity normal --expect-provider "<预估选中的 Codex 或 Gemini>" --run --wait --timeout 600 --workspace "<项目目录>" --task-id "<任务编号>" --prompt-file "<简报路径>"
检查运行编号和实际文件，独立验收并生成回执。失败时保留记录并报告原因，不以预演替代执行。双 Codex 共用账号额度，不累加百分比。尊重用户原有权限和审批，禁止未经授权发布、删除、发送消息或处理凭据。演示数据与真实记录分离。不要提交 data 下的个人数据。

## 工作通道与验收

`lane` 独立于 `executor_mode` 和 `--complexity`。动手前用一行声明实际通道和理由。

- `auto`（自动，默认）由主控按任务规模选择 `quick`、`task` 或 `release`。
- `quick`（快修）是独立执行原则的受限例外，仅允许主控直接处理明显小改或简单 Bug。改完运行 L0 差异隐私和相关冒烟或回归检查，再用 `python -m tribody quick-check --record --tests "<已运行的检查>"` 登记。最多改 2 个文件、增删合计 30 行，禁止新增文件、修改依赖、触碰保护路径或泄露隐私。任一硬门槛不通过，必须回滚自己的改动或升级为 `task` 派单，严禁自我豁免。用户明确要求派单时走独立执行。
- `task`（派单）由独立执行星完成。主控运行 L1 定向验收，覆盖受影响模块单测和必要 UI 抽检，并记录任务状态。
- `release`（封版）先对齐计划，再用高复杂度档位执行。主控完成 L2 全量单测、`verify_setup`、`privacy_audit`、浏览器实测与 `tribody verify` SHA-256 回执，再结单。

任何代码在 `git push` 或封版前须通过上述 L2 全套验收。本机可用 `python -m tribody lane install-hook` 安装预推送钩子，由钩子运行 L2 的三项自动化检查。

## Hub 交接与运行约定

- 改动 `tribody/*.py` 后，用临时端口起隔离实例验收或核对 `/api/health` 的 `stale_code`，并提醒用户重启 8765 服务。
- 给 Codex 派单时禁止桌面 GUI 自动化；`.agents/` 对其只读，由主控经用户授权同步规则。
- `AGENTS.md` 与 `.agents/rules/desktop.md` 主体必须一致，由 `scripts/verify_setup.py` 校验。
- 克隆仓库后先运行 `python -m tribody lane install-hook`。
- 启动时若存在 `data/user_prefs.md` 则读取用户偏好；`projects/` 以本地实际目录为准。
- 经用户明确授权后咨询 Claude 的方法见 `docs/hub-runbook.md`。

## Repository Boundaries

- Runtime state lives in `data/` (or `$TRIBODY_HOME`) and is gitignored. Never commit personal logs, credentials, or local workspace paths.
- Keep synthetic demo data (`--demo`) clearly separated from live telemetry. Never present demo numbers as live measurements.
- Run `python3 -m unittest discover -s tests`, `python3 scripts/verify_setup.py`, and `python3 scripts/privacy_audit.py` before pushing changes.



## Verification & Rework Limits
- Never treat "command exited" as verified; run deterministic checks via `python -m tribody verify`.
- Stop after **3 rework rounds** on the same task to do a root-cause retrospective with the user.

## Human Approval Boundaries
Always pause and ask the user before:
- Destructive deletes or force pushes
- Public publishing or external messages
- Credentials, secrets, or billing actions
