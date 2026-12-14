# One setup question

1. Run `python3 -m tribody probe --json` first. File presence cannot establish a tier.
2. Ask once, omitting anything already known:

   > Which plans do you have for Gemini and Codex (Plus or Pro each)? Only for Codex Plus, pick Sol (6.2, saves quota) or Astra 6.3 (contract, visual and media checks).

   Codex Pro automatically gets Astra 6.3. Never ask Pro users to choose a model.
   If Codex is unknown, suggest Astra with Sol as an option and leave settings unchanged.
   Keep approval boundaries for destructive changes, publication, external messages,
   credentials and billing. Only clarify exceptions if needed. Auto-sync is opt-in.
3. Follow [configure and handoff](AGENT_START.md) with `python3 -m tribody configure`,
   generate rules, run `python3 scripts/verify_setup.py`, launch the Cockpit and close in four lines.

Always talk through Gemini 4 Neon in Antigravity. It sets intent and verifies
Sol or Astra work. Claude Opus only reviews `visual_or_tone`, `major_plan_fork`
and `rework_arbitration` via <=3KB text briefs. Keep routine work and raw repositories out.
