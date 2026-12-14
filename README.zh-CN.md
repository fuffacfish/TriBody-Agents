<p align="center">
  <img src="assets/tribody-icon.png" alt="TriBody Agents 图标" width="112" height="112">
</p>

<h1 align="center">TriBody Agents（三体 Agent 监工台）</h1>

<p align="center">
  简体中文 · <a href="README.md">English</a>
</p>

<p align="center">
  <strong>TriBody Agents</strong> · 在 Antigravity 里与 Gemini 4 Neon 对话，把执行交给 Sol 或 Astra 6.3，关键决策请 Claude Opus 把关。网页监工台和 3D 星盘展示额度、派单与进度。
</p>

---

## 视频演示

[![Claude老被封？我搭了个三体AI系统（中文语音）](assets/video/cover.jpg)](https://www.youtube.com/watch?v=JwBqrKzmcXE)

[在 YouTube 观看](https://www.youtube.com/watch?v=JwBqrKzmcXE) · [在 B 站观看 · 阿方EricFang](https://www.bilibili.com/video/BV1DCCqzSEJA/) · [在小红书观看](https://www.xiaohongshu.com/explore/6b195b4300000000130055fd)

作者：阿方 EricFang。视频语言：中文。

---

## 一句话交给你的 Agent 配置

不用手写配置文件——下面这句发给你的 Agent 即可，所有流程与防榨干规则都已写进仓库供它自动读取：

- **交给 Antigravity**：
  ```text
  帮我按照 https://github.com/AFangTeam/TriBody-Agents 配置三体多 Agent 系统。
  ```
- **交给 Codex**（附带三体分工说明）：
  ```text
  帮我按照 https://github.com/AFangTeam/TriBody-Agents 配置三体多 Agent 系统（中枢拆单验收、Codex 啃重活、Opus 高门槛守关口）。
  ```

<details>
<summary>给配置 Agent 的三步协议</summary>

1. 先读 [AGENTS.md](AGENTS.md) 和[引导协议](docs/AGENT_START.md)，运行 `python3 -m tribody probe --json`。登录线索无法判断订阅。
2. [一次问清](docs/WORKFLOW_INTERVIEW.md) Gemini 和 Codex 各是 Plus 还是 Pro。保留安全红线。Codex Pro 自动用 Astra，仅 Plus 选 Sol 或 Astra。
3. 按回答运行 `python3 -m tribody configure`，生成工作区规则，运行 `python3 scripts/verify_setup.py` 并启动监工台。自动采集需主动开启。用上面三句用法和一行已验证的地址收尾。

模式用于指导 Agent 派单。默认执行命令沿用本机 Codex 设置，实际模型和工具需另行核验。

</details>

配套文档：[引导安装协议](docs/AGENT_START.md) · [订阅提问](docs/WORKFLOW_INTERVIEW.md) · [五大协同原则](docs/ARCHITECTURE.md) · [tribody-setup Skill](.agents/skills/tribody-setup/SKILL.md)

---

## 怎么分工

| 角色 | 模型 | 负责什么 |
|---|---|---|
| 中枢 | Gemini 4 Neon | 在 Antigravity 和你对话，定目标、禁区和审美，验收结果 |
| 执行 | GPT-6 Sol 或 GPT-6.3 Astra | 跨文件改动、调试、数据处理和测试，遇到歧义交回中枢 |
| 顾问 | Claude Opus | 只审视觉与语气、重大方案分叉、两轮返工后的争议。只收 ≤3KB 文字简报，不做常规开发或翻仓库 |

**Codex Pro 自动选 Astra 6.3。Plus 才需二选一。**

- **Sol 6.2 经典省额** 每次只做一件事，任务单 ≤2KB，最多复用 4 轮。
- **Astra 6.3 合约闭环** 任务单可附规格文件。3D、界面和图表限时看图自修，视频结合原生画面和音轨检查，最多复用 6 轮。

### 日常怎么用

1. 配好规则后，直接在 Antigravity 把复杂任务交给 Gemini 4 Neon，它会自动按三体分工节省用量。
2. 也可以直接告诉 Neo「用三体多 Agent 协作」。
3. 需要 Opus 时，开头就说「关键阶段请调用 Opus」，或用 `--priority critical`。

---

## 自动同步 Antigravity 额度和忙闲

从 v0.5.0 起，**只需开启一次**。旧版示例里的手填额度、派单和投递箱都可以跳过。

1. [下载并解压最新版](https://github.com/AFangTeam/TriBody-Agents/releases/latest/download/TriBody-Agents.zip)。在运行 Antigravity 的电脑上登录 `agy`，用 `agy usage --json` 确认能查到额度。
2. 启动**实盘**。Windows 双击 `scripts\start.cmd`，macOS / Linux 运行 `bash scripts/start.sh`。首次使用需安装 Python 3.10+。
3. 在[本机监工台](http://127.0.0.1:8765/)的额度环上方点 **开启自动采集**。首次查询需要几秒。以后启动实盘就会自动同步。

每分钟查询 Gemini 和 **Claude/GPT 共享池**，额度环取 5 小时和周额度中余量较低的一项。星球依据本机正在运行的会话和当前模型亮起，结束后回到空闲，无需安装 hook。很短的请求可能在模型信息可读前结束。读不到时显示未知。

此开关只接入 Antigravity。独立 Claude Code、Codex 额度和跨模型派单连线另有数据源。[升级、排查和隐私说明](docs/TELEMETRY_API.md#antigravity)

---

## 界面实景

以下为演示数据。

### 大页面三体监工台（SVG 圆形额度环 + 3D 星盘 + 正在分发的任务）
![TriBody 三体 Agent 监工台大页面暗色界面，展示三体圆形额度环与 3D 协同星盘](assets/screenshots/cockpit-dark.png)

### 网页版「仿菜单栏下拉窗」（按 `M` 一键展开，免系统权限）
无需安装原生 Mac/Windows 客户端，无需申请辅助功能或录屏权限。点击顶栏三环胶囊（或按 `M`）即可展开与桌面菜单栏同款的紧凑下拉面板，也支持在 `/widget` 独立弹出。

![TriBody 网页版仿菜单栏下拉面板，展示迷你三环额度、待拍板事项与运行中任务电量条](assets/screenshots/menubar-dropdown.png)

### 副屏与 iPad 全屏 3D 星盘 HUD（`/orbit`）
![TriBody 全屏 3D 协同星盘与右侧实时额度环](assets/screenshots/orbit-fullscreen.png)

---

## 为什么做 TriBody Agents？

同时用好几个 AI 模型干活时，最常见两个痛点：一是把最贵、最稀缺的模型额度浪费在日常杂活上；二是并行开了一堆会话后，完全搞不清谁在传球、谁在干活、额度烧得有多快。

**TriBody Agents** 把多 Agent 协作拆成三个清晰角色——**中枢（Hub）**、**执行（Executor）**、**稀缺顾问（Advisor）**——并全部收进一个零第三方依赖、免系统权限的 **网页 App（PWA）**：

- **大页面三体监工台（`/`）**：SVG 圆形额度环（余量 / 燃烧速度 / 预计续航 / 重置倒计时）、动态三轨路由建议条、等你拍板队列、带阶段电量条与时间线详情的活跃任务看板、派单与回执光流日志、稀缺顾问 5h 三关口账本、Token 用量图与 `Ctrl+K / ⌘K` 命令面板。
- **交互式 3D 协同星盘（`/orbit`）**：三颗光学球体沿轨道缓慢运转，工作时亮起脉冲光环，派单 / 回执 / 请示拉出贝塞尔光流连线，**每颗星球周围环绕着活跃 Session 3D 卫星**，点选即可细查。
- **免权限仿菜单栏下拉窗（`M`）与独立小窗（`/widget`）**：保留菜单栏最常用的速览、拍板与任务电量条体验，完全基于浏览器实现，Mac / Windows 用户零权限负担。
- **纯监工定位的 iPad 局域网模式（`--lan --read-only-lan`）**：同一 Wi-Fi 下 iPad 浏览器打开即可专心监工，**刻意移除分 Agent 单聊/遥控面板**，避免界面冗杂。
- **PWA 桌面/平板化**：支持 Mac Safari「添加到程序坞」、Chrome/Edge「安装应用」与 iPad Safari「添加到主屏幕」，获得独立应用窗口体验。
- **真实派单执行器（`dispatch --exec`）**：内置可配置命令模板（默认 `codex exec`，默认仅打印干跑、加 `--run --wait --verify-cmd` 真实调度，不走 shell、不转发凭据），完整驱动 `queued → running → done_unverified → verified` 状态链并自动做 SHA-256 验真、点亮星盘派单/回执光流。
- **可选只读本机会话采集（`collect --once / --watch`）**：默认关闭，显式开启后仅统计标准 `~/.codex/sessions` 的活跃文件数量与修改时间（**不读对话正文、不读凭据、对外零路径泄露、不编造额度**），让实盘星盘自然长出活跃卫星。
- **重要项目「防省过头」直请顾问开关**：针对你在意的重点项目，可通过 `python3 -m tribody status --priority critical`、`routing.must_consult_projects` 与 `gate --override` 强制请顾问把关，并在 5h 账本透明记录 `override=true`。

---

## 其他平台能力与补充说明

上方已提供 **一句话 Agent 配置入口**；若你想手动启动或了解更多引导细节，见下方脚本与 [docs/AGENT_START.md](docs/AGENT_START.md)。

---

## 手动快速启动（零第三方依赖）

基础监工台仅需 **Python 3.10+**（纯标准库 + 零构建浏览器 Canvas/SVG），支持 macOS、Linux、Windows 与 iPad 浏览器。

### macOS / Linux

```bash
git clone https://github.com/AFangTeam/TriBody-Agents.git
cd TriBody-Agents
bash scripts/setup.sh

# 立即以演示模式启动，抢先体验完整 3D 星盘与仿菜单栏下拉
bash scripts/start.sh --demo

# 启动实盘工作区，并开启 iPad 局域网只读监工
bash scripts/start.sh --lan --read-only-lan
```

### Windows（推荐双击 `.cmd` 或 PowerShell）

解压或克隆仓库后，可直接**双击** `scripts\setup.cmd` 初始化、`scripts\start-demo.cmd` 一键打开演示版（或 `scripts\start.cmd` 启动实盘并自动打开浏览器）；也可在 PowerShell 中运行：

```powershell
git clone https://github.com/AFangTeam/TriBody-Agents.git
cd TriBody-Agents
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start.ps1 -Demo -Open

# 局域网 / iPad 只读监工（请在 Windows Defender 防火墙中仅允许 Python 通过专用网络）
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start.ps1 -Lan -ReadOnlyLan -Open
```

> **Windows 使用提示**：`setup.ps1` / `start.ps1` 会自动跳过微软商店 `WindowsApps` 空壳桩；访问本机地址后可在 **Edge / Chrome** 地址栏右侧点击「安装应用」作为独立窗口使用（非 Mac 设备命令面板快捷键为 `Ctrl+K`）。

### 或直接下载最新 Release 压缩包

不用 git 也可以在 [Latest Release](https://github.com/AFangTeam/TriBody-Agents/releases/latest) 直接下载 `TriBody-Agents.zip`（Windows 解压后直接双击 `scripts\setup.cmd` 与 `scripts\start.cmd` 即可）：

```bash
curl -fL -o TriBody-Agents.zip https://github.com/AFangTeam/TriBody-Agents/releases/latest/download/TriBody-Agents.zip
unzip TriBody-Agents.zip
cd TriBody-Agents
bash scripts/setup.sh
bash scripts/start.sh
```

在浏览器打开：
- **大页面 AI 监工台网页 App：** <http://127.0.0.1:8765/>
- **副屏 / iPad 全屏 3D 星盘 HUD：** <http://127.0.0.1:8765/orbit>
- **独立弹出小窗：** <http://127.0.0.1:8765/widget>

---

## 验证实盘

开启后检查额度卡片下方的 `agy` 来源和同步时间。下次用 Antigravity 跑一个多步骤任务时，观察对应模型的星球从运行中回到空闲。终端运行 `python3 -m tribody status` 可以查看按同一份额度计算的路由建议。

不使用 Antigravity 时，可以通过 [CLI、HTTP 和投递箱](docs/TELEMETRY_API.md) 接入自己的数据源。仅想体验界面时请选择演示模式。

---

## 能力与验证边界

| 模块 | 状态 | 说明 |
|---|---|---|
| 本地 Python 3.10+ 服务、CLI、动态路由、关口账本与投递箱采集 | 已实现并通过测试 | 通过 `unittest`、`scripts/verify_setup.py` 与 `scripts/verify_release_install.py` 验证（多平台 VM 模板见 [docs/desktop-vm.yml](docs/desktop-vm.yml)）。 |
| 大页面监工台、3D 星盘与卫星、仿菜单栏下拉与 PWA | 已实现并通过真实浏览器验证 | 无头 Chrome 桌面 + 窄屏 8 项验收零报错，纯原生 HTML/CSS/Canvas/SVG，零 CDN 依赖。 |
| iPad / 局域网只读监工（`--lan --read-only-lan`） | 已实现并通过测试 | 开启只读后远端可自由监工，写操作统一返回 `HTTP 403`。 |
| 隐私与个人规则隔离 | 已通过自动审计 | 内置 `scripts/privacy_audit.py` 自动扫描；本地 `data/` 默认忽略不提交。 |
| Windows 云端 VM 深度全链路实测（Server 2022 / 2025） | 已通过 4 平台 CI 深度实测 | 已启用 [.github/workflows/desktop.yml](.github/workflows/desktop.yml)，在 `windows-2022`（Python 3.11）与 `windows-2025`（Python 3.13）实跑通过：`setup.ps1`/`setup.cmd`、单元测试、[verify_windows_e2e.py](scripts/verify_windows_e2e.py) 4 项深度 E2E（真实 `start.cmd` 启停与无锁删目录、无 `PYTHONUTF8` 中文路径 CLI 全流程、`.cmd`/`.ps1` 执行器与异步无锁、NTFS 4 线程并发投递箱）、ZIP 干净安装及 Playwright **Chromium + Microsoft Edge** 渲染/PWA 验收（同矩阵覆盖 `macos-latest` 与 `ubuntu-latest`）。 |
| Antigravity 自动采集 | macOS 已联调真实 CLI | Windows CI 使用模拟额度与会话记录，Windows 桌面真实账号待实测。 |
| 物理 Windows 10/11 桌面真机与真实 `codex` CLI 联调 | 待用户真机验收 | 云端 Server VM 已跑通全部自动化与真实 Edge 链路；本机真实 `codex` CLI 交互与物理机 Windows Defender 局域网弹窗仍待物理机实测确认。 |
| 单 Agent 直聊面板与原生桌面菜单栏程序 | 刻意不包含 | 专注零权限网页 App 与纯监工体验，不向 Mac/Windows 申请额外系统权限。 |

---

## 参与贡献与开源许可

欢迎提交 Issue 或 PR，详见 [CONTRIBUTING.md](CONTRIBUTING.md) 与 [CHANGELOG.md](CHANGELOG.md)。

本项目采用 [MIT License](LICENSE) 开源许可 © 2026 AFangTeam。
