# 更新日志 / Changelog

## v0.6.0 — 2026-12-19

- 监工台支持查看、新增、编辑和删除本机个人偏好。主控启动时加载偏好，派单简报不包含这些偏好。
  View, add, edit, and delete personal preferences locally in the supervision panel. The Hub loads them at startup and keeps them out of executor briefs.
- 星图显示执行星的推理强度和当前任务，详情中列出关联任务标题。
  The orbit shows the Executor’s reasoning effort and current activity. Its detail panel lists linked task titles.
- 工作流 1.1 支持用 `workflow --sample` 限定本次只交付小样。交付后原任务暂停，等待用户反馈。
  Workflow 1.1 adds `workflow --sample` to limit a run to a sample. The task pauses after delivery for user feedback.

- P0/P1 精简驾驶舱与任务列表，统一 5h/7d 额度卡高度和深色滚动条。3D 星图显示实时模型，支持 `Ctrl+滚轮` 缩放。
  P0/P1 simplify the cockpit and task list, align 5h/7d quota cards, and standardize dark scrollbars. The 3D orbit shows live models and supports Ctrl+wheel zoom.
- 新增工作通道 `lane`、快修验收 `quick-check` 和 L2 预推送钩子。Hub 交接手册记录 `rules_sync` 与 `stale_code` 校验。
  Add work lanes, quick-fix checks, and the L2 pre-push hook. The Hub runbook covers `rules_sync` and `stale_code` checks.
- Claude 顾问取消次数和额度限制，保留用户授权与台账。修复星图请示光流，回执立即结束请示并短暂点亮回流。
  Remove Claude consultation count and quota caps while retaining user authorization and the ledger. Consultation receipts switch the orbit from the outgoing stream to a brief return stream.
- 用量统计显示实测 Token、派单、快修、顾问咨询及近期执行额度变动。等待完成的执行自动记账，支持手动录入和按运行编号去重回填。
  Usage shows measured tokens, dispatches, quick fixes, consultations, and recent execution quota changes. Waiting for an executor run records reported tokens automatically, with manual entry and backfill deduplicated by run ID.

- 新增手动 DeepSeek DSH 执行星，默认使用 `DeepSeek-V4.1-Flash`，通过 `/user/balance` 轮询余额，记录余额差值与多步 Token。Auto 只在 Codex 与 Gemini 间选择。
  Add a manual DeepSeek DSH Executor defaulting to `DeepSeek-V4.1-Flash`, with `/user/balance` polling, observed balance costs, and multi-step token accounting. Auto routes between Codex and Gemini.
- 新增 DeepSeek Harness 桌面主控。与 Gemini、Codex 的手动切换仅影响新任务。
  Add DeepSeek Harness Desktop as a Hub option alongside Gemini and Codex. Manual switches apply to new tasks.
- 统一主控记忆使用追加式决策日志，提供 `context`、`search`、`add` 与 `retire`。有效置顶的项目和全局卡片自动注入派单。
  Add an append-only Hub memory journal with `context`, `search`, `add`, and `retire`. Dispatch injects active pinned project and global cards.
- 任务卡显示阶段和实际耗时。近期执行将额度与 Token 消耗分列，Token 图表按公司汇总。
  Show task stages and elapsed time, split quota and token use in recent runs, and group token charts by company.
- 移除项目图标白边，改用透明圆角。
  Remove the project icon's white border and use transparent rounded corners.
- 桌面启动器支持 `--lan`，只读监工使用 `serve --lan --read-only-lan`，服务端加强远程控制请求的 `Host` 与 `Origin` 校验。TriBody 运行 `agy usage --json` 时禁用 CLI 自动更新。
  Add desktop launcher `--lan` support and tighten server-side `Host` and `Origin` checks for remote controls. Read-only supervision uses `serve --lan --read-only-lan`. Disable CLI auto-update when TriBody runs `agy usage --json`.
- 新增只读 `probe` 和一键 `configure`。Codex 派单默认按复杂度选档，simple 使用 GPT-6.2 Sol medium，normal、complex、expert 分别使用 GPT-6.3 Astra low、medium、high。
  Add read-only `probe` and one-command `configure`. Codex dispatch defaults to GPT-6.2 Sol medium for simple tasks and GPT-6.3 Astra low, medium, and high for normal, complex, and expert tasks respectively.
- Expose the executor profile and bilingual guidance in routing results while retaining existing summaries. Add a [model upgrade checklist](docs/MODEL_UPGRADE_PLAYBOOK.md).

## v0.5.0 — 2026-12-12

- Enable Antigravity auto-sync once in the local live Cockpit. The rings use `agy usage --json` for Gemini and the shared Claude/GPT pool. Routing and advisor gates use the same snapshot.
- Observe running Gemini and Claude sessions in the orbit using local model metadata. Missing or unrecognized data stays unknown. Turning sync off restores manual readings.
- 实盘首页点一次「开启自动采集」，即可同步 Antigravity 额度和忙闲。无需安装 hook 或每天手填。详见[中文说明](README.zh-CN.md)。

## v0.4.2 — 2026-12-11
- **3D 星盘 GPU/CPU 功耗与帧率深度优化（感谢 @pagandavid758-collab，PR #1）**：
  - 将 `web/orbit.js` 每帧 1500+ 次逐段 `ctx.clip('evenodd')` 重构为 4 桶画家算法 + 解析裁剪、经纬线背面剔除与预烘焙光晕精灵，大幅降低 120Hz 屏及 Webview 下的 GPU/CPU 发热；
  - 新增自适应省电帧率调度（`60/30/20/4/1/0 fps`），并在后台隐藏、离屏或切页时暂停渲染与 `/api/state` 轮询；
  - 移除画布上方标签的实时 `backdrop-filter`，修复 `web/orbit.html` 切换语言/演示时的重复轮询定时器，并新增功耗与渲染守门回归测试。

## v0.4.1 — 2026-12-10
- **E59 视频体验优化、真正一句话配置入口与深度 Windows VM 全链路实测闭环**：
  - **真正一句话 Agent 配置与仓库内自读协议（`README.md`、`README.en.md`、`AGENTS.md`、`docs/`、`templates/`）**：重构开头介绍（紧扣「好用排序与能放开用排序恰好相反」）；对观众只保留真正的一句话指令（Antigravity 与 Codex 各一句），将工作流先问、模型能力分工表、Claude Opus 高门槛防榨干护栏（禁止日常写码/翻源码/常规调试、`<=3KB` 纯文本简报）及收尾 4 行速查卡全部下沉至仓库折叠协议与文档中供 Agent 自读。
  - **高并发配置锁加固（`tribody/config.py`）**：通过实跑 Windows Server 2025 20 线程并发压测捉出并修复 `config.json` 跨线程写入竞争，新增模块级 `_CONFIG_LOCK` 串行化原子写入并将 Windows `PermissionError` 退避重试窗口扩大至 10 次带抖动指数退避。
  - **深度 Windows VM 全链路 E2E（`scripts/verify_windows_e2e.py`、`scripts/verify_browser.py`）**：在 `windows-2022`（Python 3.11）与 `windows-2025`（Python 3.13）实跑通过真实 `scripts\start.cmd` 服务进程树与目录无锁清理、无 `PYTHONUTF8` 中文路径 CLI 全流程、`.cmd`/`.ps1` 执行器与异步派单无锁、NTFS 4 线程并发投递箱压测，以及 Playwright Chromium + **Microsoft Edge** 12 项渲染/PWA/快捷键验收。

## v0.4.0 — 2026-12-10
- **Windows 全链路兼容、一键启动体验与云端 Windows VM 实测闭环**：
  - **执行器与回执兼容（`tribody/executor.py`、`tribody/verify.py`、`tribody/__main__.py`）**：支持 `.ps1`（`pwsh`/`powershell -NoProfile -ExecutionPolicy Bypass -File`，仍 `shell=False`）与 `.cmd`/`.bat` 包装；异步派单（`wait=False`）及时关闭父进程日志句柄并附带 `CREATE_NO_WINDOW`；修复 `--wait` 参数被 `or True` 覆盖的缺陷；增加控制台 UTF-8 自配置防止中文 Windows GBK 终端乱码；`verify.py` 剥离 Windows 引号并支持 `py -3` 启动器。
  - **文件锁与网络稳健性（`tribody/config.py`、`tribody/store.py`、`tribody/collectors.py`、`tribody/server.py`）**：原子写入改用 `pid+uuid` 临时文件与 `PermissionError` 短退避重试；`InboxCollector.poll()` 增加线程锁与随机归档后缀；本地会话采集器放宽 `-5.0s` 时钟抖动容差解决 Windows NTFS 时间戳微超前漏检；`server.py` 静态文件校验改用 `is_relative_to`；`discover_lan_ips()` 过滤 `169.254.` 链路地址并为 `getaddrinfo` 增加 0.5 秒守护线程超时保护。
  - **Windows 一键入口与网页体验（`scripts/`、`web/`）**：`setup.ps1` / `start.ps1` 逐一实测跳过微软商店 `WindowsApps` 空壳桩，`start.ps1` 新增 `-Open`（自动等待就绪开浏览器）与 `-Lan` 防火墙提示；新增双击 `.cmd` 入口（`scripts/setup.cmd`、`scripts/start.cmd`、`scripts/start-demo.cmd`）；网页端在非 Apple 平台自动显示 `Ctrl+K` 快捷键与 Chrome/Edge/Windows 防火墙指引。
  - **多平台云端 VM 实测（`.github/workflows/desktop.yml`）**：启用 GitHub Actions 四机矩阵（`windows-2022` Python 3.11、`windows-2025` Python 3.13、`macos-latest` Python 3.13、`ubuntu-latest` Python 3.12）实跑验证（PowerShell/CMD 初始化、28 项单测、无 `PYTHONUTF8` 中文 CLI、ZIP 干净安装、Playwright Chromium 浏览器渲染）。

## v0.3.0 — 2026-12-09
- **Opus 5.5 审阅闭环升级（兑现 E59 全片口播承诺）**：
  - **真实派单执行器（`tribody/executor.py`）**：新增 `dispatch --exec codex [--run --wait --timeout --verify-cmd]`，配置化命令模板、默认干跑不误触发、不走 `shell=True`、不转发凭据，完整驱动 `queued → running → done_unverified → verified` 状态链并自动执行 SHA-256 验真与星盘回执光流。
  - **可选只读元数据采集器（`tribody/collectors.py`）**：新增 `collect --once / --watch --enable`，默认关闭零读取，显式开启后仅统计 `~/.codex/sessions` 活跃数量与修改时间（不读正文、对外零路径泄露、不编造额度）。
  - **重要项目「防省过头」顾问开关（`tribody/routing.py`）**：新增 `status --priority critical`、`routing.must_consult_projects` 与 `gate --override`，强制走顾问关口并在 5h 账本透明记录 `override=true`；同步补进工作流访谈问卷第 6 问。
  - **单星独立脉冲环（`web/orbit.js`）**：任意星球 `node.active=true` 时独立绘制 3D 扩散脉冲环，不再依赖拉出连线。

## v0.2.2 — 2026-12-09
- **中文优先默认体验**：根目录 `README.md`、GitHub About、Web App（`/`、`/orbit`、`/widget`）、PWA 清单、Demo 遥测、CLI `status` 与实景截图全部切换为 **简体中文优先**，同时保留完整英文入口 `README.en.md`、`README.zh-CN.md` 兼容跳转与界面右上角 `中文 / EN` 一键切换。

## v0.2.1 — 2026-12-09
- **Repository & Brand Suffix**: Renamed to **TriBody Agents** (`AFangTeam/TriBody-Agents`) so the purpose is clear at a glance.
- **Windows Compatibility Fixes**:
  - Fixed PowerShell single-element array unwrapping in `scripts/setup.ps1` and `scripts/start.ps1` (`@(Resolve-Python)`), added `PYTHONUTF8=1` and `py -3` fallback.
  - Updated `tribody/verify.py` to support both `python` and `python3` allowlist prefixes, Windows-safe `shlex.split`, and `sys.executable` dispatch.
  - Removed directory-`mtime` assumption in `tribody/collectors.py` for reliable NTFS inbox detection.
- **Browser & Clean-Install Verification**: Fixed `?lang=` query parameter override when clicking `EN / 中文`, and added `scripts/verify_browser.py`, `scripts/verify_release_install.py`, and `docs/desktop-vm.yml` (Windows Server 2022/2025 + macOS + Linux Desktop VM verification template).

## v0.2.0 — 2026-12-09
- **Web-App Menu-Bar Dropdown HUD (`M`)**: Zero-permission dropdown popover in the topbar replicating a native menu-bar monitor (3 circular quota rings, burn rates, pending decision actions, running task charge bars, quick refresh & calibrate).
- **SVG Circular Quota Rings & Reset Countdowns**: Upgraded main Cockpit cards, standalone `/orbit` HUD, and `/widget` with circular quota arcs and live reset countdown timers.
- **iPad & LAN Supervision Mode (`--lan`, `--read-only-lan`)**: Added `/api/remote-info` LAN discovery, copyable iPad/secondary-screen URLs, and optional read-only LAN enforcement (pure supervision, no direct-chat clutter).
- **Installable PWA Web App**: Added `manifest.webmanifest`, `apple-touch-icon` (`/icon-512.png`), and standalone viewport tags for Safari "Add to Dock", Chrome "Install App", and iPad "Add to Home Screen".
- **Active Task Upgrades & `⌘K` Command Palette**: Added status filter chips with live counts, task stage/progress charge bars, Task Detail & Event Timeline dialog, rework action, and keyboard shortcuts.
- **Zero-Permission JSON Inbox Collector (`data/inbox/`)**: Drop structured `.json` telemetry events into `data/inbox/` for automatic live ingestion without OS permissions or long-running daemons.
- **Docs, Screenshots & Release Packaging**: Added real rendered UI screenshots, CI workflow template (`docs/desktop-vm.yml`), and `TriBody-Agents.zip` release packaging.

## v0.1.0 — 2026-12-09
- Initial public release of TriBody: Three-body AI Cockpit, interactive 3D Optical-Volume Orbital Visualizer with Session Satellites & light-stream handoffs, dynamic 3-track routing, scarce-advisor 5h gate ledger, SHA-256 receipt verifier, bilingual EN/ZH UI, Demo Mode, and Interview-First Agent Onboarding.
