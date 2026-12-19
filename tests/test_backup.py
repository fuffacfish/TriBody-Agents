import contextlib
import datetime as dt
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tribody import backup as b
from tribody import handover, server
from tribody.config import DEFAULT_CONFIG
from tribody.__main__ import main


class BackupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.data = self.base / "state"
        self.data.mkdir()
        self.a = b.Archive(self.data)

    def put(self, name, value="内容"):
        path = self.data / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(value, encoding="utf8")
        return path

    def cli(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            rc = main(list(args))
        result = json.loads(output.getvalue())
        self.assertEqual(rc, int(not result["ok"]))
        return result

    def test_cli_new(self):
        self.put("tasks.json", "[]")
        path = self.base / "unused"
        with patch.dict(os.environ, TRIBODY_HOME=str(path)):
            self.assertEqual(self.cli("backup", "status")["count"], 0)
            self.assertFalse(path.exists())
            args = ["--data-dir", str(self.data), "backup"]
            key = self.cli(*args, "create")["snapshot"]
            self.assertEqual(self.cli(*args, "list")["snapshots"], [key])
            self.assertTrue(self.cli(*args, "verify", key)["ok"])
            self.assertTrue(self.cli(*args, "restore", "--to", str(self.base / "new"))["ok"])
            self.assertFalse(path.exists())

    def test_round_trip(self):
        for name in ("tasks.json", "memory/projects.json", "runs/A.review", "receipts/x.json",
                     "deliveries/id/src/a.py", "advisor.json", "logs/debug", "backups/x",
                     "runs/raw.json", "auth.json", "deliveries/id/.git/index"):
            self.put(name)
        self.put("config.json", json.dumps(DEFAULT_CONFIG))
        first = self.a.create()
        self.assertEqual((first["new_objects"], first["files"]), (2, 7))
        self.assertEqual(self.a.create()["new_objects"], 0)
        self.put("tasks.json", "updated")
        self.assertEqual(self.a.create()["new_objects"], 1)
        dest = self.base / "restore"
        self.a.verify(first["snapshot"], dest)
        self.assertEqual((dest / "tasks.json").read_text(encoding="utf8"), "内容")
        self.assertFalse((dest / "auth.json").exists())
        self.assertFalse((dest / "runs/raw.json").exists())
        for target in (dest, self.data / "new", self.a.root / "new", self.base / ".." / "escape"):
            with self.assertRaises(b.BackupError):
                self.a.verify(destination=target)

    def test_handover_bytes(self):
        history = []
        for action in ("confirm", "cancel"):
            draft = dict(action="prepare", mode="default", version=len(history)+1,
                         source="Codex", to="Gemini", snapshot={"lane": "测试"})
            history.extend([draft, dict(action=action, digest=handover._digest(draft))])
        raw = json.dumps({"_handover": {"history": history}}, indent=2,
                         ensure_ascii=False).encode("utf-8-sig")
        path = self.data / "config.json"
        path.write_bytes(raw)
        self.a.create()
        dest = self.base / "restored"
        self.a.verify(destination=dest)
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual((dest / "config.json").read_bytes(), raw)

    def test_handover_rejections(self):
        draft = dict(action="prepare")
        sha = handover._digest(draft)
        row = dict(action="confirm", digest=sha)
        unsafe = dict(draft, password="x")
        for history in ([row], [draft, dict(row, digest="0"*64)],
                        [draft, dict(row, action="preview")], [draft, {}, row],
                        [draft, dict(row, nested={"digest": sha})],
                        [draft, dict(row, note=sha)],
                        [unsafe, dict(row, digest=handover._digest(unsafe))]):
            with self.subTest(history=history), self.assertRaisesRegex(b.BackupError, "sensitive_config"):
                b.safe_config(json.dumps({"_handover": {"history": history}}).encode())
        for config in ({"digest": sha}, {"history": [draft, row]},
                       {"nested": {"_handover": {"history": [draft, row]}}}):
            with self.assertRaisesRegex(b.BackupError, "sensitive_config"):
                b.safe_config(json.dumps(config).encode())

    def test_sibling_repositories(self):
        archives = []
        for name in ("one", "two"):
            repo = self.base / name
            (repo / "data").mkdir(parents=True)
            (repo / "data/tasks.json").write_text("[]", encoding="utf8")
            with patch.object(b, "repo_root", return_value=repo), patch.dict(os.environ, TRIBODY_HOME=""):
                archive = b.Archive()
            self.assertEqual(archive.root, self.base / "Backups" / "TriBody-State" / archive.instance)
            self.assertEqual(archive.ids(), [])
            archives.append((archive, archive.create(daily=True)["snapshot"]))
        for archive, key in archives:
            self.assertEqual(archive.ids(), [key])
            self.assertEqual(archive.verify()["snapshot"], key)
            self.assertTrue(archive.create(daily=True)["skipped"])

    def test_usage_scope(self):
        included = {"scheduler.jsonl", "tokens.json"}
        for name in included | {"quotas.json", "sessions.json", "projects/demo/x.py",
                                "deliveries/demo/tokens.json", "cache/tokens.json"}:
            self.put(name, '{"count": 3}')
        self.assertEqual(self.a.create()["files"], 2)
        dest = self.base / "usage"
        self.a.verify(destination=dest)
        for name in included:
            self.assertEqual((dest / name).read_bytes(), (self.data / name).read_bytes())

    def test_delivery_names(self):
        for name in ("client_credentials.json", "access_token.txt", "Client-CREDENTIALS.json",
                     "ACCESS.Token.TXT", "clientCredentials.json", "Refresh Token.json",
                     "private-key.txt", "prod.ID_ECDSA", "server.ppk", "key.pem.old",
                     "prod_api_key.txt", "db.password.txt", "cookies.json", "secrets/a.txt"):
            self.put("deliveries/x/" + name)
            self.assertFalse(b.allowed("deliveries/x/" + name), name)
        keep = {"tokens.json", "deliveries/x/tokenizer.py", "deliveries/x/report.pdf"}
        for name in keep:
            self.put(name)
        self.assertEqual(set(self.a.inventory()), keep)

    def test_sensitive(self):
        for value in ('{"nested":[{"api_key":"xyz"}]}', '{"x":"sk-1234567890"}'):
            self.put("config.json", value)
            with self.assertRaisesRegex(b.BackupError, "sensitive_config"):
                self.a.create()
            self.assertEqual(self.a.status()["last_error"], "sensitive_config")
            self.assertFalse(self.a.ids())

    def test_damage(self):
        self.put("tasks.json")
        key = self.a.create()["snapshot"]
        obj = next((self.a.root / "objects").iterdir())
        obj.write_bytes(b"changed")
        with self.assertRaisesRegex(b.BackupError, "corrupt_object"):
            self.a.verify(destination=self.base / "new")
        self.assertFalse((self.base / "new").exists())
        with self.assertRaises(b.BackupError):
            self.a.create()
        self.assertEqual(self.a.ids(), [key])
        (self.a.manifests / (key + ".json")).write_bytes(b"{}")
        with self.assertRaisesRegex(b.BackupError, "invalid_manifest"):
            self.a.verify(key)

    def test_hostile_manifest(self):
        stamp = "20261218T010101000000"
        for name in ("../bad", "deliveries/x/../bad", "deliveries/x/C:bad",
                     "deliveries/x/con.txt", "runs/a.json", "receipts/../../x.json"):
            raw = json.dumps(dict(version=1, stamp=stamp, instance=self.a.instance,
                                  files={name: "0"*64})).encode()
            key = stamp + "-" + b.digest(raw)
            b.atomic(self.a.manifests / (key + ".json"), raw)
            with self.assertRaisesRegex(b.BackupError, "invalid_manifest"):
                self.a.verify(key)

    def test_concurrent(self):
        self.put("tasks.json")
        key = self.a.create()["snapshot"]
        with b.locked(self.a.root), self.assertRaisesRegex(b.BackupError, "backup_busy"):
            self.a.create()
        original = b.inventory
        for mutate in (lambda: self.put("advisor.json"), lambda: (self.data / "advisor.json").unlink(),
                       lambda: self.put("tasks.json", "changed")):
            def changed(data):
                result = original(data)
                mutate()
                return result
            with patch.object(b, "inventory", side_effect=changed), self.assertRaises(b.BackupError):
                self.a.create()
            self.assertEqual(self.a.ids(), [key])

    def test_links(self):
        path = self.put("tasks.json")
        original = Path.lstat
        for attributes in (dict(st_nlink=2), dict(st_file_attributes=1024)):
            def linked(p):
                info = original(p)
                if p != path:
                    return info
                return SimpleNamespace(st_mode=info.st_mode, **attributes)
            with patch.object(Path, "lstat", linked), self.assertRaises(b.BackupError):
                self.a.create()

    def test_daily(self):
        self.put("tasks.json", "[]")
        app = SimpleNamespace(demo_mode=True)
        with patch.object(b.threading, "Thread") as thread:
            b.start_daily(app, self.data)
            app.demo_mode = False
            with patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="1"):
                b.start_daily(app, self.data)
            thread.assert_not_called()
            with patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="0"):
                event = b.start_daily(app, self.data)
                with patch.object(event, "wait", side_effect=lambda _: event.set()):
                    thread.call_args.kwargs["target"]()
        self.assertEqual(len(self.a.ids()), 1)
        self.assertTrue(self.a.create(daily=True)["skipped"])
        old = self.a.capture(dt.datetime.now() - dt.timedelta(days=31))
        self.assertIn(old["snapshot"], self.a.status()["expired"])
        self.a.verify(old["snapshot"])

    def manifest(self, files):
        stamp = dt.datetime.now().strftime("%Y%m%dT%H%M%S%f")
        raw = json.dumps(dict(version=1, stamp=stamp, instance=self.a.instance, files=files)).encode()
        key = stamp + "-" + b.digest(raw)
        b.atomic(self.a.manifests / (key + ".json"), raw)
        return key

    def test_empty_retry(self):
        self.assertEqual(self.cli("--data-dir", str(self.data), "backup", "create"),
                         dict(ok=False, error="missing_data"))
        with self.assertRaisesRegex(b.BackupError, "missing_data"):
            self.a.create(daily=True)
        self.assertFalse(self.a.ids())
        key = self.manifest({})
        with self.assertRaisesRegex(b.BackupError, "invalid_manifest"):
            self.a.verify(key)
        self.put("tasks.json", "[]")
        self.assertEqual(self.a.create(daily=True)["files"], 1)

    def test_artifact_names_and_digest(self):
        for folder, ext in (("receipts", ".json"), ("runs", ".review"), ("deliveries", ".json")):
            for stem in ("credentials", "Accounts", "key", "client-secret"):
                name = folder + "/" + stem + ext
                self.put(name)
                self.assertFalse(b.allowed(name))
        names = ("receipts/T-ABC123.json", "receipts/T-ABC123-handoff.json",
                 "receipts/T-ABC123-RUN-1234ABCD.json", "receipts/T-ABC123-RUN-1234ABCD-v2.json",
                 "runs/RUN-1234ABCD.review", "deliveries/demo/result.txt")
        for name in names:
            self.put(name, json.dumps(dict(digest=b.digest(b"ok"), model="model-" + "a"*50)))
        self.assertEqual(self.a.create()["files"], len(names))
        dest = self.base / "copy"
        self.a.verify(destination=dest)
        for name in names:
            self.assertEqual((dest / name).read_bytes(), (self.data / name).read_bytes())

    def test_sensitive_artifact(self):
        for name, value in (("receipts/T-ABC123.json", '{"api_key":"test-only"}'),
                            ("runs/A.review", "password = test-only"),
                            ("deliveries/a.txt", "-----BEGIN OPENSSH PRIVATE KEY-----"),
                            ("deliveries/b.txt", "sk-test-only-123456789")):
            with self.subTest(name=name):
                path = self.put(name, value)
                raw = path.read_bytes()
                sha = b.digest(raw)
                obj = self.a.root / "objects" / sha
                with self.assertRaisesRegex(b.BackupError, "^sensitive_content$"):
                    self.a.create()
                self.assertFalse(obj.exists())
                path.unlink()
                b.atomic(obj, raw)
                key = self.manifest({name: sha})
                with self.assertRaisesRegex(b.BackupError, "^sensitive_content$"):
                    self.a.verify(key)

    @unittest.skipUnless(os.name == "nt", "Windows publication")
    def test_restore_interrupted(self):
        path = self.put("tasks.json", "[]")
        key = self.a.create()["snapshot"]
        dest = self.base / "copy"
        with patch.object(self.a, "blob", side_effect=[b"[]", OSError()]), self.assertRaises(OSError):
            self.a.verify(key, dest)
        self.assertFalse(dest.exists())
        self.assertEqual(path.read_bytes(), b"[]")
        self.assertEqual(self.a.verify(key)["files"], 1)

    @unittest.skipUnless(os.name == "nt", "Windows publication")
    def test_restore_publish_collision(self):
        self.put("tasks.json", "[]")
        self.a.create()
        dest = self.base / "copy"
        rename = os.rename

        def race(source, target):
            self.assertEqual(source.parent, dest.parent)
            self.assertEqual((source / "tasks.json").read_bytes(), b"[]")
            dest.mkdir()
            (dest / "existing").write_bytes(b"keep")
            rename(source, target)

        with patch.object(os, "rename", side_effect=race), self.assertRaisesRegex(
                b.BackupError, "destination_exists"):
            self.a.verify(destination=dest)
        self.assertEqual((dest / "existing").read_bytes(), b"keep")
        self.assertFalse((dest / "tasks.json").exists())

    def test_daily_latest_damage(self):
        self.put("tasks.json")
        self.a.create()
        key = self.a.create()["snapshot"]
        manifest = self.a.manifests / (key + ".json")
        manifest.write_bytes(b"broken")
        replacement = self.a.create(daily=True)["snapshot"]
        self.assertEqual(self.a.verify()["snapshot"], replacement)
        self.assertEqual(manifest.read_bytes(), b"broken")
        obj = next((self.a.root / "objects").iterdir())
        obj.unlink()
        result = self.a.create(daily=True)
        self.assertEqual(result["new_objects"], 1)
        self.assertEqual(self.a.verify()["snapshot"], result["snapshot"])
        self.assertTrue(self.a.create(daily=True)["skipped"])

    def test_daily_bad_object_retry(self):
        self.put("tasks.json")
        key = self.a.create()["snapshot"]
        obj = next((self.a.root / "objects").iterdir())
        obj.write_bytes(b"broken")
        with self.assertRaisesRegex(b.BackupError, "corrupt_object"):
            self.a.create(daily=True)
        self.assertEqual(self.a.status()["last_error"], "corrupt_object")
        self.assertEqual(self.a.ids(), [key])
        self.put("tasks.json", "new")
        result = self.a.create(daily=True)
        self.assertEqual(self.a.verify()["snapshot"], result["snapshot"])
        self.assertIsNone(self.a.status()["last_error"])
        self.assertEqual(obj.read_bytes(), b"broken")

    def test_unavailable_import(self):
        original = __import__
        def unavailable(name, *args, **kwargs):
            if name == "backup":
                raise RuntimeError("private detail")
            return original(name, *args, **kwargs)

        output = io.StringIO()
        with patch("builtins.__import__", unavailable), contextlib.redirect_stdout(output), patch.object(
                server, "TriBodyApp") as app, patch.object(server, "TriBodyHTTPServer") as http:
            with self.assertRaises(SystemExit) as caught:
                main(["--help"])
            self.assertEqual(caught.exception.code, 0)
            self.assertEqual(self.cli("--data-dir", str(self.data), "backup", "status"),
                             {"ok": False, "error": "backup_unavailable"})
            server.run_server(data_dir=self.data)
            http.return_value.serve_forever.assert_called_once()
            app.return_value.close.assert_called_once()
            http.return_value.server_close.assert_called_once()
        self.assertIn("scheduler_unavailable", output.getvalue())
        self.assertNotIn("private detail", output.getvalue())

    def test_midnight_retry(self):
        app = SimpleNamespace(demo_mode=False)
        today = dt.date.today()
        tomorrow = today + dt.timedelta(days=1)
        with patch.dict(os.environ, TRIBODY_EXECUTOR_CHILD="0"), patch.object(
                b.threading, "Thread") as thread, patch.object(b.dt, "date") as clock, patch.object(
                b.Archive, "create", side_effect=[OSError(), {}, {}]) as create:
            event = b.start_daily(app, self.data)
            clock.today.side_effect = [today, today, today, tomorrow]
            def tick(_):
                if clock.today.call_count == 4:
                    event.set()
            with patch.object(event, "wait", side_effect=tick), contextlib.redirect_stdout(io.StringIO()):
                thread.call_args.kwargs["target"]()
            self.assertEqual(create.call_count, 3)
            create.assert_called_with(daily=True)
