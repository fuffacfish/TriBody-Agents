# Telemetry, LAN Supervision & Inbox API (`TELEMETRY_API.md`)

TriBody uses a vendor-neutral local HTTP API, CLI, and zero-permission JSON drop-in inbox so you can wire **any** agent, IDE hook, or custom quota script into the Web App Cockpit and 3D Orbital Visualizer.

<a id="antigravity"></a>

## Antigravity auto-sync / 自动采集

**升级**　旧版用户可停止服务后用 `git pull --ff-only` 更新。用 ZIP 安装的用户请解压到新目录，需要沿用设置时把 `TRIBODY_HOME` 指向原有的 `data` 目录，保留旧目录。Windows 双击 `scripts\start.cmd` 启动实盘，在本机首页点一次「开启自动采集」。演示模式和局域网查看端没有开关。

**排查**　先在启动监工台的同一账号下试 `agy usage --json`。若找不到命令，用 `where.exe agy`（Windows）或 `command -v agy`（macOS/Linux）确认路径。安装并登录支持 usage 的 Antigravity CLI，重启监工台。也可在启动前把环境变量 `TRIBODY_AGY_BIN` 设为可执行文件的绝对路径，Windows 需指向 `agy.exe`。仅有桌面应用未必能查询额度。无需向他人提供登录信息、原始 JSON 或聊天记录。

**如何看**　角色提供方设为 Gemini 和 Claude，分别使用 Gemini 池和 Claude/GPT 共享池。星球显示正在运行且能确认模型的会话。模型尚未写入、版本不兼容或数据过期时，显示未知。短请求可能来不及显示。已接入模型的忙闲只看实际会话。旧任务仍在看板上，不会让星球一直亮着。派单连线与 Codex 采集器各有来源。关闭后恢复原有手动额度。只读本机索引、步号和模型标识，跳过对话内容。开启局域网访问后，同网访问者能看到额度和活跃数。

### Upgrade and verify

Stop the previous server. Update a clean Git checkout with `git pull --ff-only`, or extract the new ZIP separately and point `TRIBODY_HOME` at the original data directory to preserve settings. Start the live server, then choose **Enable auto-sync** on localhost. Demo and LAN viewers have no switch.

- **Quota.** Run `agy usage --json` as the same OS user. Check `where.exe agy` on Windows or `command -v agy` elsewhere. Install and sign in to an Antigravity CLI with the usage command. Restart TriBody after changing PATH. An absolute executable path in `TRIBODY_AGY_BIN` overrides PATH (Windows requires an `.exe`). The desktop app alone may lack this command. Keep CLI output private.
- **Scope.** Set the provider labels to Gemini and Claude for Antigravity accounts. Role names and positions can change. Standalone Claude Code is excluded. The minimum remaining fraction across 5h and weekly windows drives the ring, routing and advisor budget. Claude/GPT share a pool. No quota is inferred from session counts. Automatic readings take precedence for matched roles until disabled. Other roles retain their existing data.
- **Privacy.** The server runs the signed-in CLI every ten minutes when idle or three minutes while executing and caches only normalized quota fields in `data/antigravity-usage.json`. Timeouts retain the last reading until reset or 30 minutes. Readings older than 15 minutes are marked stale. Manual entries in `quotas.json` are kept separate. The local activity reader only inspects SQLite run state, step and model metadata in `~/.gemini/antigravity` and `~/.gemini/antigravity-cli`. It skips message bodies. Active satellites are anonymous and transient. LAN viewers can see quota and counts.
- **Limitations.** Session metadata is version-dependent. Only a fresh running record (within five minutes) with a model for the current turn lights up a model satellite. Short requests may end between polls or before metadata appears. An unknown model is counted separately. Open task cards remain on the board and cannot keep a tracked planet busy. Handoff arcs need an actual dispatch event. Neither a hook nor a daily manual update is required for Antigravity.
- **Health.** Inspect `GET /api/state` on localhost. Look for `antigravity.quota_status`, `activity_status` and `unattributed`. A healthy integration reports `ok` for both and `source: agy_usage` on mapped nodes. The local UI changes `collectors.antigravity.enabled` via `POST /api/antigravity` with JSON `{"enabled":true}` and header `X-TriBody-Local: 1`. It defaults to false. The generic config endpoint cannot change this switch.

## Base URL & iPad / LAN Supervision

- **Default (localhost only)**: `http://127.0.0.1:8765`
- **LAN / iPad Supervision Mode**:
  ```bash
  bash scripts/start.sh --lan --read-only-lan
  ```
  `--lan` binds `0.0.0.0` so an iPad or secondary screen on the same Wi-Fi can open `http://<LAN-IP>:8765/` or `http://<LAN-IP>:8765/orbit`. Adding `--read-only-lan` allows remote browsers to monitor freely while rejecting write/config mutations (`HTTP 403`) from non-loopback clients.

## Views & PWA

| Path | Purpose |
|---|---|
| `/` | Full bilingual AI Cockpit Web App (SVG Quota Rings, 3D Orbit, Web-App Menu-Bar Dropdown `M`, Decisions, Active Tasks, Feeds, Usage Analytics, Role Setup) |
| `/orbit` | Standalone fullscreen 3D Orbital HUD + live quota sidebar (ideal for an iPad or secondary monitor) |
| `/widget` | Compact pop-out HUD replicating the menu-bar dropdown |
| `/manifest.webmanifest` | PWA manifest for Safari "Add to Dock", Chrome "Install App", and iPad "Add to Home Screen" |

## Zero-Permission JSON Drop-In Inbox (`data/inbox/`)

Any local script or agent hook can write a `.json` file into `data/inbox/` without needing HTTP requests or OS permissions. TriBody ingests and archives processed files into `data/inbox/processed/` automatically on poll.

Supported event objects (single JSON object or JSON array):

```json
[
  { "type": "quota", "role": "executor", "remaining_pct": 64.0, "burn_rate_pct_per_h": 7.5, "resets_at": "2026-12-09T14:00:00Z" },
  { "type": "session", "session_id": "S-01", "role": "executor", "label": "Run integration tests", "status": "running" },
  { "type": "dispatch", "source": "hub", "target": "executor", "kind": "dispatch", "status": "active", "summary": "Build CSV export + unit tests" },
  { "type": "task", "title": "Build CSV export", "owner": "executor", "stage": "execute", "progress": 65 },
  { "type": "decision", "question": "Ship dark mode as default?", "options": ["Yes", "No"], "recommended": "Yes" }
]
```

## REST Endpoints

### Read State
- `GET /api/health` — Server health, active mode (`demo_mode`), and `read_only_client` flag.
- `GET /api/state` — Complete cockpit snapshot (`config`, `quotas`, `routing`, `tasks`, `decisions`, `sessions`, `dispatches`, `gates`, `orbit`). Append `?demo=1` or `?demo=0` to preview without mutating mode.
- `GET /api/orbit` — Bounded 3D orbit projection (`nodes`, `satellites`, `links`, `events`).
- `GET /api/remote-info` — LAN supervision status, local IPv4 addresses, and iPad-ready URLs.
- `GET /api/tokens?days=7` — Daily stacked token series, role totals/shares, and model-company totals (`companies`: `gemini`, `deepseek`, `gpt`, `claude`, `unknown`; each `series` row also carries `companies`) (`days` 1–90).
- `GET /api/config` — Current `data/config.json`.

### Push Telemetry & Actions
- `POST /api/quotas` — Update role quota (`role`, `remaining_pct`, `burn_rate_pct_per_h`, `window_label`, `resets_at`).
- `POST /api/sessions` — Register/update a running **Session Satellite** orbiting a planet.
- `POST /api/dispatches` — Light up a directed **Light-Stream Arc** between two planets (`dispatch`, `receipt`, `consult`).
- `POST /api/tasks` / `POST /api/tasks/update` — Create or update tasks. Send `expected_version` from the last task `version` on update to reject stale writes. CLI updates and dispatch accept `--expected-version`. After a confirmed task [handover](operations/handover.md), task updates and dispatch events via HTTP or inbox are rejected. Use the CLI with the controlling `--client` and current `--expected-version`. Only verification can set `receipt_verified`. Completion requires a checked receipt for the current task, workspace, run and snapshot.
- `POST /api/decisions` / `POST /api/decisions/resolve` — Queue or resolve human-in-the-loop choices.
- `POST /api/gates/reserve` — Record an Advisor gate (`event_id`, `gate`, `reason`). Duplicate event IDs return HTTP 409.
- `POST /api/tokens` — Push daily token totals (`date`, `hub`, `executor`, `advisor`). Optional `companies` map or `company`/`provider`/`model` markers classify companies; role-only payloads are recorded as `unknown`.
- `POST /api/demo/toggle` — Switch between synthetic Demo Mode and clean Live Mode (`{"enabled": true}`).

## CLI Equivalents

These integration examples write to the selected workspace. Use a disposable `TRIBODY_HOME` for samples. They are optional for Antigravity auto-sync.

```bash
# Evaluate dynamic routing (supports --priority critical for high-stakes projects & --hook for SessionStart injection)
python3 -m tribody status --lang zh
python3 -m tribody status --priority critical --json
python3 -m tribody status --hook

# Substitute an existing task ID. Check selection.allowed, provider and estimates.
python3 -m tribody dispatch --exec configured --task-id T-01 --complexity normal --workspace . "Implement CSV exporter"
# Use the previewed provider below. Automatic checks leave the task in review.
python3 -m tribody dispatch --exec configured --task-id T-01 --complexity normal --workspace . --client Gemini --expected-version 1 --prepare-plan --wait --verify-cmd "python -m unittest discover -s tests" "Implement CSV exporter"
python3 -m tribody dispatch --exec configured --task-id T-01 --complexity normal --workspace . --client Gemini --expected-version 1 --expect-provider Codex --run --plan-id PLAN_ID --wait --verify-cmd "python -m unittest discover -s tests" "Implement CSV exporter"

# Opt-in metadata-only local session collector (off by default; reads mtime/count only, zero transcript or path leaks)
python3 -m tribody collect --once --enable
python3 -m tribody collect --watch --enable --interval 15

# Record a user-authorized critical-project consultation with override=true
python3 -m tribody gate --event-id gate-001 --gate major_plan_fork --reason "Critical architecture review" --override

# Update observed quota (with optional reset timestamp)
python3 -m tribody quota executor --remaining 64.5 --burn 7.2 --window "5h window" --resets-at "2026-12-09T14:00:00Z"

# Spin up a 3D Session Satellite around Executor
python3 -m tribody session S-01 --role executor --label "Run test suite" --status running

# Emit a light-stream dispatch arc from Hub -> Executor
python3 -m tribody dispatch --from hub --to executor --kind dispatch "Build CSV exporter"

# Record a user-authorized Advisor consultation
python3 -m tribody gate --event-id gate-001 --gate visual_or_tone --reason "Approve color contrast"

# Idempotently attribute historical execution tokens to model companies (never changes day totals; non-RUN manual rows stay unknown)
python3 -m tribody tokens migrate-companies

# Create and verify a bound receipt for a successful run in review
python3 -m tribody verify create --workspace . --task-id T-01 --out data/receipt-T01.json --command "python3 -m unittest discover -s tests"
python3 -m tribody verify check data/receipt-T01.json
# Only after PASS and independent Hub review
python3 -m tribody task update T-01 --status done --stage done --progress 100
```

## Snapshot scope

New runs use v3. Only the system workspace prunes its top-level `projects/` tree. A subproject covers just its own tree, including nested directories named `projects`. The digest covers the scope, rules revision, relative paths and file contents, including uncommitted changes. The v2 exclusions for caches, private state and dot paths still apply, with `.agents` included. Links and reparse points in selected inputs are rejected.

For system work, include `--snapshot-dependency projects/alpha --snapshot-dependency projects/beta` on the execution preview, plan preparation and run. Use one option per existing direct project directory. The plan binds the declarations and dependency hashes. Review, delivery and bound receipts inherit the frozen scope. Changes to that scope require a new execution. No extra access is granted. Only `verify deliver --dependency` selects supporting files for a delivery copy. A passing copy with a stale workspace cannot close a task.

Static checks flag common literal source paths, imports and configuration references. Documentation and test samples do not trigger the warning. Check computed paths, generated code and environment-dependent imports manually before declaring dependencies. Missing or changed dependencies invalidate the previous snapshot. Existing v1 and v2 receipts keep their original algorithms. Runs started before scope metadata existed keep v2 through review and closure.

For a standalone check that cannot complete a task, use a fresh output path.

```bash
python3 -m tribody verify create --standalone --workspace . --task-id local-check --snapshot-dependency projects/alpha --out data/local-check.json
python3 -m tribody verify check data/local-check.json
```

In `status --json`, `lane_policy.verification_tiers` uses C0 for quick-fix checks, C1 for targeted checks and C2 for release checks. Lane settings remain `auto`, `quick`, `task` and `release`. Deliverable acceptance uses L0 Prototype, L1 Basic, L2 Detailed and L3 Full.
