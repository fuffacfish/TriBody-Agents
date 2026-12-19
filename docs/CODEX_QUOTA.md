# Codex 真实额度维护说明

## 使用与配置

双击原有「三体工作台」快捷方式，打开[本机监工台](http://127.0.0.1:8765/)。实盘模式下，提供方为 Codex 的 Executor 默认自动采集。卡片分别显示实际返回的 5 小时和每周额度、重置倒计时及北京时间。综合环和低额度保护使用有效窗口中的最低剩余比例。

- 点「立即刷新」安排一次后台查询；查询进行中时会合并请求。刷新网页只读取缓存。
- 点「关闭自动采集」后可继续使用 Executor 的手动校准。点「开启自动采集」恢复官方额度并立即查询。两套数据独立保存。
- 可在服务停止时修改工作区配置 `collectors.codex_quota.enabled`，其布尔默认值为 `true`。省略这项的旧配置会自动启用。演示模式暂停查询。
- 局域网查看者可看到现有服务发布的额度，但开关和立即刷新只接受本机同源请求。它们分别使用 `POST /api/codex-quota`（JSON `{"enabled":true}`）和 `POST /api/codex-quota/refresh`，都要求 `X-TriBody-Local: 1` 请求头。

## 数据来源与刷新

TriBody 使用官方 [Codex App Server](https://developers.openai.com/codex/app-server/) 的 stdio JSON-RPC。完成 `initialize` / `initialized` 后，仅调用 `account/rateLimits/read`。按 `windowDurationMins` 识别周期，优先读取 `rateLimitsByLimitId.codex`，旧版可使用明确属于 Codex 的 `rateLimits`。Antigravity 共享池及其他模型池分别由原有功能管理。

配置了 `codex.exe` 绝对路径时，检测、额度采集、预估和派单优先沿用该文件。Windows 商店更新导致原文件消失时，仅对系统 Program Files 下的 `WindowsApps/OpenAI.Codex_<版本>_<架构>__2p2nqsd0c76g0/app/resources/codex.exe` 查询当前用户已注册的同发布者、同架构包，按版本号从高到低选取可用文件。无需重启或改写配置，命令参数仍按原派单规则处理。

若返回 `binary_not_found`，请检查服务运行账户的商店安装，或将 `executors.codex.command[0]` 指向可信的现有 CLI，再重新预估。失效的绝对路径不会转用 PATH。未指定原生绝对路径时，额度采集仍支持 PATH 和 Windows 下的 `~/.codex/.sandbox-bin/codex.exe`。

Codex 和反重力各自缓存额度，空闲时每 3 分钟查询，执行期间每 1 分钟查询。正式派单前，使用中的额度池若超过 5 分钟未更新，会尝试刷新。失败后的一分钟内合并重复请求。手动刷新和窗口重置可提前查询。页面轮询和预估仅读本地缓存。

超时保留上次成功读数和原始时间。5 分钟内沿用缓存，5 至 15 分钟结合未计入的近期任务预估，15 分钟起标为过期，30 分钟或对应窗口重置后不再使用。没有可靠样本时不虚构消耗。同模型、强度、复杂度和窗口至少有 5 条独立有效样本，才采用消耗中位数。共享账号的变化不归到单次任务。

任务难度决定模型和推理强度。自动模式优先选择可用且额度充足的执行器。低于 30% 优先换池，低于 15% 提醒，剩余或预计剩余低于 5% 或未知时需用户确认。已派发的任务不受后续额度变化影响。

只将归一化后的周期、百分比、时间和状态写入工作区的 `codex-rate-limits.json`；官方返回并识别到套餐时也会保存套餐名。账号登录沿用 CLI。TriBody 额度采集器不读登录令牌、不保存原始响应、不发起模型对话。

## 排查与兼容

| 界面状态 | 检查方法 |
| --- | --- |
| 未找到 Codex CLI | 在启动监工台的同一环境用 `where.exe codex` 检查安装位置，或检查执行器配置中的原生可执行文件路径。 |
| 需要登录 ChatGPT | 在 Codex 自己的界面确认当前账号登录。完成后回到监工台点「立即刷新」。 |
| 网络不可用或同步超时 | 恢复网络后点「立即刷新」。后台也会按退避间隔重试。 |
| 未收到有效额度 | 检查 CLI 版本是否支持 `account/rateLimits/read`。只有一个有效窗口是正常情况。 |
| 额度已过期 | 点击「立即刷新」。工作台停止或机器休眠期间，旧读数会自然失效。 |

`GET /api/state` 的 `codex_quota` 提供采集状态和最近成功同步时间，`quotas.executor.windows` 提供窗口详情。旧的 `remaining_pct`、`resets_at` 和 `window_label` 仍提供综合额度字段。Orbit 在原节点结构上增补 `quota_windows`，Mini Widget 继续使用相同的综合环并提供两个窗口的百分比。会话数量和派单连线仍来自原有会话与任务采集。

## 回滚

如需暂时停用，只关闭卡片内的「自动采集」。若需要回退代码，先等派单任务结束并停止 TriBody 的 Python 服务。进入项目同级 `Backups` 下对应时间的升级前快照，运行 `python restore_upgrade.py` 预览，再运行 `python restore_upgrade.py --apply`。脚本只还原本次升级涉及的程序文件，归档当前版本，保留运行期间累积的配置、任务和日志。最后用原桌面快捷方式启动。

快照包含升级前的项目与运行数据。需要找回某份旧记录时，从快照取出对应文件，在单独目录核对后再合并。
