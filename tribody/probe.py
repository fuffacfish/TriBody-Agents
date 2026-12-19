"""Read-only onboarding signals. Only the user can identify a subscription."""

import re
import shutil
from pathlib import Path

from .agy_usage import fetch_agy_usage
from .codex_path import codex_binary
from .config import EXECUTOR_PROFILES

_MAC_CODEX = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex")
_MODEL = re.compile(r"""model\s*=\s*(["'])([A-Za-z0-9][A-Za-z0-9._ -]{0,79})\1\s*(?:#.*)?""")


def _configured_model(path: Path) -> str | None:
    # Stop at the first table or multiline string. Never echo arbitrary TOML.
    try:
        if path.is_file() and not path.is_symlink():
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    if line.startswith("[") or '"""' in line or "'''" in line:
                        break
                    match = _MODEL.fullmatch(line)
                    if match:
                        return match[2]
    except (OSError, UnicodeError):
        pass
    return None


def probe_environment(settings=None) -> dict:
    usage = fetch_agy_usage()
    codex = Path.home() / ".codex"
    config = codex / "config.toml"
    return {
        "gemini": {
            "cli_found": usage["status"] != "missing_cli",
            "signed_in": usage["status"] in ("ok", "partial"),
            "remaining_pct": usage["quotas"].get("gemini", {}).get("remaining_pct"),
        },
        "codex": {
            "cli_found": bool(codex_binary(settings or {})) or _MAC_CODEX.is_file(),
            "signed_in_hint": (codex / "auth.json").is_file() or config.is_file(),
            "configured_model": _configured_model(config),
        },
        "detected_tier_guess": {"ask_user_plus_or_pro": True},
    }


def recommend_executor_profile(
    codex_tier: str, gemini_tier: str = "unknown", preferred: str | None = None
) -> dict:
    """Only Codex tier affects the executor. Pro always selects Astra."""
    auto = codex_tier == "pro"
    chosen = codex_tier == "plus" and preferred in EXECUTOR_PROFILES
    profile = "astra63" if codex_tier != "plus" else (preferred if chosen else None)
    return {
        "executor_profile": profile,
        "auto_selected": auto,
        "needs_choice": not (auto or chosen),
        "choices": [] if auto or chosen else ["sol", "astra63"],
    }
