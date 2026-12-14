<p align="center">
  <img src="assets/tribody-icon.png" alt="TriBody Agents icon" width="112" height="112">
</p>

<h1 align="center">TriBody Agents</h1>

<p align="center">
  <a href="README.zh-CN.md">简体中文</a> · English
</p>

<p align="center">
  <strong>TriBody Agents</strong> · Talk to Gemini 4 Neon in Antigravity. Delegate work to Sol or Astra 6.3 and reserve Claude Opus for key decisions. Track quotas, handoffs and progress in the web Cockpit and 3D Orbit.
</p>

> **Language note:** The Web App opens in Simplified Chinese. Click **EN** in the top bar (or open `/?lang=en`) to switch the entire Cockpit and 3D Orbit to English at any time.

---

## Watch TriBody Agents in Action

[![Claude老被封？我搭了个三体AI系统 (Chinese audio)](assets/video/cover.jpg)](https://www.youtube.com/watch?v=JwBqrKzmcXE)

[Watch on YouTube](https://www.youtube.com/watch?v=JwBqrKzmcXE) · [Watch on Bilibili · 阿方EricFang](https://www.bilibili.com/video/BV1DCCqzSEJA/) · [Watch on Xiaohongshu](https://www.xiaohongshu.com/explore/6b195b4300000000130055fd)

By AFang EricFang. Video language: Chinese.

---

## One-Line Setup Prompts

No manual config needed—just copy one sentence to your Agent; every guardrail and setup step lives inside the repo for the Agent to read automatically:

- **For Antigravity**:
  ```text
  Set up TriBody Agents on this machine from https://github.com/AFangTeam/TriBody-Agents.
  ```
- **For Codex** (with how TriBody works):
  ```text
  Set up TriBody Agents from https://github.com/AFangTeam/TriBody-Agents (Hub splits & verifies, Codex does heavy lifting, Opus guards high-bar gates).
  ```

<details>
<summary>Three-step protocol for setup agents</summary>

1. Read [AGENTS.md](AGENTS.md) and [the onboarding guide](docs/AGENT_START.md). Run `python3 -m tribody probe --json`. Sign-in hints cannot identify a plan.
2. [Ask once](docs/WORKFLOW_INTERVIEW.md) for the Gemini and Codex tiers (Plus or Pro). Keep safety defaults. Select Astra automatically for Codex Pro. Offer Sol or Astra only for Plus.
3. Run `python3 -m tribody configure` with the answers, generate workspace rules, run `python3 scripts/verify_setup.py` and launch the Cockpit. Sync is opt-in. Close with the three usage lines above and one line of verified URLs.

Profiles guide agent dispatch. The default runner uses local Codex settings. Verify the actual model and tools separately.

</details>

Guides: [Onboarding Protocol](docs/AGENT_START.md) · [Plan question](docs/WORKFLOW_INTERVIEW.md) · [Five Principles](docs/ARCHITECTURE.md) · [tribody-setup Skill](.agents/skills/tribody-setup/SKILL.md)

---

## How TriBody splits work

| Role | Model | Responsibility |
|---|---|---|
| Hub | Gemini 4 Neon | Handles all user dialogue in Antigravity, sets scope and visual direction, verifies results |
| Executor | GPT-6 Sol or GPT-6.3 Astra | Edits across files, debugs, processes data and tests. Returns ambiguous decisions to the Hub |
| Advisor | Claude Opus | Reviews visual direction or tone, major plan forks and disputes after two revisions. Text briefs ≤3KB only. No routine coding or repository browsing |

**Codex Pro gets Astra 6.3 automatically. Only Plus users choose.**

- **Sol 6.2** saves quota with one goal per ≤2KB brief and up to four rounds per thread.
- **Astra 6.3** works from a contract with an optional linked spec. It checks renders for 3D, UI and charts within a time limit and reviews video with native frames and audio. Reuse a thread for up to six rounds.

### Daily use

1. With the rules installed, give Gemini 4 Neon complex tasks in Antigravity for automatic, quota-aware TriBody routing.
2. To invoke it explicitly, tell Neo “Use TriBody multi-agent collaboration.”
3. Name the stage for Claude Opus review upfront or use `--priority critical`.

---

## Automatic Antigravity quotas and activity

Since v0.5.0, **enable auto-sync once**. You can skip the sample quota commands, dispatches and JSON inbox.

1. [Download and extract the latest ZIP](https://github.com/AFangTeam/TriBody-Agents/releases/latest/download/TriBody-Agents.zip). Sign in to the Antigravity CLI on the same computer and check that `agy usage --json` reports quota.
2. Start **Live Mode** with `scripts\start.cmd` on Windows or `bash scripts/start.sh` on macOS and Linux. The server requires Python 3.10+.
3. In the [local Cockpit](http://127.0.0.1:8765/?lang=en), select **Enable auto-sync** above the rings. The first reading takes a few seconds. TriBody remembers your choice across restarts.

Every minute, TriBody checks Gemini and the **shared Claude/GPT pool**. Each ring shows the lower remaining percentage across the five-hour and weekly windows. Active sessions light up their model’s planet automatically. A short turn may finish before model metadata appears. Missing data stays unknown.

This switch covers Antigravity. Standalone Claude Code, Codex quota and handoff arcs have separate sources. [Upgrade, troubleshooting and privacy](docs/TELEMETRY_API.md#antigravity)

---

## Live Preview

Screenshots use demo data.

### Full-Page Three-Body Cockpit (SVG Quota Rings + 3D Orbit + Active Tasks)
![TriBody Agents full-page dark view showing three SVG circular quota rings and the interactive 3D collaboration orbit](assets/screenshots/cockpit-dark.png)

### Zero-Permission Web-App Menu-Bar Dropdown (`M`)
No macOS Accessibility permissions, no Screen Recording prompts, and no native installer required. Click the compact 3-ring status pill in the top bar (or press `M`) to drop down a menu-bar-style HUD—or pop it out at `/widget`.

![TriBody Web-App Menu-Bar Dropdown Popover showing three mini quota rings, pending decision choices, and running task charge bars](assets/screenshots/menubar-dropdown.png)

### Fullscreen 3D Orbital HUD for Secondary Monitors & iPad (`/orbit`)
![TriBody Fullscreen 3D Orbital HUD with live side quota rings](assets/screenshots/orbit-fullscreen.png)

---

## Why TriBody Agents?

Running multiple AI models side by side usually creates two headaches: burning scarce top-tier model quota on routine chores, and losing track of which agent is actually working on what.

**TriBody Agents** organizes your AI stack into three clear roles—**Hub**, **Executor**, and **Advisor**—inside one lightweight, zero-dependency **Web App (PWA)**:

- **Full-Page Three-Body Cockpit (`/`)**: SVG circular quota rings with live burn rate, ETA & reset countdown, dynamic 3-track routing banner, pending human decisions, active task charge bars with timeline drawer, dispatch & receipt feed, scarce-advisor 5h gate ledger, token usage charts, and `Ctrl+K / ⌘K` command palette.
- **Interactive 3D Orbital Visualizer (`/orbit`)**: three optical-volume planets orbiting smoothly, pulsing activity rings, luminous Bezier light-stream handoffs (`Dispatch` / `Receipt` / `Consult`), and **3D orbiting Session Satellites** around each planet.
- **Zero-Permission Menu-Bar Dropdown (`M`) & Pop-Out Widget (`/widget`)**: get the exact compact menu-bar overview inside your browser or installed Web App without granting any macOS or Windows system permissions.
- **Supervision-First iPad / LAN Mode (`--lan --read-only-lan`)**: open the Cockpit or `/orbit` on an iPad on the same Wi-Fi to supervise progress—deliberately **without** per-agent direct-chat steering clutter.
- **Installable PWA**: use macOS Safari *Add to Dock*, Chrome/Edge *Install App*, or iPad Safari *Add to Home Screen* to run TriBody in its own standalone window.
- **Configurable Real Executor Runner (`dispatch --exec`)**: Ships a configurable command template (default `codex exec`; dry-run by default, add `--run --wait --verify-cmd` to execute without `shell=True` or credential forwarding), driving `queued → running → done_unverified → verified`, automatic SHA-256 verification, and live orbit handoff arcs.
- **Opt-In Metadata-Only Session Collector (`collect --once / --watch`)**: Off by default; when explicitly enabled, reads only file counts and `mtime` from `~/.codex/sessions` (**never reads transcripts, never exposes local paths, never fabricates quotas**) so live planets naturally orbit real active satellites.
- **Critical-Project Advisor Override**: For high-stakes projects you care deeply about, use `--priority critical`, `routing.must_consult_projects`, and `gate --override` so budget-saving rules never over-optimize away Advisor review (logged transparently with `override=true`).

---

## Manual Quickstart & Details

Use the **one-line setup prompts** above to have your agent check your plans and configure TriBody for you—or launch manually below.

---

## Manual Quickstart (Zero External Dependencies)

The base server requires **Python 3.10+** only (pure Python standard library + zero-build browser Canvas/SVG). Works on macOS, Linux, Windows, and iPad browsers.

### macOS / Linux

```bash
git clone https://github.com/AFangTeam/TriBody-Agents.git
cd TriBody-Agents
bash scripts/setup.sh

# Preview immediately with live-animated 3D Demo telemetry
bash scripts/start.sh --demo

# Start live workspace with read-only iPad / LAN supervision
bash scripts/start.sh --lan --read-only-lan
```

### Windows (One-Click `.cmd` or PowerShell)

After cloning or extracting the ZIP, you can **double-click** `scripts\setup.cmd` to initialize and `scripts\start-demo.cmd` to launch Demo Mode in your browser (`scripts\start.cmd` starts Live Mode and auto-opens the browser), or run from PowerShell:

```powershell
git clone https://github.com/AFangTeam/TriBody-Agents.git
cd TriBody-Agents
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start.ps1 -Demo -Open

# Read-only LAN / iPad supervision (allow Python on Private networks only in Windows Defender Firewall)
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start.ps1 -Lan -ReadOnlyLan -Open
```

> **Windows Notes**: `setup.ps1` and `start.ps1` automatically skip Microsoft Store `WindowsApps` stub shims. In **Edge / Chrome**, click **Install App** in the address bar for a standalone window (non-Apple platforms automatically show `Ctrl+K` for the command palette).

### Or Download the Latest Release ZIP

You can also grab `TriBody-Agents.zip` directly from [Latest Release](https://github.com/AFangTeam/TriBody-Agents/releases/latest) without git (on Windows, extract and double-click `scripts\setup.cmd` then `scripts\start.cmd`):

```bash
curl -fL -o TriBody-Agents.zip https://github.com/AFangTeam/TriBody-Agents/releases/latest/download/TriBody-Agents.zip
unzip TriBody-Agents.zip
cd TriBody-Agents
bash scripts/setup.sh
bash scripts/start.sh
```

Open in your browser (append `?lang=en` for English immediately):
- **Full AI Cockpit Web App:** <http://127.0.0.1:8765/?lang=en>
- **Fullscreen 3D Orbit HUD (secondary monitor / iPad):** <http://127.0.0.1:8765/orbit?lang=en>
- **Pop-Out Mini HUD:** <http://127.0.0.1:8765/widget?lang=en>

---

## Verify Live Mode

Check for the `agy` source and last sync time below the rings. During your next multi-step Antigravity task, watch the corresponding planet switch to running and back to idle. Run `python3 -m tribody status --lang en` to see routing based on the same quota snapshot.

For other providers, use the [CLI, HTTP or inbox adapters](docs/TELEMETRY_API.md). For sample data, use Demo Mode.

---

## Capability & Verification Boundary

| Area | Status | Notes |
|---|---|---|
| Local Python 3.10+ server, CLI, routing, gate ledger & inbox collector | Built & tested | Verified via `unittest`, `scripts/verify_setup.py`, and `scripts/verify_release_install.py` (Desktop VM workflow template in [docs/desktop-vm.yml](docs/desktop-vm.yml)). |
| Full-page Cockpit, 3D Orbit + Session Satellites, Menu-Bar Dropdown & PWA | Built & browser-verified | Verified in headless Chrome (desktop + narrow viewport, zero console/page errors). |
| iPad / LAN read-only supervision (`--lan --read-only-lan`) | Built & tested | Localhost writes allowed, non-loopback writes blocked (`HTTP 403`) when `--read-only-lan` is enabled. |
| Privacy & personal-rule isolation | Audited | Automated check via `scripts/privacy_audit.py`; runtime `data/` is gitignored. |
| Windows Cloud VM Deep E2E (Server 2022 / 2025) | Verified on 4-OS CI | [.github/workflows/desktop.yml](.github/workflows/desktop.yml) passes on `windows-2022` (Python 3.11) and `windows-2025` (Python 3.13): `setup.ps1`/`setup.cmd`, unit tests, all 4 deep E2E suites in [verify_windows_e2e.py](scripts/verify_windows_e2e.py) (real `start.cmd` service lifecycle & unlocked cleanup, Chinese-path CLI without `PYTHONUTF8`, `.cmd`/`.ps1` + async executors, 4-thread NTFS inbox stress), clean ZIP install, and Playwright **Chromium + Microsoft Edge** PWA/rendering suite (alongside `macos-latest` and `ubuntu-latest`). |
| Antigravity auto-sync | Live CLI tested on macOS | Windows CI uses synthetic account and session fixtures. Native Windows desktop accounts still need verification. |
| Physical Windows 10/11 & live `codex` CLI integration | Pending physical device verification | All automated flows and headless Edge are verified on Windows Server VMs; real-world `codex` CLI execution and interactive Windows Defender LAN prompts remain to be confirmed on a physical Windows PC. |
| Per-agent direct-chat steering & native OS menu-bar binaries | Intentionally excluded | Kept strictly supervision-first and zero-permission across macOS, Windows, Linux, and iPadOS. |

---

## Contributing & License

Contributions are welcome—see [CONTRIBUTING.md](CONTRIBUTING.md) and [CHANGELOG.md](CHANGELOG.md).

[MIT License](LICENSE) © 2026 AFangTeam.
