"""DeepSeek Harness discovery and non-blocking local balance snapshots."""
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.request
from decimal import Decimal
from pathlib import Path

from . import quota_policy as policy
from .config import _atomic_write_json, load_config
from .store import utc_now

CACHE = "deepseek-balance.json"
POLL_SECONDS = policy.IDLE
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


def _windows_launcher(*, probe=None):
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
                                if location and probe:
                                    probe.check(location)
                                path = Path(location) / "resources/runtime/cli/bin/dsh.cmd"
                                if location and path.is_file():
                                    return str(path)
                        except OSError:
                            continue
            except OSError:
                continue


def dsh_path(config=None, *, probe=None) -> str | None:
    command = (config or {}).get("executors", {}).get("deepseek", {}).get("command")
    for path in (os.getenv("TRIBODY_DSH_BIN"), command[0] if command else None):
        if path and probe:
            probe.check(path)
        if path and Path(path).is_file():
            return str(Path(path).resolve())
    which = probe.which if probe else shutil.which
    return which("dsh") or which("dsh.cmd") or (_windows_launcher(probe=probe) if os.name == "nt" else None)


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


def polling_enabled(config: dict | None) -> bool:
    config = config or {}
    hub = config.get("roles", {}).get("hub", {}).get("provider")
    return (hub == "DeepSeek" or config.get("executor_mode") == "DeepSeek") and api_key_present()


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
    _atomic_write_json(data_dir / CACHE, dict(result, attempt_at=time.time()))
    return result


def balance_snapshot(data_dir: Path, config=None, *, refresh=False) -> dict:
    configured = api_key_present()
    result = _empty("pending" if configured else "missing_key")
    if configured:
        try:
            cached = json.loads((data_dir / CACHE).read_text(encoding="utf8"))
            if cached["status"] == "ok" and policy.stamp(cached["synced_at"]):
                result = _balance(cached, cached["is_available"], cached["synced_at"])
            elif cached["status"] in ("auth_required", "network_error", "timeout", "invalid_response"):
                result = _empty(cached["status"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        if refresh:
            interval = policy.ACTIVE if policy.active(data_dir) else policy.IDLE
            if time.time() - policy.stamp(result["synced_at"]) >= interval:
                result = refresh_balance(data_dir)
    return dict(result, key_configured=configured, dsh_found=bool(dsh_path(config)))


class DeepSeekBalanceMonitor:
    """Refresh the local API balance while DeepSeek is selected."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self._lock = threading.Lock()
        self._stop: threading.Event | None = None
        self._thread: threading.Thread | None = None

    def configure(self, config: dict, demo: bool = False) -> None:
        run = not demo and polling_enabled(config)
        with self._lock:
            if run:
                if self._thread is not None and self._thread.is_alive():
                    return
                self._stop = threading.Event()
                self._thread = threading.Thread(
                    target=self._poll, args=(self._stop,), name="deepseek-balance", daemon=True
                )
                self._thread.start()
            elif self._thread is not None:
                self._stop.set()
                self._thread.join()
                self._thread = self._stop = None

    def close(self) -> None:
        self.configure({}, demo=True)

    def _poll(self, stop: threading.Event) -> None:
        path = self.data_dir / CACHE
        while not stop.is_set() and polling_enabled(load_config(self.data_dir)):
            remaining = policy.delay(path, POLL_SECONDS)
            if remaining > 0:
                stop.wait(min(remaining, 5))
                continue
            policy.refresh(path, fetch_deepseek_balance, idle=POLL_SECONDS, cancelled=stop)
            stop.wait(0.2)
