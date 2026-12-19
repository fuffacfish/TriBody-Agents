# Hub 交接与运营手册

## 接手 Hub

1. 新克隆仓库后，先运行 `python -m tribody lane install-hook`。
2. Gemini、Codex 和 DeepSeek 主控按[统一启动](operations/startup.md)运行 `python -m tribody startup --json --client <实际入口> --scope <范围>`，读取[核心规则](core/CORE_RULES.md)、偏好、项目和任务。旧任务带 `--task-id <ID>`。项目以 `projects/` 下的实际目录为准。
3. Codex 沙箱对 `.agents/` 只读。修改 `AGENTS.md` 后，由主控经用户授权同步 `.agents/rules/desktop.md` 的主体，保留文件顶部的 YAML frontmatter，再运行 `python scripts/verify_setup.py` 的 `rules_sync` 检查。

## 做一个能体验的阶段

清晰任务照常派单。重大方向按[协作摘要操作](operations/workflow.md)留存各方原话、取舍、已定依据和下一步。小样交付后停在决策点，技术通过不代表用户接受。新目标用 `--creative` 附理由，原目标纠错沿用问题标识，人工和自动共计三轮后复盘。摘要更新也会增加任务版本。仅编辑摘要时保留当前技术回执绑定，换运行须重新验证。

## 手动切换主控

在本机监工台的 Hub 控制条选择入口。Codex 用 Codex 桌面版，Gemini 用反重力，DeepSeek 用 **DeepSeek Harness 桌面版**。切换只影响新任务，既有任务沿用创建时的 `hub_provider`，缺失时沿用 Gemini。指定任务的已确认接管优先，操作见[工作交接](operations/handover.md)。接管后的所有派单、恢复、修改和验收示例均须补上 `--client <实际入口> --expected-version <当前版本>`。切换不会启动应用、迁移对话、改变执行模式或工作通道。入口不符时请回到对应应用。

选择 DeepSeek 后，在 Harness 桌面版手动打开本仓库根目录（包含 `AGENTS.md`、`tribody/`、`projects/` 的 `TriBody-Agents` 文件夹，可在仓库根目录用 PowerShell 的 `Get-Location` 确认完整路径），新建对话并手动选择模型，建议 DeepSeek-V4.1-Flash。无需 TUI。首条消息可直接使用下面这段话。

> 请先读取根目录 AGENTS.md 并遵守其中的主控、派单和权限审批规则。在仓库根目录运行 `python -m tribody startup --json --client DeepSeek --scope TriBody-Agents`，核对只读标记、核心规则、控制方、执行模式、通道和记忆。切换子项目时改用 projects 下实际目录名，项目不明用 global。入口不符先提醒我切换，等待我的任务。

DeepSeek 按量计费。监工台展示本机 API 余额快照，可手动刷新，桌面账户可能不同。两个角色显示同一快照时只计一次。切换本身不发起模型调用。DeepSeek 执行星仍需单独手动选择，Auto 仅在 Codex 和 Gemini 间选择，原有权限和审批不变。

## 共用本地记忆

三个 Hub 在同一数据目录下共用记忆。以下示例从仓库根目录运行，请替换项目目录名、来源和记忆 ID。所有子命令都支持 `--json`。

1. 如需单独复查，运行 `python -m tribody memory context --scope alpha --json`。主控单独读取返回的 `preferences`（来自数据目录的 `user_prefs.md`，最多 1200 个 UTF-8 字节）。`text` 包含项目档案及生效资料，默认加载预算 4096 字节，强制项可超预算。项目不明用 `--scope global`。根仓库用根目录名。省略范围时查询和用户纠正按当前工作目录判断。
2. 需要历史经验时运行 `python -m tribody memory search "关键词" --scope alpha`。按正文匹配，最新优先，星号表示置顶。省略关键词列出最近记录。最多 5 条、1500 字节，超限整条省略并提示。已替代或退役的记录只留在历史中。
3. 验收后由主控查重、选择值得复用的结论。每条正文最多 600 个 UTF-8 字节。默认类型为 `decision`。不自动总结，不保存原始对话、隐私、凭据或临时进度。

   ```powershell
   python -m tribody memory add --source T-123ABC --scope alpha --pin "导出前先检查单位"
   python -m tribody memory add --source EV-456DEF --type lesson --scope alpha "上次失败是因为输入文件为空"
   python -m tribody memory add --source user --scope global --pin "用户明确纠正的跨项目约定"
   python -m tribody memory add --source T-123ABC --pin --supersedes M-旧ID "导出前检查单位和比例"
   python -m tribody memory retire M-旧ID --source T-123ABC
   ```

   任务须处于 review 或 done，回执须能在本地派单记录中找到，写入时保存回执状态。有关联项目的来源默认沿用该项目，禁止改投其他范围。无项目回执必须明确指定范围。失败回执不能置顶。仅在用户明确纠正时用 `user`，无需建单。全局共享需显式指定 `global`。替代时重新指定是否置顶。存储不限制置顶总字节数，加载时按预算省略并返回索引，见[项目与记忆](operations/memory.md)。退役按目标 ID 确定范围。每次替代或退役只追加一个事件。
4. 按原流程预估和派单。任务项目必须与工作目录精确匹配，支持根目录名和 `projects/alpha`（任务也可写 `alpha`）。显式任务号不存在、执行模式冲突或项目错配时拒绝派单。省略任务号时，先按工作目录确定项目再注入记忆，预演不建单。目录不明时至多附全局。通过共用派单流程接收提示词的提供方（含手动 DeepSeek）会收到原简报及全局和匹配项目的有效置顶记录。个人偏好和其他项目的记录留在本地。复杂度按原简报判断，预估计入背景卡片。检查 `memory_sha256` 判断背景是否变化。预演隐藏卡片，执行日志会脱敏执行器回显的卡片。必要要求仍须写进简报。

新增适配应直接使用派单流程组装好的提示词，通过模板 `{prompt}` 或对应的 stdin 路径发送一次，并沿用预演和日志脱敏。Windows 命令行长度保护仅对 argv 传输生效。携带卡片的运行会等待结果，以便在写入日志前脱敏。

唯一事实源为数据目录下的 `memory/lessons.jsonl`。写入使用跨进程锁，等待约 2 秒超时即拒写。遇到损坏或未换行的末条记录，查询报告行号，暂停写入和注入，派单继续。查看 `memory_warning`，保留原文件供人工核查。执行子进程标记只防误写，不能提供系统级隔离。背景不授予任何权限。

## 咨询 Claude

取得用户明确授权后，按以下顺序操作。

可选用本地离线工作流 `python -m tribody advisor ...`：先由主控记录问题、独立判断、依据和不确定项，再显式选取当前项目档案字段和有效记忆 ID 生成可预览的最小资料，记录绑定资料版本与摘要的用户授权，才生成人工咨询请求并登记既有咨询事件和顾问台账；导入筛选后的回复后须逐项采纳、拒绝或待验证并说明理由，重大架构、费用、权限和偏好分歧须经用户裁决。完整命令与限制见[顾问工作流](operations/advisor.md)。该工具不调用 Claude、不自动外发，授权声明不是认证，台账记录不等于真实答复；以下手工步骤继续有效。

1. 创建咨询事件，记下返回的 `EV-xxxxxx`。

   ```powershell
   python -m tribody dispatch --from hub --to advisor --kind consult --status active "<摘要>"
   ```

   星图兼容 `active` 和 `running`。

2. 用该事件编号登记顾问台账。按场景选择 `visual_or_tone`、`major_plan_fork` 或 `rework_arbitration`。

   ```powershell
   python -m tribody gate --event-id EV-xxxxxx --gate "<关口>" --reason "<理由>"
   ```

3. 将必要上下文和问题内联到提示词中。无头纯文本模式下，必须在提示词开头和结尾都写明「严禁调用任何工具、不要读文件或执行命令，仅基于下方内联上下文直接用纯文本回复」。无头模式会自动拒绝工具调用，模型尝试调用 shell 时可能只返回空输出。

   在 Windows PowerShell 5.1 中，用单引号 here-string 保留多行提示词，正文用中文引号 `「」`，避免英文双引号让原生命令拆分参数。也可在本机 CLI 明确支持时通过文件或标准输入传入。使用 `-p` 时，紧跟提示词。

   ```powershell
   $consultPrompt = @'
   严禁调用任何工具、不要读文件或执行命令，仅基于下方内联上下文直接用纯文本回复。

   上下文和问题写在这里。

   严禁调用任何工具、不要读文件或执行命令，仅基于下方内联上下文直接用纯文本回复。
   '@
   agy --model claude-opus-5-5-medium --mode plan --disable-slash-commands -p $consultPrompt
   ```

   `--mode plan` 与 `--disable-slash-commands` 同用时出现警告属于预期提示，可以继续查看纯文本回复。本机 CLI 支持时也可省略 `--mode plan`。

4. 收到回复后，记录结论和回执。

   ```powershell
   python -m tribody dispatch --from advisor --to hub --kind receipt --status done "[EV-xxxxxx] <结论>"
   ```

   如顾问工具返回实测 Token，可用咨询事件编号避免重复记账。

   ```powershell
   python -m tribody tokens add --role advisor --tokens 1234 --key EV-xxxxxx
   ```

   将 `1234` 和 `EV-xxxxxx` 替换为实测值和咨询事件编号。

## 预演与异常中断

默认安装即使没有 `hub_switch`，也可用 `dispatch --exec configured` 预演。新任务缺省执行方为 Codex，升级保留原配置。已有任务按建单时的模式执行。Auto 只选 Codex 或 Gemini，DeepSeek 需手选。切换入口的可用性取决于本机配置。默认 Codex 模板含独立的 `exec` 参数，普通 complex 默认使用 Astra medium，以预演为准。缺少该参数的旧 Codex 模板或自定义非托管命令沿用原命令，没有托管选档和额度预估。不要据此推断已获执行许可。

无 ID 预演不建单。正式派单须先建单，带任务号、版本、实际入口及全部需求执行 `--prepare-plan`，核对选择后将该标志替换为 `--plan-id <计划号> --expect-provider <执行方> --run`。准备计划不生成运行号。需求变化后重新预演并准备计划。`--sample` 和 `--direct` 只传给 `workflow`，后者只优先于讨论，不扩大授权范围。详见[派单预检](operations/preflight.md)和[小样操作](operations/workflow.md)。

仓库和已知子项目使用真实目录，避免同名副本、目录链接和含 `..` 的路径。外部独立工作区首次运行后也固定路径。`default` 任务只接收全局记忆。

若异常退出后仍有 `active_run_id`，先核实执行进程和后台子进程均已停止。只有用户明确确认已停止后，才可读取当前任务的 `version` 和 `active_run_id`，替换下例并填写真实原因。

```powershell
python -m tribody task recover T-123ABC --expected-version 2 --run-id RUN-12345678 --confirm-stopped --reason "进程已退出，用户确认后台执行已停止"
```

此操作不会检测或终止进程，也不会按超时自动解锁。任务号、版本和运行号必须匹配。普通执行恢复会记录原因，清除活动标记，作废回执并转为 `blocked`。旧运行记为 `interrupted`，迟到的完成通知无效。保留历史日志，重新预演并成功执行后才能验收。

## 原任务独立复核

用 `python -m tribody review-show <原任务号>` 查当前执行的门槛和版本。新单常规风险各难度均按需复核。指定 `--blind-review` 或旧版复杂、攻坚须一次独立盲审，对照可选。高风险（L3 或显式升档）须独立盲审一次，再用新会话对照一次。可用 `--high-risk` 升档。按[复核操作和证据格式](operations/review.md)在原任务用 `dispatch --role reviewer` 逐次预演、锁定和运行。复核中断恢复要带实际入口与复核运行号，原任务仍处于 review。重试和验收均使用同一任务号。每份报告都须在证据的 `responses` 中按复核运行号附上 `sha256` 和逐项回应 `items`。

## 验收与结单

以下示例适用于有 `validation` 的任务。按当前运行的 `validation[run_id].plan.required_checks` 原文逐项填写 UTF-8 JSON 文件，放在工作区快照之外。结构示意为 `{"items":{"<检查项原文>":{"status":"PENDING","evidence":""}}}`。尚未验证或缺项保持 PENDING，失败填 FAIL。只有独立实测通过才填 PASS，且 evidence 必须写明实际操作、观察结果及可复查的位置。不得预填通过或用摘要代替证据。按计划另附所需的独立复核材料。无 `validation` 的旧任务不传 `--evidence`。

逐步执行，每次从最新任务记录读取 version。创建会更新版本，校验开始和结束都可能更新版本，失败也要重读。不要按固定增量推算。

主控先独立核对派单的运行编号、实际改动文件、受影响模块的单测，并按需要实测 UI。完成当前通道的检查后，从仓库根目录执行以下三步。替换示例中的任务号和项目目录，验收本仓库时把 `$workspace` 设为 `'.'`。回执放在本地 `data/` 下，以免回执自身改变工作区的快照哈希。

```powershell
$taskId = 'T-123ABC'
$workspace = 'projects/alpha'
$client = Read-Host '实际入口 Codex、Gemini 或 DeepSeek'
$evidence = Read-Host '逐项证据 JSON 路径'
$summary = Read-Host '实际执行的命令与观察结果'
$receipt = "data/receipts/$taskId-$([guid]::NewGuid()).json"

# 校验时在 $workspace 目录执行 --command。请换成该项目实际可运行的白名单测试命令，子项目没有对应测试时省略 --command。
$version = Read-Host '创建前的当前任务版本'
python -m tribody verify create --workspace $workspace --task-id $taskId --client $client --expected-version $version --evidence $evidence --out $receipt --command 'python -m unittest discover -s tests' --summary $summary
if ($LASTEXITCODE -ne 0) { throw '回执生成失败' }

$version = Read-Host '创建后的最新任务版本'
python -m tribody verify check $receipt --client $client --expected-version $version
if ($LASTEXITCODE -ne 0) { throw '回执校验未返回 PASS' }

# 小样在此停下等反馈。用户确认本阶段完成并登记后再结单。
$version = Read-Host '结单前的最新任务版本'
python -m tribody task update $taskId --client $client --expected-version $version --status done --stage done --progress 100
```

第二步必须得到 `PASS`。普通任务无需额外确认。小样若需继续，沿用原单重派，新样例再等反馈。用户明确同意本阶段完成时，用 `workflow` 带当前 `--run-id`、`--status confirmed`、决定、依据和来源登记。成果未变可复用有效回执。第三步同时设置 `--status done`、`--stage done` 和 `--progress 100`，并核对返回的任务状态。调整文件后，按新快照重新生成并校验回执。

## 快照范围与兼容约定

新执行采用 v3。主仓只跳过根目录下独立的 `projects/` 树，其他层级同名目录仍参与哈希。子项目仅扫描自身，不支持声明同级依赖。普通外部工作区也保留自己的 `projects/`。快照按相对路径和文件内容计算 SHA-256，覆盖未提交及未跟踪的非排除文件。

主仓若依赖两个项目，在执行预演、`--prepare-plan`、`--run` 的参数中都加 `--snapshot-dependency projects/alpha --snapshot-dependency projects/beta`。只接受真实存在的直属项目目录。越界、私有运行目录、链接或联接点会被拒绝。声明只用于哈希，不增加读写、复核或执行权限。`verify deliver --dependency` 仍只指定交付副本所需的工作区文件。声明的项目不会因此复制给复核会话或交付副本。

计划绑定快照规则、声明和依赖内容。执行开始时冻结范围，复核和绑定回执自动继承。复核命令不要重复声明，`verify create` 不得改范围。内容变化后旧复核和回执失效，交付副本即使单独通过，工作区为 STALE 也不能结单。若要换声明或规则版本，重新派单。已有 v1、v2 回执和历史沿用原算法。升级前已启动且未记录快照策略的运行继续使用 v2 全工作区算法，沿用原任务号复核和结单。

主控须在执行前人工确认真实外部输入，显式声明依赖并绑定其内容。子项目快照不支持直接跨同级项目引用。例如 `alpha` 读取 `beta` 时，应改从主仓执行，同时声明 `--snapshot-dependency projects/alpha --snapshot-dependency projects/beta`。

静态检查只辅助发现常见字面路径和导入。Python 普通相对路径按所属项目根目录解析，再消去 `.` 和 `..`。例如主仓 `src/app.py` 的 `open('src/../projects/alpha/file.txt')` 指向 `alpha`，而 `alpha/src/app.py` 的 `open('../beta/file.txt')` 指向同级的 `beta`。以 `Path(__file__).parent` 为起点的路径和 JS/TS 的 `./`、`../` 相对导入按源文件目录解析。

实际工作目录不同、运行时拼接、环境变量、生成代码或自定义模块解析可能导致漏报，形似路径的普通字符串也可能误报。文档、测试和示例目录中的引用不触发提示，文件仍按快照规则哈希。没有提示也须核实依赖。

独立快照可用 `python -m tribody verify create --standalone --workspace . --task-id local-check --snapshot-dependency projects/alpha --out data/local-check.json`，再执行 `python -m tribody verify check data/local-check.json`。这种回执不能结单。

v2 和 v3 覆盖各层级的 `.agents/` 规则和 Skill，仍排除下述敏感和缓存路径。每份回执使用新文件名，禁止覆盖。只有成功运行且绑定运行号、运行版本和工作区的任务才能创建正式回执，手动进入 `review` 无效。旧版（v1）仍可验算，不能用作新结单凭据。自动 `--verify-cmd` 最多进入 `review`。主控对处于 `review` 的任务生成回执，校验后保留原文件。用 `task update` 改动任务、重新执行或变更快照内文件后，须重新生成并校验回执。仅用 `workflow` 记录当前小样的反馈时，可沿用仍然有效的回执。普通任务三步可选传 `--expected-version`，已接管或当前执行已发起复核的任务必须同时传 `--client` 和 `--expected-version`。每步都会更新任务版本，必须按当前值填写，不能沿用派单前的版本。

除上述范围和 `.agents` 例外外，快照按 [`tribody/verify.py`](../tribody/verify.py) 的 `EXCLUDED_DIRS`、`EXCLUDED_SUFFIXES` 和点前缀规则筛选文件。任一相对路径组件以 `.` 开头（如 `.github/`），或命中 `data`、`node_modules`、`__pycache__`、`venv` 等排除名称，即跳过该路径。`.log`、`.tmp`、`.env`、`.pyc`、`.pyo` 后缀也会被排除，后缀匹配不区分大小写。涉及这些路径的改动须由主控用 `git diff` 单独核对。未跟踪或被 Git 忽略的文件须另行检查实际内容。

## 多语言项目与 verify 白名单说明

`tribody/verify.py` 的默认命令白名单仅放行 Python 测试和校验命令的前缀，例如 `python -m unittest`、`pytest`、`python scripts/verify`。`node` 和 `npm` 当前不在白名单中。

验收 Node/JS 项目时，主控先在项目目录独立运行该项目实际使用的 `node` 测试和构建命令，并核对结果。回到仓库根目录，沿用上一节的变量，用下面的命令执行前两步，再按上一节第三步结单。为本次验收另取新回执路径，并填写实际的 `$summary` 和 `$evidence`。SHA-256 回执校验工作区快照，JS 测试与构建结果来自前面的独立实测。

```powershell
$version = Read-Host '创建前的当前任务版本'
python -m tribody verify create --workspace $workspace --task-id $taskId --client $client --expected-version $version --evidence $evidence --out $receipt --summary $summary
if ($LASTEXITCODE -ne 0) { throw '回执生成失败' }

$version = Read-Host '创建后的最新任务版本'
python -m tribody verify check $receipt --client $client --expected-version $version
if ($LASTEXITCODE -ne 0) { throw '回执校验未返回 PASS' }
```

生成这类回执时省略 `--command`。此类回执只证明快照覆盖的文件在回执生成后未变，不证明测试通过。白名单拦截属于回执命令限制，禁止据此判定执行失败或计入返工。

## 常见报错与快速处理

| 提示或现象 | 处理 |
| --- | --- |
| `command not in verification allowlist` | 在项目目录独立运行相关测试和构建，记录实测结果。省略 `--command` 重新生成并校验快照回执。 |
| `card full, saved unpinned` | 记录已保存为未置顶。若确需置顶，由主控查看现有卡片并按需替代或退役已失效的记录。 |
| `preferences truncated` | `context` 的偏好字段达到 1200 个 UTF-8 字节上限。需要完整偏好时，由主控直接读取 `data/user_prefs.md`。 |
| 无头咨询返回空输出 | 工具调用可能被自动拒绝。检查提示词首尾的纯文本约束、必要上下文是否已内联，以及 PowerShell 是否拆分了参数。 |
| 任务停留在 `review` | 核对回执校验是否已返回 `PASS`，随后用 `task update` 同时设置 `--status done --stage done --progress 100`。 |

## 验收后端与识别旧服务

- 修改 `tribody/*.py` 后，查询本机服务的 `/api/health`。核对 UTC 启动时间 `started_at`、启动时包内 Python 文件的最新修改时间 `code_mtime`（Unix 秒）和随请求更新的 `stale_code`。
- 若 `stale_code` 为 `true`，或旧服务尚未提供这三个字段，使用临时数据目录和空闲端口启动隔离实例。把示例端口 `18765` 换成确认空闲的端口。核对隔离实例初始返回 `stale_code: false`，再验收改动。

  ```powershell
  $isolatedData = Join-Path ([System.IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
  python -m tribody --data-dir $isolatedData serve --host 127.0.0.1 --port 18765
  ```

- 验收后关闭隔离实例，提醒用户重启本机 8765 服务。重启后可再次查询 `/api/health` 确认新进程已加载。
