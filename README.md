<p align="center">
  <img src="assets/tribody-icon.png" alt="TriBody Agents icon" width="112" height="112">
</p>

<h1 align="center">TriBody Agents</h1>

<p align="center">
  <a href="README.zh-CN.md">简体中文</a> · English
</p>

<p align="center">
  <strong>TriBody Agents</strong> · A local Cockpit for AI collaboration. Choose your Hub, delegate to an Executor, and track tasks, quotas, and receipts in the browser and 3D Orbit.
</p>

> **Language note:** The Web App opens in Simplified Chinese. Click **EN** in the top bar (or open `/?lang=en`) to switch the entire Cockpit and 3D Orbit to English at any time.

---

## Quick start with demo data

1. Install **Python 3.10+**. To try TriBody, [download the source ZIP](https://github.com/fuffacfish/TriBody-Agents/archive/refs/heads/master.zip), extract it and open the folder containing `scripts`. For development, use `git clone https://github.com/fuffacfish/TriBody-Agents.git` and `cd TriBody-Agents` instead.
2. **Windows** — double-click `scripts\setup.cmd` once, then `scripts\start-demo.cmd`. **macOS / Linux** — run `bash scripts/setup.sh` once, then `bash scripts/start.sh --demo`.
3. Keep the terminal open and visit the [Cockpit](http://127.0.0.1:8765/?lang=en) or [3D Orbit](http://127.0.0.1:8765/orbit?lang=en). By default only this computer can connect. Press `Ctrl+C` in the terminal to stop the demo.

The download contains no personal settings or accounts. Demo Mode uses sample data. To run AI tasks, install and sign in to your own clients and authorize their use. For Live Mode, start `scripts\start.cmd` on Windows or run `bash scripts/start.sh` on macOS / Linux.

## Watch TriBody Agents in Action

[Watch on YouTube](https://www.youtube.com/watch?v=JwBqrKzmcXE) · [Watch on Bilibili · 阿方EricFang](https://www.bilibili.com/video/BV1DCCqzSEJA/) · [Watch on Xiaohongshu](https://www.xiaohongshu.com/explore/6b195b4300000000130055fd)

This project is derived from [AFangTeam/TriBody-Agents](https://github.com/AFangTeam/TriBody-Agents). Thanks to upstream author 阿方 EricFang, who created the Chinese-language demo above.

---

## One-Line Setup Prompts

Copy a prompt to your Agent.

- **For Antigravity**
  ```text
  Set up TriBody Agents on this machine from https://github.com/fuffacfish/TriBody-Agents.
  ```
- **For Codex**
  ```text
  Set up TriBody Agents from https://github.com/fuffacfish/TriBody-Agents.
  ```

<details>
<summary>Setup steps for agents</summary>

1. Read [AGENTS.md](AGENTS.md) and the [Setup guide (Chinese)](docs/AGENT_START.md), then run `python -m tribody probe --json`.
2. Confirm the user's plans and workflow. Check `python -m tribody configure --help` and run only the matching command. For Codex Pro, use `python -m tribody configure --codex-tier pro`. For Plus, use `--codex-tier plus` and add either `--executor-profile sol` or `--executor-profile astra63` as chosen by the user.
3. Run `python scripts/verify_setup.py` and launch the Cockpit. Auto-sync is opt-in.

</details>

Guides: [Setup guide (Chinese)](docs/AGENT_START.md) · [Plan question](docs/WORKFLOW_INTERVIEW.md) · [Five Principles](docs/ARCHITECTURE.md) · [tribody-setup Skill](.agents/skills/tribody-setup/SKILL.md)

---

## Hub, Executor, and Advisor

Switch the Hub manually in the Cockpit, then start new tasks in the corresponding app.

| Hub | Chat entry point |
|---|---|
| Gemini | Antigravity |
| Codex | Codex Desktop |
| DeepSeek | DeepSeek Harness Desktop, with a new chat in this repository and manual model selection |

A Hub switch applies only to new tasks. Executor mode is configured independently. DeepSeek Desktop and the local API may use different accounts.

| Executor mode | simple | normal | complex | expert |
|---|---|---|---|---|
| Codex | GPT-6.2 Sol medium | GPT-6.3 Astra low | GPT-6.3 Astra medium | GPT-6.3 Astra high |
| Gemini | Neon low | Neon medium | Neon high | Neon xhigh |
| DeepSeek DSH (manual selection) | low | high | max | max |

**Auto** routes by quota between Codex and Gemini only. DeepSeek DSH defaults to `DeepSeek-V4.1-Flash`. TriBody polls `/user/balance`, records observed costs from balance changes, and totals the tokens DSH reports across steps.

**Claude** is available whenever the user explicitly authorizes a consultation, with no call or quota percentage cap. TriBody records each consultation in the advisor ledger.

### Unified Hub memory

The append-only decision journal supports `tribody memory context`, `search`, `add`, and `retire`. The common dispatch flow automatically injects active pinned global and project cards into Executor briefs. Personal preferences stay with the Hub.

### Work lanes and verification

Independent reviews and retries use the original task ID. New routine tasks at every complexity level allow optional review. Use `--blind-review` to require one blind review. Legacy complex and expert runs retain that requirement. See [stage notes, sample pauses and correction limits](docs/operations/workflow.md). High-risk runs require exactly one blind review followed by one comparison in a new session. Use `dispatch --role reviewer --task-id <ID>` and `review-show <ID>`, respond to each finding, then verify and close the original task once. See the [review workflow](docs/operations/review.md).

The `lane` setting is independent of Executor mode and complexity. `auto` selects a lane by scope, `quick` uses `tribody quick-check` to record quick-fix checks, `task` uses independent dispatch and targeted checks, and `release` requires release checks. In a Git clone, run `python -m tribody lane install-hook` to install the pre-push hook for automated release checks. Skip this step for ZIP downloads, which have no `.git` directory. Deliverable acceptance levels are L0 Prototype, L1 Basic, L2 Detailed and L3 Full.

New system snapshots skip the top-level `projects/` tree. To include a project, repeat `--snapshot-dependency projects/alpha` with each required name on the execution preview, `--prepare-plan` and `--run`. Review and bound receipts inherit that scope. Subprojects cover their own files. Declarations grant no permissions. See [snapshot scope and compatibility](docs/TELEMETRY_API.md#snapshot-scope) for standalone receipts, exclusions and legacy runs.

---

## Automatic Antigravity quotas and activity

Since v0.5.0, **enable auto-sync once**. You can skip the sample quota commands, dispatches and JSON inbox.

1. Clone the repository or download the source ZIP using the instructions below. Sign in to the Antigravity CLI on the same computer and check that `agy usage --json` reports quota. TriBody disables `agy` auto-update during polling.
2. Start **Live Mode** with `scripts\start.cmd` on Windows or `bash scripts/start.sh` on macOS and Linux. The server requires Python 3.10+.
3. In the [local Cockpit](http://127.0.0.1:8765/?lang=en), select **Enable auto-sync** above the rings. The first reading takes a few seconds. TriBody remembers your choice across restarts.

Every minute, TriBody checks Gemini and the **shared Claude/GPT pool**. Each ring shows the lower remaining percentage across the five-hour and weekly windows. Active sessions light up their model’s planet automatically. A short turn may finish before model metadata appears. Missing data stays unknown.

This switch covers Antigravity. Standalone Claude Code, Codex quota and handoff arcs have separate sources. [Upgrade, troubleshooting and privacy](docs/TELEMETRY_API.md#antigravity)

---

## Live Preview

With Demo Mode running, open these local views.

### Full-Page Three-Body Cockpit (SVG Quota Rings + 3D Orbit + Active Tasks)
[Open the Cockpit](http://127.0.0.1:8765/?lang=en)

### Zero-Permission Web-App Menu-Bar Dropdown (`M`)
No macOS Accessibility permissions, no Screen Recording prompts, and no native installer required. Click the compact 3-ring status pill in the top bar (or press `M`) to drop down a menu-bar-style HUD—or pop it out at `/widget`.

[Open the mini HUD](http://127.0.0.1:8765/widget?lang=en)

### Fullscreen 3D Orbital HUD for Secondary Monitors & iPad (`/orbit`)
[Open 3D Orbit](http://127.0.0.1:8765/orbit?lang=en)

---

## Cockpit and desktop launcher

- **Cockpit (`/`)** puts Hub switching in a compact control bar. Task cards show the stage and actual elapsed time. Recent runs have separate **Quota usage** and **Token usage** columns. Quota usage shows DeepSeek costs or subscription-window changes. Cells with missing data stay blank. Token charts group usage by company.
- **3D Orbit (`/orbit`)** shows model activity, dispatches, receipts, and consultations. Zoom with `Ctrl+wheel`. Press `M` in the Cockpit for a compact overview or open `/widget` directly.
- **Windows desktop launcher** starts with `pythonw desktop.pyw`. Use `pythonw desktop.pyw --lan` to enable LAN access when launching a new service. For read-only supervision, use `python -m tribody serve --lan --read-only-lan` or the startup scripts below. The server checks `Host` and `Origin` on permitted remote control endpoints.

---

## Manual Quickstart (Zero External Dependencies)

The base server requires **Python 3.10+** only (pure Python standard library + zero-build browser Canvas/SVG). Works on macOS, Linux, Windows, and iPad browsers.

If you extracted the ZIP, open a terminal in the extracted source folder and skip the `git clone` and `cd` lines. Stop the demo with `Ctrl+C` before starting another mode. The final LAN command in each example is optional and allows other devices on your network to view the Cockpit.

### macOS / Linux

```bash
git clone https://github.com/fuffacfish/TriBody-Agents.git
cd TriBody-Agents
bash scripts/setup.sh

# Preview immediately with live-animated 3D Demo telemetry
bash scripts/start.sh --demo

# Start live workspace with read-only iPad / LAN supervision
bash scripts/start.sh --lan --read-only-lan
```

### Windows (`.cmd` or PowerShell)

After cloning or extracting the ZIP, you can **double-click** `scripts\setup.cmd` to initialize and `scripts\start-demo.cmd` to launch Demo Mode in your browser (`scripts\start.cmd` starts Live Mode and auto-opens the browser), or run from PowerShell:

```powershell
git clone https://github.com/fuffacfish/TriBody-Agents.git
cd TriBody-Agents
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start.ps1 -Demo -Open

# Read-only LAN / iPad supervision (allow Python on Private networks only in Windows Defender Firewall)
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start.ps1 -Lan -ReadOnlyLan -Open
```

> **Windows Notes**: `setup.ps1` and `start.ps1` skip all `WindowsApps` paths. We recommend installing standalone Python 3.10+ from python.org and adding it to `PATH`. If you only have the Microsoft Store version, confirm that `python --version` reports 3.10 or later. From the extracted root folder, run `python -m tribody init`, then `python -m tribody serve --demo` (demo) or `python -m tribody serve` (live). In **Edge / Chrome**, click **Install App** in the address bar for a standalone window (non-Apple platforms automatically show `Ctrl+K` for the command palette).

### Download the source ZIP

On the [GitHub repository](https://github.com/fuffacfish/TriBody-Agents), select **Code → Download ZIP**. Extract it, open the source folder, and run the setup and start scripts for your platform.

Open in your browser (append `?lang=en` for English immediately):
- **Full AI Cockpit Web App:** <http://127.0.0.1:8765/?lang=en>
- **Fullscreen 3D Orbit HUD (secondary monitor / iPad):** <http://127.0.0.1:8765/orbit?lang=en>
- **Pop-Out Mini HUD:** <http://127.0.0.1:8765/widget?lang=en>

---

## Verify Live Mode

Check for the `agy` source and last sync time below the rings. During your next multi-step Antigravity task, watch the corresponding planet switch to running and back to idle. Run `python3 -m tribody status --lang en` to see routing based on the same quota snapshot.

For other providers, use the [CLI, HTTP or inbox adapters](docs/TELEMETRY_API.md). For sample data, use Demo Mode.

---

## Local verification

Run `python scripts/verify_setup.py` to check setup and core Cockpit behavior, and `python scripts/privacy_audit.py` to scan for privacy leaks. Demo Mode uses separate sample data.

---

## Contributing & License

Contributions are welcome—see [CONTRIBUTING.md](CONTRIBUTING.md) and [CHANGELOG.md](CHANGELOG.md).

[MIT License](LICENSE) © 2026 AFangTeam.
