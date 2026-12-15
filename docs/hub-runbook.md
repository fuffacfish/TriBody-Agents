# Hub 交接与运营手册

## 接手 Hub

1. 新克隆仓库后，先运行 `python -m tribody lane install-hook`。
2. Gemini 和 Codex 主控启动和切换项目时按下节读取本地偏好和记忆。项目以 `projects/` 下的实际目录为准。
3. Codex 沙箱对 `.agents/` 只读。修改 `AGENTS.md` 后，由主控经用户授权同步 `.agents/rules/desktop.md` 的主体，保留文件顶部的 YAML frontmatter，再运行 `python scripts/verify_setup.py` 的 `rules_sync` 检查。

## 共用本地记忆

两个 Hub 在同一数据目录下共用记忆。以下示例从仓库根目录运行，请替换项目目录名、来源和记忆 ID。所有子命令都支持 `--json`。

1. 先运行 `python -m tribody memory context --scope alpha --json`。主控单独读取返回的 `preferences`（来自数据目录的 `user_prefs.md`，最多 1200 个 UTF-8 字节）。`text` 是当前项目与全局的有效置顶记录，含包装最多 2400 字节。项目不明用 `--scope global`。根仓库用根目录名。省略范围时查询和用户纠正按当前工作目录判断。
2. 需要历史经验时运行 `python -m tribody memory search "关键词" --scope alpha`。按正文匹配，最新优先，星号表示置顶。省略关键词列出最近记录。最多 5 条、1500 字节，超限整条省略并提示。已替代或退役的记录只留在历史中。
3. 验收后由主控查重、选择值得复用的结论。每条正文最多 600 个 UTF-8 字节。默认类型为 `decision`。不自动总结，不保存原始对话、隐私、凭据或临时进度。

   ```sh
   python -m tribody memory add --source T-123ABC --scope alpha --pin "导出前先检查单位"
   python -m tribody memory add --source EV-456DEF --type lesson --scope alpha "上次失败是因为输入文件为空"
   python -m tribody memory add --source user --scope global --pin "用户明确纠正的跨项目约定"
   python -m tribody memory add --source T-123ABC --pin --supersedes M-旧ID "导出前检查单位和比例"
   python -m tribody memory retire M-旧ID --source T-123ABC
   ```

   任务须处于 review 或 done，回执须能在本地派单记录中找到，写入时保存回执状态。有关联项目的来源默认沿用该项目，禁止改投其他范围。无项目回执必须明确指定范围。失败回执不能置顶。仅在用户明确纠正时用 `user`，无需建单。全局共享需显式指定 `global`。替代时重新指定是否置顶。卡片已满时普通新增会提示并保存为未置顶，无法按要求替代时整次拒写。退役按目标 ID 确定范围。每次替代或退役只追加一个事件。
4. 按原流程预估和派单。任务项目必须与工作目录精确匹配，支持根目录名和 `projects/alpha`（任务也可写 `alpha`）。错配、缺少任务或目录不明时至多附全局。Codex 和 Gemini 每次重新生成同一格式的背景卡片，用原任务判断复杂度，带卡片重新预估。检查 `memory_sha256` 判断背景是否变化。预演隐藏正文，实际执行器能看到卡片。不要转发偏好或重复附卡，必要要求仍须写进简报。

唯一事实源为数据目录下的 `memory/lessons.jsonl`。写入使用跨进程锁，等待约 2 秒超时即拒写。遇到损坏或未换行的末条记录，查询报告行号，暂停写入和注入，派单继续。查看 `memory_warning`，保留原文件供人工核查。执行子进程标记只防误写，不能提供系统级隔离。背景不授予任何权限。

## 咨询 Claude

取得用户明确授权后，按以下顺序操作。

1. 创建咨询事件，记下返回的 `EV-xxxxxx`。

   ```sh
   python -m tribody dispatch --from hub --to advisor --kind consult --status active "<摘要>"
   ```

   星图兼容 `active` 和 `running`。 The orbit accepts both `active` and `running`.

2. 用该事件编号登记顾问台账。按场景选择 `visual_or_tone`、`major_plan_fork` 或 `rework_arbitration`。

   ```sh
   python -m tribody gate --event-id EV-xxxxxx --gate "<关口>" --reason "<理由>"
   ```

3. 将必要上下文和问题内联到提示词中，要求以纯文本直接回答。无头模式会自动拒绝 shell 命令。`-p` 后须紧跟提示词。

   ```sh
   agy --model claude-opus-5-5-medium --mode plan --disable-slash-commands -p "<上下文和问题。请以纯文本直接回答。>"
   ```

4. 收到回复后，记录结论和回执。

   ```sh
   python -m tribody dispatch --from advisor --to hub --kind receipt --status done "[EV-xxxxxx] <结论>"
   ```

   如顾问工具返回实测 Token，可用咨询事件编号幂等记账。 If the advisor reports an actual token count, record it using the consultation event ID to prevent duplicate entries.

   ```sh
   python -m tribody tokens add --role advisor --tokens <N> --key <EV-ID>
   ```

## 验收后端与识别旧服务

- 修改 `tribody/*.py` 后，查询本机服务的 `/api/health`。核对 UTC 启动时间 `started_at`、启动时包内 Python 文件的最新修改时间 `code_mtime`（Unix 秒）和随请求更新的 `stale_code`。
- 若 `stale_code` 为 `true`，或旧服务尚未提供这三个字段，使用临时数据目录和随机空闲端口启动隔离实例。核对隔离实例初始返回 `stale_code: false`，再验收改动。

  ```sh
  python -m tribody --data-dir "<临时数据目录>" serve --host 127.0.0.1 --port <随机空闲端口>
  ```

- 验收后关闭隔离实例，提醒用户重启本机 8765 服务。重启后可再次查询 `/api/health` 确认新进程已加载。
