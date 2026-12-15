# Hub 交接与运营手册

## 接手 Hub

1. 新克隆仓库后，先运行 `python -m tribody lane install-hook`。
2. Gemini 和 Codex 主控启动时共同读取本地 `data/user_prefs.md`（若存在）。个人协作偏好保存在此文件中，由 Git 忽略。项目以 `projects/` 下的实际目录为准。
3. Codex 沙箱对 `.agents/` 只读。修改 `AGENTS.md` 后，由主控经用户授权同步 `.agents/rules/desktop.md` 的主体，保留文件顶部的 YAML frontmatter，再运行 `python scripts/verify_setup.py` 的 `rules_sync` 检查。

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
