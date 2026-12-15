"""DeepSeek Harness discovery and non-blocking local balance snapshots."""
import json
import os
import re
import shutil
import time
import urllib.error
import urllib.request
from decimal import Decimal
from pathlib import Path

from .config import _atomic_write_json
from .quota_policy import stamp
from .store import utc_now

CACHE = "deepseek-balance.json"
KEY = "DEEPSEEK_API_KEY"
EFFORTS = ("low", "high", "max")
PATCH_MODELS = {
    "DeepSeek-V4.1-Flash": "deepseek-flash",
    "deepseek-flash": "deepseek-flash",
    "DeepSeek-V4-Pro": "deepseek-v4-pro",
    "deepseek-v4-pro": "deepseek-v4-pro",
}


def write_effort_patch(runs_dir: Path, run_id: str, model: str, effort: str) -> Path:
    if model not in PATCH_MODELS:
        raise ValueError("Unsupported DeepSeek model")
    if effort not in EFFORTS:
        raise ValueError("Unsupported DeepSeek reasoning effort")
    path = Path(runs_dir) / f"{run_id}.dsh-patch.yml"
    content = (
        "- id: agent-default-model\n"
        '  name: "@deepseek-ai/dsh-agent-default-model"\n'
        "  config:\n"
        "    provider: deepseek-official\n"
        f"    model: {PATCH_MODELS[model]}\n"
        f"    reasoningEffort: {effort}\n"
    )
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)
    return path


def _windows_launcher():
    import winreg as reg
    base = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    for hive in (reg.HKEY_CURRENT_USER, reg.HKEY_LOCAL_MACHINE):
        for view in (reg.KEY_WOW64_64KEY, reg.KEY_WOW64_32KEY):
            try:
                with reg.OpenKey(hive, base, 0, reg.KEY_READ | view) as root:
                    for i in range(reg.QueryInfoKey(root)[0]):
                        try:
                            with reg.OpenKey(root, reg.EnumKey(root, i)) as app:
                                if reg.QueryValueEx(app, "DisplayName")[0] != "DeepSeek Harness":
                                    continue
                                location = reg.QueryValueEx(app, "InstallLocation")[0]
                                path = Path(location) / "resources/runtime/cli/bin/dsh.cmd"
                                if location and path.is_file():
                                    return str(path)
                        except OSError:
                            continue
            except OSError:
                continue


def dsh_path(config=None) -> str | None:
    command = (config or {}).get("executors", {}).get("deepseek", {}).get("command")
    for path in (os.getenv("TRIBODY_DSH_BIN"), command[0] if command else None):
        if path and Path(path).is_file():
            return str(Path(path).resolve())
    return shutil.which("dsh") or shutil.which("dsh.cmd") or (_windows_launcher() if os.name == "nt" else None)


def read_api_key() -> str | None:
    value = os.getenv(KEY, "").strip()
    if value:
        return value
    if os.name == "nt":
        import winreg as reg
        for hive, path in ((reg.HKEY_CURRENT_USER, "Environment"),
                           (reg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
            try:
                with reg.OpenKey(hive, path) as handle:
                    value = reg.QueryValueEx(handle, KEY)[0]
                    if isinstance(value, str) and value.strip():
                        return value.strip()
            except OSError:
                continue
    return None


def api_key_present() -> bool:
    return bool(read_api_key())


def _empty(status):
    return dict(status=status, is_available=False, balance_display=None, currency=None,
                total_balance=None, source="deepseek_api", synced_at=None)


def _balance(row, available, synced):
    currency, amount = row["currency"], str(row["total_balance"])
    if (type(available) is not bool or not re.fullmatch("[A-Z]{3}", currency)
            or not re.fullmatch(r"-?[0-9]{1,20}(?:\.[0-9]{1,20})?", amount)):
        raise ValueError
    symbol = {"CNY": "¥", "USD": "$"}.get(currency, currency + " ")
    return dict(_empty("ok"), is_available=available, currency=currency, total_balance=amount,
                balance_display=f"{symbol}{Decimal(amount):.2f}", synced_at=synced)


def fetch_deepseek_balance(timeout: float = 10.0) -> dict:
    key = read_api_key()
    if not key:
        return _empty("missing_key")
    try:
        request = urllib.request.Request("https://api.deepseek.com/user/balance", method="GET")
        # Never forward the bearer header on redirects.
        request.add_unredirected_header("Authorization", "Bearer " + key)
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read())
        rows = data["balance_infos"]
        row = next((r for r in rows if r["currency"] == "CNY"), rows[0])
        return _balance(row, data["is_available"], utc_now())
    except urllib.error.HTTPError as exc:
        return _empty("auth_required" if exc.code in (401, 403) else "network_error")
    except TimeoutError:
        return _empty("timeout")
    except OSError as exc:
        return _empty("timeout" if isinstance(getattr(exc, "reason", None), TimeoutError) else "network_error")
    except (ValueError, TypeError, IndexError, KeyError, RecursionError):
        return _empty("invalid_response")


def refresh_balance(data_dir: Path) -> dict:
    result = fetch_deepseek_balance()
    _atomic_write_json(data_dir / CACHE, result)
    return result


def balance_snapshot(data_dir: Path, config=None, *, refresh=False) -> dict:
    configured = api_key_present()
    result = _empty("pending" if configured else "missing_key")
    if configured:
        try:
            cached = json.loads((data_dir / CACHE).read_text(encoding="utf8"))
            if cached["status"] == "ok" and stamp(cached["synced_at"]):
                result = _balance(cached, cached["is_available"], cached["synced_at"])
            elif cached["status"] in ("auth_required", "network_error", "timeout", "invalid_response"):
                result = _empty(cached["status"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        if refresh and time.time() - stamp(result["synced_at"]) >= 300:
            result = refresh_balance(data_dir)
    return dict(result, key_configured=configured, dsh_found=bool(dsh_path(config)))
