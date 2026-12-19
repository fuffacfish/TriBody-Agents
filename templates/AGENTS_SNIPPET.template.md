# Tailored Three-Body Agent Rules (Template)

> Generate **only after** the tier question and profile selection. Replace all `{{PLACEHOLDERS}}`.

## Roles and scope

- The Hub ({{HUB_MODEL}}) confirms intent, exclusions, trade-offs and acceptance criteria. Run `python -m tribody startup --client <actual-client> --scope <project> --json` and check the controller, version, `hub_provider`, `executor_mode` and `lane`. Use Codex Desktop, Gemini in Antigravity or DeepSeek Harness Desktop as selected. Existing tasks retain their recorded roles. Legacy defaults are Gemini Hub and Codex Executor.
- Read the project memory returned by startup. Repeat startup on project changes and include `--task-id <ID>` when resuming work. Use the actual project directory name or `global` if unknown. Keep preferences local to the Hub.
- An Executor ({{EXECUTOR_MODEL}}) receiving `[TriBody Executor]` or `TRIBODY_EXECUTOR_CHILD=1` completes the brief directly and never delegates.
- Answer ordinary questions directly. Declare the lane before work. Quick fixes must fit the limits in [AGENTS.md](../AGENTS.md), including two existing files and 30 added plus deleted lines total. Protect all of `.agents/`. Run quick-fix checks and record the result. Use an independent task for larger work or explicit dispatch. Agree on the release plan before release work.
- Summarize large logs locally when useful. Keep exact errors and evidence that affect acceptance.

## Dispatch and quota

Use a focused UTF-8 brief with goal, boundaries and checks. Preview with `dispatch --exec configured` and the recorded task ID, workspace and complexity. Include `--client`, `--expected-version`, `--prompt-file` and `--wait`. Check `preflight.executable`, `selection.allowed`, provider, estimates, model and effort. Keep all arguments and requirements unchanged. Add `--prepare-plan`, review the selection, then replace that flag with `--plan-id <id> --expect-provider <provider> --run` within five minutes. Preview again if selection changes. Never retry across providers.

Choose simple, normal, complex or expert by difficulty. Use the previewed model and effort. Codex defaults to Sol 6.2 medium for simple tasks and Astra 6.3 low, medium and high for normal, complex and expert tasks respectively. Gemini Neon scales from low to xhigh. Auto considers only Codex and Gemini. Select DeepSeek manually.

Below 30% prefer a healthier pool in Auto. Warn at 5–15%. Obtain explicit confirmation before using unknown quota or actual or projected quota below 5%. Count shared balances once and retain the effort the task needs.

## Verification and consultation

Keep reviews and retries on the original task. New routine runs allow optional review at every difficulty. An explicit `--blind-review` or a legacy complex or expert run requires a blind review. L3 or explicitly high-risk runs require exactly one blind review followed by one comparison in a new session. Follow [the review workflow](../docs/operations/review.md) for `dispatch --role reviewer`, `review-show` and responses to every report. Close the original task once.

Verify the run ID and files independently, run targeted tests and inspect the affected UI as needed. Automatic verification leaves the task in review. Follow [the Hub runbook](../docs/hub-runbook.md) for `verify create`, `verify check` with PASS and `task update <ID> --status done --stage done --progress 100`. For a [sample requested for feedback](../docs/operations/workflow.md), mark it with `workflow --sample` before dispatch. After technical checks, keep the task open for feedback. Record acceptance of the current sample before closing, or revise and verify on the same task. Complete release checks before release or push.

Consult the Advisor ({{ADVISOR_MODEL}}) only with explicit user authorization. Register the consultation in the ledger. Critical priority and project settings alone grant no permission. Authorized consultations have no call or quota cap. Use a short, self-contained comparison for visual direction, architectural choices or arbitration after two reworks. Keep coding, debugging and raw repository access with the Executor. Pause for discussion if the same issue remains unresolved after three correction deliveries. Creative changes do not count.

## Human Approval Boundaries
Always pause and ask the user before:
{{USER_APPROVAL_BOUNDARIES}}
