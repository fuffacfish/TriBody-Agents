"""TriBody Windows launcher and tray owner."""
from pathlib import Path
import ctypes, hashlib, json, os, queue, shutil, socket, subprocess as sp, sys, threading, time, urllib.request
from tribody.config import load_config

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'data'
HOME = Path.home()
APP = HOME / 'AppData/Local/Programs/antigravity/Antigravity.exe'
PY = Path(sys.executable).with_name('python.exe')
BASE = 'http://127.0.0.1:8765'
APP_ID = 'ndclgahegldohknijikipmikgfefalhe'
PORT = 40000 + int(hashlib.sha256(str(ROOT).lower().encode()).hexdigest()[:6], 16) % 20000
NO_CONSOLE = getattr(sp, 'CREATE_NO_WINDOW', 0)
ACTIVE = {'running', 'in_progress', 'active', 'pending', 'queued', 'dispatched'}


def api(path, timeout=.8):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(BASE + path, timeout=timeout) as response:
        return json.load(response)


def health(needs_hub_switch=False):
    try:
        data = api('/api/health', .6)
        if needs_hub_switch and data.get('ok') is True and data.get('hub_switch_version', 0) < 3:
            raise RuntimeError('当前后台版本不支持新版主星切换。请退出本项目的后台服务，再打开三体工作台。')
        return data.get('ok') is True and data.get('demo_mode') is False and 'read_only_client' in data
    except (OSError, ValueError, AttributeError):
        return False


def state():
    try:
        result = api('/api/state', 1.5)
        return result if isinstance(result, dict) and result.get('is_demo') is False and isinstance(result.get('tasks'), list) else None
    except (OSError, ValueError, AttributeError):
        return None


def task_busy(task):
    result = task.get('run_result')
    if task.get('active_run_id') or result == 'running':
        return True
    stage = str(task.get('status', '')).lower()
    if stage == 'in_progress' and task.get('run_id') and result in ('failed', 'timeout', 'interrupted', 'done_unverified'):
        return False
    return stage in ACTIVE


def busy(snapshot):
    if snapshot is None:
        return True
    # Account activity and old dispatch records are not running local jobs.
    return any(task_busy(t) for t in snapshot.get('tasks', [])) or any(
        s.get('status') in ACTIVE and (s.get('session_id', 'RUN-').startswith('RUN-') or s.get('task_id'))
        for s in snapshot.get('sessions', []))


def status(snapshot):
    if snapshot is None:
        return '服务：离线 · 任务：未知'
    tasks = snapshot['tasks']
    count = sum(task_busy(t) for t in tasks if isinstance(t, dict))
    return f'服务：运行中 · 任务：{count} 进行中 / {len(tasks)} 总计'


def edge_proxy():
    candidates = [Path(os.environ.get('PROGRAMFILES(X86)', r'C:\Program Files (x86)')) / 'Microsoft/Edge/Application/msedge_proxy.exe',
                  Path(os.environ.get('PROGRAMFILES', r'C:\Program Files')) / 'Microsoft/Edge/Application/msedge_proxy.exe',
                  Path(os.environ.get('LOCALAPPDATA', str(HOME / 'AppData/Local'))) / 'Microsoft/Edge/Application/msedge_proxy.exe']
    found = shutil.which('msedge_proxy.exe')
    if found: candidates.append(Path(found))
    return next((p for p in candidates if p.is_file()), None)


def edge_windows():
    # The short-lived msedge_proxy process hands the HWND to a shared Edge process.
    found = {}
    if os.name != 'nt': return found
    user, kernel = ctypes.windll.user32, ctypes.windll.kernel32
    kernel.OpenProcess.restype = ctypes.c_void_p
    @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
    def collect(hwnd, unused):
        h = ctypes.c_void_p(hwnd)
        if not user.IsWindowVisible(h): return True
        title = ctypes.create_unicode_buffer(512)
        user.GetWindowTextW(h, title, len(title))
        if 'TriBody' not in title.value: return True
        pid = ctypes.c_ulong()
        user.GetWindowThreadProcessId(h, ctypes.byref(pid))
        proc = ctypes.c_void_p(kernel.OpenProcess(0x1000, False, pid.value))
        if not proc: return True
        try:
            exe = ctypes.create_unicode_buffer(2048)
            size = ctypes.c_ulong(len(exe))
            if not kernel.QueryFullProcessImageNameW(proc, 0, exe, ctypes.byref(size)): return True
            if Path(exe.value).name.lower() != 'msedge.exe': return True
            if title.value in ('TriBody 三体 Agent 监工台', 'TriBody — 三体 Agent 监工台'):
                found['/'] = (hwnd, pid.value)
            elif title.value == 'TriBody — 3D 协同星盘':
                found['/orbit'] = (hwnd, pid.value)
        finally:
            kernel.CloseHandle(proc)
        return True
    user.EnumWindows(collect, 0)
    return found


def open_app(path, windows):
    current = edge_windows().get(path)
    if current:
        hwnd = ctypes.c_void_p(current[0])
        user = ctypes.windll.user32
        if user.IsIconic(hwnd): user.ShowWindow(hwnd, 9)
        user.SetForegroundWindow(hwnd)
        return
    proxy = edge_proxy()
    if not proxy: raise RuntimeError('未找到 Edge App 启动器')
    args = ([str(proxy), '--profile-directory=Default', f'--app-id={APP_ID}', f'--app-url={BASE}/']
            if path == '/' else [str(proxy.with_name('msedge.exe')), '--profile-directory=Default', f'--app={BASE}/orbit'])
    sp.Popen(args, cwd=ROOT)
    for _ in range(40):
        opened = edge_windows().get(path)
        if opened:
            windows[path] = opened
            break
        time.sleep(.1)


def close_windows(windows):
    # Never close a reused window or an ordinary Edge tab.
    current = edge_windows()
    for path, identity in windows.items():
        if current.get(path) == identity:
            ctypes.windll.user32.PostMessageW(ctypes.c_void_p(identity[0]), 0x0010, 0, 0)


def configure():
    os.chdir(ROOT)
    os.environ.update(PYTHONUTF8='1', TRIBODY_HOME=str(DATA),
        PATH=os.pathsep.join([str(PY.parent), str(HOME / '.codex/.sandbox-bin'),
                              str(HOME / 'AppData/Local/agy/bin'), os.environ.get('PATH', '')]))


def launch_service(needs_switch, lan=False):
    DATA.mkdir(parents=True, exist_ok=True)
    cmd = [str(PY), '-u', '-m', 'tribody', 'serve', '--port', '8765']
    cmd.extend(['--lan'] if lan else ['--host', '127.0.0.1'])
    with open(DATA / 'desktop.log', 'ab') as log:
        proc = sp.Popen(cmd,
            stdin=sp.DEVNULL, stdout=log, stderr=log, creationflags=NO_CONSOLE, cwd=ROOT)
    for _ in range(50):
        if health(needs_switch): return proc
        if proc.poll() is not None: break
        time.sleep(.25)
    raise RuntimeError('监工台未就绪，请检查端口 8765 或查看 ' + str(DATA / 'desktop.log'))


def stop_service(proc):
    if proc is None or proc.poll() is not None: return False
    proc.terminate()  # Only the Popen handle created by this desktop instance.
    try: proc.wait(timeout=5)
    except sp.TimeoutExpired: return False
    return True


def launch_hub(cfg):
    if cfg['roles']['hub']['provider'] == 'DeepSeek':
        return  # Open the repository manually in Harness Desktop.
    codex = cfg['roles']['hub']['provider'] == 'Codex'
    if not codex and not APP.exists(): raise RuntimeError('未找到反重力桌面版 ' + str(APP))
    if codex:
        cli = Path(cfg['executors']['codex']['command'][0])
        gui = cli.parent.parent / 'Codex.exe'
        if cli.parent.name.lower() == 'resources' and gui.is_file() and 'WindowsApps' in gui.parts:
            try: sp.Popen([str(gui), str(ROOT)], cwd=ROOT); return
            except OSError: pass
        os.startfile(r'shell:AppsFolder\OpenAI.Codex_2p2nqsd0c76g0!App')
        return
    sp.Popen([str(APP), str(ROOT)], cwd=ROOT)
    marker = DATA / 'desktop-welcome.seen'
    if not marker.exists():
        ctypes.windll.user32.MessageBoxW(0, '请在反重力中选择 TriBody-Agents 项目。若尚未添加，请点击新建项目 → 添加文件夹，选择：\n\n' + str(ROOT), '三体工作台 · 首次使用', 0x10040)
        marker.touch()


def mutex():
    if os.name != 'nt': return None, False
    name = 'Local\\TriBodyDesktop-' + hashlib.sha256(str(ROOT).lower().encode()).hexdigest()[:24]
    ctypes.windll.kernel32.CreateMutexW.restype = ctypes.c_void_p
    handle = ctypes.windll.kernel32.CreateMutexW(None, False, name)
    if not handle: raise ctypes.WinError()
    return handle, ctypes.windll.kernel32.GetLastError() == 183


def notify_existing(tray_only):
    try:
        with socket.create_connection(('127.0.0.1', PORT), timeout=.8) as sock:
            sock.sendall(b'TRAY_ONLY\n' if tray_only else b'WAKE\n')
        return True
    except OSError: return False


def listen(sock, commands):
    while True:
        try: conn, _ = sock.accept()
        except OSError: return
        with conn:
            conn.settimeout(1)
            try: command = conn.recv(32).strip().decode('ascii')
            except (OSError, UnicodeError): continue
            if command in ('WAKE', 'TRAY_ONLY'): commands.put(command)


def read_tray(proc, commands):
    for line in proc.stdout: commands.put(line.strip())
    commands.put('TRAY_CLOSED')


def send_tray(proc, line):
    try: proc.stdin.write(line + '\n'); proc.stdin.flush()
    except (OSError, ValueError): pass


def run(tray_only=False, lan=False):
    configure()
    cfg = load_config(DATA)
    needs_switch = bool(cfg.get('hub_switch'))
    if not tray_only:
        shortcut = ROOT / 'TriBody.lnk'
        if shortcut.exists():
            try:
                dst = HOME / 'Desktop' / '三体工作台.lnk'
                if dst.parent.is_dir() and not dst.exists(): shutil.copyfile(shortcut, dst)
            except OSError: pass
    service = None
    if not health(needs_switch):
        service = launch_service(needs_switch, lan)
    snapshot = state()
    # The live DSH card projects its running model over the saved executor.
    saved = snapshot.get('config') if snapshot else None
    if saved and 'configured_executor' in snapshot:
        saved = dict(saved, roles=dict(saved['roles'], executor=snapshot['configured_executor']))
    if saved != cfg:
        stop_service(service)
        raise RuntimeError('端口 8765 的服务无法确认属于本项目')
    windows = {}
    if not tray_only:
        open_app('/', windows)
    commands = queue.Queue()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', PORT)); sock.listen(4)
        threading.Thread(target=listen, args=(sock, commands), daemon=True).start()
        tray = sp.Popen(['powershell.exe', '-NoProfile', '-Sta', '-File', str(ROOT / 'desktop_tray.ps1')],
            stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.DEVNULL, text=True, encoding='utf-8', bufsize=1,
            creationflags=NO_CONSOLE, cwd=ROOT)
        threading.Thread(target=read_tray, args=(tray, commands), daemon=True).start()
        try:
            while True:
                snapshot = state()
                send_tray(tray, 'STATUS ' + status(snapshot))
                send_tray(tray, 'RESTART ' + ('enabled' if service and service.poll() is None and not busy(snapshot) else 'disabled'))
                try: command = commands.get(timeout=3)
                except queue.Empty: continue
                if command == 'TRAY_CLOSED': raise RuntimeError('托盘进程意外退出，请重新启动工作台。')
                if command == 'EXIT':
                    if busy(state()): send_tray(tray, 'NOTICE 正在运行任务或状态未知，暂不退出。'); continue
                    break
                if command in ('WAKE', 'OPEN_MAIN'): open_app('/', windows)
                elif command == 'OPEN_ORBIT': open_app('/orbit', windows)
                elif command == 'OPEN_DIR': os.startfile(str(ROOT))
                elif command == 'RESTART':
                    if busy(state()): send_tray(tray, 'NOTICE 正在运行任务或状态未知，暂不重启。')
                    elif not stop_service(service): send_tray(tray, 'NOTICE 仅可重启本次桌面启动的服务。')
                    else: service = launch_service(needs_switch, lan)
        finally:
            close_windows(windows)
            send_tray(tray, 'QUIT')
            try: tray.wait(timeout=3)
            except sp.TimeoutExpired: tray.terminate()
            if not busy(state()): stop_service(service)


def main():
    tray_only = '--tray-only' in sys.argv
    lan = '--lan' in sys.argv
    if '--test' in sys.argv:
        configure()
        assert PY.exists() and shutil.which('codex') and shutil.which('agy')
        print('Local dependencies OK')
        return
    handle, exists = mutex()
    if exists:
        if not tray_only and '/' in edge_windows():
            open_app('/', {})
            return
        for _ in range(75):
            if notify_existing(tray_only): return
            time.sleep(.2)
        raise RuntimeError('三体工作台已有实例，但无法唤醒托盘')
    try: run(tray_only, lan)
    finally:
        if handle: ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(handle))


if __name__ == '__main__':
    try: main()
    except Exception as exc:
        if '--test' in sys.argv: raise
        ctypes.windll.user32.MessageBoxW(0, str(exc), '三体启动失败', 0x10010)
