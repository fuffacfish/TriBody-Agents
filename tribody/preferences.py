"""Local-only, line-preserving edits of the Hub's preference file."""
import codecs
import hashlib
import os
import re
import stat
import tempfile

from .memory import write_lock


class Conflict(Exception):
    pass


ENTRY = re.compile(r"( {0,3}-[ \t]+\*\*)(.+?)(\*\*[：:][ \t]*)(.*)")
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")


def _scan(parts):
    entries = {}
    opening = None
    for i in range(0, len(parts), 2):
        line = parts[i]
        fence = FENCE.fullmatch(line)
        if opening is not None:
            if fence and fence[1].startswith(marker) and not fence[2].strip(" \t"):
                opening = None
            continue
        if fence and (fence[1][0] == "~" or "`" not in fence[2]):
            opening, marker = i, fence[1]
            continue
        match = ENTRY.fullmatch(line)
        if match and "**" not in match[2]:
            entries[i // 2] = match
    return entries, opening


def _check(info, directory=False):
    if (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not (stat.S_ISDIR(info.st_mode) if directory else
                    stat.S_ISREG(info.st_mode) and info.st_nlink == 1)):
        raise ValueError()


def _inspect(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    _check(info)
    return info


def _read(path):
    _check(path.parent.lstat(), directory=True)
    info = _inspect(path)
    if info is None:
        return b"", "missing"
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as stream:
        opened = os.fstat(fd)
        _check(opened)
        if not os.path.samestat(info, opened):
            raise Conflict()
        raw = stream.read()
    return raw, hashlib.sha256(raw).hexdigest()


def _replace(path, raw, version):
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    name = stream.name
    try:
        with stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if _read(path)[1] != version:
            raise Conflict()
        os.replace(name, path)
    except BaseException:
        if os.path.exists(name):
            os.unlink(name)
        raise


def _field(value):
    if (not isinstance(value, str) or not value.strip()
            or re.search(r"[\x00-\x08\x0a-\x1f\x7f-\x9f\u2028\u2029]", value)):
        raise ValueError()
    return value


def preferences(root, body):
    if os.getenv("TRIBODY_EXECUTOR_CHILD") == "1" or body.get("demo") is not False:
        raise PermissionError()
    action = body.get("action")
    required = {"read": set(), "add": {"name", "text", "version"},
                "edit": {"name", "text", "version", "line"},
                "delete": {"line", "version", "confirm"}}
    if action not in required or set(body) != required[action] | {"action", "demo"}:
        raise ValueError()
    path = root / "user_prefs.md"
    raw, version = _read(path)
    source = raw.decode("utf-8-sig")
    parts = re.split(r"(\r\n?|\n)", source)
    entries, opening = _scan(parts)
    if action == "read":
        return {"version": version, "source": source, "bytes": len(raw),
                "rows": [{"line": i, "name": m[2], "text": m[4]} for i, m in entries.items()]}
    if not isinstance(body["version"], str):
        raise ValueError()
    if body["version"] != version:
        raise Conflict()
    if action != "add":
        line = body["line"]
        if type(line) is not int or line not in entries:
            raise ValueError()
        old = entries[line]
    if action == "delete":
        if body["confirm"] is not True:
            raise ValueError()
        del parts[2 * line:2 * line + 2]
    else:
        name, text = _field(body["name"]), _field(body["text"])
        if "**" in name or name.endswith("*"):
            raise ValueError()
        if action == "edit":
            parts[2 * line] = old[1] + name + old[3] + text
        else:
            newline = parts[1] if len(parts) > 1 else "\n"
            entry = f"- **{name}**：{text}"
            if not source:
                parts = ["# 用户个人协作偏好", newline, newline, entry, newline]
            elif opening is not None:
                parts[opening:opening] = [entry, newline]
            elif parts[-1]:
                parts.extend([newline, entry])
            else:
                parts.extend([entry, newline])
    updated = (codecs.BOM_UTF8 if raw.startswith(codecs.BOM_UTF8) else b"") + "".join(parts).encode()
    _inspect(path.with_suffix(".lock"))
    with write_lock(path):
        _replace(path, updated, version)
    return {"ok": True}
