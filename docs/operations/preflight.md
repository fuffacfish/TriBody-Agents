# 派单预检与计划锁定（3A/3B）

主控先按[统一启动](startup.md)核对入口、控制权和任务版本。以下 PowerShell 示例假设当前任务由 Gemini 控制，项目为 alpha。替换编号、版本、入口和文件名。预演只读本地信息，不启动执行器、不刷新在线额度、不试写工作区。

```powershell
$job = @("dispatch", "--exec", "configured", "--workspace", "projects/alpha",
         "--task-id", "T-123ABC", "--client", "Gemini", "--expected-version", "3",
         "--complexity", "normal", "--prompt-file", "brief.md", "--role", "executor",
         "--require-tool", "python", "--read-path", "src/main.py",
         "--write-path", "tests/test_main.py", "--operation", "test", "--wait", "--timeout", "600")
python -m tribody @job
```

先看 `preflight.executable`，再核对 `selection.allowed`、执行方、预估消耗和 `unknown`。旧接口的 `ok` 可能只表示成功生成预估。确认各项条件及必要审批后，假如预估选中 Codex，沿用相同参数执行。

```powershell
$plan = python -m tribody @job --prepare-plan | ConvertFrom-Json
if (!$plan.ok -or !$plan.plan_id -or $plan.selection.provider -ne "Codex") { throw "停止，核对计划" }
$plan.selection
# 核对执行方、模型、推理档位和费用后再单独运行下一行
python -m tribody @job --expect-provider Codex --run --plan-id $plan.plan_id
```

准备成功才在私有数据目录 plans 下写入随机数、到期时间和摘要。plan_id 仅供本机受控接口使用，五分钟有效，expires_at 为 Unix 秒。请勿转发。计划绑定任务版本、控制方、项目目录身份、简报与实际记忆、规则、配置、执行参数、权限、需求和验收命令。验收目标写入简报并声明相关路径。准备与运行均须带任务号、版本、实际入口和同样的参数，包括等待、超时和低额度确认。运行时另传计划号及期望执行方。普通预演不发号。

任务锁内校验计划期限和版本，成功占用即消耗该版本的所有计划，即使启动失败也要重新取版本。invalid_plan、plan_expired、plan_mismatch 或版本冲突时停止，核查变化后重新准备。余额变化按实时门槛判断。过期摘要留在本机。此机制依赖本机私有目录和任务记录可信，不能限制直接调用底层进程。Python 无任务号的旧式建单执行仅供内部兼容，正式 CLI 不开放；已有任务的 Python 执行同样要求计划。

正式运行按当时环境重新检查，沿用原有额度刷新策略。拒绝时不启动执行器、不登记运行或排队、不计执行消耗。预演不锁定参数，主控须保留全部需求。环境仍可能在检查后变化。

主仓任务若依赖独立项目，按[快照范围与兼容约定](../hub-runbook.md#快照范围与兼容约定)将 `--snapshot-dependency projects/alpha` 加入执行预演、准备和运行共用的参数。每项依赖单独声明，不改变 `--read-path`、`--write-path` 或操作权限。子项目只覆盖自身。

## 需求与权限

- 前四类需求参数均可重复。工具填 PATH 中的命令名，只检查能否定位。读写目标相对工作区，读目标须存在，新输出检查最近已存在的父目录。权限检查只反映系统可见信息，不验证工具版本、客户端登录、沙箱内可用性或实际写入结果。
- `--operation` 支持 `test`、`execute`、`read`、`write`。读写也可直接通过路径声明，单独声明读写操作必须同时给出对应路径。未知操作拒绝。外发、发布、删除、强推、凭据、密钥、账单等操作须另由主控按核心规则办理，本入口不签发授权。桌面自动化不开放，Codex 禁止 GUI。
- 主控须符合任务控制权和交接版本。Python 调用可用 `requirements=Requirements(...)` 声明需求，`hub_permissions` 只可缩小本地操作集合。当前执行器可写，主控缺少读、写或执行权限时拒绝派单。复核角色 `--role reviewer` 仅允许走[隔离复核](review.md)。仅请求读取也不能保证执行器只读。
- 越界、链接、运行数据、跨项目及保护路径写入均拒绝，包括写入 `.agents/`、`AGENTS.md` 和 `docs/core/`。简报、任务文本和参数不能增加权限。预检只处理结构化需求，不解析任意自然语言，不认证客户端，不替代沙箱或强制约束外部程序。旧任务可沿用原调用，无需补协议。

## 失败处理

查看 `preflight.reasons`、`missing` 和 `suggestions`。有 `requirement_index` 时按对应类别从 1 开始核对。报告不回显目标、工具路径或凭据。带需求的预演省略工作区和命令行，旧接口仍可返回本地路径和简报，勿转发原始输出。

- 缺少工具或执行器时检查安装、PATH 和启动宿主。目录不匹配时检查项目绑定及迁移状态，禁止用同名副本绕过。
- 控制权、角色、核心规则或权限不符时停止，恢复合法入口和任务范围后重新预演。执行方变化也须重新预演。
- 凭据异常由主控在原客户端核对。额度不足或未知按[核心规则](../core/CORE_RULES.md)处理。`--confirm-low-quota` 仅用于已获用户同意的额度确认。未知项不能当作验证通过。
