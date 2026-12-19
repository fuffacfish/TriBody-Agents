#!/usr/bin/env python3
"""End-to-end onboarding and smoke verification for TriBody."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sys
import tempfile
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tribody.lane import find_git  # noqa: E402
from tribody.server import TriBodyApp, make_handler  # noqa: E402


def check_rules_sync(root: Path) -> None:
    agents = (root / "AGENTS.md").read_text(encoding="utf-8").replace("\r\n", "\n").strip()
    desktop = (root / ".agents/rules/desktop.md").read_text(encoding="utf-8")
    lines = desktop.replace("\r\n", "\n").split("\n")
    if lines[0] == "---":
        try:
            end = lines.index("---", 1)
        except ValueError:
            raise ValueError("Unclosed YAML frontmatter in .agents/rules/desktop.md") from None
        lines = lines[end + 1:]
    body = "\n".join(lines).strip()
    if hashlib.sha256(agents.encode("utf-8")).digest() != hashlib.sha256(body.encode("utf-8")).digest():
        raise ValueError("Hub rules differ. Sync the bodies of AGENTS.md and .agents/rules/desktop.md.")


def check_hub_references(root: Path) -> None:
    manual = root / "docs/hub-runbook.md"
    entry = (root / "AGENTS.md").read_text(encoding="utf-8")
    if not manual.is_file() or "`docs/hub-runbook.md`" not in entry:
        raise ValueError("AGENTS.md must reference the Hub runbook")
    templates = root / "templates"
    snippet = (templates / "AGENTS_SNIPPET.template.md").read_text(encoding="utf-8")
    if "{{HUB_MODEL}}" not in snippet or "hub_provider" not in snippet:
        raise ValueError("Use the selected Hub in the rules template")
    for path in templates.glob("*.md"):
        body = path.read_text(encoding="utf-8")
        if re.search(r"(?i)\b(?:the hub|hub model)\s*(?:is|[:=(])\s*(?:gemini|codex|deepseek)|"
                     r"\b(?:gemini|codex|deepseek)\s+(?:is the|as) hub\b", body):
            raise ValueError(f"Hardcoded Hub in {path.name}")
        if path.name in ("AGENTS_SNIPPET.template.md", "ADVISOR_GATE_BRIEF.md"):
            links = re.findall(r"\]\(([^)]+)\)", body)
            if not any((path.parent / link).resolve() == manual.resolve() for link in links):
                raise ValueError(f"Missing Hub runbook link in {path.name}")


def check_toolchain() -> dict[str, bool]:
    return {"git": bool(find_git()), "node": bool(shutil.which("node"))}


def _get_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=5) as resp:
        assert resp.status == 200, f"GET {url} returned {resp.status}"
        return json.loads(resp.read().decode("utf-8"))


def _get_bytes(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=5) as resp:
        assert resp.status == 200, f"GET {url} returned {resp.status}"
        return resp.read()


def _post_json(url: str, payload: dict) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> int:
    try:
        check_rules_sync(ROOT)
        check_hub_references(ROOT)
    except (ValueError, OSError) as exc:
        print(f"rules_sync: {exc}", file=sys.stderr)
        return 1

    with tempfile.TemporaryDirectory(prefix="tribody-verify-") as tmp:
        tmp_path = Path(tmp)
        app = TriBodyApp(tmp_path, demo_mode=False)
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            health = _get_json(f"{base}/api/health")
            assert health["ok"] is True

            # Verify live workspace starts clean
            live = _get_json(f"{base}/api/state")
            assert live["is_demo"] is False
            assert live["tasks"] == []

            # Verify Demo mode preview is isolated and populates 3 planets + satellites + active links
            demo = _get_json(f"{base}/api/state?demo=1")
            assert demo["is_demo"] is True
            assert len(demo["orbit"]["nodes"]) == 3
            assert any(n["concurrent"] > 0 for n in demo["orbit"]["nodes"])
            assert any(l["active"] for l in demo["orbit"]["links"])

            # Verify live API mutations
            _post_json(f"{base}/api/quotas", {"role": "hub", "remaining_pct": 81.5, "burn_rate_pct_per_h": 4.0})
            _post_json(f"{base}/api/tasks", {"title": "Smoke test task", "owner": "executor", "project": "verify", "stage": "execute", "progress": 65})
            _post_json(f"{base}/api/sessions", {"session_id": "S-SMOKE", "role": "executor", "label": "Running smoke checks", "status": "running"})
            _post_json(f"{base}/api/dispatches", {"source": "hub", "target": "executor", "kind": "dispatch", "status": "active", "summary": "Smoke dispatch"})

            # Verify zero-permission inbox drop-in ingestion
            inbox_file = tmp_path / "inbox" / "smoke.json"
            inbox_file.write_text(json.dumps({"type": "quota", "role": "advisor", "remaining_pct": 74.0}), encoding="utf-8")

            after = _get_json(f"{base}/api/state")
            assert after["quotas"]["hub"]["remaining_pct"] == 81.5
            assert after["quotas"]["advisor"]["remaining_pct"] == 74.0
            assert len(after["tasks"]) == 1
            exec_node = next(n for n in after["orbit"]["nodes"] if n["id"] == "executor")
            assert exec_node["concurrent"] >= 1
            assert any(l["source"] == "hub" and l["target"] == "executor" and l["active"] for l in after["orbit"]["links"])

            # Verify remote-info endpoint
            remote = _get_json(f"{base}/api/remote-info")
            assert "lan_enabled" in remote

            # Verify Web App HTML views, PWA manifest, and icon serve cleanly
            for route in ("/", "/orbit", "/widget", "/manifest.webmanifest", "/favicon.svg", "/icon-512.png", "/orbit.js", "/cockpit.js", "/i18n.js"):
                body = _get_bytes(f"{base}{route}")
                assert len(body) > 50, f"Empty asset at {route}"

            print(json.dumps({
                "ok": True,
                "toolchain": check_toolchain(),
                "checked": [
                    "rules_sync",
                    "health",
                    "clean_live_workspace",
                    "demo_isolation_and_satellites",
                    "live_quota_task_session_dispatch_apis",
                    "zero_permission_inbox_collector",
                    "remote_info_lan_metadata",
                    "cockpit_orbit_widget_pwa_assets",
                ],
            }, indent=2))
            return 0
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    raise SystemExit(main())
