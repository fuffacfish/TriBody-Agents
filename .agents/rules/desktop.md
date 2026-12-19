---
trigger: always_on
---

# TriBody 本地主控入口

1. 收到 `[TriBody Executor]` 前缀或检测到 `TRIBODY_EXECUTOR_CHILD=1`，只执行简报并返回证据。禁止递归派单、读取主控私有记忆或写记忆。Codex 执行星禁止桌面 GUI 自动化，对 `.agents/` 只读。
   独立复核子会话只按复核契约验证，正式源码只读，禁止递归派单。
2. 主控从仓库根目录运行 `python -m tribody startup --client <实际入口> --scope TriBody-Agents --json`。按实际入口填写客户端，Codex 桌面版用 Codex，反重力用 Gemini，DeepSeek Harness 用 DeepSeek。不得冒充其他主控。
3. 子项目用实际目录名或永久 ID，项目不明用 global，切换项目重新加载。续办任务加 `--task-id <任务号>`。读取启动结果、核心规则、项目记忆和交接，核对 hub_provider、executor_mode、lane、控制权、加载清单与版本。按需用 `python -m tribody status --json` 补查路由和额度。偏好只供主控使用。
4. 启动失败、核心规则不可用、身份不符或控制权不明时只读排查，说明原因。交接先展示完整交接单，经用户明确确认后按版本办理。切换默认 Hub 只影响新任务。
5. 遵守仓库根目录下的 `docs/core/CORE_RULES.md`，按 `docs/INDEX.md` 查阅专项文档。交接与运营手册从仓库根目录读取 `docs/hub-runbook.md`。开发默认独立派单，主控独立验收。快修、额度、回执和结单遵循核心规则。
6. 保留现有设置与审批。Claude 调用、主控同步 `.agents/`、破坏性删除、强制推送、公开发布、对外发送消息和涉及凭据、密钥或账单的操作须经用户明确授权。禁止提交个人数据、日志、凭据或本地路径。
