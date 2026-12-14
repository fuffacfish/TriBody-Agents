# Set up TriBody in three steps

Gemini 4 Neon (Neo) in Antigravity is always the user-facing Hub. It owns intent,
boundaries, aesthetic choices and acceptance. Sol or Astra executes. Reserve Claude
Opus for `visual_or_tone`, `major_plan_fork` and `rework_arbitration` after two
failed revisions. Send at least two options in <=3KB of text. No routine code,
debugging or raw repository reads.

## 1. Probe before writing

Run `python3 -m tribody probe --json`. Report missing tools briefly. A Codex
sign-in hint only means a file exists. Gemini sign-in means usage was observed.
Neither indicates a subscription. Never request credentials or invent quotas.

## 2. Ask once

Use [the short question](WORKFLOW_INTERVIEW.md). Keep current approval rules.
Codex Pro selects Astra 6.3 automatically. Only Plus needs the Sol/Astra choice.
Wait for missing answers before writing. Skip questions already answered.

## 3. Configure, verify and hand off

Run **one** matching command, substituting the actual Gemini tier. Omit
`--gemini-tier` if unknown. Add `--enable-antigravity` only on explicit opt-in.

```sh
python3 -m tribody configure --codex-tier pro --gemini-tier plus
python3 -m tribody configure --codex-tier plus --gemini-tier pro --executor-profile sol
python3 -m tribody configure --codex-tier plus --gemini-tier plus --executor-profile astra63
```

Check `python3 -m tribody status --json` for the chosen profile. Render
[workspace rules](../templates/AGENTS_SNIPPET.template.md) with the saved models,
thresholds and approval boundaries. Install within the authorized workspace,
preserving existing rules. Never overwrite global instructions. Profile settings
guide the agent. Verify model availability and tool support before dispatch,
since the default command still uses the local Codex CLI settings.

Run `python3 scripts/verify_setup.py` for an isolated smoke test. Start Live Mode
with `bash scripts/start.sh` (Windows: `scripts\start.cmd`). Check the actual
Cockpit, `/orbit`, `/widget` and `/api/state` at the configured host and port
(default `http://127.0.0.1:8765/`). For opted-in sync, verify both Antigravity
status fields and real sources using [telemetry checks](TELEMETRY_API.md#antigravity).
Keep demo readings separate. Report any missing integration.

Close in four short lines in the user's language:

1. Give Gemini 4 Neon complex work in Antigravity for automatic, quota-aware TriBody routing.
2. To request it explicitly, tell Neo “Use TriBody multi-agent collaboration.”
3. Name the stage for Claude Opus upfront or use `--priority critical`.
4. Give the selected profile, verification result and only the URLs checked.
