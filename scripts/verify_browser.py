#!/usr/bin/env python3
"""Real-browser end-to-end verification for TriBody Agents (macOS / Linux / Windows)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tribody.server import TriBodyApp, make_handler  # noqa: E402


def _launch_browser(playwright):
    # On CI VMs Playwright's bundled chromium is installed; locally fall back to system Chrome if needed.
    try:
        return playwright.chromium.launch(headless=True), "chromium"
    except Exception:
        return playwright.chromium.launch(channel="chrome", headless=True), "chrome"


def more(page, selector):
    if not page.locator("#moreMenu").is_visible():
        page.click("#moreBtn")
    page.click(selector)
    if page.locator("#moreMenu").is_visible():
        page.click("#moreBtn")


def refresh(page):
    if not page.locator("#menuBarPopover").is_visible():
        page.click("#menuBarBtn")
    with page.expect_response("**/api/state*"):
        page.click("#popoverRefresh")
    page.keyboard.press("Escape")


def _check_pwa_and_controls(page, base):
    for route in ("/manifest.webmanifest", "/icon-512.png", "/favicon.svg"):
        response = page.request.get(base + route)
        assert response.status == 200, route
        if route.endswith("webmanifest"):
            assert response.json()["display"] == "standalone"
        else:
            assert len(response.body()) > 50
    initial = page.locator("html").get_attribute("data-theme")
    page.keyboard.press("t")
    assert page.locator("html").get_attribute("data-theme") != initial
    page.keyboard.press("t")
    assert page.locator("html").get_attribute("data-theme") == initial
    more(page, "#demoToggle")
    page.wait_for_function("document.querySelector('#menuBarBtn').dataset.mode === 'live'")
    assert page.locator("#demoToggle").get_attribute("aria-pressed") == "false"
    live = page.request.get(base + "/api/state").json()
    assert live["is_demo"] is False
    more(page, "#demoToggle")
    page.wait_for_function("document.querySelector('#menuBarBtn').dataset.mode === 'demo'")
    assert page.request.get(base + "/api/state").json()["is_demo"] is True
    return live


def _check_antigravity(page, base, snapshot):
    """Drive the actual UI against synthetic responses, never starting a local collector."""
    ag = {"enabled": False, "roles": {"hub": "gemini", "advisor": "claude"}}
    snapshot.update(antigravity=ag, can_configure_antigravity=True,
                    hub_provider="Gemini", executor_provider="Codex",
                    codex_quota={"enabled": False, "can_configure": True})
    nodes = {n["id"]: n for n in snapshot["orbit"]["nodes"]}
    nodes["executor"].update(shared_with=None, remaining_pct=None)
    changes = []

    def toggle(route):
        req = route.request
        changes.append((req.method, req.headers.get("x-tribody-local"), req.post_data_json))
        ag.update(enabled=req.post_data_json["enabled"], quota_status="ok", activity_status="ok")
        nodes["hub"].update(activity="idle", source="agy_usage", pool="gemini", window="7d", remaining_pct=23)
        nodes["advisor"].update(activity="running", source="agy_usage", pool="claude_gpt", window="5h",
                                remaining_pct=0, active=True, concurrent=1)
        route.fulfill(json={"ok": True})

    page.route("**/api/state*", lambda route: route.fulfill(json=snapshot))
    page.route("**/api/antigravity", toggle)
    page.goto(base + "/?lang=zh")
    if not page.locator("#controlStrip").evaluate("el => el.open"):
        page.click("#controlStrip > summary")
    page.click("#agyToggle")
    page.wait_for_selector('#agyToggle[aria-pressed="true"]')
    assert page.evaluate("(node) => TriBodyI18n.quotaPool(node)", nodes["advisor"]) == "Claude/GPT 共享"
    cards = page.locator("#quotaGrid .quota-card")
    assert "Claude" in cards.nth(2).inner_text() and "5h" in cards.nth(2).inner_text()
    assert "空闲" in page.locator("#quotaGrid").inner_text()
    assert "运行中" in page.locator("#quotaGrid").inner_text()
    assert "运行中" in cards.nth(2).inner_text()
    assert "Claude" in page.locator(".orbit-nodes").inner_text()
    assert page.locator('#quotaForm option:disabled').count() == 2
    assert page.locator("#quotaGrid .ring-center").all_text_contents() == ["23%", "—", "0%"]
    assert page.locator("[data-edit-quota]").count() == 1
    more(page, '[data-set-lang="en"]')
    page.wait_for_selector("#agyStatus:has-text('Quotas synced')")
    ag.update(quota_status="missing_cli", activity_status="partial", unattributed=1)
    for key in ag["roles"]:
        nodes[key].update(remaining_pct=None, activity="unknown", active=False, concurrent=0)
    refresh(page)
    page.wait_for_selector("#agyStatus:has-text('PATH')")
    assert "Unidentified model" in page.locator("#agyStatus").inner_text()
    assert all("agy · Unknown" in cards.nth(i).inner_text() for i in (0, 2))
    assert page.locator("#quotaGrid .ring-center").all_text_contents() == ["—", "—", "—"]
    page.click("#agyToggle")
    page.wait_for_selector('#agyToggle[aria-pressed="false"]')
    assert changes == [("POST", "1", {"enabled": enabled}) for enabled in (True, False)]
    snapshot["can_configure_antigravity"] = False
    refresh(page)
    page.wait_for_selector("#agyToggle", state="hidden")
    assert page.locator("#agySync").is_visible()


def _check_task_views(page, base):
    snapshot = page.request.get(base + "/api/state").json()
    notes = "Long description " * 80 + "end"
    snapshot["tasks"] = [
        dict(task_id=f"T-VIEW{i:02}", title=f"Fixture {i}", owner="hub", project="alpha",
             stage="done" if i else "execute", status="done" if i else "blocked",
             created_at="2026-01-01T00:00:00Z", updated_at=f"2026-01-{i + 1:02}T00:00:00Z",
             notes=notes if i else "Blocked fixture", events=[])
        for i in range(24)
    ]
    snapshot["tasks"][-1].update(
        receipt_verified=True,
        workflow=dict(
            result=dict(entry="<b>Output</b>", how="Try it", verified="Checked locally"),
            issues={"default": 1}),
        acceptance_plan=dict(
            level="L1", goal="Working core features", reason="Routine functional check",
            required_checks=["Run main features"], budget_seconds=0, auto_rework_limit=0))
    page.route("**/api/state*", lambda route: route.fulfill(json=snapshot))
    page.goto(base + "/?lang=en")
    page.wait_for_selector("#taskRows .task-row")
    assert page.locator("#taskRows .task-row").count() == 1
    assert page.locator("#taskRows .task-description").inner_text()
    assert page.locator("#recentRows article").evaluate_all(
        "rows => rows.map(r => r.dataset.taskId)") == ["T-VIEW23", "T-VIEW22", "T-VIEW21"]
    card = page.locator('#recentRows [data-task-id="T-VIEW23"]')
    visible = card.inner_text()
    assert all(x in visible for x in ("<b>Output</b>", "Try it", "Acceptance passed"))
    assert all(x not in visible for x in ("T-VIEW23", "alpha", "Checked locally", "Stage notes"))
    card.locator("[data-inspect-task]").click()
    assert page.locator("#taskDetailDialog button.superLevel").is_visible()
    assert page.locator("#detailHeading:focus").count() == 1
    assert not page.locator("#superTip").is_visible()
    detail = page.inner_text("#taskDetailBody")
    assert all(x in detail for x in ("alpha", "Checked locally", "General issue"))
    assert "Undecided" not in detail
    page.keyboard.press("Escape")
    page.wait_for_selector("#taskDetailDialog:not([open])", state="attached")
    page.click("#recentDone summary")
    page.click("#taskHistory")
    page.click("#taskNext")
    assert page.locator("#taskRows article").count() == 10
    page.locator("#taskRows [data-inspect-task]").first.focus()
    page.eval_on_selector("#tasksList", "el => el.scrollTop = 100")
    snapshot["tasks"][13]["title"] = "Updated fixture"
    page.keyboard.press("r")
    page.wait_for_selector("#taskRows .task-title:text-is('Updated fixture')")
    assert page.inner_text("#taskPage") == "2 / 3"
    assert page.evaluate("document.activeElement.dataset.inspectTask") == "T-VIEW13"
    assert page.eval_on_selector("#tasksList", "el => el.scrollTop") == 100
    page.click("#taskNext")
    assert page.locator("#taskRows article").count() == 3
    assert page.is_disabled("#taskNext")
    page.click("#taskCurrent")
    assert not page.eval_on_selector("#recentDone", "el => el.open")
    page.fill("#taskSearch", "T-VIEW04")
    page.click("#taskRows [data-inspect-task]")
    assert page.text_content("#taskDetailBody .task-description") == notes
    page.keyboard.press("Escape")
    page.fill("#taskSearch", "missing-fixture")
    assert page.is_visible("#taskRows .empty-note")


def _check_handover(page, app, base):
    # Insert the handover between rendering the task and sending the update.
    task = app.store.create_task("Handover fixture", project="alpha", stage="execute")
    ident = task["task_id"]
    page.goto(base + "/?lang=zh")
    row = page.locator(f'.task-row[data-task-id="{ident}"]')
    review = row.locator('[data-next="review"]')
    review.wait_for()
    before = []

    def transfer(route):
        assert route.request.post_data_json["expected_version"] == task["version"]
        with app.store._task_write() as rows:
            item = next(t for t in rows if t["task_id"] == ident)
            item.update(handover=[dict(action="confirm", to="Codex")], version=task["version"] + 1)
        before.append(app.store.tasks_path.read_bytes())
        route.continue_()

    page.route("**/api/tasks/update", transfer, times=1)
    with page.expect_response("**/api/tasks/update") as response:
        review.click()
    assert response.value.status == 400
    assert response.value.json()["error"] == "stale_task_version"
    page.wait_for_selector("#toast:visible")
    assert "刷新" in page.locator("#toast").inner_text()
    # Even a current version and a client name cannot grant the browser control.
    refused = page.request.post(base + "/api/tasks/update", data={
        "task_id": ident, "status": "review", "expected_version": task["version"] + 1, "client": "Codex"
    })
    assert refused.status == 400
    assert refused.json()["error"] == "handover_requires_client_and_version"
    assert before == [app.store.tasks_path.read_bytes()]
    row.get_by_text("已确认交接", exact=False).wait_for()
    assert row.locator("[data-task-status], [data-task-rework]").count() == 0
    assert row.locator("[data-inspect-task]").is_visible()
    more(page, '[data-set-lang="en"]')
    row.get_by_text("Handed over.", exact=False).wait_for()

    normal = app.store.create_task("Normal fixture", project="alpha", stage="execute")
    refresh(page)
    page.click(f'[data-task-status="{normal["task_id"]}"][data-next="review"]')
    page.locator(f'[data-task-status="{normal["task_id"]}"][data-next="review"]').wait_for(state="detached")
    saved = next(t for t in app.store.get_tasks() if t["task_id"] == normal["task_id"])
    assert saved["status"] == "review"


def main() -> int:
    if not __debug__:
        print("Browser checks require Python assertions. Disable -O / PYTHONOPTIMIZE.", file=sys.stderr)
        return 2
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Playwright is required: pip install playwright && playwright install chromium", file=sys.stderr)
        return 2

    errors: list[str] = []
    checks: dict[str, bool] = {}
    browsers = {}

    with tempfile.TemporaryDirectory(prefix="tribody-browser-") as tmp:
        app = TriBodyApp(Path(tmp), demo_mode=True, listen_host="0.0.0.0", listen_port=8765, read_only_lan=True)
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
        port = server.server_address[1]
        app.listen_port = port
        # Exercise local UI transitions without turning on live collectors.
        for monitor in (app.monitor, app.codex_quota, app.deepseek_balance):
            monitor.configure = lambda *args, **kwargs: None
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            with sync_playwright() as p:
                for channel in (["chromium", "msedge"] if sys.platform == "win32" else ["chromium"]):
                    checks = {}
                    before = len(errors)
                    app.demo_mode = True
                    try:
                        if channel == "msedge":
                            browser = p.chromium.launch(channel=channel, headless=True)
                        else:
                            browser, channel = _launch_browser(p)
                    except Exception as exc:
                        missing_edge = any(message in str(exc).lower() for message in (
                            "executable doesn't exist", "chromium distribution 'msedge' is not found"))
                        if channel == "msedge" and missing_edge:
                            browsers[channel] = {"status": "skipped", "reason": "Microsoft Edge is not installed"}
                        else:
                            errors.append(f"{channel} launch failed: {exc}")
                            browsers[channel] = {"status": "failed"}
                        continue
                    try:
                        # 1. Desktop viewport (1440x960)
                        ctx = browser.new_context(viewport={"width": 1440, "height": 960})
                        page = ctx.new_page()
                        page.on("pageerror", lambda e: errors.append(f"desktop pageerror: {e}"))
                        page.on("console", lambda m: errors.append(f"desktop console.{m.type}: {m.text}") if m.type == "error" else None)

                        page.goto(f"{base}/", wait_until="networkidle")
                        page.wait_for_timeout(900)
                        assert "三体" in page.locator(".wordmark").inner_text(), "Default UI should be Simplified Chinese"

                        # Verify 3 quota rings + non-blank 3D canvas
                        rings = page.locator("#quotaGrid .quota-card").count()
                        assert rings == 3, f"Expected 3 quota cards, got {rings}"
                        non_blank = page.evaluate("""() => {
                            const c = document.querySelector('#orbitMount canvas');
                            if (!c || !c.width || !c.height) return false;
                            const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
                            for (let i = 3; i < d.length; i += 64) { if (d[i] > 0) return true; }
                            return false;
                        }""")
                        assert non_blank, "3D orbit canvas rendered blank"
                        checks["desktop_cockpit_and_3d_canvas"] = True
                        live = _check_pwa_and_controls(page, base)
                        checks["pwa_theme_and_live_controls"] = True
                        assert page.locator("#agySync").evaluate("el => el.hidden")
                        ag_page = ctx.new_page()
                        ag_page.on("pageerror", lambda e: errors.append(f"antigravity pageerror: {e}"))
                        _check_antigravity(ag_page, base, live)
                        ag_page.close()
                        checks["local_antigravity_switch_and_status"] = True

                        # Verify zero-permission Menu-Bar Dropdown (click + shortcut M)
                        page.click("#menuBarBtn")
                        page.wait_for_timeout(200)
                        assert page.locator("#menuBarPopover").is_visible()
                        assert page.locator("#popoverRings .popover-ring-item").count() == 3
                        assert page.locator("#popoverTasks .popover-task-row").count() >= 1
                        checks["menubar_dropdown_popover"] = True

                        # Close popover, test Command Palette, iPad/LAN modal, Usage tab & Bilingual switch
                        page.keyboard.press("Escape")
                        page.wait_for_timeout(150)
                        assert not page.locator("#menuBarPopover").is_visible()

                        for shortcut in ("Control+k", "Meta+k"):
                            page.keyboard.press(shortcut)
                            assert page.locator("#cmdDialog").is_visible(), shortcut
                            assert page.locator("#cmdQuery").evaluate("(el) => el === document.activeElement")
                            page.keyboard.press(shortcut)
                            assert not page.locator("#cmdDialog").is_visible(), shortcut
                        expected_shortcut = page.evaluate("() => /Mac|iPhone|iPad|iPod/i.test(navigator.userAgentData?.platform || navigator.platform) ? '⌘K' : 'Ctrl+K'")
                        assert page.locator("#cmdBtn").inner_text() == expected_shortcut
                        checks["command_palette_shortcuts"] = True

                        # Exercise both label branches even on a single OS runner.
                        for platform, label in (("Win32", "Ctrl+K"), ("MacIntel", "⌘K")):
                            platform_ctx = browser.new_context()
                            platform_ctx.add_init_script(
                                "Object.defineProperty(navigator, 'platform', {value: " + json.dumps(platform) + "});"
                                "Object.defineProperty(navigator, 'userAgentData', {value: undefined});"
                            )
                            platform_page = platform_ctx.new_page()
                            platform_page.goto(base, wait_until="networkidle")
                            assert platform_page.locator("#cmdBtn").inner_text() == label
                            more(platform_page, '[data-set-lang="en"]')
                            assert platform_page.locator("#cmdBtn").inner_text() == label
                            assert platform_page.locator('#helpDialog [data-i18n="btnCmd"]').inner_text() == label
                            platform_ctx.close()
                        checks["windows_and_mac_shortcut_labels"] = True

                        more(page, "#lanBtn")
                        page.wait_for_timeout(200)
                        assert page.locator("#lanDialog").is_visible()
                        page.keyboard.press("Escape")
                        checks["lan_supervision_modal"] = True

                        more(page, '[data-set-lang="en"]')
                        page.wait_for_timeout(250)
                        assert "Three-Body Agent Cockpit" == page.locator(".wordmark").get_attribute("title")
                        checks["bilingual_en_switch"] = True

                        page.click('[data-tab="usage"]')
                        page.wait_for_timeout(350)
                        assert page.locator("#donutWrap svg").count() == 1
                        assert page.locator("#barsWrap svg").count() == 1
                        checks["usage_charts"] = True

                        # 2. Standalone /orbit & /widget pages
                        orbit_page = ctx.new_page()
                        orbit_page.on("pageerror", lambda e: errors.append(f"orbit pageerror: {e}"))
                        orbit_page.goto(f"{base}/orbit?lang=en", wait_until="networkidle")
                        orbit_page.wait_for_timeout(800)
                        assert orbit_page.locator("#sideQuotas .quota-card").count() == 3
                        checks["standalone_orbit_hud"] = True

                        widget_page = ctx.new_page()
                        widget_page.on("pageerror", lambda e: errors.append(f"widget pageerror: {e}"))
                        widget_page.goto(f"{base}/widget", wait_until="networkidle")
                        widget_page.wait_for_timeout(500)
                        assert widget_page.locator("#widgetRings .popover-ring-item").count() == 3
                        checks["standalone_widget_hud"] = True

                        # 3. Narrow iPad / mobile viewport (390x844)
                        mobile_ctx = browser.new_context(viewport={"width": 390, "height": 844})
                        m_page = mobile_ctx.new_page()
                        m_page.on("pageerror", lambda e: errors.append(f"mobile pageerror: {e}"))
                        m_page.goto(f"{base}/orbit?lang=en", wait_until="networkidle")
                        m_page.wait_for_timeout(600)
                        assert m_page.locator("#orbitFull canvas").is_visible()
                        checks["narrow_viewport_orbit"] = True

                        # 4. Verify independent single-planet active pulse WITHOUT any active links
                        pulse_page = ctx.new_page()
                        pulse_page.on("pageerror", lambda e: errors.append(f"pulse pageerror: {e}"))
                        pulse_page.route("**/api/state*", lambda route: route.fulfill(
                            status=200,
                            content_type="application/json",
                            body=json.dumps({
                                "is_demo": False,
                                "server_time": "2026-12-09T00:00:00Z",
                                "routing": {"summary_zh": "测试单星脉冲", "summary_en": "Single-node pulse test"},
                                "orbit": {
                                    "is_demo": False,
                                    "server_time": "2026-12-09T00:00:00Z",
                                    "nodes": [
                                        {"id": "hub", "name": "Hub", "provider": "Gemini", "color": "#3B82F6", "accent": "#7C3AED", "radius": 0.59, "active": False, "concurrent": 0, "satellites": [], "pressure": "normal", "remaining_pct": 80},
                                        {"id": "executor", "name": "Executor", "provider": "Codex", "color": "#10A37F", "accent": "#34D399", "radius": 0.31, "active": True, "concurrent": 1, "satellites": [{"id": "S-1", "label": "Solo work"}], "pressure": "normal", "remaining_pct": 65},
                                        {"id": "advisor", "name": "Advisor", "provider": "Claude", "color": "#D97757", "accent": "#FFB547", "radius": 0.34, "active": False, "concurrent": 0, "satellites": [], "pressure": "normal", "remaining_pct": 55},
                                    ],
                                    "links": [],
                                    "events": [],
                                },
                            }),
                        ))
                        pulse_page.goto(f"{base}/orbit", wait_until="networkidle")
                        pulse_page.wait_for_timeout(400)
                        assert pulse_page.locator("#orbitFull").get_attribute("data-active-pulses") == "executor"
                        snap1 = pulse_page.locator("#orbitFull canvas").screenshot()
                        pulse_page.wait_for_timeout(650)
                        snap2 = pulse_page.locator("#orbitFull canvas").screenshot()
                        assert snap1 != snap2, "Active planet without links must animate visible pulse frames"
                        checks["independent_single_planet_pulse_without_links"] = True
                        pulse_page.close()
                        orbit_page.goto(base + "/orbit?demo=1")
                        orbit_page.wait_for_selector('#demoBtn[aria-pressed="true"]')
                        orbit_page.click("#demoBtn")
                        orbit_page.wait_for_selector('#demoBtn[aria-pressed="false"]')
                        assert "demo=" not in orbit_page.url and not app.demo_mode
                        checks["standalone_demo_exit"] = True
                        # This page intentionally receives a 400 for the stale write.
                        task_page = ctx.new_page()
                        task_page.on("pageerror", lambda e: errors.append(f"handover pageerror: {e}"))
                        views_page = ctx.new_page()
                        _check_task_views(views_page, base)
                        views_page.close()
                        checks["task_views"] = True
                        _check_handover(task_page, app, base)
                        task_page.close()
                        checks["handover_readonly_and_stale_action"] = True
                    except Exception as exc:
                        errors.append(f"{channel}: {type(exc).__name__}: {exc}")
                    finally:
                        browser.close()
                        browsers[channel] = {"status": "failed" if len(errors) > before else "passed", "checks": dict(checks)}
        finally:
            server.shutdown()
            server.server_close()
            app.close()

    report = {
        "ok": not errors and all(b["status"] == "passed" for b in browsers.values()),
        "platform": sys.platform,
        "python": sys.version.split()[0],
        "checks": {key: all(b.get("checks", {}).get(key, False) for b in browsers.values())
                   for key in sorted({k for b in browsers.values() for k in b.get("checks", {})})},
        "browsers": browsers,
        "errors": errors,
    }
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
