"""Local content-addressed snapshots. Only the manifest publishes a snapshot."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import ntpath
import os
from pathlib import Path
import re
import stat
import tempfile
from contextlib import contextmanager


FILES = {"tasks.json", "memory/projects.json", "memory/lessons.jsonl", "user_prefs.md",
         "config.json", "advisor.json", "advisor-gates.jsonl", "acceptance_preferences.json",
         "decisions.json", "dispatches.jsonl", "scheduler.jsonl", "tokens.json"}
ID = re.compile(r"[0-9]{8}T[0-9]{12}-[0-9a-f]{64}")
PRIVATE = ".tribody-state"
ERRORS = {"unsafe_path", "invalid_manifest", "corrupt_object", "sensitive_config",
          "invalid_config", "source_changed", "backup_busy", "destination_exists",
          "no_snapshot", "io_error", "missing_data", "sensitive_content"}


class BackupError(ValueError):
    pass


def require(ok, error="unsafe_path"):
    if not ok:
        raise BackupError(error)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def component(name):
    return (name and name[-1] not in ". " and not re.search(r'[\x00-\x1f<>:"/\\|?*]', name)
            and not re.fullmatch(r"CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³]|CONIN\$|CONOUT\$",
                                 name.split(".")[0].rstrip(), re.I))


def local(value):
    raw = os.fspath(value)
    require(raw and not raw.replace("\\", "/").startswith("//") and "://" not in raw)
    path = Path(raw).expanduser()
    require(not path.drive or path.is_absolute())
    require(".." not in path.parts and not (os.name != "nt" and ntpath.splitdrive(raw)[0]))
    path = path.absolute()
    require(not path.drive.startswith("\\") and all(component(p) for p in path.parts[1:]))
    if os.name == "nt":
        import ctypes
        require(ctypes.windll.kernel32.GetDriveTypeW(path.anchor) in (2, 3, 6))
    return path


def check(path):
    """Check ancestors before touching a leaf, including dangling links."""
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            return None
        require(not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        if not stat.S_ISDIR(info.st_mode):
            require(part == path and stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    return info


def mkdir(path):
    if check(path) is None:
        mkdir(path.parent)
        path.mkdir(mode=0o700, exist_ok=True)
    require(stat.S_ISDIR(check(path).st_mode))


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "invalid_manifest")
    return result


def allowed(name):
    parts = name.split("/")
    if not all(component(p) and not p.startswith(".") for p in parts):
        return False
    if name in FILES:
        return True
    if parts[0] in ("runs", "receipts"):
        return (len(parts) == 2 and not sensitive_name(parts[1])
                and name.endswith(".review" if parts[0] == "runs" else ".json"))
    return (parts[0] == "deliveries" and len(parts) >= 2 and
            all(delivery_part(p) for p in parts[1:]))


def sensitive_name(name):
    name = name.casefold()
    compact = re.sub(r"[\W_]+", "", name)
    if re.search(r"credential|secret|password|passwd|passphrase|privatekey|apikey|accesskey|"
                 r"(?:access|refresh|bearer|auth|session|client|id|api)token|"
                 r"id(?:rsa|dsa|ecdsa|ed25519)|密钥|私钥|密码|令牌", compact):
        return True
    return bool(re.search(r"(?:^|[\W_])(?:accounts?|tokens?|cookies?|auth|authorization|pwd|netrc|env|"
                          r"pem|keys?|pfx|p12|ppk|jks|keystore|kdbx)(?:$|[\W_])", name))


def delivery_part(name):
    name = name.casefold()
    return (not sensitive_name(name) and not name.startswith((".", "config.", "backup."))
            and name not in {"data", "logs", "cache", "backups", "projects", "node_modules",
                             "__pycache__", "venv", "runs", "git"}
            and Path(name).suffix not in {".log", ".tmp", ".pyc", ".bak", ".sqlite", ".db"})


SENSITIVE_CONTENT = re.compile(
    r"-----BEGIN [A-Z0-9 -]*PRIVATE KEY-----|"
    r"\b(?:sk[-_][\w-]{6,}|gh[pousr]_[\w-]{6,}|github_pat_[\w-]+|AKIA[A-Z0-9]{16}|"
    r"AIza[\w-]{20,}|eyJ[\w-]+\.eyJ[\w-]+\.[\w-]+|bearer\s+\S+)|"
    r"://[^/\s:]+:[^/\s]+@|"
    r"(?:(?<![a-z0-9])(?:password|passwd|passphrase|pwd|(?:api|access|private|auth|secret)[ _-]?key|"
    r"(?:client[ _-]?)?secret|(?:(?:access|refresh|auth|api|session)[ _-]?)?token|authorization)"
    r"|密码|密钥|私钥|令牌)['\"]?\s*[:=]\s*['\"]?[^\s'\",;}\]]",
    re.I)


def inventory(data):
    result = {}

    def add(name):
        info = check(data / name)
        if info:
            require(stat.S_ISREG(info.st_mode) and allowed(name))
            result[name] = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    def walk(folder):
        path = data / folder
        if check(path) is None:
            return
        for child in path.iterdir():
            name = folder + "/" + child.name
            if folder.startswith("deliveries"):
                if not delivery_part(child.name):
                    continue
                require(component(child.name))
                if stat.S_ISDIR(check(child).st_mode):
                    walk(name)
                    continue
            if allowed(name):
                add(name)

    for name in FILES:
        add(name)
    for folder in ("runs", "receipts", "deliveries"):
        walk(folder)
    require(len({n.casefold() for n in result}) == len(result))
    return result


def atomic(path, raw):
    mkdir(path.parent)
    check(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    require(tmp.read_bytes() == raw, "io_error")
    os.replace(tmp, path)


@contextmanager
def locked(root):
    mkdir(root)
    path = root / "writer.lock"
    check(path)
    with os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR, 0o600), "r+b") as stream:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise BackupError("backup_busy") from None
        yield


def error_code(exc):
    return str(exc) if isinstance(exc, BackupError) and str(exc) in ERRORS else "io_error"


class BackupStore:
    def __init__(self, repo, data, validate_config):
        self.validate_config = validate_config
        self.base = repo.parent / "Backups" / "TriBody-State"
        self.data = local(data)
        require(check(self.data) is None or self.data.is_dir())
        self.instance = digest(os.path.normcase(str(self.data.resolve())).encode())
        self.root = (self.base / self.instance if self.data == repo / "data"
                     else self.data / PRIVATE / self.instance)
        check(self.root)
        self.manifests = self.root / "manifests"
        self.state = self.root / "status.json"

    def inventory(self):
        return inventory(self.data)

    def ids(self):
        if check(self.manifests) is None:
            return []
        ids = []
        for p in self.manifests.iterdir():
            if p.suffix == ".json":
                require(ID.fullmatch(p.stem), "invalid_manifest")
                check(p)
                ids.append(p.stem)
        return sorted(ids, reverse=True)

    def status(self):
        ids = self.ids()
        cutoff = (dt.date.today() - dt.timedelta(days=30)).strftime("%Y%m%d")
        failure = None
        if check(self.state):
            value = json.loads(self.state.read_bytes())
            require(value is None or value in ERRORS, "io_error")
            failure = value
        return dict(latest=ids[0] if ids else None, count=len(ids), retention_days=30,
                    expired=[i for i in ids if i[:8] <= cutoff], last_error=failure)

    def blob(self, sha):
        path = self.root / "objects" / sha
        require(check(path), "corrupt_object")
        raw = path.read_bytes()
        require(digest(raw) == sha, "corrupt_object")
        return raw

    def create(self, daily=False):
        require(check(self.data), "missing_data")
        with locked(self.root):
            try:
                now = dt.datetime.now()
                if daily:
                    day = now.strftime("%Y%m%d")
                    latest = next((key for key in self.ids() if key.startswith(day)), None)
                    if latest:
                        try:
                            self.verify(latest)
                        except (ValueError, OSError):
                            # Capture anew. Existing objects must still pass blob() unchanged.
                            pass
                        else:
                            return dict(skipped=True)
                result = self.capture(now)
            except Exception as exc:
                atomic(self.state, json.dumps(error_code(exc)).encode())
                raise
            atomic(self.state, b"null")
            return result

    def capture(self, now):
        before = self.inventory()
        require(before, "missing_data")
        files = {}
        added = 0
        for name in sorted(before):
            path = self.data / name
            require(check(path), "source_changed")
            raw = path.read_bytes()
            self.validate_file(name, raw)
            sha = files[name] = digest(raw)
            obj = self.root / "objects" / sha
            if check(obj) is None:
                atomic(obj, raw)
                added += 1
            self.blob(sha)
        require(before == self.inventory(), "source_changed")
        for name, sha in files.items():
            path = self.data / name
            require(check(path) and digest(path.read_bytes()) == sha, "source_changed")
        require(before == self.inventory(), "source_changed")
        stamp = now.strftime("%Y%m%dT%H%M%S%f")
        raw = json.dumps(dict(version=1, instance=self.instance, stamp=stamp, files=files),
                         sort_keys=True).encode()
        key = stamp + "-" + digest(raw)
        target = self.manifests / (key + ".json")
        require(check(target) is None, "backup_busy")
        atomic(target, raw)
        return dict(snapshot=key, files=len(files), new_objects=added)

    def validate_file(self, name, raw):
        if name == "config.json":
            self.validate_config(raw)
        elif name.startswith(("receipts/", "runs/", "deliveries/")):
            text = raw.decode("utf-8", errors="replace").replace('\\"', '"')
            require(not SENSITIVE_CONTENT.search(text), "sensitive_content")

    def verify(self, key=None, destination=None):
        if key in (None, "latest"):
            ids = self.ids()
            require(ids, "no_snapshot")
            key = ids[0]
        require(ID.fullmatch(key), "invalid_manifest")
        path = self.manifests / (key + ".json")
        require(check(path), "no_snapshot")
        raw = path.read_bytes()
        stamp, checksum = key.split("-")
        require(digest(raw) == checksum, "invalid_manifest")
        doc = json.loads(raw, object_pairs_hook=unique)
        files = doc.get("files") if isinstance(doc, dict) else None
        require(isinstance(files, dict) and files and type(doc.get("version")) is int and
                doc == dict(files=files, version=1, instance=self.instance, stamp=stamp),
                "invalid_manifest")
        dt.datetime.strptime(stamp, "%Y%m%dT%H%M%S%f")
        names = {n.casefold() for n in files}
        require(len(names) == len(files), "invalid_manifest")
        for name, sha in files.items():
            require(allowed(name) and isinstance(sha, str) and re.fullmatch("[0-9a-f]{64}", sha)
                    and not any(p.as_posix().casefold() in names for p in Path(name).parents),
                    "invalid_manifest")
            self.validate_file(name, self.blob(sha))
        if destination is not None:
            dest = local(destination)
            require(check(dest) is None, "destination_exists")
            require(check(dest.parent) and dest.parent.is_dir())
            require(PRIVATE not in {part.casefold() for part in dest.parts})
            require(not dest.is_relative_to(self.base))
            for tree in (self.data, self.root):
                require(not dest.resolve().is_relative_to(tree.resolve())
                        and not tree.resolve().is_relative_to(dest.resolve()))
            if os.name == "nt":
                target = Path(tempfile.mkdtemp(prefix=".tribody-restore-", dir=dest.parent))
            else:
                dest.mkdir(mode=0o700)
                target = dest
            for name, sha in files.items():
                out = target / name
                mkdir(out.parent)
                require(check(out) is None, "destination_exists")
                with os.fdopen(os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                                      getattr(os, "O_BINARY", 0), 0o600), "wb") as stream:
                    stream.write(self.blob(sha))
                require(digest(out.read_bytes()) == sha, "io_error")
            if os.name == "nt":
                # Windows rename fails if another writer claimed dest during restoration.
                try:
                    os.rename(target, dest)
                except FileExistsError:
                    raise BackupError("destination_exists") from None
        return dict(snapshot=key, files=len(files), restored=destination is not None)
