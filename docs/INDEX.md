# TriBody 按需阅读

- [工作流 1.1](proposals/tribody-workflow.md)与[主控操作示例](operations/workflow.md)涵盖方向比较、样例暂停、委托、风险复核与纠错计数。

- 日常维护见[维护手册](operations/maintenance.md)和[业务备份与恢复](operations/backup.md)。[第五阶段审计](operations/phase5-audit.md)是 Codex 调档前的快照。

- 按[原任务独立复核](operations/review.md)核对门槛、盲审、对照、失败恢复及逐项回应。高风险任务共两场，独立盲审一次，再用新会话对照一次。

- 每次主控启动读取 [核心规则](core/CORE_RULES.md)，入口、只读原因和故障处理见 [统一启动](operations/startup.md)。
- 新装或客户端升级后查看 [三端自检](operations/startup.md#三端自检)。
- 交接工作、纠正、取消或切换默认主控时读 [交接操作](operations/handover.md)。
- 注册项目、调整档案、迁移目录、检索或更新决策时读 [项目与记忆](operations/memory.md)。
- 派单前声明工具、读写目标和操作，排查权限或能力不足时读 [派单预检与五分钟计划锁定（3A/3B）](operations/preflight.md)。
- 需要向 Claude 顾问咨询时读 [3D Claude 顾问工作流](operations/advisor.md)，在主控独立判断后准备最小资料、登记授权和台账，并逐项处理回复。
- 预估、派单、顾问登记、验收、运行恢复和结单见 [Hub 交接与运营手册](hub-runbook.md)。
- 首次安装见 [启动指引](AGENT_START.md)。排查额度或接口时读 [Codex 额度](CODEX_QUOTA.md) 或 [遥测接口](TELEMETRY_API.md)。
