#!/usr/bin/env python3
"""Stdlib Windows process/filesystem E2E. Only portable checks run elsewhere."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
WINDOWS = os.name == "nt"
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def eventually(check, timeout=30):
    deadline = time.monotonic() + timeout
    while True:
        if check():
            return
        if time.monotonic() >= deadline:
            raise TimeoutError("Condition did not become true")
        time.sleep(0.1)


def environment(home):
    env = dict(os.environ)
    env.pop("PYTHONUTF8", None)
    env.pop("PYTHONIOENCODING", None)
    env["TRIBODY_HOME"] = str(home)
    env["TRIBODY_PYTHON"] = sys.executable
    env["TRIBODY_NO_PAUSE"] = "1"
    return env


# Exercise the CLI in a separate process with only the project root and
# quota sources replaced. The three commands are absolute fixture paths.
FIXTURE_CLI = """
import os
from pathlib import Path
from tribody import executor, memory
from tribody.store import utc_now
from tribody.__main__ import main
memory.ROOT = Path(os.environ["TRIBODY_HOME"]).parent
executor.pools = lambda *_: {"Codex": dict(remaining_pct=80, window_label="5h", synced_at=utc_now())}
raise SystemExit(main())
"""


def cli(env, *args, structured=True, fixture=False, expected=0):
    entry = ["-c", FIXTURE_CLI] if fixture else ["-m", "tribody"]
    result = subprocess.run([sys.executable, *entry, *args], cwd=ROOT,
                            env=env, capture_output=True, timeout=40)
    if result.returncode != expected:
        try:
            reason = json.loads(result.stdout).get("state")
        except (ValueError, AttributeError):
            reason = None
        if not isinstance(reason, str) or not re.fullmatch("[a-z_]{1,64}", reason):
            reason = "unexpected_exit"
        raise AssertionError(f"CLI {args[0]} failed ({result.returncode}): {reason}")
    output = result.stdout.decode("utf-8")  # Strict: catches broken Windows console encoding.
    require("\ufffd" not in output, "Replacement characters in CLI output")
    return json.loads(output) if structured else output


def get(base, route, structured=True):
    with HTTP.open(base + route, timeout=5) as response:
        require(response.status == 200, f"HTTP failure: {route}")
        body = response.read()
        return json.loads(body) if structured else body


def kill_tree(proc):
    if WINDOWS:
        result = subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                                capture_output=True, timeout=20)
        require(result.returncode == 0 or proc.poll() is not None, "taskkill failed")
    elif proc.poll() is None:
        proc.terminate()
    proc.wait(timeout=20)


@contextmanager
def service(home, *flags):
    home.mkdir()
    (home / "config.json").write_text(json.dumps({"collectors": {"codex_quota": {"enabled": False}}}))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    command = (["cmd", "/d", "/c", r"scripts\start.cmd", *flags, "-Port", str(port)]
               if WINDOWS else [sys.executable, "-m", "tribody", "serve", "--port", str(port)])
    base = f"http://127.0.0.1:{port}"
    # File output avoids PIPE handles keeping the parent blocked on descendants.
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen(command, cwd=ROOT, env=environment(home), stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT)
        try:
            def ready():
                require(proc.poll() is None, "Service exited before readiness")
                try:
                    return get(base, "/api/health")["ok"] is True
                except OSError:
                    return False
            eventually(ready, 45)
            yield base
        finally:
            kill_tree(proc)
            def closed():
                with socket.socket() as sock:
                    sock.settimeout(0.3)
                    return sock.connect_ex(("127.0.0.1", port)) != 0
            eventually(closed, 10)


def cmd_service(root):
    for name, flags, demo, lan in (("demo", ["-Demo"], True, False),
                                  ("lan", ["-Lan", "-ReadOnlyLan"], False, True)):
        home = root / name
        with service(home, *flags) as base:
            require(get(base, "/api/health")["ok"], "Unhealthy service")
            require(get(base, "/api/state")["is_demo"] is demo, "Demo/live isolation failed")
            info = get(base, "/api/remote-info")
            require(info["lan_enabled"] is lan and info["read_only_lan"] is lan, "LAN flags lost")
            require("169.254." not in json.dumps(info), "Link-local address advertised")
            for route in ("/", "/orbit", "/widget", "/icon-512.png"):
                require(len(get(base, route, False)) > 50, f"Empty asset: {route}")
            require(get(base, "/manifest.webmanifest")["display"] == "standalone", "Manifest display")
        shutil.rmtree(home)  # Windows must release database and subprocess handles.
        require(not home.exists(), "Service directory remains locked")
    return {"modes": ["demo", "read_only_lan"], "process_tree_and_directory_cleanup": True}


def chinese_cli(root):
    home = root / "三体中文 workspace"
    env = environment(home)
    require("PYTHONUTF8" not in env, "UTF8 override still present")
    require(cli(env, "init")["ok"], "Init failed")
    require(cli(env, "quota", "advisor", "--remaining", "80")["remaining_pct"] == 80, "Quota failed")
    require(bool(cli(env, "status", structured=False).strip()), "Empty status")
    critical = cli(env, "status", "--priority", "critical", "--json")
    require(critical["must_consult"], "Critical priority not honored")
    session = cli(env, "session", "中文会话", "--role", "executor", "--label", "中文任务")
    require(session["label"] == "中文任务", "Session Unicode corrupted")
    dispatch = cli(env, "dispatch", "中文派单")
    require(dispatch["summary"] == "中文派单", "Dispatch Unicode corrupted")
    sessions = root / "空会话"
    sessions.mkdir()
    cli(env, "collect", "--once", "--enable", "--sessions-dir", str(sessions))
    require(cli(env, "gate", "--event-id", "中文关口", "--gate", "major_plan_fork",
                "--reason", "验证关口")["allowed"], "Gate denied")
    return {"commands": ["init", "quota", "status", "critical", "session", "dispatch", "collect", "gate"],
            "pythonutf8_unset": True}


def executors(root):
    home, workspace, binaries = root / "data", root / "projects" / "中文 workspace", root / "fake-bin"
    workspace.mkdir(parents=True)
    binaries.mkdir()
    env = environment(home)
    cli(env, "init")
    (binaries / "codex.cmd").write_text("@echo off\r\necho fake-codex-ok\r\nexit /b 0\r\n", encoding="ascii")
    (workspace / "test_receipt.py").write_text(
        "import unittest\nfrom pathlib import Path\nclass Receipt(unittest.TestCase):\n"
        " def test_output(self):\n"
        "  logs = list(Path('../../data/runs').glob('*.log'))\n"
        "  self.assertEqual(len(logs), 1)\n"
        "  self.assertIn('fake-codex-ok', logs[0].read_text(encoding='utf-8'))\n", encoding="utf-8")
    script = binaries / "worker.ps1"
    script.write_text("param([string]$Brief)\n[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)\nWrite-Output $Brief\nexit 0\n", encoding="utf-8-sig")
    config_path = home / "config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["collectors"]["codex_quota"]["enabled"] = False
    config["executors"]["codex"]["command"] = [str(binaries / "codex.cmd"), "exec", "{prompt}"]
    config["executors"]["powershell"] = {"command": [str(script), "{prompt}"]}
    # Handshake: the async child cannot finish until CLI has returned and releases it.
    worker = workspace / "async_worker.py"
    worker.write_text("from pathlib import Path\nimport time\n"
                      "deadline = time.monotonic() + 25\n"
                      "while not Path('release').exists():\n"
                      " if time.monotonic() > deadline: raise SystemExit(1)\n"
                      " time.sleep(.1)\nPath('finished').write_text('ok')\n", encoding="utf-8")
    config["executors"]["async"] = {"command": [sys.executable, str(worker)]}
    config_path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    base = ("dispatch", "--workspace", str(workspace))
    old = cli(env, *base, "--run", "--exec", "codex", "--wait", "中文执行任务",
              fixture=True, expected=1)
    require(old["state"] == "plan_context_required" and not old["ok"], "Legacy run accepted")
    require(not list((home / "runs").glob("*")), "Legacy run created artifacts")

    def planned(name, summary, *flags):
        task = cli(env, "task", "create", summary, "--project", workspace.name, fixture=True)
        args = (*base, "--exec", name, "--task-id", task["task_id"], "--client", task["hub_provider"],
                "--expected-version", str(task["version"]), "--operation", "test", *flags, summary)
        provider = "Codex" if name == "codex" else name

        def check(out):
            require(out["dry_run"] and out["preflight"]["executable"] and
                    out["task_version"] == task["version"], "Preflight failed")
            pick = out["selection"]
            if name == "codex":
                require(pick["allowed"] and pick["provider"] == provider and
                        pick["projected_pct"] == 80 and pick["estimate_pct"] == {"5h": None},
                        "Unexpected quota or approval")
            else:
                require(pick is None and out["executor"] == name, "Wrong local executor")

        preview = cli(env, *args, fixture=True)
        check(preview)
        require("plan_id" not in preview, "Preview issued plan")
        lock = ("--expect-provider", provider)
        plan = cli(env, *args, *lock, "--prepare-plan", fixture=True)
        check(plan)
        require(plan["plan_id"], "Missing plan")
        return (*args, *lock, "--run", "--plan-id", plan["plan_id"])

    result = cli(env, *planned("codex", "中文执行任务", "--wait", "--verify-cmd",
                               "python -m unittest discover -s ."), fixture=True)
    require(result["states"] == ["queued", "running", "done_unverified", "verified"], "CMD state chain")
    require(result["verification"]["verdict"] == "PASS", "Receipt failed")
    result = cli(env, *planned("powershell", "中文执行任务", "--wait"), fixture=True)
    require(result["states"] == ["queued", "running", "done_unverified"], "PS1 state chain")
    require("中文执行任务" in (home / result["log_file"]).read_text(encoding="utf-8"), "PS1 argument lost")
    args = planned("async", "异步执行任务")
    started = time.monotonic()
    result = cli(env, *args, fixture=True)
    # Open the process before releasing the worker, so PID reuse cannot confuse exit checks.
    import ctypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(0x00100000, False, result["pid"])
    try:
        require(handle, "Cannot inspect async worker")
        require(time.monotonic() - started < 15, "Async dispatch blocked")
        require(result["state"] == "running", "Async state is not running")
        require(not (workspace / "finished").exists(), "Async child did not wait for release")
    finally:
        (workspace / "release").touch()
        if handle:
            try:
                require(kernel.WaitForSingleObject(handle, 10000) == 0, "Async worker did not exit")
            finally:
                kernel.CloseHandle(handle)
    require((workspace / "finished").read_text() == "ok", "Async worker did not complete")
    shutil.rmtree(home)
    shutil.rmtree(workspace)
    return {"legacy_rejected": True, "planned_runs": 3, "cmd_receipt": "PASS", "ps1": "done_unverified", "async": "running", "directories_deleted": True}


def concurrent_inbox(root):
    filesystem = "portable filesystem"
    if WINDOWS:
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        volume = ctypes.create_unicode_buffer(1024)
        fs_name = ctypes.create_unicode_buffer(64)
        require(kernel.GetVolumePathNameW(str(root), volume, len(volume)), "Cannot resolve test volume")
        require(kernel.GetVolumeInformationW(volume.value, None, 0, None, None, None,
                                             fs_name, len(fs_name)), "Cannot inspect test filesystem")
        filesystem = fs_name.value
        require(filesystem == "NTFS", f"NTFS required, found {filesystem}")
    home = root / "data"
    with service(home) as base:
        inbox = home / "inbox"
        titles = {f"并发任务 {i}" for i in range(5)}
        for i, title in enumerate(sorted(titles)):
            (inbox / f"中文事件 {i}.json").write_text(json.dumps(
                {"type": "task", "title": title, "owner": "executor"}, ensure_ascii=False), encoding="utf-8")
        barrier = threading.Barrier(4)
        with ThreadPoolExecutor(max_workers=4) as pool:
            def poll(_):
                barrier.wait(timeout=10)
                for _ in range(10):
                    state = get(base, "/api/state")
                    time.sleep(0.1)
                return state
            states = list(pool.map(poll, range(4)))
        for state in states:
            actual = [task["title"] for task in state["tasks"]]
            require(set(actual) == titles and len(actual) == 5, "Lost or duplicated inbox events")
        archived = list((inbox / "processed").glob("*.json"))
        require(len(archived) == 5, "Expected five archived events")
        require(not list(inbox.glob("*.json")), "Unprocessed inbox files")
        require({json.loads(p.read_text(encoding="utf-8"))["title"] for p in archived} == titles, "Archive content mismatch")
    shutil.rmtree(home)
    return {"threads": 4, "events": 5, "archived": 5, "filesystem": filesystem}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, help="Also write JSON report to this file")
    args = parser.parse_args()
    report = {"ok": True, "platform": sys.platform, "python": sys.version.split()[0],
              "windows_full_suite": WINDOWS, "checks": {}}
    for name, function, windows_only in (("E2E-1", cmd_service, True), ("E2E-2", chinese_cli, False),
                                         ("E2E-3", executors, True), ("E2E-4", concurrent_inbox, False)):
        if windows_only and not WINDOWS:
            report["checks"][name] = {"status": "skipped", "reason": "Requires Windows"}
            continue
        try:
            with tempfile.TemporaryDirectory(prefix="tribody-e2e-") as tmp:
                detail = function(Path(tmp))
            report["checks"][name] = {"status": "passed", "detail": detail}
        except Exception as exc:
            report["ok"] = False
            report["checks"][name] = {"status": "failed", "error": str(exc) if isinstance(exc, AssertionError) else type(exc).__name__}
    output = json.dumps(report, indent=2, ensure_ascii=True)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(output + "\n", encoding="utf-8")
    print(output)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
