# 统一启动

从仓库根目录运行。只读本地文件和安装信息，不启动应用、采集器、网络请求、模型或派单，不创建数据目录。只有主控执行本流程。

```powershell
python -m tribody startup --json --client Codex --scope global
python -m tribody startup --json --client Gemini --scope alpha
python -m tribody startup --json --client DeepSeek --task-id T-123ABC
```

按当前应用选择一条。Codex 使用桌面版，Gemini 使用反重力。DeepSeek 在 **DeepSeek Harness 桌面版** 手动打开仓库根目录，新建对话，用户手动选模并发送启动指令。无需 TUI。桌面账户和本机 API 余额分别确认。不要因交接自动选择付费执行。

- `--client` 仅声明入口，`authenticated` 为 false。未声明或不匹配时只读，提示用户切换。对指定任务看 `task.controller` 和 `task.executor_mode`，顶层 `hub_provider` 和 `executor_mode` 是新任务默认值。已确认接管仅授予该任务的流程控制权。启动不修改任何授权。
- 项目使用实际目录名或注册 ID，仓库本身用根目录名。未指定项目和任务时只读全局背景，不列全库任务。指定任务可推导范围，显式范围必须匹配。无项目的旧 default 任务仅在指定编号时单独显示。切换项目或任务时重新启动检查。
- 不加 `--json` 输出一行摘要。JSON 中先核对 `read_only`、`read_only_reasons`、`loaded` 和 `warnings`。命令成功返回仅表示生成了报告。阅读 `rules`（UTF-8 正文统一换行为 LF 后计算 `rules_sha256`），按需打开 `index` 中的文档。哈希用于版本比对，不是数字签名。
- `profile` 是当前项目档案，`memory` 是动态卡片和省略索引，`preferences` 只供本地主控使用。`tasks` 列出范围内未完成工作及最新已确认交接、有效草稿。显式查询已结单任务只读。全部背景均不授予权限。不要把启动 JSON 转发给执行星或贴入公开日志。常见路径、邮件、凭据会被过滤，仍需人工检查。
- 收到 `[TriBody Executor]` 直接执行简报，不走启动流程。环境标记 `TRIBODY_EXECUTOR_CHILD=1` 下启动只给防递归提示，不返回背景。标记由启动方设置，不能隔离可自行读取磁盘的外部客户端。

## 三端自检

主控配置可读时，摘要和 JSON 的 `client_health` 显示执行端发现结果。可发现仅表示找到 CLI，登录、密钥和余额均未验证。缺端或发现异常不改变控制权和派单门禁。修复后重新运行启动命令。

自检会跳过 PATH 中可识别的 UNC 网络目录并提示。配置、用户目录、环境变量或安装登记指向 UNC 路径时，该端停止查找，避免误报其他本地程序可用。此检查只识别显式网络路径，无法保证识别所有映射盘、挂载点或链接。日常派单的查找规则不变。

- Windows Store 的 Codex 固定路径优先选同安装根、同包族、同架构且已注册的更高数字版本。无可用新版时保留有效原路径。固定路径失效且无可信替代时停止使用该端，检查安装或手动核对路径。自定义固定路径不会自动迁移。
- Gemini 先查用户安装的 agy，再查 PATH。DeepSeek 依次查 `TRIBODY_DSH_BIN`、配置路径、PATH 和 Windows Harness 安装登记。升级后若旧入口仍有效，先核对优先级。自检不下载安装包。
- 新装时 `hub_switch` 未配置可核对 `hub_switch.gemini_model`。`codex_review` 模板不符时，核对 Windows 原生 codex.exe 绝对路径、MXC 和 workspace-write 参数。默认简版模板不满足[独立复核](review.md)要求。模板就绪仍须通过实际任务的工作区隔离检查。

## 恢复

核心规则缺失、无法解码或缺少关键条款时停止写入，恢复并核对 [原文](../core/CORE_RULES.md) 后重试。配置损坏时保留现场，核查数据目录和 JSON。范围或任务异常时核查编号、项目 ID 和 `python -m tribody project preview --json`，不猜测同名目录。

偏好缺失可以继续，偏好截断、读取失败或卡片损坏会提示。只在本地核对数据目录的 `user_prefs.md` 和 [记忆说明](memory.md)，必要约束由主控写进简报。禁止自行截断日志。索引异常可直接读 [运营手册](../hub-runbook.md)。需要路由信息时单独运行 `python -m tribody status --json`。交接见 [操作说明](handover.md)。
