# Scarce Advisor Gate Brief Template

## High-Bar Pre-Check (Pass All 3 Before Calling Opus / Advisor)
1. **High-leverage gate only?** Must be `visual_or_tone` (new UI/creative framing), `major_plan_fork` (high-rework architectural fork), `rework_arbitration` (stuck after 2 rework rounds), or an explicit user `--priority critical` request—**never** routine coding, normal debugging, or raw repo reading.
2. **Self-contained `<= 3 KB` plain-text brief?** Contains `>= 2` concrete candidate options—never ask the Advisor to browse directories or read large source files.
3. **Slot reserved?** Reserve first:
   `python3 -m tribody gate --event-id <unique-id> --gate <visual_or_tone|major_plan_fork|rework_arbitration>` (add `--override` only when user requested critical-project review).

---

## Gate Type
`visual_or_tone` | `major_plan_fork` | `rework_arbitration`

## Verbatim User Goal
> One or two sentences capturing what the user actually wants.

## Context Summary (<= 10 lines)
- Key facts already verified
- Current constraints or blockers

## Candidate Options (At Least 2)
- **Option A**: ...
- **Option B**: ...

## Requested Reply Format (<= 500 tokens)
1. Recommended option & why
2. Biggest hidden risk to avoid
3. Concrete next step for the Executor
4. What still requires human sign-off
