# Upgrade an executor after a model trial

- [ ] Compare the candidate and current executor on the same coding, visual and media tasks. Record supported tools, quality, elapsed time, quota cost and failure cases without private logs. Separate live evidence from fixtures.
- [ ] Update `EXECUTOR_PROFILES` in `tribody/config.py` first. Set model, interaction mode, effort, reuse and rollout limits, and both summaries. Keep old profile IDs readable. Align defaults, `templates/config.example.json`, routing fallback and tier selection in `tribody/probe.py`.
- [ ] Check `probe --json`, `configure` and `status --json` in a disposable workspace. Confirm Pro skips selection, Plus waits for a choice and unknown stays unconfirmed. Verify actual model selection separately in the dispatch integration.
- [ ] Sync `AGENTS.md`, both onboarding docs, the setup skill, rule and task templates, both READMEs and the unreleased changelog. Keep the one-line prompts, video links, safety boundaries and three Opus gates.
- [ ] Extend `tests/test_profiles_and_probe.py` with migration, privacy and fallback cases. Run the checks below from the repository root with a clean temporary `TRIBODY_HOME`. Review the diff for local data before release.

```sh
python3 -m unittest discover -s tests
python3 scripts/verify_setup.py
python3 scripts/privacy_audit.py
git diff --check
git status --short
```

For a confirmed Codex Plus user, apply a tested profile in one command, e.g.
`python3 -m tribody configure --codex-tier plus --gemini-tier pro --executor-profile astra63`.
Use the user's actual tiers. Check the saved profile and regenerate workspace rules.
