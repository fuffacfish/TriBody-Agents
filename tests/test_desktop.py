"""Offline checks for the desktop entry point; no service or UI is launched."""
import importlib.machinery
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ENTRY = Path(__file__).resolve().parents[1] / 'desktop.pyw'
loader = importlib.machinery.SourceFileLoader('tribody_desktop_test', str(ENTRY))
spec = importlib.util.spec_from_loader(loader.name, loader)
desktop = importlib.util.module_from_spec(spec)
loader.exec_module(desktop)


class DesktopTests(unittest.TestCase):
    def test_edge_apps_use_original_proxy_and_distinct_urls(self):
        windows = {}
        with patch.object(desktop, 'edge_windows', side_effect=[{}, {'/':(1,101)}, {}, {'/orbit':(2,102)}]), patch.object(desktop, 'edge_proxy', return_value=Path('msedge_proxy.exe')), \
             patch.object(desktop.sp, 'Popen', side_effect=[Mock(pid=101), Mock(pid=102)]) as popen:
            desktop.open_app('/', windows)
            desktop.open_app('/orbit', windows)
        self.assertEqual(windows, {'/':(1,101), '/orbit':(2,102)})
        self.assertEqual(popen.call_args_list[0].args[0][1:], [
            '--profile-directory=Default', f'--app-id={desktop.APP_ID}',
            '--app-url=http://127.0.0.1:8765/'])
        self.assertEqual(popen.call_args_list[1].args[0][-1], '--app=http://127.0.0.1:8765/orbit')

    def test_work_and_unknown_state_protect_shutdown(self):
        self.assertTrue(desktop.busy(None))
        self.assertTrue(desktop.busy({'tasks': [{'status': 'in_progress'}]}))
        self.assertTrue(desktop.busy({'sessions': [{'status': 'running'}]}))
        self.assertFalse(desktop.busy({'tasks': [{'status': 'done'}], 'sessions': []}))

    def test_terminal_run_with_stale_progress(self):
        for result in ('failed', 'timeout', 'interrupted', 'done_unverified'):
            task = dict(status='in_progress', run_id='RUN-1', run_result=result)
            snapshot = dict(tasks=[task], sessions=[])
            self.assertFalse(desktop.busy(snapshot))
            self.assertIn('0 进行中', desktop.status(snapshot))
            self.assertTrue(desktop.busy(dict(snapshot, sessions=[dict(session_id='RUN-2', status='running')])))
            task['active_run_id'] = 'RUN-2'
            self.assertTrue(desktop.busy(snapshot))
        self.assertTrue(desktop.task_busy(dict(status='blocked', run_result='running')))
        self.assertTrue(desktop.task_busy(dict(status='queued', run_id='RUN-1', run_result='failed')))

    def test_idle_despite_account_activity_and_history(self):
        self.assertFalse(desktop.busy({'sessions':[{'session_id':'COL-EXE-01','status':'running'}],
                                      'dispatches':[{'status':'active'}], 'tasks':[{'status':'done'}]}))
        self.assertTrue(desktop.busy({'sessions':[{'session_id':'RUN-17','status':'running'}]}))

    def test_service_stop_only_uses_owned_handle(self):
        self.assertFalse(desktop.stop_service(None))
        proc = Mock()
        proc.poll.return_value = None
        self.assertTrue(desktop.stop_service(proc))
        proc.terminate.assert_called_once_with()
        proc.wait.assert_called_once_with(timeout=5)

    def test_health_rejects_unrelated_or_demo_server(self):
        with patch.object(desktop, 'api', return_value={'ok': True, 'demo_mode': False, 'read_only_client': False}):
            self.assertTrue(desktop.health())
        with patch.object(desktop, 'api', return_value={'ok': True, 'demo_mode': True, 'read_only_client': False}):
            self.assertFalse(desktop.health())
        with patch.object(desktop, 'api', return_value={'ok': True}):
            self.assertFalse(desktop.health())

    def test_only_cockpit_on_start_and_wake(self):
        cfg = {"hub_switch": True}
        def feed(proc, commands):
            for action in ("WAKE", "OPEN_ORBIT", "EXIT"):
                commands.put(action)
        with (patch.object(desktop, "configure"), patch.object(desktop, "PORT", 0),
              patch.object(desktop, "health", return_value=True),
              patch.object(desktop, "load_config", return_value=cfg),
              patch.object(desktop, "state", return_value={"config":cfg,"tasks":[]}),
              patch.object(desktop, "launch_hub") as hub,
              patch.object(desktop, "read_tray", side_effect=feed),
              patch.object(desktop.sp, "Popen"), patch.object(desktop, "close_windows"),
              patch.object(desktop, "open_app") as opened, patch.object(desktop, "ROOT", ENTRY.parent / "tests")):
            desktop.run()
        hub.assert_not_called()
        self.assertEqual([item.args[0] for item in opened.call_args_list], ["/", "/", "/orbit"])

    def test_secondary_tray_only_does_not_open_window(self):
        with patch.object(desktop.sys, 'argv', ['desktop.pyw', '--tray-only']), \
             patch.object(desktop, 'mutex', return_value=(Mock(), True)), \
             patch.object(desktop, 'notify_existing', return_value=True) as notify, \
             patch.object(desktop, 'run') as run:
            desktop.main()
        notify.assert_called_once_with(True)
        run.assert_not_called()

    def test_launch_service_supports_lan_flag(self):
        with patch.object(desktop, 'health', return_value=True), \
             patch.object(desktop.sp, 'Popen', return_value=Mock(poll=Mock(return_value=None))) as popen:
            desktop.launch_service(False, lan=True)
        self.assertIn('--lan', popen.call_args.args[0])
        self.assertNotIn('--host', popen.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
