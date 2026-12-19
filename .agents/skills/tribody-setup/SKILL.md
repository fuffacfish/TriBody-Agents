---
name: tribody-setup
description: Set up TriBody with a read-only environment probe, one subscription question and verified Cockpit handoff.
---

# TriBody setup

Follow the [Setup guide (Chinese)](../../../docs/AGENT_START.md) from the repository root. On macOS or Linux, `python3` can replace `python`.

## Probe and confirm subscriptions

1. Run `python -m tribody probe --json` first. The probe is read-only. Do not infer a subscription tier from file presence or ask for credentials.
2. Use the [short interview](../../../docs/WORKFLOW_INTERVIEW.md) to ask once for the Gemini and Codex tiers. Skip known answers and honor existing approval rules. Codex Pro automatically selects Astra 6.3. Only Codex Plus users choose between Sol and Astra 6.3.

## Configure and generate workspace rules

Run `python -m tribody configure --help` to confirm the options supported by the installed CLI. Run one matching command:

```sh
python -m tribody configure --codex-tier pro --gemini-tier plus
python -m tribody configure --codex-tier plus --gemini-tier pro --executor-profile sol
python -m tribody configure --codex-tier plus --gemini-tier plus --executor-profile astra63
```

Wait for the Codex tier before configuring. Omit `--gemini-tier` if the Gemini tier is unknown. Add `--enable-antigravity` only with the user's explicit consent.

Run `python -m tribody status --json` to check `executor_profile` and `hub_provider`. Check the saved subscription tiers under `workflow_profile.subscriptions` in the local data directory's `config.json`.

Generate workspace rules from the [workspace rules template](../../../templates/AGENTS_SNIPPET.template.md) using the current [AGENTS.md](../../../AGENTS.md) and actual configuration. Preserve existing workspace rules and global instructions.

## Verify and launch the Cockpit

1. Run `python -m tribody lane install-hook` to install the pre-push hook.
2. Run `python scripts/verify_setup.py`.
3. Start the Cockpit with `.\scripts\start.cmd` in Windows PowerShell or `bash scripts/start.sh` on macOS or Linux.
4. Check the running Cockpit home page, `/orbit`, `/widget`, and `/api/state`. The default address is `http://127.0.0.1:8765/`. Verify and report demo data separately from live data. Report the configured profile, verification result, and URLs actually checked.

## Hub and advisor handoff

Use `hub_provider` from `python -m tribody status --json` to identify the Hub. Codex uses the Codex desktop app, Gemini uses Antigravity, and DeepSeek uses the DeepSeek Harness desktop app.

Consult Claude only with the user's explicit authorization. Keep routine coding, debugging, and raw repository access outside the consultation. Follow [AGENTS.md](../../../AGENTS.md) and the [Hub runbook](../../../docs/hub-runbook.md) for dispatch, verification, and advisor procedures.
