# 用一张任务单做一个能体验的阶段

你可以直接说「修好重置按钮」，也可以说「先给我看两种方案」「只做一关，我试过再说」或「配色由你决定」。主控负责记录重要取舍。明确的小改照常走[派单预检](preflight.md)，不用填摘要。每张单围绕一个能试的结果，局部调试留给执行者。

## 主控接续与讨论

先按[启动说明](startup.md)核对实际入口、控制权和任务。Gemini 适合规划，Codex 适合开发。保留用户手选、路由、模型和额度规则。Claude 的每次专业咨询须单独获得用户明确许可。以下是 PowerShell 虚构示例，替换项目、实际入口和任务号。先看当前版本，所有写操作带刚读到的版本。冲突时重读并核对变化，切勿盲目重试。

```powershell
$id = 'T-123ABC'
$hub = 'Gemini'
python -m tribody startup --client $hub --scope alpha --task-id $id --json
$w = python -m tribody workflow $id | ConvertFrom-Json
$w
$w = python -m tribody workflow $id --client $hub --expected-version $w.version --request '让学生看懂小车为什么撞墙' --multiple --impact | ConvertFrom-Json
$w.briefs
```

方向未选、存在多条可行路线且取舍影响大时同时传 `--multiple --impact`。已有明确选择就复用。用户主动要求讨论用 `--discuss`，明确要求直接做用 `--direct`，后者只优先于讨论，不扩大授权范围。只看样例用 `--sample`。两者都传给 `workflow`，不要传给 `dispatch`。这些指令由主控据实标注。只输出两份独立文字简报，不自动联系模型、扣费或改配置。征得相应许可后再分别交给两方。以下只示范如何录入，缺席的一方留空。

```powershell
$w = python -m tribody workflow $id --client $hub --expected-version $w.version --proposal A --origin '课堂讨论甲' --original '碰撞前暂停并标注读数' --reason '便于讲解' | ConvertFrom-Json
$w = python -m tribody workflow $id --client $hub --expected-version $w.version --proposal B --origin '课堂讨论乙' --original '同时看两条轨迹' --reason '便于比较阈值' --difference '单次讲解或两次对比' --recommend '先试暂停' | ConvertFrom-Json
$w = python -m tribody workflow $id --client $hub --expected-version $w.version --status confirmed --decision '只做一关，碰撞前暂停' --basis '用户说先按 A 做一关' --source '用户' --sample | ConvertFrom-Json
```

未选为 `unselected`。建议用 `--recommend` 或 `--status suggested`，后者暂停等确认。明确选择用 `confirmed`。明确委托可把决定参数换成 `--status delegated --decision '蓝色标线' --scope '第一关标线配色' --source 'Gemini' --basis '用户说第一关标线颜色你定'`。确认与委托都要保留来源和依据。执行简报只追加已定方向、委托范围或小样停止点。简报和摘要只写可分享内容，禁填隐私、密钥、绝对路径或链接。来源、建议和其他方案不会自动发给执行者。

首次直接做无需填写决定表单。已有运行时，用 `--direct` 或 `--sample` 解除等待须和确认方向一样带上当前 `--run-id $w.run_id`。

`--sample` 一直有效到小样成功交付，交付后自动暂停。改写 `--request` 或变更任务需求会清除旧决定，保留小样限制。记录待答问题、讨论后确认方向、失败重试或说「直接做」都不授权扩做。

## 预演、执行和体验

在原有命令中声明实际工具和权限。以下只演示一个已存在的文件。按实际工作修改，先预演，再逐步执行。准备计划只生成计划号，正式运行才有运行号。需求、参数或版本变化后重新预演并准备计划。普通 complex 的 Codex 默认档为 Astra medium，以预演为准。

```powershell
$job = @('dispatch','--exec','configured','--workspace','projects/alpha','--client',$hub,'--task-id',$id,'--expected-version',"$($w.version)",'--complexity','complex','--role','executor','--write-path','demo.html','--operation','write','--wait','演示碰撞前暂停和继续，检查重置，不做其他关卡')
python -m tribody @job
$plan = python -m tribody @job --prepare-plan | ConvertFrom-Json
if (!$plan.ok -or !$plan.plan_id) { throw '检查预检结果、额度与审批' }
$plan.selection
# 仅在核对模型、费用、权限和批准范围之后执行
python -m tribody @job --run --plan-id $plan.plan_id --expect-provider $plan.selection.provider
```

难度只调度执行。常规风险新单即使 complex、expert 也按需复核。重大架构可在建单或上面三步统一加 `--blind-review` 指定一次针对性盲审。L3 或 `--high-risk` 仍强制盲审再对照。旧运行保持原门槛。按[原任务复核](review.md)与[技术验收](../hub-runbook.md)办理，决策暂停不影响两者。样例交付后自动暂停扩做。主控实际体验后记录，以下是示例值。

```powershell
$w = python -m tribody workflow $id | ConvertFrom-Json
$w = python -m tribody workflow $id --client $hub --expected-version $w.version --run-id $w.run_id --entry 'demo.html' --how '打开后点运行，再点继续' --verified '已验暂停和继续，未验触屏' --pending '停顿时机合适吗' | ConvertFrom-Json
# 仅在用户明确要求再看一个改样时
$w = python -m tribody workflow $id --client $hub --expected-version $w.version --run-id $w.run_id --status confirmed --decision '保留暂停，换绿色标线' --source '用户' --basis '看过这版后要求试绿色' --sample | ConvertFrom-Json
```

已有运行后记录决定或成果须指定对应运行号。启动上下文和本机任务卡可读摘要，局域网隐藏。成果入口仅显示文字，换运行移入历史。实际内容以回执和当前文件核对。技术 PASS 不等于用户接受。小样停在原单等反馈。用户要求继续就按授权重派，再交小样须再等反馈。用户明确同意本阶段完成时，用当前 `--run-id` 和 `--status confirmed` 如实填写 `--decision`、`--basis`、`--source`，不加 `--sample`。成果未变可沿用有效回执，按最新版本结单。普通任务无需额外确认。

## 新创作和纠错

沿用上面三步，先更新版本、目标和权限，再选择一行参数追加到新的 `$job`。重新预演、准备并按确认的计划运行。

```powershell
$job += @('--creative','用户想比较绿色标线')  # 新创作，无次数上限
# 或者人工修正原有要求
$job += @('--issue','pause')
# 或者自动修正同一问题
$job += @('--auto-rework','--issue','pause')
```

首次交付、内部调试、预演、准备失败、未交付的失败尝试、复核均不计。已有交付后默认重派算纠错，启动时在任务锁内确定类别，交付时按运行号记一次。省略标识沿用当前问题，初始为 `default`。不同问题各计各的，切换问题或创作不清零。自动另受验收等级累计上限约束。累计返工数保留，不能手动调低。第三轮仍能复核、验收、结单，未解决时第四次纠错被拦截。先复盘根因和替代路线，禁止靠改名或换单绕过。仅在明确解决且有依据后重置该问题的连续计数。

```powershell
$w = python -m tribody workflow $id | ConvertFrom-Json
python -m tribody workflow $id --client $hub --expected-version $w.version --resolve pause --basis '重复运行三次均只暂停一次'
```
