# Tailored Three-Body Agent Rules (Template)

> Generate **only after** the tier question and profile selection. Replace all `{{PLACEHOLDERS}}`.

## Role Mapping
- **Hub (`{{HUB_MODEL}}`)**: Gemini 4 Neon in Antigravity is the sole user contact. Lock intent, exclusions, aesthetic trade-offs and acceptance criteria before dispatch. Verify receipts.
- **Executor (`{{EXECUTOR_MODEL}}`)**: Heavy lifting — multi-file coding, write-run-fix loops, scripts, data, and automated verification.
- **Advisor (`{{ADVISOR_MODEL}}` · High Bar Only)**: Scarce senior consultant strictly for 3 high-leverage gates (`visual_or_tone`, `major_plan_fork`, `rework_arbitration`). **Never** assign routine coding, normal debugging, or raw source browsing to Advisor.

## What Goes Where (Multi-Agent Task Scope)
- **Track 0 (Hub Direct)**: Quick Q&A, copy/framing, or tiny edits (`<= 1` file, `<= 30` lines, no debug loops).
- **Track 1 (Local Compression)**: Compress large files/logs with a local script into `<= 2 KB` before any LLM reads them.
- **Track 2 (Multi-Agent Handoff → `{{EXECUTOR_MODEL}}`)**: Multi-file features, write-run-fix debug loops, `>3` file reads, data processing, or batch automation using the 4-part single-axis brief.

## Dispatch by routing.executor_profile

Automatically route complex requests through TriBody, including explicit requests
to Neo for multi-agent collaboration. Read `python3 -m tribody status --json`.

- **Sol (6.2 micro-brief)** — one axis per <=2KB brief, `high` effort. Start a fresh thread at 4 rounds or 1.5 MB of rollout, whichever comes first.
- **Astra 6.3 (contract)** — <=2KB brief plus optional `spec.md`, `high` by default. Start fresh at 6 rounds or 3 MB. Return ambiguous decisions to Gemini 4 Neon.
  For 3D, UI and charts, set a hard timeout before using `persistent`. Render, inspect with `view_image`, fix and recheck within the cap. Record evidence in `iteration_log.md`. For video use native frames and audio together, and listen to the native track for audio tasks. Report missing tools or timeouts.

## Dynamic Quota Guardrails & On-Demand Override
- Check `python3 -m tribody status` before major dispatches.
- Hub `< {{HUB_THIN_PCT}}%`: switch Hub to thin coordinator mode (intent, dispatch, receipt only).
- Executor `< {{EXECUTOR_RECOVERY_PCT}}%`: pause heavy dispatches and handle small work directly on Hub.
- Advisor `< {{ADVISOR_BREAKER_PCT}}%`: trip Advisor circuit breaker (0 automatic gate calls; `<= 3 KB` text briefs only).
- **User Override (Don't Over-Save)**: If an important task hasn't invoked `{{ADVISOR_MODEL}}` and the user asks for it (or the project is listed in `routing.must_consult_projects`), run `python3 -m tribody status --priority critical` / `gate --override` and consult Advisor with a `<= 3 KB` brief.

## Verification & Rework Limits
- Never treat "command exited" as verified; run deterministic checks via `python3 -m tribody verify`.
- Stop after **3 rework rounds** on the same task to do a root-cause retrospective with the user.

## Human Approval Boundaries
Always pause and ask the user before:
{{USER_APPROVAL_BOUNDARIES}}
