# 工作交接与默认主控

**指定任务临时接管**只变更该任务的有效控制方。创建时的 Hub、执行模式、工作通道和其他任务不变。有效期到结单或下次明确交接。要交回也要重新确认。**永久切换默认 Hub**只影响之后创建的任务。两个操作独立，不会自动执行另一个，也不启动应用或迁移对话。

当前由 CLI 和聊天完成确认。只有当前有效主控可以提交交接变更，目标主控在确认后接手。客户端声明、进程标记与摘要用于避免误操作，不能认证身份、证明用户已同意或强制外部客户端配合。须向用户展示完整工作单、范围、版本、目标和摘要，收到对应的明确确认才可执行 confirm。审批、额度、Claude 授权和验收要求继续生效。不要把完整交接资料放进监工台、收件箱或执行提示词。

## 指定任务

例如从 Gemini 交给 Codex。把示例编号换成实际编号。准备本地 UTF-8 JSON 文件 `sheet.json`，放在不提交的私有目录。八项均须是 1 至 4096 UTF-8 字节的非空文本。没有证据时明确写未验证。不要写绝对路径、凭据、原始对话或私人资料。

```json
{
  "goal": "完成离线演示",
  "boundaries": "限输入模块，不接入真实服务",
  "decisions": "采用标准库，便于离线运行",
  "progress": "已完成输入检查",
  "pending": "空输入处理尚未确定",
  "evidence": "尚未验证",
  "risks": "旧样例可能缺字段",
  "next": "先确认空值规则，再跑回归"
}
```

```powershell
$id = "T-123ABC"
python -m tribody startup --client Gemini --task-id $id --json
$current = python -m tribody handover preview --task-id $id | ConvertFrom-Json
python -m tribody handover prepare --task-id $id --client Gemini --to Codex --expected-version $current.version --file sheet.json
$shown = python -m tribody handover preview --task-id $id | ConvertFrom-Json
$shown | ConvertTo-Json -Depth 12
```

`pending` 是待确认版本，`active` 是最近已确认的工作单。纠正时修改文件，用展示的最新版本重新 prepare，再完整展示。不要自动重读替换用户已确认的版本。以下只在用户确认该版本时执行。

```powershell
python -m tribody handover confirm --task-id $id --client Gemini --to Codex --expected-version $shown.version --digest $shown.digest
```

若用户取消，改用相同参数的 `handover cancel`。用 `python -m tribody handover history --task-id $id` 核对历次准备、纠正、确认和取消。准备与取消保留当前控制方。确认后旧验收绑定作废，新主控复核证据并重建回执。工作单历史随任务保存在本机任务账本，不随任务 API 返回。

## 新主控继续执行

按 [启动说明](startup.md) 手动进入目标应用。指定任务重新启动检查。转交后的任务通过 CLI 操作，派单、状态修改、故障恢复和三步验收都要同时提供当前主控及任务版本。API 和收件箱不接收主控声明，不能改这类任务。未交接任务兼容原流程。以下示例假设已获得操作授权，已按核心规则确认任务、工作区、简报与额度。预估后检查允许标记、执行方和预估用量，按原规则取得必要授权，再单独执行正式命令。

```powershell
$s = python -m tribody startup --client Codex --task-id $id --json | ConvertFrom-Json
if ($s.read_only) { throw $s.summary }
$common = @("dispatch","--task-id",$id,"--client","Codex","--expected-version",$s.task.version,"--exec","configured","--complexity","normal","--workspace","projects/alpha","--prompt-file","brief.md","--wait","--timeout",600)
$plan = python -m tribody @common --prepare-plan | ConvertFrom-Json
$plan.selection
```

```powershell
if (!$plan.ok -or !$plan.selection.allowed) { throw "预估未通过" }
python -m tribody @common --run --plan-id $plan.plan_id --expect-provider $plan.selection.provider
```

核对运行编号、文件和独立验收结果。用 `handover preview` 逐步核对版本，示例假定下一步版本依次为 5、6、8。检查 PASS 时有两次写入。替换为实际值，发现并发修改先重新审阅。回执选用未占用的路径。

```powershell
python -m tribody handover preview --task-id $id
python -m tribody verify create --task-id $id --workspace projects/alpha --out data/receipt-alpha.json --client Codex --expected-version 5 --command "python -m unittest discover -s tests"
python -m tribody handover preview --task-id $id
python -m tribody verify check data/receipt-alpha.json --client Codex --expected-version 6
# 仅在 PASS 且人工验收通过后结单
python -m tribody handover preview --task-id $id
python -m tribody task update $id --status done --stage done --progress 100 --client Codex --expected-version 8
```

## 永久切换

需要已配置监工台的 Hub 切换选项。以下从默认 Gemini 切到 DeepSeek，使用配置自己的版本，无需任务工作单。先展示变更。

```powershell
$d = python -m tribody handover preview --default | ConvertFrom-Json
python -m tribody handover prepare --default --client Gemini --to DeepSeek --expected-version $d.version
$shown = python -m tribody handover preview --default | ConvertFrom-Json
$shown | ConvertTo-Json -Depth 10
```

用户明确同意永久切换后才执行下一条。取消时将 confirm 换成 cancel。用 `handover history --default` 查 CLI 历史，记录与设置一起原子保存。监工台原有切换功能仍保留。

```powershell
python -m tribody handover confirm --default --client Gemini --to DeepSeek --expected-version $shown.version --digest $shown.digest
```

在 DeepSeek Harness 桌面版手动打开仓库、新建对话、选模，执行 `python -m tribody startup --client DeepSeek --scope global --json`。执行星仍单独选择。

## 异常恢复

- 版本过期、重复提交、目标或摘要不同会拒写。其他任务写入会使该任务草稿失效，配置写入会使默认切换草稿失效。先 preview 和 history 核对实际结果，必要时重新 prepare 并重新确认。
- 运行中不得接管。等运行结束，异常退出时先查明进程确实停止，再由当前主控按 [运营手册](../hub-runbook.md) 执行 `task recover`。禁止通过修改 JSON 抢占。
- 读写失败时保留原账本，先核查权限、配置及核心规则。丢失客户端访问能力时请用户恢复原入口，切换默认主控不能接管旧任务。
