# One setup question

1. Run `python -m tribody probe --json` first. This is a read-only check. File presence cannot establish a tier. Do not ask for credentials. On macOS and Linux, `python3` can replace `python`.
2. Ask once, omitting anything already known:

   > Which plans do you have for Gemini and Codex (Plus or Pro each)? Only for Codex Plus, pick Sol (6.2, saves quota) or Astra 6.3 (contract, visual and media checks).

   Codex Pro automatically gets Astra 6.3. Never ask Pro users to choose a model.
   If Codex is unknown, suggest Astra with Sol as an option and leave settings unchanged.
   Keep approval boundaries for destructive changes, publication, external messages,
   credentials and billing. Only clarify exceptions if needed. Auto-sync is opt-in.
3. Follow the [Setup guide (Chinese)](AGENT_START.md). Check `python -m tribody configure --help`, run one matching configuration command, and confirm the executor profile and Hub with `python -m tribody status --json`. Check the saved subscription tiers under `workflow_profile.subscriptions` in the local data directory's `config.json`. Generate workspace rules. Run `python -m tribody lane install-hook` only in a Git clone with `.git`. Skip the hook for ZIP downloads. In both cases, run `python scripts/verify_setup.py`, then launch and check the Cockpit.

After setup, use [startup](operations/startup.md) with the actual `--client`, adding `--task-id` for existing work. Check `read_only` and `controller` before acting. `hub_provider` is the default for new tasks. Codex uses the Codex desktop app, Gemini uses Antigravity, and DeepSeek uses the DeepSeek Harness desktop app. Consult Claude only with the user's explicit authorization. Keep routine coding and raw repository access outside the consultation.
