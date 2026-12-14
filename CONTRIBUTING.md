# Contributing to TriBody

Thank you for your interest in improving **TriBody**!

## Design Guardrails

1. **Zero OS Permissions**: TriBody runs as a pure local Web App (PWA) with zero native macOS/Windows system permissions (no Accessibility or Screen Recording prompts).
2. **Supervision-First, Not a Chat Wrapper**: Keep the Cockpit focused on visibility, routing, quotas, 3D orbital state, decisions, and verification receipts—not per-agent direct-chat steering panes.
3. **Zero External Core Dependencies**: Keep the core server and frontend dependency-free (Python 3.10+ stdlib + native HTML/CSS/Canvas/SVG).
4. **Honest Telemetry & Privacy**: Never mix synthetic Demo telemetry with live workspace data, and never commit personal paths, tokens, or `data/`.

## Before Opening a PR

Run all local checks:

```bash
python3 -m unittest discover -s tests -v
python3 scripts/verify_setup.py
python3 scripts/privacy_audit.py
for f in web/*.js; do node --check "$f"; done
```
