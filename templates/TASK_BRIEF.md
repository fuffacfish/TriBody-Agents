# Single-Axis Task Brief Template

Keep each dispatch focused on **one main goal** (at most 3 tightly coupled sub-items) and under ~2 KB.

## 派单契约（必填）

- 原始目标与用户原话（保留限制，移除凭据）___
- 已核实事实及证据 ___；待验证假设 ___
- 允许的工作目录、读写目标、工具和操作 ___；禁止范围 ___
- 验收命令、目标文件、预期结果和人工检查项 ___
- 交付文件、变更说明、测试证据、未验证项和剩余风险 ___

主控在简报外记录任务版本、入口及计划号。准备后修改简报或需求须重新准备。

## 1. Verbatim User Request
> Paste the user's exact words without reinterpreting away critical constraints.

## 2. Intent & Non-Goals
- **Goal**: What problem this task solves.
- **Non-goals (do NOT touch)**: Files, behaviors, or refactors explicitly out of scope.

## 3. Acceptance Criteria
- **Machine-verifiable checks**:
  - [ ] Exact command(s) that must pass (e.g., `python3 -m unittest discover -s tests`)
  - [ ] Expected files/outputs or API responses
- **Human visual / taste check (if applicable)**:
  - [ ] Items to inspect visually rather than auto-reworking in loops

## 4. Verified Evidence (Optional — No Unverified Guesses)
- Observed error message, exact `file:line`, or command output.
- Do not speculate on root causes you have not observed.

## Execution contract (fill only applicable fields)

- Record the selected provider, model and effort from the preview for the chosen complexity. Include a relative link to `spec.md` when useful.
- Hub decisions: approved visual reference, intent, exclusions and trade-offs. Return unresolved choices to the task’s recorded Hub.
- 3D/UI/charts: hard `persistent` timeout ___ seconds (required before starting). Stop at expiry and report remaining issues.
- Render and inspect via `view_image`. Record defects, fixes and final recheck in `iteration_log.md`.
- Media: inspect native frames + audio together, report timestamps and any missing evidence.
