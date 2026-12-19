import io
import json
import os
import stat
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tribody.preferences import Conflict, preferences
from tribody.server import make_handler


class PreferencesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "user_prefs.md"
        self.app = SimpleNamespace(data_dir=self.root, web_dir=self.root, demo_mode=False, read_only_lan=False,
                                   _settings_lock=threading.RLock())
        env = patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="0")
        env.start()
        self.addCleanup(env.stop)

    def call(self, action="read", **params):
        return preferences(self.root, dict(action=action, demo=False, **params))

    def test_preserve_lines_and_duplicates(self):
        first = "\ufeff# 偏好\r\n\r\n手写\n- **甲**：一\r\n"
        self.path.write_bytes((first + "- **甲**：二").encode())
        view = self.call()
        self.call("edit", version=view["version"], line=view["rows"][1]["line"], name="乙", text="三")
        self.assertEqual(self.path.read_bytes(), (first + "- **乙**：三").encode())
        self.call("delete", version=self.call()["version"], line=4, confirm=True)
        self.assertEqual(self.path.read_bytes(), first.encode())

    def test_add_empty_and_long(self):
        for raw in [b"", "# 测试\r\n\r\n".encode(), ("长"*500).encode()]:
            self.path.write_bytes(raw)
            self.call("add", version=self.call()["version"], name="a", text="b")
            self.assertTrue(self.path.read_bytes().startswith(raw))
            self.assertEqual(self.call()["rows"][0]["text"], "b")
            if b"\r" in raw:
                self.assertTrue(self.path.read_bytes().endswith(b"b\r\n"))

    def test_code_examples_are_read_only(self):
        raw = ("  ````md\n- **a**: x\n```\n~~~\n- **b**: y\n````` \n"
               "~~~md\n- **c**: z\n~~~ extra\n- **d**: w\n ~~~\t\n"
               "    - **e**: x\n \t- **f**: y\n  - **real**: ok").encode()
        self.path.write_bytes(raw)
        view = self.call()
        self.assertEqual([r["line"] for r in view["rows"]], [13])
        for line in (1, 4, 7, 9, 11, 12):
            with self.assertRaises(ValueError):
                self.call("edit", version=view["version"], line=line, name="x", text="y")
            with self.assertRaises(ValueError):
                self.call("delete", version=view["version"], line=line, confirm=True)
        self.assertEqual(self.path.read_bytes(), raw)

    def test_add_before_unclosed_fence(self):
        for tail in ("```md\n- **demo**: x", "~~~\r\n- **demo**: x\r\n"):
            prefix = "\ufeff手写\r\n"
            self.path.write_bytes((prefix + tail).encode())
            self.call("add", version=self.call()["version"], name="a", text="b")
            self.assertEqual(self.path.read_bytes(), (prefix + "- **a**：b\r\n" + tail).encode())
            self.assertEqual([r["name"] for r in self.call()["rows"]], ["a"])

    def test_first_add_heading(self):
        for raw in (None, b"", b"\xef\xbb\xbf"):
            if raw is not None:
                self.path.write_bytes(raw)
            self.call("add", version=self.call()["version"], name="a", text="b")
            self.assertEqual(self.path.read_bytes(),
                             (raw or b"") + "# 用户个人协作偏好\n\n- **a**：b\n".encode())

    def test_bad_inputs(self):
        raw = "- **abc**：test\n".encode()
        self.path.write_bytes(raw)
        v = self.call()["version"]
        for args in [dict(name="", text="x"), dict(name="a**b", text="x"),
                     dict(name="x", text="a\nb"), dict(name="x", text=1),
                     dict(name="x", text=" ", path="other")]:
            with self.assertRaises(ValueError):
                self.call("add", version=v, **args)
        for line, confirm in [(True, True), (-1, True), (0, 1)]:
            with self.assertRaises(ValueError):
                self.call("delete", version=v, line=line, confirm=confirm)
        self.assertEqual(self.path.read_bytes(), raw)
        self.path.write_bytes(b"\xff")
        with self.assertRaises(ValueError):
            self.call()

    def test_atomic_and_stale(self):
        self.path.write_bytes(b"initial")
        args = dict(name="x", text="y", version=self.call()["version"])
        with patch("tribody.preferences.os.replace", side_effect=OSError()):
            with self.assertRaises(OSError):
                self.call("add", **args)
        self.assertEqual(self.path.read_bytes(), b"initial")
        self.assertFalse(list(self.root.glob("tmp*")))
        self.path.write_bytes(b"changed")
        with self.assertRaises(Conflict):
            self.call("add", **args)
        self.assertEqual(self.path.read_bytes(), b"changed")

    def test_links(self):
        directory = self.root.lstat()
        for mode, links, flags in [(stat.S_IFREG, 2, 0), (stat.S_IFLNK, 1, 0),
                                   (stat.S_IFREG, 1, stat.FILE_ATTRIBUTE_REPARSE_POINT)]:
            info = SimpleNamespace(st_mode=mode, st_nlink=links, st_file_attributes=flags)
            with patch.object(Path, "lstat", side_effect=[directory, info]), self.assertRaises(ValueError):
                self.call()

    def route(self, params, ip="127.0.0.1", host="localhost:9000", origin="http://localhost:9000",
              local="1", path="/api/preferences", method="POST"):
        payload = json.dumps(params).encode()
        request = (f"{method} {path} HTTP/1.0\r\nHost: {host}\r\nOrigin: {origin}\r\n"
                   f"X-TriBody-Local: {local}\r\nContent-Type: application/json\r\n"
                   f"Content-Length: {len(payload)}\r\n\r\n").encode() + payload
        output = io.BytesIO()

        class Handler(make_handler(self.app)):
            def setup(self):
                self.rfile = io.BytesIO(request)
                self.wfile = output

            def finish(self):
                pass

        Handler(None, (ip, 1234), SimpleNamespace(server_address=("127.0.0.1", 9000)))
        headers, data = output.getvalue().split(b"\r\n\r\n")
        self.assertIn(b"Cache-Control: no-store", headers)
        return int(headers.split()[1]), json.loads(data)

    def test_route_roundtrip(self):
        read = dict(action="read", demo=False)
        status, data = self.route(read)
        self.assertEqual(status, 200)
        self.assertFalse(self.path.exists())
        add = dict(action="add", demo=False, version=data["version"], name="a", text="<test>")
        self.assertEqual(self.route(add), (200, {"ok": True}))
        self.assertEqual(self.route(add), (409, {"ok": False}))
        data = self.route(read)[1]
        self.assertEqual(data["rows"][0]["text"], "<test>")
        line = data["rows"][0]["line"]
        edit = dict(add, action="edit", version=data["version"], line=line, text="updated")
        self.assertEqual(self.route(edit), (200, {"ok": True}))
        updated = self.route(read)[1]
        self.assertEqual(updated["rows"][0]["text"], "updated")
        delete = dict(action="delete", demo=False, version=updated["version"], line=line, confirm=False)
        self.assertEqual(self.route(delete)[0], 400)
        self.assertEqual(self.route(dict(delete, confirm=True)), (200, {"ok": True}))
        self.assertEqual(self.route(read)[1]["rows"], [])
        self.assertEqual(self.route(read, method="GET")[0], 404)

    def test_route_restrictions(self):
        with patch("tribody.preferences._read") as access:
            for params in [dict(action="read", demo=False),
                           dict(action="add", demo=False, version="missing", name="x", text="y")]:
                for kw in [dict(ip="192.168.0.2"), dict(origin="http://other"), dict(local=""),
                           dict(host="other"), dict(path="/api/preferences?demo=1")]:
                    self.assertEqual(self.route(params, **kw), (403, {"ok": False}))
                self.assertEqual(self.route(dict(params, demo=True))[0], 403)
                self.app.demo_mode = True
                self.assertEqual(self.route(params)[0], 403)
                self.app.demo_mode = False
                self.app.read_only_lan = True
                self.assertEqual(self.route(params, ip="192.168.0.2")[0], 403)
                self.app.read_only_lan = False
                with patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="1"):
                    self.assertEqual(self.route(params)[0], 403)
            access.assert_not_called()
