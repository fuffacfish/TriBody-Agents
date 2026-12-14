# TriBody Architecture & Five Universal Principles

TriBody separates **coordination**, **heavy execution**, and **scarce high-judgment consultation** into three distinct roles—visualized as an interactive 3D three-body orbital system.

## The Three Roles

| Role ID | Default Label | Primary Responsibility | High-Bar & Context Budget |
|---|---|---|---|
| `hub` | **Hub** (e.g., Gemini) | Translate plain language into crisp single-axis briefs, manage routing, verify compact receipts, and talk to the user. | Lean; never hoards raw logs or giant diffs; thin-hub `<30%`. |
| `executor` | **Executor** (e.g., Codex) | Own multi-file edits, write-run-fix loops, data processing, builds, and automated tests. Returns structured receipts. | Heavy lifting; isolated threads per task; recovery `<20%`. |
| `advisor` | **Advisor** (e.g., Claude Opus) | User-authorized consultation on visual/tone direction, architectural forks, and post-rework arbitration. | Use concise text briefs for high-leverage reviews. Authorized consultations have no call or quota cap. |

Every role's display name, provider label, and thresholds are customizable in `data/config.json` (or right inside the Cockpit's **Setup & Rules** tab).

---

## The Five Universal Principles

### 1. Budget-Aware 3-Track Routing
- **Track 0 (Direct)**: Quick Q&A, copy/planning, or tiny edits (<=1 file, <=30 lines, no debug loops).
- **Track 1 (Local Compression)**: Use a zero-LLM local script to compress large logs/directories into a concise summary before any model reads it.
- **Track 2 (Heavy Execution)**: Multi-file edits, build/test loops, data analysis, or >3 file reads go straight to the **Executor**.
- **Dynamic Thresholds**: Hub `<30%` → thin-hub mode. Executor recovery uses the configured threshold, or 5% on hub-switch installations.

### 2. User-Authorized Advisor Consultation
Reserve the most expensive, fastest-draining model strictly for **high-leverage gates**:
1. `visual_or_tone` — Visual direction, UI design, or creative voice before building.
2. `major_plan_fork` — Architectural forks with high rework cost.
3. `rework_arbitration` — Direction/taste tie-breaker after 2 failed rework attempts.

- **Hard Ban on Quota-Draining Chores**: Never pass raw source directories, un-compressed logs, or routine implementation/debugging work to the Advisor. Always compress context into `<=3KB` plain text with `>=2` concrete options (`templates/ADVISOR_GATE_BRIEF.md`) and reserve via `python3 -m tribody gate`.
- Get explicit user authorization before consulting the Advisor. Critical routing can suggest a review. Record the consultation via `tribody gate`, using `--override` when the ledger should mark the event with `override=true`. The 5-hour window reports recent activity.

### 3. Single-Axis Dispatch Contract
Each dispatch targets **one main goal** (at most 3 tightly coupled sub-items) using the 4-part structure (`templates/TASK_BRIEF.md`):
1. Verbatim user request
2. Intent & explicit Non-goals
3. Machine-verifiable acceptance criteria (mark subjective taste items as human-visual-check)
4. Verified evidence only (no unverified guesses)

### 4. Deterministic Verification & Rework Circuit Breaker
- "Execution finished" is never the same as "verified."
- Capture a deterministic workspace snapshot hash and run allowlisted verification commands via `python3 -m tribody verify`.
- Stop and do a root-cause retrospective if the same task hits **3 rework cycles**.

### 5. Context Hygiene & Honest Telemetry
- Keep coordinator context lean; rotate long sessions with a concise handoff summary (`state.md`).
- Never mix synthetic demo metrics with real telemetry: TriBody clearly badges Demo Mode (`DEMO`) and never overwrites live state files when Demo Mode is toggled.
