<p align="center">
  <img src="assets/tribody-icon.png" alt="TriBody Agents 图标" width="112" height="112">
</p>

<h1 align="center">TriBody Agents（三体 Agent 监工台）</h1>

<p align="center">
  简体中文 · <a href="README.md">English</a>
</p>

<p align="center">
  <strong>TriBody Agents</strong> · 本地多 Agent 协作监工台。手动选择主控，独立派单，在网页驾驶舱和 3D 星盘查看进度、额度与回执。
</p>

---

## 快速安装与本机演示

1. 安装 **Python 3.10+**。想先体验，可[下载源码 ZIP](https://github.com/fuffacfish/TriBody-Agents/archive/refs/heads/master.zip)，解压后进入包含 `scripts` 的目录。要参与开发，可运行 `git clone https://github.com/fuffacfish/TriBody-Agents.git`，再运行 `cd TriBody-Agents`。
2. **Windows** 首次双击 `scripts\setup.cmd` 初始化，完成后双击 `scripts\start-demo.cmd`。**macOS / Linux** 首次运行 `bash scripts/setup.sh`，再运行 `bash scripts/start.sh --demo`。
3. 保持终端开启，打开[监工台](http://127.0.0.1:8765/)或 [3D 星盘](http://127.0.0.1:8765/orbit)。默认仅限本机访问。在终端按 `Ctrl+C` 停止演示。

源码不含原用户的个人设置或账号。演示使用示例数据。要执行 AI 任务，需自行安装、登录对应客户端并授权使用。启动实盘时，Windows 双击 `scripts\start.cmd`，macOS / Linux 运行 `bash scripts/start.sh`。

## 视频演示

[在 YouTube 观看](https://www.youtube.com/watch?v=JwBqrKzmcXE) · [在 B 站观看 · 阿方EricFang](https://www.bilibili.com/video/BV1DCCqzSEJA/) · [在小红书观看](https://www.xiaohongshu.com/explore/6b195b4300000000130055fd)

本项目衍生自 [AFangTeam/TriBody-Agents](https://github.com/AFangTeam/TriBody-Agents)。感谢上游作者阿方 EricFang，以上中文演示由他制作。

---

## 一句话交给你的 Agent 配置

复制下面一句给你的 Agent。

- **交给 Antigravity**
  ```text
  帮我按照 https://github.com/fuffacfish/TriBody-Agents 配置三体多 Agent 系统。
  ```
- **交给 Codex**
  ```text
  帮我按照 https://github.com/fuffacfish/TriBody-Agents 配置三体多 Agent 系统。
  ```

<details>
<summary>给配置 Agent 的步骤</summary>

1. 阅读 [AGENTS.md](AGENTS.md) 和[首次安装指南](docs/AGENT_START.md)，运行 `python -m tribody probe --json`。
2. 确认用户的订阅和工作流，用 `python -m tribody configure --help` 核对参数，只运行匹配的命令。Codex Pro 可用 `python -m tribody configure --codex-tier pro`。Plus 改用 `--codex-tier plus`，并按用户选择加上 `--executor-profile sol` 或 `--executor-profile astra63`。
3. 运行 `python scripts/verify_setup.py`，启动监工台。自动采集需主动开启。

</details>

配套文档：[首次安装指南](docs/AGENT_START.md) · [订阅提问](docs/WORKFLOW_INTERVIEW.md) · [五大协同原则](docs/ARCHITECTURE.md) · [tribody-setup Skill](.agents/skills/tribody-setup/SKILL.md)

---

## 主控、执行星与顾问

在监工台手动切换主控后，从对应入口开始新任务。

| 主控 | 对话入口 |
|---|---|
| Gemini | Antigravity |
| Codex | Codex 桌面端 |
| DeepSeek | DeepSeek Harness 桌面端，在本仓库中新建对话并手动选模 |

切换主控仅影响新任务。执行模式独立设置，本机 DeepSeek API 余额与桌面端账户可能不同。

| 执行模式 | simple | normal | complex | expert |
|---|---|---|---|---|
| Codex | GPT-6.2 Sol medium | GPT-6.3 Astra low | GPT-6.3 Astra medium | GPT-6.3 Astra high |
| Gemini | Neon low | Neon medium | Neon high | Neon xhigh |
| DeepSeek DSH（手动选择） | low | high | max | max |

**Auto** 只在 Codex 和 Gemini 之间按额度路由。DeepSeek DSH 默认使用 `DeepSeek-V4.1-Flash`，通过 `/user/balance` 轮询 API 余额，从前后余额差值记录费用，并汇总 DSH 回报的多步 Token。

**Claude 顾问**经用户明确授权即可随时咨询，无次数或额度百分比限制，每次照常登记顾问台账。

### 统一主控记忆

追加式决策日志支持 `tribody memory context`、`search`、`add` 和 `retire`。派单时，共用流程将有效置顶的全局与项目卡片自动注入执行星简报。个人偏好仅供主控读取。

### 工作通道与验收

独立复核和重试都使用原任务号。新单常规风险各难度均按需复核。指定 `--blind-review` 或旧版复杂、攻坚须一次盲审，对照可选。见[协作摘要、小样暂停和纠错示例](docs/operations/workflow.md)。高风险（L3 或显式升档）须独立盲审一次，再用新会话对照一次。用 `dispatch --role reviewer --task-id <原任务号>` 派出复核，用 `review-show <原任务号>` 查阅意见。主控逐项回应后只验收、结单一次。详见[复核流程](docs/operations/review.md)。

`lane` 独立于执行器与复杂度。`auto` 按任务规模选通道，`quick` 用 `tribody quick-check` 登记快修检查，`task` 独立派单并进行定向检查，`release` 执行封版检查。仅在 Git 克隆的仓库中用 `python -m tribody lane install-hook` 安装预推送钩子，自动运行封版检查中的测试、安装校验和隐私检查。ZIP 解压目录没有 `.git`，跳过此步。成果验收等级分为 L0 原型、L1 基础、L2 精细和 L3 完整。

新版主仓快照默认跳过顶层 `projects/`。主仓依赖独立项目时，在执行预演、锁定计划和正式运行时都加 `--snapshot-dependency projects/alpha`，多个项目逐个声明。复核和绑定回执沿用执行范围。子项目仅覆盖自身。声明不增加权限。详见[快照范围与兼容约定](docs/hub-runbook.md#快照范围与兼容约定)。

---

## 自动同步 Antigravity 额度和忙闲

从 v0.5.0 起，**只需开启一次**。旧版示例里的手填额度、派单和投递箱都可以跳过。

1. 按下方说明克隆仓库或下载源码 ZIP。在同一台电脑登录 Antigravity CLI，用 `agy usage --json` 确认能查到额度。TriBody 采集时会禁用 `agy` 自动更新。
2. 启动**实盘**。Windows 双击 `scripts\start.cmd`，macOS / Linux 运行 `bash scripts/start.sh`。首次使用需安装 Python 3.10+。
3. 在[本机监工台](http://127.0.0.1:8765/)的额度环上方点 **开启自动采集**。首次查询需要几秒。以后启动实盘就会自动同步。

每分钟查询 Gemini 和 **Claude/GPT 共享池**，额度环取 5 小时和周额度中余量较低的一项。星球依据本机正在运行的会话和当前模型亮起，结束后回到空闲，无需安装 hook。很短的请求可能在模型信息可读前结束。读不到时显示未知。

此开关只接入 Antigravity。独立 Claude Code、Codex 额度和跨模型派单连线另有数据源。[升级、排查和隐私说明](docs/TELEMETRY_API.md#antigravity)

---

## 界面实景

启动演示模式后，可打开以下本机页面。

### 大页面三体监工台（SVG 圆形额度环 + 3D 星盘 + 正在分发的任务）
[打开监工台](http://127.0.0.1:8765/)

### 网页版「仿菜单栏下拉窗」（按 `M` 一键展开，免系统权限）
无需安装原生 Mac/Windows 客户端，无需申请辅助功能或录屏权限。点击顶栏三环胶囊（或按 `M`）即可展开与桌面菜单栏同款的紧凑下拉面板，也支持在 `/widget` 独立弹出。

[打开独立小窗](http://127.0.0.1:8765/widget)

### 副屏与 iPad 全屏 3D 星盘 HUD（`/orbit`）
[打开 3D 星盘](http://127.0.0.1:8765/orbit)

---

## 驾驶舱与桌面启动器

- **监工台（`/`）**将主控切换收进紧凑控制条。任务卡显示所处阶段与实际耗时。近期执行消耗将「额度消耗」和「Token 消耗」分列，额度列显示 DeepSeek 费用或订阅池窗口变化，缺少数据时对应单元格留空。Token 用量图按公司汇总。
- **3D 星盘（`/orbit`）**显示模型活动与派单、回执、咨询。按 `Ctrl+滚轮` 缩放。按 `M` 打开监工台的小窗，也可直接访问 `/widget`。
- **Windows 桌面启动器**可用 `pythonw desktop.pyw` 启动，`pythonw desktop.pyw --lan` 为新启动的服务开启局域网访问。只读监工使用 `python -m tribody serve --lan --read-only-lan`，或用下方的启动脚本。服务端对允许的远程控制请求执行 `Host` 和 `Origin` 校验。

---

## 手动快速启动（零第三方依赖）

基础监工台仅需 **Python 3.10+**（纯标准库 + 零构建浏览器 Canvas/SVG），支持 macOS、Linux、Windows 与 iPad 浏览器。

使用 ZIP 时，在解压后的源码目录打开终端，跳过 `git clone` 和 `cd` 两行。切换模式前先按 `Ctrl+C` 停止演示。两组示例最后的局域网命令均为可选项，仅在需要同一网络的其他设备查看监工台时运行。

### macOS / Linux

```bash
git clone https://github.com/fuffacfish/TriBody-Agents.git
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
git clone https://github.com/fuffacfish/TriBody-Agents.git
cd TriBody-Agents
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start.ps1 -Demo -Open

# 局域网 / iPad 只读监工（请在 Windows Defender 防火墙中仅允许 Python 通过专用网络）
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start.ps1 -Lan -ReadOnlyLan -Open
```

> **Windows 使用提示**：`setup.ps1` 和 `start.ps1` 会跳过所有 `WindowsApps` 路径。建议从 python.org 安装独立版 Python 3.10+ 并加入 `PATH`。如果只有微软商店版，先确认 `python --version` 显示 3.10 或更高版本，再从解压根目录直接运行 `python -m tribody init`，然后运行 `python -m tribody serve --demo`（演示）或 `python -m tribody serve`（实盘）。访问本机地址后可在 **Edge / Chrome** 地址栏右侧点击「安装应用」作为独立窗口使用（非 Mac 设备命令面板快捷键为 `Ctrl+K`）。

### 下载源码 ZIP

在 [GitHub 仓库](https://github.com/fuffacfish/TriBody-Agents) 选择 **Code → Download ZIP**。解压后进入源码目录，运行上方对应平台的初始化与启动脚本。

在浏览器打开：
- **大页面 AI 监工台网页 App：** <http://127.0.0.1:8765/>
- **副屏 / iPad 全屏 3D 星盘 HUD：** <http://127.0.0.1:8765/orbit>
- **独立弹出小窗：** <http://127.0.0.1:8765/widget>

---

## 验证实盘

开启后检查额度卡片下方的 `agy` 来源和同步时间。下次用 Antigravity 跑一个多步骤任务时，观察对应模型的星球从运行中回到空闲。终端运行 `python3 -m tribody status` 可以查看按同一份额度计算的路由建议。

不使用 Antigravity 时，可以通过 [CLI、HTTP 和投递箱](docs/TELEMETRY_API.md) 接入自己的数据源。仅想体验界面时请选择演示模式。

---

## 本地验证

运行 `python scripts/verify_setup.py` 检查配置和监工台基本功能，运行 `python scripts/privacy_audit.py` 检查隐私。演示模式使用独立的示例数据。

---

## 参与贡献与开源许可

欢迎提交 Issue 或 PR，详见 [CONTRIBUTING.md](CONTRIBUTING.md) 与 [CHANGELOG.md](CHANGELOG.md)。

本项目采用 [MIT License](LICENSE) 开源许可 © 2026 AFangTeam。
