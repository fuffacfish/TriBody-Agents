"""Zero-dependency HTTP server for the TriBody Web App, 3D Orbital HUD, and LAN supervision."""

from __future__ import annotations

import json
import mimetypes
import os
import re
import socket
import stat
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import handover
from .antigravity import AntigravityMonitor
from .codex_quota import CodexQuotaMonitor, enabled as codex_quota_enabled
from .codex_quota import uses_codex
from .collectors import InboxCollector, codex_hub_count, collect_local_sessions_metadata
from .config import (HUB_PROVIDERS, _configure_console_utf8, hub_patch, load_config,
                     repo_root, resolve_data_dir, update_config)
from .deepseek import DeepSeekBalanceMonitor
from .demo import build_demo_snapshot, build_demo_tokens
from .executor import extract_tokens_used
from .lane import DEFAULT_LANE, LANES, quick_ratio_stats
from .orbit import project_orbit
from .providers import MODES, describe
from .quota_policy import stamp
from .routing import evaluate_routing, reserve_advisor_gate
from .store import TriBodyStore, utc_now


def discover_lan_ips() -> list[str]:
    """Return non-loopback IPv4 LAN addresses using Python stdlib only."""
    ips: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith(("127.", "169.254.")):
                ips.append(ip)
    except OSError:
        pass
    resolved_ips: list[str] = []

    def resolve_hostname() -> None:
        try:
            host = socket.gethostname()
            for info in socket.getaddrinfo(host, None, socket.AF_INET):
                ip = info[4][0]
                if ip and not ip.startswith(("127.", "169.254.")) and ip not in resolved_ips:
                    resolved_ips.append(ip)
        except OSError:
            pass

    # Hostname/mDNS resolution can hang offline; never hold up the HTTP response.
    resolver = threading.Thread(target=resolve_hostname, daemon=True)
    resolver.start()
    resolver.join(timeout=0.5)
    if not resolver.is_alive():
        ips.extend(ip for ip in resolved_ips if ip not in ips)
    # A late resolver only touches its private list, not the returned snapshot.
    return ips


HUB_SWITCH_VERSION = 3


def _latest_package_mtime() -> float:
    latest = 0.0
    for module in Path(__file__).resolve().parent.glob("*.py"):
        try:
            latest = max(latest, module.stat().st_mtime)
        except FileNotFoundError:
            continue
    return round(latest, 3)


def scheduler_recent(rows: list[dict[str, Any]], limit: int = 5) -> list[dict[str, Any]]:
    """Expose only dispatch telemetry needed by the cockpit, never brief text."""
    fields = ("at", "provider", "mode", "run_id", "phase", "complexity", "model", "effort", "window",
              "cost_pct", "attribution", "result")
    recent = []
    for row in reversed(rows):
        if row.get("phase") not in ("before", "after"):
            continue
        item = {key: row[key] for key in fields if key in row}
        item["estimate_pct"] = row.get("estimate_pct")
        recent.append(item)
        if len(recent) >= limit:
            break
    return recent


class HubUnavailable(Exception):
    """The current mode or configuration prevents switching the Hub."""


def _hub_unavailable(config: dict, demo: bool) -> str | None:
    if demo:
        return "hub_demo_mode"
    options = config.get("hub_switch")
    if not isinstance(options, dict) or not options.get("gemini_model"):
        return "hub_not_configured"
    return None


class TriBodyApp:
    """Shared application state for the HTTP server."""

    def __init__(
        self,
        data_dir: Path,
        demo_mode: bool = False,
        listen_host: str = "127.0.0.1",
        listen_port: int = 8765,
        read_only_lan: bool = False,
    ) -> None:
        self.started_at = utc_now()
        self.code_mtime = _latest_package_mtime()
        self.data_dir = data_dir
        self.store = TriBodyStore(data_dir)
        self.inbox = InboxCollector(self.store)
        self.web_dir = repo_root() / "web"
        self.assets_dir = repo_root() / "assets"
        self.demo_mode = demo_mode
        self.listen_host = listen_host
        self.listen_port = listen_port
        self.read_only_lan = read_only_lan
        self.monitor = AntigravityMonitor(data_dir)
        self.codex_quota = CodexQuotaMonitor(data_dir, self.store.get_config())
        self.deepseek_balance = DeepSeekBalanceMonitor(data_dir)
        self._settings_lock = threading.RLock()

    def configure(self, *, patch: dict | None = None, demo: bool | None = None) -> dict:
        with self._settings_lock:
            if demo is not None:
                self.demo_mode = demo
            config = update_config(self.data_dir, patch) if patch else self.store.get_config()
            self.monitor.configure(config, self.demo_mode)
            self.codex_quota.configure(not self.demo_mode and codex_quota_enabled(config))
            self.deepseek_balance.configure(config, self.demo_mode)
            return config

    def switch_executor(self, mode: str) -> None:
        with self._settings_lock:
            reason = _hub_unavailable(self.store.get_config(), self.demo_mode)
            if reason:
                raise HubUnavailable(reason)
            if mode not in MODES:
                raise ValueError("Invalid executor")
            self.configure(patch={"executor_mode": mode})

    def switch_lane(self, lane: str) -> None:
        with self._settings_lock:
            reason = _hub_unavailable(self.store.get_config(), self.demo_mode)
            if reason:
                raise HubUnavailable(reason)
            self.configure(patch={"lane": lane})

    def switch_hub(self, provider: str) -> None:
        with self._settings_lock:
            config = self.store.get_config()
            reason = _hub_unavailable(config, self.demo_mode)
            if reason:
                raise HubUnavailable(reason)
            self.configure(patch=hub_patch(config, provider))

    def close(self) -> None:
        self.monitor.configure({}, demo=True)
        self.codex_quota.close()
        self.deepseek_balance.close()

    def snapshot(self, force_demo: bool | None = None, lang: str | None = None) -> dict[str, Any]:
        use_demo = self.demo_mode if force_demo is None else force_demo
        history = []
        conversations = None
        config = self.store.get_config()
        if use_demo:
            snap = build_demo_snapshot(config, lang=lang)
        else:
            self.inbox.poll()
            collect_local_sessions_metadata(self.store)
            quotas, agy = self.store.quota_snapshot(config)
            auto_sessions = self.monitor.sessions(agy) if not self.demo_mode else []
            if self.demo_mode and agy["enabled"]:
                agy["activity_status"] = "off"
            gates = self.store.get_gates(limit=None)
            routing = evaluate_routing(quotas, gates, config)
            history = self.store.scheduler_history()
            if not self.demo_mode and config["roles"]["hub"]["provider"] == "Codex":
                conversations = codex_hub_count(self.store, config)
            snap = {
                "is_demo": False,
                "server_time": utc_now(),
                "config": config,
                "quotas": quotas,
                "routing": routing,
                "tasks": [_public_task(task, card=True) for task in self.store.get_tasks()],
                "decisions": self.store.get_decisions(),
                "sessions": self.store.get_sessions() + auto_sessions,
                "antigravity": agy,
                "dispatches": self.store.get_dispatches(limit=24),
                "gate_count": len(gates),
                "gates": list(reversed(gates[-20:])),
                "scheduler_recent": scheduler_recent(history),
            }
            if config.get("hub_switch"):
                snap["hub_providers"] = list(HUB_PROVIDERS)
                snap["hub_provider"] = config["roles"]["hub"]["provider"]
            if uses_codex(config) and not self.demo_mode:
                enabled = codex_quota_enabled(config)
                snap["codex_quota"] = {
                    "enabled": enabled,
                    "status": quotas["executor"]["status"] if enabled else "off",
                    "refreshing": enabled and self.codex_quota.refreshing(),
                    "last_success_at": quotas["executor"].get("last_success_at") if enabled else None,
                }
        if not use_demo and config.get("hub_switch"):
            readings = describe(self.store, config, quotas, routing)
            recent = snap["scheduler_recent"]
            running = {r["session_id"] for r in snap["sessions"] if r.get("status") == "running"}
            active = next((r for r in recent if r.get("run_id") in running and r.get("provider")), None)
            provider = active["provider"] if active else routing["executor_provider"]
            snap["executor_mode"] = routing["executor_mode"]
            snap["executor_provider"] = provider
            snap["executor_pools"] = readings
            snap["deepseek_balance"] = dict(readings["DeepSeek"], can_configure=False)
            if provider == "DeepSeek":
                snap["configured_executor"] = config["roles"]["executor"]
                quotas["executor"] = dict(readings["DeepSeek"])
                if snap["hub_provider"] == "DeepSeek":
                    quotas["executor"]["shared_with"] = "hub"
                quotas["hub"] = dict(quotas["hub"])
                quotas["hub"].pop("shared_with", None)
                model = active["model"] if active else routing["executor_preview"]["model"]
                snap["config"] = dict(config, roles=dict(config["roles"], executor=dict(
                    config["roles"]["executor"], provider=provider, model=model)))
            elif provider == "Gemini":
                quotas["executor"] = dict(readings["Gemini"])
                if snap["hub_provider"] == "Gemini":
                    quotas["executor"]["shared_with"] = "hub"
                else:
                    quotas["hub"] = dict(quotas["hub"])
                    quotas["hub"].pop("shared_with", None)
                snap["config"] = dict(config, roles=dict(config["roles"], executor=dict(
                    config["roles"]["executor"], provider="Gemini", model="Gemini 4 Neon")))
        snap["lane"] = config.get("lane", DEFAULT_LANE)
        snap["lane_stats"] = quick_ratio_stats(None if use_demo else self.store)
        snap["orbit"] = project_orbit(snap, conversations=conversations, history=history)
        if not use_demo and snap.get("executor_provider") != "DeepSeek":
            snap["config"] = config
        return snap

    def remote_info(self) -> dict[str, Any]:
        lan_enabled = self.listen_host in ("0.0.0.0", "::", "")
        ips = discover_lan_ips()
        urls = [f"http://{ip}:{self.listen_port}" for ip in ips] if lan_enabled else []
        orbit_urls = [f"http://{ip}:{self.listen_port}/orbit" for ip in ips] if lan_enabled else []
        return {
            "lan_enabled": lan_enabled,
            "read_only_lan": self.read_only_lan,
            "host": self.listen_host,
            "port": self.listen_port,
            "local_url": f"http://127.0.0.1:{self.listen_port}",
            "lan_ips": ips,
            "urls": urls,
            "orbit_urls": orbit_urls,
        }

    def tokens(self, days: int = 7, force_demo: bool | None = None) -> dict[str, Any]:
        days = max(1, min(90, int(days)))
        use_demo = self.demo_mode if force_demo is None else force_demo
        if use_demo:
            return build_demo_tokens(days)
        result = self.store.get_tokens(days)
        counts = quick_ratio_stats(self.store, days)
        now = time.time()
        cutoff = now - days * 86400
        after = [row for row in reversed(self.store.scheduler_history()) if row.get("phase") == "after"]
        after.sort(key=lambda row: stamp(row.get("at")), reverse=True)
        task_status = {t["task_id"]: t.get("status") for t in self.store.get_tasks()}
        fields = ("run_id", "provider", "model", "complexity", "effort", "result", "at")
        runs = {}
        for row in after:
            run_id = row.get("run_id")
            if not run_id:
                continue
            if run_id not in runs:
                if len(runs) >= 12:
                    continue
                run = {key: row.get(key) for key in fields}
                if run.get("result") == "done_unverified" and task_status.get(row.get("task_id")) == "done":
                    run["result"] = "done"
                run["windows"] = {}
                runs[run_id] = run
            run = runs[run_id]
            # Newest observation wins, including an explicitly unknown value.
            window = str(row.get("window"))
            if window in ("300", "10080"):
                run["windows"].setdefault(window, row.get("observed_change_pct"))
            tokens = row.get("tokens")
            if type(tokens) is int and tokens > 0 and "tokens" not in run:
                run["tokens"] = tokens
            cost_amount = row.get("cost_amount")
            currency = row.get("currency")
            if cost_amount is not None and currency is not None and "cost_amount" not in run:
                run["cost_amount"] = cost_amount
                run["currency"] = currency
        for run_id, run in runs.items():
            if "tokens" not in run:
                try:
                    log_path = self.store.data_dir / "runs" / f"{run_id}.log"
                    if log_path.is_file():
                        tokens = extract_tokens_used(log_path.read_text(encoding="utf-8", errors="replace"))
                    else:
                        tokens = None
                except OSError:
                    tokens = None
                if type(tokens) is int and tokens > 0:
                    run["tokens"] = tokens
            run["windows"] = {"300": None, "10080": None, **run["windows"]}
        result["activity"] = {
            "dispatches": counts["task_count"],
            "quick_fixes": counts["quick_count"],
            "consults": sum(cutoff <= stamp(row.get("at")) <= now for row in self.store.get_gates(limit=None)),
            "recent_runs": list(runs.values()),
        }
        return result


class TriBodyHTTPServer(ThreadingHTTPServer):
    """Use an exclusive Windows listener so a second service cannot poll alongside it."""

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


_HOST_LABEL = r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
_REMOTE_AUTHORITY = re.compile(
    rf"(?:{_HOST_LABEL}(?:\.{_HOST_LABEL})*\.?|\[[0-9a-fA-F:.]+\])(?::[0-9]{{1,5}})?"
)


def _valid_remote_authority(host: str) -> bool:
    if len(host) > 260 or not _REMOTE_AUTHORITY.fullmatch(host):
        return False
    try:
        # urlsplit validates the bracketed IPv6 address and the port range.
        authority = urllib.parse.urlsplit(f"//{host}")
        return len(authority.hostname or "") <= 254 and authority.port != 0
    except ValueError:
        return False


def _public_task(task, *, card=False):
    # The ledger contains absolute paths for local verification only.
    public = {key: value for key, value in task.items()
            if key not in ("workspace", "receipt_binding", "handover", "validation", "review_binding", "reviews",
                           "review_failure", "review_retry_of", "retry_binding_hash", "snapshot", "snapshot_digest",
                           "workflow", "workflow_history", "iterations", "active_iteration", "issue_counts",
                           "counted_reworks", "current_issue", "last_delivery")}
    if card:
        from .cockpit import review_progress
        from .workflow import view
        from .startup import redact
        if summary := view(task):
            public["workflow"] = redact(summary)
        public["handover_confirmed"] = handover.active(task) is not None
        if task.get("review_failure"):
            public["review_failure"] = True  # legacy stopped card, no diagnostics
        active = task.get("validation", {}).get(task.get("run_id"), {})
        if active.get("review_attempts") or (active and task.get("status") == "review"):
            # The list uses ledger counts. Only the detail drawer rechecks files.
            public["review_progress"] = review_progress(None, task, active)
            if public["review_progress"] and public.get("acceptance_plan"):
                from .acceptance import review_hint
                public["acceptance_plan"] = dict(public["acceptance_plan"],
                    review_hint=review_hint(public["review_progress"]))
    return public


def _attach_task_descriptions(data_dir: Path, tasks: list[dict]) -> None:
    """Enrich only the local response copies. The optional file is untrusted."""
    path = data_dir / "task-descriptions.json"
    limit = 512 * 1024
    try:
        for parent in reversed(path.parents):
            if parent.is_symlink() or getattr(parent, "is_junction", lambda: False)():
                return
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            return
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd, "rb") as stream:
            if not os.path.samestat(info, os.fstat(fd)):
                return
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            return
        entries = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return
    if not isinstance(entries, dict):
        return
    for task in tasks:
        key, created = task.get("task_id"), task.get("created_at")
        if not isinstance(key, str) or not key or not isinstance(created, str) or not created:
            continue
        entry = entries.get(key)
        if not isinstance(entry, dict) or entry.get("created_at") != created:
            continue
        text = entry.get("description")
        if isinstance(text, str) and 0 < len(text) <= 200 and text.isprintable() and text.strip():
            task["local_description"] = text.strip()


def make_handler(app: TriBodyApp) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _is_loopback(self) -> bool:
            ip = (self.client_address[0] or "").strip()
            return ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

        def _local_settings_error(self, *, hub: bool = False) -> str | None:
            if not self._is_loopback():
                return "hub_local_only"
            host = self.headers.get("Host", "").lower()
            port = self.server.server_address[1]
            allowed = {f"{name}:{port}" for name in ("localhost", "127.0.0.1", "[::1]")}
            if port == 80:
                allowed.update({"localhost", "127.0.0.1", "[::1]"})
            if host not in allowed:
                return "hub_invalid_host"
            expected = "http://" + host
            origins = self.headers.get_all("Origin", [])
            if not origins or origins == [expected]:
                return None
            if hub and len(origins) == 1 and self._same_origin_with_omitted_port(host, origins[0]):
                return None
            return "hub_invalid_origin"

        def _control_settings_error(self) -> str | None:
            if self._is_loopback():
                return self._local_settings_error(hub=True)
            if app.read_only_lan:
                return "read_only_lan_supervision"

            hosts = self.headers.get_all("Host", [])
            if len(hosts) != 1 or not _valid_remote_authority(hosts[0]):
                return "hub_invalid_host"
            host = hosts[0].lower()
            if "cross-site" in (value.strip().lower() for value in self.headers.get_all("Sec-Fetch-Site", [])):
                return "hub_invalid_origin"
            origins = self.headers.get_all("Origin", [])
            if not origins:
                return None
            if len(origins) == 1:
                origin = origins[0]
                for scheme in ("http", "https"):
                    if origin == f"{scheme}://{host}" or self._same_origin_with_omitted_port(host, origin, scheme):
                        return None
            return "hub_invalid_origin"

        def _same_origin_with_omitted_port(self, host: str, origin: str, scheme: str = "http") -> bool:
            # Some Edge requests omit the port in Origin. The browser must
            # independently identify the request and its full referrer as same-origin.
            expected = urllib.parse.urlsplit(f"{scheme}://{host}")
            portless_host = expected.netloc.rsplit(":", 1)[0] if expected.port is not None else expected.netloc
            if origin != f"{scheme}://{portless_host}" or self.headers.get_all("Sec-Fetch-Site") != ["same-origin"]:
                return False
            referrers = self.headers.get_all("Referer", [])
            if len(referrers) != 1:
                return False
            try:
                referrer = urllib.parse.urlsplit(referrers[0])
            except ValueError:
                return False
            return referrer.scheme == scheme and referrer.netloc.lower() == host

        def _local_settings(self) -> bool:
            return self._local_settings_error() is None

        def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_file(self, path: Path) -> None:
            if not path.exists() or not path.is_file():
                self._send_json({"error": "not_found"}, HTTPStatus.NOT_FOUND)
                return
            mime, _ = mimetypes.guess_type(str(path))
            if path.suffix == ".svg":
                mime = "image/svg+xml"
            elif path.suffix == ".webmanifest":
                mime = "application/manifest+json; charset=utf-8"
            elif path.suffix == ".js":
                mime = "application/javascript; charset=utf-8"
            elif path.suffix == ".css":
                mime = "text/css; charset=utf-8"
            elif path.suffix == ".html":
                mime = "text/html; charset=utf-8"
            data = path.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0 or length > 1_048_576:
                return {}
            raw = self.rfile.read(length)
            try:
                parsed = json.loads(raw.decode("utf-8"))
                return parsed if isinstance(parsed, dict) else {}
            except ValueError:
                return {}

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)
            demo_q = qs.get("demo", [None])[0]
            lang_q = qs.get("lang", [None])[0]
            force_demo = True if demo_q == "1" else (False if demo_q == "0" else None)

            if app.demo_mode:
                force_demo = True

            if path == "/api/health":
                self._send_json({
                    "ok": True,
                    "hub_switch_version": HUB_SWITCH_VERSION,
                    "started_at": app.started_at,
                    "code_mtime": app.code_mtime,
                    "stale_code": _latest_package_mtime() > app.code_mtime,
                    "demo_mode": app.demo_mode,
                    "read_only_client": app.read_only_lan and not self._is_loopback(),
                    "server_time": utc_now(),
                })
                return
            if path == "/api/state":
                snap = app.snapshot(force_demo=force_demo, lang=lang_q)
                reason = self._control_settings_error() or _hub_unavailable(
                    snap["config"], snap["is_demo"] or app.demo_mode
                )
                snap.update(can_switch_hub=reason is None, can_switch_lane=reason is None, hub_switch_reason=reason)
                if self._is_loopback():
                    snap["hub_local_url"] = f"http://127.0.0.1:{self.server.server_address[1]}/"
                snap["read_only_client"] = app.read_only_lan and not self._is_loopback()
                local_live = self._local_settings() and not (app.demo_mode or snap["is_demo"])
                snap["can_configure_antigravity"] = local_live
                local_tasks = self._local_settings_error(hub=True) is None
                if local_tasks and not (app.demo_mode or snap["is_demo"]):
                    _attach_task_descriptions(app.store.data_dir, snap["tasks"])
                if "deepseek_balance" in snap:
                    snap["deepseek_balance"]["can_configure"] = self._local_settings() and not app.demo_mode
                if "codex_quota" in snap:
                    snap["codex_quota"]["can_configure"] = self._local_settings()
                if not local_tasks and not snap["is_demo"]:
                    from .cockpit import remote_summary
                    remote_summary(snap)
                    snap["task_details_hidden"] = True
                self._send_json(snap)
                return
            if path == "/api/orbit":
                snap = app.snapshot(force_demo=force_demo, lang=lang_q)
                if not self._local_settings() and not snap["is_demo"]:
                    from .cockpit import remote_summary
                    remote_summary(snap)
                self._send_json(snap["orbit"])
                return
            if path == "/api/remote-info":
                self._send_json(app.remote_info())
                return
            if path == "/api/tokens":
                days = int(qs.get("days", ["7"])[0] or 7)
                self._send_json(app.tokens(days=days, force_demo=force_demo))
                return
            if path == "/api/config":
                self._send_json(load_config(app.data_dir))
                return
            if path == "/icon-512.png":
                self._send_file(app.assets_dir / "tribody-icon.png")
                return

            routes = {
                "/": "index.html",
                "/index.html": "index.html",
                "/orbit": "orbit.html",
                "/embed/orbit": "orbit.html",
                "/widget": "widget.html",
                "/manifest.webmanifest": "manifest.webmanifest",
                "/favicon.svg": "favicon.svg",
                "/favicon.ico": "favicon.svg",
            }
            if path in routes:
                self._send_file(app.web_dir / routes[path])
                return

            candidate = (app.web_dir / path.lstrip("/")).resolve()
            if candidate.is_relative_to(app.web_dir.resolve()) and candidate.is_file():
                self._send_file(candidate)
                return

            self._send_json({"error": "not_found", "path": path}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            # Optional read-only LAN supervision guard: remote devices (e.g., iPad) can monitor freely
            if app.read_only_lan and not self._is_loopback():
                self._send_json(
                    {"ok": False, "error": "read_only_lan_supervision"},
                    HTTPStatus.FORBIDDEN,
                )
                return

            if path == "/api/preferences":
                from .preferences import Conflict, preferences
                self.close_connection = True
                if (self._local_settings_error(hub=True) or self.path != path
                        or self.headers.get_all("X-TriBody-Local") != ["1"]
                        or self.headers.get_content_type() != "application/json"
                        or self.headers.get("Transfer-Encoding")
                        or len(self.headers.get_all("Host", [])) != 1
                        or os.getenv("TRIBODY_EXECUTOR_CHILD") == "1"):
                    self._send_json({"ok": False}, HTTPStatus.FORBIDDEN)
                    return
                try:
                    request = self._read_json_body()
                    with app._settings_lock:
                        if app.demo_mode or request.get("demo") is not False:
                            raise PermissionError()
                        result = preferences(app.data_dir, request)
                except PermissionError:
                    self._send_json({"ok": False}, HTTPStatus.FORBIDDEN)
                except Conflict:
                    self._send_json({"ok": False}, HTTPStatus.CONFLICT)
                except (TypeError, ValueError, RecursionError):
                    self._send_json({"ok": False}, HTTPStatus.BAD_REQUEST)
                except OSError:
                    self._send_json({"ok": False}, HTTPStatus.INTERNAL_SERVER_ERROR)
                else:
                    self._send_json(result)
                return
            body = self._read_json_body()
            if path == "/api/cockpit":
                if (self._local_settings_error(hub=True) or self.headers.get("X-TriBody-Local") != "1"
                        or app.demo_mode or parsed.query or body.get("demo") is not False):
                    self._send_json({"ok": False}, HTTPStatus.FORBIDDEN)
                    return
                from .cockpit import project_view
                try:
                    view = project_view(app.store, body)
                    if app.demo_mode:
                        raise ValueError()
                except (ValueError, TypeError, KeyError, AttributeError, OSError, RuntimeError):
                    self._send_json({"ok": False}, HTTPStatus.BAD_REQUEST)
                    return
                self._send_json(view)
                return
            try:
                if path == "/api/demo/toggle":
                    app.configure(demo=bool(body.get("enabled", not app.demo_mode)))
                    self._send_json({"ok": True, "demo_mode": app.demo_mode})
                    return
                if path in ("/api/hub", "/api/executor", "/api/lane"):
                    is_executor = path == "/api/executor"
                    is_lane = path == "/api/lane"
                    reason = self._control_settings_error()
                    if reason or self.headers.get("X-TriBody-Local") != "1":
                        self._send_json({"error": reason or "hub_request_header"}, HTTPStatus.FORBIDDEN)
                        return
                    field = "lane" if is_lane else "provider"
                    value = body.get(field)
                    choices = LANES if is_lane else MODES if is_executor else HUB_PROVIDERS
                    if value not in choices:
                        error = "invalid_lane" if is_lane else "hub_invalid_provider"
                        self._send_json({"error": error}, HTTPStatus.BAD_REQUEST)
                        return
                    try:
                        if is_lane:
                            app.switch_lane(value)
                        elif is_executor:
                            app.switch_executor(value)
                        else:
                            app.switch_hub(value)
                    except HubUnavailable as exc:
                        status = HTTPStatus.FORBIDDEN if str(exc) == "hub_demo_mode" else HTTPStatus.CONFLICT
                        self._send_json({"error": str(exc)}, status)
                        return
                    except OSError:
                        self._send_json({"error": "hub_save_failed"}, HTTPStatus.INTERNAL_SERVER_ERROR)
                        return
                    self._send_json({"ok": True, field: value})
                    return
                if path == "/api/antigravity":
                    if (not self._local_settings() or self.headers.get("X-TriBody-Local") != "1"
                            or app.demo_mode):
                        self._send_json({"ok": False, "error": "local_live_only"}, HTTPStatus.FORBIDDEN)
                        return
                    if type(body.get("enabled")) is not bool:
                        raise ValueError("enabled must be a boolean")
                    app.configure(patch={"collectors": {"antigravity": {"enabled": body["enabled"]}}})
                    self._send_json({"ok": True, "enabled": body["enabled"]})
                    return
                if path == "/api/deepseek-balance/refresh":
                    if not self._local_settings() or self.headers.get("X-TriBody-Local") != "1" or app.demo_mode:
                        self._send_json({"ok": False, "error": "local_live_only"}, HTTPStatus.FORBIDDEN)
                        return
                    from .deepseek import refresh_balance
                    self._send_json(refresh_balance(app.store.data_dir))
                    return
                if path in ("/api/codex-quota", "/api/codex-quota/refresh"):
                    if (not self._local_settings() or self.headers.get("X-TriBody-Local") != "1"
                            or app.demo_mode or not uses_codex(app.store.get_config())):
                        self._send_json({"ok": False, "error": "local_live_codex_only"}, HTTPStatus.FORBIDDEN)
                        return
                    if path.endswith("/refresh"):
                        accepted = app.codex_quota.refresh()
                        self._send_json({"ok": accepted}, HTTPStatus.ACCEPTED if accepted else HTTPStatus.CONFLICT)
                        return
                    if type(body.get("enabled")) is not bool:
                        raise ValueError("enabled must be a boolean")
                    app.configure(patch={"collectors": {"codex_quota": {"enabled": body["enabled"]}}})
                    self._send_json({"ok": True, "enabled": body["enabled"]})
                    return
                if getattr(app, "demo_mode", False) is True and path in (
                    "/api/config", "/api/quotas", "/api/tasks", "/api/tasks/update",
                    "/api/decisions", "/api/decisions/resolve", "/api/sessions",
                    "/api/dispatches", "/api/gates/reserve", "/api/tokens",
                ):
                    self._send_json({"ok": False, "error": "hub_demo_mode"}, HTTPStatus.FORBIDDEN)
                    return
                if path == "/api/config":
                    if app.store.get_config().get("hub_switch"):
                        body.pop("hub_switch",None)
                        body.pop("executor_mode",None)
                        body.pop("lane", None)
                        if "roles" in body:
                            if not isinstance(body["roles"],dict): raise ValueError("Invalid roles")
                            for key in ("hub","executor"):
                                if key in body["roles"]:
                                    entry = body["roles"][key]
                                    if not isinstance(entry,dict): raise ValueError("Invalid role")
                                    entry.pop("provider",None)
                                    entry.pop("model",None)
                    elif "lane" in body and body["lane"] not in LANES:
                        raise ValueError("Invalid lane")
                    # Collector switches are managed by their localhost-only endpoints.
                    if "collectors" in body:
                        if not isinstance(body["collectors"], dict):
                            raise ValueError("collectors must be an object")
                        body["collectors"].pop("antigravity", None)
                        body["collectors"].pop("codex_quota", None)
                    self._send_json({"ok": True, "config": app.configure(patch=body)})
                    return
                if path == "/api/quotas":
                    updated = app.store.set_quota(
                        role=str(body.get("role", "")),
                        remaining_pct=body.get("remaining_pct"),
                        burn_rate_pct_per_h=body.get("burn_rate_pct_per_h"),
                        window_label=str(body.get("window_label", "5h window")),
                        source=str(body.get("source", "api")),
                        eta_minutes=body.get("eta_minutes"),
                        resets_at=body.get("resets_at"),
                    )
                    self._send_json({"ok": True, "quota": updated})
                    return
                if path == "/api/tasks":
                    task = app.store.create_task(
                        title=str(body.get("title", "")),
                        acceptance_level=body.get("acceptance_level", "auto"),
                        budget_minutes=body.get("budget_minutes"),
                        delivery_type=body.get("delivery_type"),
                        owner=str(body.get("owner", "hub")),
                        project=str(body.get("project", "default")),
                        notes=str(body.get("notes", "")),
                        track=str(body.get("track", "track2")),
                        status=str(body.get("status", "in_progress")),
                        receipt_verified=body.get("receipt_verified"),
                        stage=body.get("stage"),
                        progress=body.get("progress"),
                    )
                    self._send_json({"ok": True, "task": _public_task(task)}, HTTPStatus.CREATED)
                    return
                if path == "/api/tasks/update":
                    task = app.store.update_task(
                        str(body.get("task_id", "")),
                        status=body.get("status"),
                        owner=body.get("owner"),
                        stage=body.get("stage"),
                        progress=body.get("progress"),
                        notes=body.get("notes"),
                        rework_count=body.get("rework_count"),
                        expected_version=body.get("expected_version", body.get("version")),
                        receipt_verified=body.get("receipt_verified"),
                    )
                    self._send_json({"ok": True, "task": _public_task(task)})
                    return
                if path == "/api/decisions":
                    dec = app.store.create_decision(
                        question=str(body.get("question", "")),
                        options=list(body.get("options", [])),
                        task_id=body.get("task_id"),
                        recommended=body.get("recommended"),
                    )
                    self._send_json({"ok": True, "decision": dec}, HTTPStatus.CREATED)
                    return
                if path == "/api/decisions/resolve":
                    dec = app.store.resolve_decision(
                        str(body.get("decision_id", "")),
                        str(body.get("chosen", "")),
                    )
                    self._send_json({"ok": True, "decision": dec})
                    return
                if path == "/api/sessions":
                    sess = app.store.upsert_session(
                        session_id=str(body.get("session_id", "")),
                        role=str(body.get("role", "executor")),
                        label=str(body.get("label", "")),
                        status=str(body.get("status", "running")),
                        task_id=body.get("task_id"),
                    )
                    self._send_json({"ok": True, "session": sess})
                    return
                if path == "/api/dispatches":
                    ev = app.store.record_dispatch(
                        source=str(body.get("source", "hub")),
                        target=str(body.get("target", "executor")),
                        summary=str(body.get("summary", "")),
                        kind=str(body.get("kind", "dispatch")),
                        status=str(body.get("status", "active")),
                        task_id=body.get("task_id"),
                        receipt_hash=body.get("receipt_hash"),
                    )
                    self._send_json({"ok": True, "event": ev}, HTTPStatus.CREATED)
                    return
                if path == "/api/gates/reserve":
                    res = reserve_advisor_gate(
                        app.store,
                        event_id=str(body["event_id"]) if body.get("event_id") is not None else "",
                        gate=str(body.get("gate", "")),
                        reason=str(body.get("reason", "")),
                        override=bool(body.get("override", False)),
                    )
                    status = HTTPStatus.OK if res.get("allowed") else HTTPStatus.CONFLICT
                    self._send_json(res, status)
                    return
                if path == "/api/tokens":
                    extra: dict[str, Any] = {}
                    companies = body.get("companies")
                    if isinstance(companies, dict):
                        extra["companies"] = companies
                    for field in ("company", "provider", "model"):
                        value = body.get(field)
                        if isinstance(value, str) and value.strip():
                            extra[field] = value.strip()
                    row = app.store.record_token_day(
                        date_str=str(body.get("date", "")),
                        hub=int(body.get("hub", 0)),
                        executor=int(body.get("executor", 0)),
                        advisor=int(body.get("advisor", 0)),
                        **extra,
                    )
                    self._send_json({"ok": True, "row": row})
                    return
            except (ValueError, KeyError) as exc:
                self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            self._send_json({"error": "not_found", "path": path}, HTTPStatus.NOT_FOUND)

    return Handler


def run_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    data_dir: Path | None = None,
    demo_mode: bool = False,
    read_only_lan: bool = False,
) -> None:
    _configure_console_utf8()
    resolved = resolve_data_dir(data_dir)
    app = TriBodyApp(
        resolved,
        demo_mode=demo_mode,
        listen_host=host,
        listen_port=port,
        read_only_lan=read_only_lan,
    )
    server = TriBodyHTTPServer((host, port), make_handler(app))
    mode_tag = "DEMO" if demo_mode else "LIVE"
    lan_note = " · LAN READ-ONLY" if (host in ("0.0.0.0", "::") and read_only_lan) else (" · LAN" if host in ("0.0.0.0", "::") else "")
    print(f"TriBody Cockpit [{mode_tag}{lan_note}] listening on http://{host}:{port}")
    print(f"  Full Cockpit : http://127.0.0.1:{port}/")
    print(f"  3D Orbit HUD : http://127.0.0.1:{port}/orbit")
    print(f"  Mini Widget  : http://127.0.0.1:{port}/widget")
    if host in ("0.0.0.0", "::"):
        for ip in discover_lan_ips():
            print(f"  iPad / LAN   : http://{ip}:{port}/   (3D Orbit: http://{ip}:{port}/orbit)")
    print(f"  Workspace    : {resolved}")
    backup_stop = None
    try:
        app.configure()
        try:
            from .backup import start_daily
            backup_stop = start_daily(app, resolved)
        except Exception:
            print("TriBody backup: scheduler_unavailable")
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down TriBody Cockpit.")
    finally:
        if backup_stop is not None:
            backup_stop.set()
        app.close()
        server.server_close()
