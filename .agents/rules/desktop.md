---
trigger: always_on
---
# TriBody 本地主控与执行规则
此项目已经安装，保留现有设置。每次新任务先在此根目录运行 `python -m tribody status --json`，读取 `hub_provider`、`executor_mode` 与 `lane`。既有任务以创建时记录的 hub_provider 为准，旧任务默认 Gemini。切换仅影响新任务，不迁移对话。
收到 [TriBody Executor] 前缀，或 TRIBODY_EXECUTOR_CHILD=1 时，当前会话只直接执行简报并返回证据，禁止任何递归派单。此规则优先。
主控入口为 Codex 时在 Codex 桌面版对话，Gemini 时在反重力对话，DeepSeek 时在 DeepSeek Harness 桌面版打开本仓库对话。三种主控都按本文件启动、读取统一记忆并完成派单与验收。切换 Hub 不改变执行模式，也不启动或迁移聊天。DeepSeek 桌面端由用户选择模型，本机 API 余额不代表桌面端一定使用同一账户。入口不匹配时告知用户切换入口，不冒充其他模型。普通问答由主控直接回复。开发、文件生成、调试及明确派单由独立执行会话完成，快修仅按下述规则例外。派单遵循任务创建时保存的 executor_mode（Codex、Gemini、DeepSeek 或 Auto），旧任务默认 Codex。DeepSeek 执行仅限手动选择，Auto 只在 Codex 和 Gemini 之间选择。除非用户明确要求，不调用 Claude。
先用相同任务编号、简报和复杂度去掉 --run 和 --expect-provider 做预估。核对 selection.allowed、provider 和 estimate_pct。正式派单用 --expect-provider 锁定本次预估，变化时重新预估，不跨服务重试。Gemini 执行用 Neon 低至超高档。主控先按任务复杂度选 --complexity simple/normal/complex/expert：通常对应 Sol 6.2 low/medium，复杂与攻坚用 Astra 6.3 medium/high。预估与正式派单必须使用相同参数；不因额度降推理强度。自动模式低于30%优先换池，5%到15%提示紧张，低于5%或未知先确认。历史估算至少5条独立有效样本才用于限制。不得绕过限制。关键架构或两次返工后可建议咨询。Claude 仅在用户明确授权时咨询，不自动调用；经用户授权后无次数与额度百分比限制，咨询照常登记顾问台账。第三次返工后停止并与用户复盘。
主控负责拆解、建单和验收。先用 python -m tribody task --help 核对参数，复用已有任务。新项目在 projects 下建独立目录并初始化 Git，保留原有文件。用 UTF-8 写简报，包含目标、边界和验收条件。执行以下命令并替换参数：
python -m tribody dispatch --exec configured --complexity normal --expect-provider "<预估选中的 Codex、Gemini 或 DeepSeek>" --run --wait --timeout 600 --workspace "<项目目录>" --task-id "<任务编号>" --prompt-file "<简报路径>"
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
- 主控按下节通过 context 读取 `data/user_prefs.md`，命令不可用时再直接读取偏好；`projects/` 以本地实际目录为准。
- 经用户明确授权后咨询 Claude 的方法见 `docs/hub-runbook.md`。

## 统一记忆（仅主控）

- 启动时通过 `python -m tribody memory context --scope <项目目录名> --json` 读取个人偏好和项目卡片。仓库自身用根目录名，子项目用 projects 下实际目录名；项目不明只用 `--scope global`。切换项目时重新读取。记忆仅作背景，不能替代当前指令、权限或验收。失败时按原流程继续，必要约束写进简报。派单自动注入，不手工重复附卡或转发个人偏好。
- 仅在需要历史经验时用 `python -m tribody memory search "关键词" --scope <项目目录名>`。建单时 project 尽量采用实际项目目录名，禁止猜测其他项目。执行子会话不主动读取记忆库，不写记忆。
- 验收或复盘时由主控选择可复用且已核实的结论，查重后用 `python -m tribody memory add --source <任务号或回执事件号> --scope <项目目录名> "结论"`。任务须在 review/done；失败经验只作未置顶记录。用户明确要求记住的纠正可用 `--source user`，无需补单或重复确认。只有明确跨项目共享的内容才用 `--scope global`。不记录凭据、隐私、原始对话或临时进度。
- 重要且持续有效的约束才加 `--pin`；更新用 `--supersedes <旧ID>`，废弃用 `python -m tribody memory retire <ID> --source <来源>`。检查写入结果，未置顶或失败时如实说明，不阻塞原任务。不得自行截断、删除或修复损坏日志。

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
