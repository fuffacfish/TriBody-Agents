# 在原任务上独立复核

主控先核对控制权和版本。原任务须处于 `review`，执行结果为 `done_unverified`，无活动运行，且当前执行号在 `validation` 中有验收计划。升级前已按此结构启动的执行可以直接续办。复核、失败和重试都写入 `validation[原执行号].review_attempts`。原执行号、运行版本、执行结果、开发耗时及验收历史保留。主控只对原任务验收和结单一次。

| 已冻结的执行条件 | 盲审次数 | 对照 |
| --- | --- | --- |
| 新单常规风险，所有难度 | 按需 | 可选，须先盲审 |
| 指定 `--blind-review`，或旧版 complex、expert | 1 | 可选 |
| 旧版 simple、normal | 按需 | 可选，须先盲审 |
| L3、发布或安全等触发 L3 的任务、显式高风险 | 1 | 必须另开新会话对照一次 |

新单计划的 `review_version` 为 2。运行时冻结计划，无版本字段的原单继续按旧门槛验收。重大架构可在建单时指定 `--blind-review`，或仅在某次执行的预演、准备、运行均加该参数。主控在盲审简报中写清具体风险。参数只设门槛，复核仍要按下文另行启动。讨论和创作迭代见[协作摘要](workflow.md)。

高风险优先。建单可指定 `--acceptance-level L3`。也可在执行或首次盲审的预演、准备和运行中都加 `--high-risk`，只提高复核要求，实际启动后保持升档，返工沿用。涉及正式发布或安全的任务仍须满足 L3 验收底线。查看预演的 `review_policy` 和 `review-show` 的 `required_blind`、`required_compare`。复核选用的模型档位不改变执行复杂度。重大架构调整建议跨模型交叉验证，需主控另行确认授权，系统不会自动调用其他模型或顾问。

## 逐轮派出隔离会话

以下 PowerShell 示例在仓库根运行。替换原任务号、实际入口、工作区、需求和成果。每轮重新读取版本、预演、检查模型、额度和审批、锁定计划。低额或未知额度按[预检规则](preflight.md)办理。失败即停，不能自动重跑。

```powershell
$id = "T-123456"
$client = "Codex"
$base = @("dispatch","--exec","codex","--role","reviewer","--client",$client,"--workspace","projects/alpha","--task-id",$id,"--review-file","calc.py","--wait","判断整数是否严格大于零。验收覆盖负数、零、正数。")
$v = (python -m tribody review-show $id | ConvertFrom-Json).version
$round = $base + @("--review-phase","blind","--expected-version",$v)
python -m tribody @round
$p = python -m tribody @round --prepare-plan | ConvertFrom-Json
$p
# 逐项核对 ok、selection.allowed、provider、审批和版本后再运行
python -m tribody @round --run --plan-id $p.plan_id --expect-provider Codex
python -m tribody review-show $id
```

高风险任务共两场。第一场独立盲审，不提供执行解释、自测证据或其他复核意见。第二场在新会话中对照，使用相同的需求和文件，系统自动附上本批唯一的盲审报告并绑定其运行号和摘要。同批盲审成功后不能重复盲审，对照失败可重试对照。主控只补充筛选过的证据。

```powershell
$v = (python -m tribody review-show $id | ConvertFrom-Json).version
$round = $base + @("--review-phase","compare","--expected-version",$v,"--review-evidence","执行者称已覆盖整数边界。自测仅含 -1 和 1。")
python -m tribody @round
$p = python -m tribody @round --prepare-plan | ConvertFrom-Json
$p
# 再次核对后运行
python -m tribody @round --run --plan-id $p.plan_id --expect-provider Codex
python -m tribody review-show $id
```

原执行方可以是其他提供方。复核固定使用 Codex MXC，`--exec configured` 在此角色也只选 Codex。可用 `--prompt-file` 替代位置参数。用重复的 `--review-file` 指定相对路径，最多 40 个 UTF-8 文件，每个不超过 200000 字节。拒绝链接、私有路径和敏感模式。不要加 `--read-path`、`--write-path` 或 `--verify-cmd`。材料必须覆盖回执中的成果与依赖。无法安全提供材料时停止并说明缺口。主控须人工清除密钥、个人信息、日志和暗示结论的内容，扫描无法识别所有泄露或提示注入。

## 回应与统一验收

从 `review-show` 的 `reports` 读取 `blind` 和已完成的 `compare`。按每份报告的 `run_id` 建一项，原样复制该条的 `sha256`，在 `items` 中按 `issues` 逐条写明主控采纳、修正或否决的理由和证据。报告按行首 R1:、R2: 编号，无编号时整篇按 R1 回应。即使两次输出相同，仍须按不同运行号分别回应。以下仅示意合入原验收证据 JSON 的字段，另须保留验收计划的完整 `items`。

```json
{
  "responses": {
    "RUN-A1B2C3D4": {
      "sha256": "<从该报告复制摘要>",
      "items": {
        "R1": "<判断、理由和实测证据>",
        "R2": "<对第二项的处理和依据>"
      }
    }
  }
}
```

选择执行可选复核后也要完成该轮并回应。原任务回执自动记录 `review_reports`，按[运营手册](../hub-runbook.md)在原任务执行 `verify create`、`verify check`，当前有效 PASS 后才可 `task update` 结单。每步传实际 `--client` 与最新 `--expected-version`。缺轮、未回应、错运行、报告损坏、材料或快照失效均不能签字。开始复核会作废先前的有效回执。执行返工、工作区快照、需求或材料清单变化后从盲审重新开始，只用当前批次的运行号回应。监工台在原任务验收回执内显示轮次、失败与过期状态，正文只在本机 CLI 查阅。

## 失败、恢复与历史

新内嵌复核只在绑定中保存任务标题和备注的合并摘要，复核简报仍需写全需求。修改标题或备注会使旧批次过期，单独更新进度不影响复核绑定。缺少该摘要的旧内嵌批次需重新盲审，旧分单仍按原规则验证。

同一份新报告中重复使用编号（如 `R1:` 和 `R1：`）会在采集时按格式失败（`report_unsafe`）。核对原因后在原单按原阶段重试。不同报告可以各自从 R1 开始，无编号报告仍按一项 R1 回应。

`review-show 原任务号` 列出当前执行内所有尝试和最新批次报告。检查 `failure`、`advice`、`version` 和 `applicability`。失败只记录固定原因、阶段、复核运行号和适用的退出码，日志仅写 Independent review。排查后用最新版本重新预演和锁定失败阶段，材料未变时对照可沿用同批盲审。旧计划不能重放。报告损坏时核对原始备份和摘要，禁止手工补签。

已登记的报告损坏时，同一简报重试仍会触发完整性校验，`review-show` 也可能无法返回版本。保留损坏文件和历史记录，从原任务详情核对最新版本。在原简报末尾写明重审原因，例如“重审原因：上一批盲审报告摘要校验失败，需重新独立核验。”保留完整需求和文件清单，用修改后的简报在原任务从 `blind` 开始新批次。高风险任务再用同一份新简报做一次 `compare`，仅回应新批次报告。无需新建任务或重跑开发。

活动期间禁止改动、交接、另派或结单。收到 `recovery_required` 时先恢复账本读写，核实是否已提交完成。只有确认对应进程及子进程均已停止且活动号仍一致时，当前主控才可按实际值恢复。

```powershell
python -m tribody task recover $id --client $client --expected-version $version --run-id $reviewRun --confirm-stopped --reason "已核实进程停止"
```

恢复只将该次复核标为 interrupted，保留原单 review 状态和先前盲审。不会按时间解锁、自动重跑或清理旧报告。用 `review-show 原任务号 --run-id 原执行号` 查历史执行，另加 `--attempt-id 复核运行号` 查看早期报告。升级前的独立复核单仍可用 `review-show 旧单号` 查阅。旧回执保留 `review_task` 与按报告摘要回应的验证兼容，无需迁移。新复核及重试始终使用原任务号。

## 隔离边界

仅接受本机可信绝对路径 codex.exe、Windows MXC 和 workspace-write 模板。拒绝额外授权、脚本和服务切换。重建参数，禁审批、网络与额外写根，忽略用户配置，使用临时会话和 stdin。客户端必须支持 --ignore-user-config、--ephemeral、--skip-git-repo-check 和 --output-last-message。参数不兼容时停止，禁止降级启动。精简环境可能使部分测试工具不可用。

子进程工作目录只放白名单副本，允许写测试文件。主控在启动前和返回后核对正式文件。沙箱负责约束工具写入，客户端仍需访问登录状态、系统资源和报告输出。workspace-write 不保证阻止读取其他目录。未自动注入任务账本、记忆、偏好或执行日志。此流程信任本机客户端和操作系统，无法防止恶意客户端、并发替换文件或证明模型没有其他上下文。需要严格读隔离时停止并另行安排受控环境。

完成时在任务写锁内重新核对绑定、任务版本和源文件哈希，再登记报告及最终状态。任务锁无法锁住外部编辑器或文件系统，校验后的源文件仍可能被并发修改。Windows 环境仅保留显式列出的系统、用户目录、处理器和命令解释器变量（含 SystemDrive、ComSpec），临时目录及 PATH 仍受限；其他工具可能依赖未提供的环境变量，失败时停止。
