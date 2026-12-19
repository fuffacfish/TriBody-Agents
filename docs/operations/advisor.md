# 3D Claude 顾问工作流

本工作流只在本地离线记录资料和判定，**不会调用 Claude、启动模型、外发消息或提权**。旧的手工咨询步骤仍保留在 [Hub 交接与运营手册](../hub-runbook.md)。所有命令都输出 JSON，可加 `--json`；示例假设从仓库根目录运行，请换成本项目的任务号、客户端、版本、项目字段和记忆 ID。`--client` 必须与任务当前主控一致，`--expected-version` 必须是任务当前版本；任务版本、控制权或项目绑定变化后原咨询会过期，需要重新发起。执行子会话（`TRIBODY_EXECUTOR_CHILD=1`）禁止运行本流程。

## 1. 主控先独立判断

先读核心规则、任务、项目档案和必要记忆，由主控自行形成判断与依据，再记录问题、判断、依据和不确定项。`--mode independent` 让顾问独立评估，发送资料会隐藏主控判断、依据和不确定项；`--mode plan_review` 用 `--plan` 审查已有方案，仍隐藏主控判断。两种模式都不影响任务验收状态，也不修改任务版本或回执。

```powershell
python -m tribody advisor begin --task-id T-ABC123 --client Gemini --expected-version 2 `
  --question "是否把缓存拆成独立模块？" `
  --judgment "主控判断：保持单模块，先补测试" `
  --basis "已核对当前任务边界和本地测试" `
  --uncertainty "并发写入可能改变结论" `
  --mode independent
```

`begin` 绑定真实任务、当前版本、项目和控制主控；无项目任务、错误主控、过期版本和同一任务重复活动问题会被拒绝。

## 2. 生成可预览的最小资料

`material` 只包含显式传入的当前项目档案字段（`--profile-field`，可选 name、goal、architecture、constraints、current）和有效记忆 ID（`--memory-id`）。每条记忆附带当前采纳/否决/待定状态和已记录的理由；历史记录没有理由时保持为空并如实标明原因缺失，不补造理由；不会自动附带个人偏好、执行日志、原始聊天或私有路径。跨项目记忆、已退役或未知记忆、凭据敏感内容、私有路径会被拒绝。资料可反复预览；新资料版本会使旧授权失效。每次 `authorize` 和 `request`（包括重复请求返回）都会按原选取范围重建最新白名单资料并重算摘要，重新过滤主控问题/方案中的敏感内容，再核对存储的实际展示内容、选定档案字段、选定记忆、有效资料版本与最新材料历史以及授权绑定；版本缺失、布尔、浮点、非正数或异常大，或版本与记录/最新材料历史不一致时会被拒绝。只有所选内容变化才会使授权或请求失效。

```powershell
python -m tribody advisor material --id ADV-ABCDEF12 --client Gemini --expected-version 2 `
  --profile-field goal --profile-field constraints `
  --memory-id M-11111111111111111111111111111111
```

核对返回的 `material`、`material_version`、`material_digest` 和 `preview_only: true`。此时还没有外发，也没有登记咨询请求。

## 3. 明确用户授权并绑定资料

只有用户明确授权向顾问咨询后，才由主控执行 `authorize`。命令必须带 `--user-authorized`，并强制提供刚刚预览的正整数 `--material-version` 和 `--material-digest` 绑定展示版本；版本缺失、类型错误、非正数或与最新材料历史不一致，资料变化、存储的实际展示内容与原选取不一致或摘要不符都会被拒绝，且不会写入授权或台账。此时仍处于未登记状态，可重新执行 `material` 选取最新资料并重新 `authorize`。`authenticated` 恒为 false：CLI 声明只是主控记录，不是身份认证或防伪证明。

```powershell
python -m tribody advisor authorize --id ADV-ABCDEF12 --client Gemini --expected-version 2 `
  --material-version 1 --material-digest <预览返回的64位摘要> `
  --user-authorized --note "用户已明确同意就本问题咨询 Claude"
```

## 4. 生成人工咨询请求并登记既有台账

授权后才可生成供人工复制的请求。请求首尾带纯文本约束，正文只含已核验的预览资料；同时复用现有派单咨询事件和 `advisor-gates.jsonl` 顾问台账登记一次。首次和重复请求都会在追加任何台账前完成资料、版本和授权核验；资料或授权失效时不写台账、不返回请求；重复请求会先做同样的重建核验，通过后返回同一台账记录，不重复追加。无效关口、无授权或授权过期会被拒绝。写入前会在任务锁内再次核对控制权与任务版本，避免任务交接竞态。若追加台账后的最终复验失败，可能已经留下已追加的台账记录，但本次命令仍按失败处理，不能视为已经成功登记，须人工核对。工具只准备请求，**不会发送、不会调用 Claude，也不会把台账记录当成真实答复**。主控须按用户授权自行选择是否以及如何人工咨询。

```powershell
python -m tribody advisor request --id ADV-ABCDEF12 --client Gemini --expected-version 2 `
  --gate major_plan_fork --reason "方案分叉需要顾问意见"
```

返回的 `request.prompt` 可用于人工咨询；`event_id` 对应现有派单记录，`gate_ledger` 对应顾问台账。未执行 `request` 或台账缺少对应记录时，后续导入和结项都会被拒绝。

## 5. 导入筛选后的原意见和证据并逐项判定

人工拿到顾问回复后，由主控先筛选，只把需要评估的原意见/建议和证据写入 UTF-8 JSON 文件，再导入。文件不保存路径，只记录内容摘要；凭据、私有路径等敏感内容会被拒绝。

```json
{
  "items": [
    {"id": "C1", "opinion": "保留单模块并补并发测试", "evidence": "现有测试覆盖不足"},
    {"id": "C2", "suggestion": "拆成独立缓存服务", "evidence": "便于横向扩展"},
    {"id": "C3", "opinion": "后续压测确认延迟表现"}
  ]
}
```

```powershell
python -m tribody advisor import --id ADV-ABCDEF12 --client Gemini --expected-version 2 --file reply.json
python -m tribody advisor decide --id ADV-ABCDEF12 --client Gemini --expected-version 2 `
  --item C1 --decision adopt --reason "与当前范围一致"
python -m tribody advisor decide --id ADV-ABCDEF12 --client Gemini --expected-version 2 `
  --item C2 --decision reject --reason "超出本阶段" `
  --disagreement "是否引入独立缓存服务" --category cost
```

`--decision` 只能是 `adopt`、`reject` 或 `verify`（待验证），且必须写明理由。可修订判定，历史事件会保留旧值；若改动决定、理由、分歧或类别，之前记录的用户裁决会被清除，必须按新内容重新请用户裁决，不能沿用旧裁决。分歧可用 `--disagreement` 和 `--category` 记录；`architecture`、`cost`、`permission`、`preference` 属于重大分歧，必须由用户裁决后才能结项，其他分歧仍会保存但不阻塞结项。不得漏项自动通过：未逐项判定、理由为空或有重大分歧未裁决时结项失败；重复导入同一回复或重复项 ID 会被拒绝。

用户作出裁决后，由主控记录并保留声明非认证标记：

```powershell
python -m tribody advisor rule --id ADV-ABCDEF12 --client Gemini --expected-version 2 `
  --item C2 --ruling "用户决定本阶段不引入独立缓存服务" --user-confirmed
python -m tribody advisor decide --id ADV-ABCDEF12 --client Gemini --expected-version 2 `
  --item C3 --decision verify --reason "等待后续压测数据"
python -m tribody advisor finalize --id ADV-ABCDEF12 --client Gemini --expected-version 2
```

`finalize` 返回每项采纳/拒绝/待验证统计、全部分歧及用户裁决；它只结束顾问流程记录，不修改任务状态、阶段、版本或回执，也不影响任务验收。查看记录用 `python -m tribody advisor show --id ADV-ABCDEF12`，按任务列出用 `python -m tribody advisor list --task-id T-ABC123`。

## 存储、隔离与局限

- 咨询状态保存在数据目录 `advisor.json`，该文件使用跨进程锁和临时文件替换写入，单文件更新不会出现半截 JSON；历史事件追加保留。`advisor.json` 的写入会在任务锁内再次核对控制权和版本。拒绝、过期、重复和子会话操作不会改动任务文件。`request` 跨 `advisor.json`、`dispatches.jsonl` 和 `advisor-gates.jsonl` 三个文件，不是跨文件事务：首次校验失败会先于任何台账写入而终止；但追加台账后的最终复验仍可能失败，进程崩溃或磁盘 I/O 失败也可能留下已追加的台账记录或缺失对应请求记录，此时即使存在已追加的台账记录也不能视为登记成功，须人工核对。
- 顾问请求复用现有 `dispatches.jsonl` 的 consult 事件和 `advisor-gates.jsonl` 台账；台账只是本地追加记录，只证明存在登记记录，不证明模型答复、完整性或不可伪造。未登记或缺少对应台账记录的咨询不能导入或结项，但本地有文件写权限的人仍可伪造这些记录。
- 资料选择是白名单机制，但敏感扫描只能识别常见模式和私有路径，不能发现所有泄露或提示注入；主控仍须逐项筛选回复和资料，清除不应外发的信息。
- CLI 授权、用户裁决和主控身份声明都不是系统级认证；本流程信任本机主控和本地文件权限。不要用本工具自动调用任何模型或绕过用户审批。
