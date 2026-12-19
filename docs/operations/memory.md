# 本地项目身份与记忆

所有命令使用当前 TriBody 数据目录。也可以在子命令前指定 `--data-dir`。
项目注册完全可选，注册表保存在数据目录的 `memory/projects.json`。不向项目目录写标识文件。
执行会话只能读取，个人偏好只加载到主控的独立字段。

## 先预览，再注册

```powershell
python -m tribody project preview --json
python -m tribody project list --json
python -m tribody project register alpha --name "教具" --goal "完成离线演示" --constraints "只用标准库"
python -m tribody project show alpha
python -m tribody project update alpha --architecture "单进程 CLI" --current "正在做输入验证"
```

将示例 `alpha` 替换为 `projects/` 下的实际一级目录名，根仓库用自身目录名。
预览只读取真实目录、无 ID 或无法解析的任务、失联的有效记忆和冲突。它不新建数据目录，不改任务或日志。
`possible_move` 表示检测到同一目录的新位置。预览不做任何合并。首次注册前没有目录身份可供比对，
请先核对同名历史是否属于该项目。首次注册明确认领这个目录名下无 ID 的旧记录。
未注册时仍按旧名称使用。跨目录链接、根仓库同名子目录和嵌套路径不能用作注册范围。

注册结果的 `project.project_id` 是本机永久 ID。显示名、目标、架构、强制约束和当前资料各限
4096 UTF-8 字节。更新只替换指定字段，`project show` 的 `history` 留存旧版本。
同一项目用当前目录名或 ID 建单。新任务自动保存 ID，旧任务按原始名称在读取时关联。

```powershell
$projectId = (python -m tribody project show alpha --json | ConvertFrom-Json).project.project_id
python -m tribody task create "校验输入" --project $projectId
# 在外部将原目录改名为 beta 后再执行以下命令
python -m tribody project preview
python -m tribody project move $projectId beta --confirm
python -m tribody project show beta
```

`move` 只更新登记。要求旧目录已不存在，新目录具有相同的文件系统设备号、目录编号和可用的创建时间。
复制品、跨卷移动、目标旧记录冲突、还存在的旧路径和根仓库迁移均拒绝。建议在改名前完成在途任务和回执校验。
旧运行的回执仍绑定实际运行路径，改名后需在新位置重新运行才能生成新的有效回执。
旧目录名不作为命令别名。旧路径被其他项目重新使用时，须显式注册新 ID，旧记录仍归原项目。
注册表与记忆日志应一起保留。不要将单独复制的注册表当作跨机器迁移工具。

## 决策与检索

```powershell
python -m tribody memory context --scope $projectId --json
python -m tribody memory search "输入" --scope beta --json
python -m tribody memory add --scope beta --source user --state adopted --priority required --reason "用户已确认" "输入必须离线校验"
python -m tribody memory add --scope beta --source user --state deferred --reason "尚无需求" "批量导入"
python -m tribody memory search "deferred" --scope beta --budget 8192 --json
```

`--source user` 只用于用户已明确确认的内容。也可以用处于 review 或 done 的任务号、
唯一的回执事件号作为来源。失败回执不能置顶或用作强制约束。跨项目内容须明确选择 `--scope global`。
不要记录凭据、敏感信息或原始对话。卡片会进入执行提示词。

- `--state adopted` 表示生效，`proposed` 为建议，`rejected` 为否决，`deferred` 为暂缓。
  后三者仅供检索，即使置顶也不进入卡片。用 `--reason` 补充理由。
- `--priority` 支持 `required`、`high`、`normal`、`low`。指定理由或非普通优先级时，
  未显式指定状态的决策默认为生效。普通旧用法继续通过 `--pin` 选择进入卡片的记录。
  正文和理由分别限 600 UTF-8 字节。重复正文会返回 `duplicates`，不会自动合并。
- 用 `memory add --scope beta --source user --supersedes M-原ID --pin "新结论"` 替代同范围有效记录，
  或 `memory retire M-原ID --source user --scope beta` 明确废弃。操作只追加到 `memory/lessons.jsonl`。
  损坏的日志会阻止写入，派单跳过卡片并给出警告。不要手工截断日志。

卡片按档案、项目和全局生效资料实时组装。置顶存储无总字节上限。默认加载预算为 4096 UTF-8 字节，
检索默认 1500 字节且最多 5 条。用 `--budget` 调整字节数，最小 256。
档案约束和 required 决策保留全文，超过预算会标记 `over_budget`。Windows 命令行过长时，
原派单保护仍会跳过整张卡并返回 `memory_warning`，应核对提示后缩短简报。
`omitted_count` 与 `index` 给出因预算或条数省略的数量和索引。使用
`memory search M-记录ID --scope beta` 读取整条记录，档案索引 `profile.*` 用 `project show beta` 查看。

## 监工台查看项目记忆

本机实时模式打开「项目记忆」，按档案编号核对项目，点「查看详情」才读取该项目正文。
全局单独查看。可搜正文、编号或来源，筛选置顶、决策、经验或已废弃记录。
历史显示被替代或废弃前的正文。置顶不保证每次加载。
有效项可预览置顶、取消置顶或废弃请求。点「复制请求」仅复制项目、记忆编号和操作，
需自行交给主控核对办理，预览和复制均未生效。

## 供启动流程使用的只读 API

```python
from tribody import memory, projects
from tribody.store import TriBodyStore

def read_project(data_dir, scope):
    store = TriBodyStore(data_dir, initialize=False)  # data_dir 为 pathlib.Path
    item = projects.resolve(store, scope)  # 未注册返回 None，失联或歧义抛 ValueError
    return item, memory.context(store, scope, preferences=False)
```

`memory.context(store, scope)` 接受当前目录名、永久 ID 或 `global`，返回
`scope`、`project_id`、`text`、`omitted`、`omitted_count`、`index` 和 `over_budget`。
主控默认还会获得可选的 `preferences` 和读取警告。传 `keyword="关键词"` 检索，传 `budget=8192` 调整加载量。
只需全局资料时直接调用 `memory.context(store, "global")`。用 `projects.preview(store)` 读取迁移预览。
调用方应捕获数据损坏或目录失联导致的 ValueError、OSError、RuntimeError，提示用户核对，
不要猜测同名项目。执行提示词使用 `memory.background(store, task, workspace)` 校验任务与物理目录，
只取卡片及脱敏元数据，切勿转发整个主控上下文。
