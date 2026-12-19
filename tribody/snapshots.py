"""Project-scoped snapshots. A declaration affects hashing only."""
from __future__ import annotations

import ast
from fnmatch import fnmatch
import hashlib
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import sys

from . import memory
from .config import resolve_data_dir
from .dispatch_plan import digest

VERSION = 3
RULES = "project-scope-1"
STATE_DIRS = {"runs", "plans", "deliveries", "inbox", "memory"}
STATE_FILES = {"quick_ledger.jsonl", "task-descriptions.json"}
SOURCE = {".py", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".json", ".jsonc",
          ".yaml", ".yml", ".toml", ".ini", ".cfg", ".xml", ".html", ".css", ".sh",
          ".ps1", ".bat", ".cmd", ".c", ".cpp", ".h", ".go", ".rs", ".java", ".gradle"}


class SnapshotError(ValueError):
    pass


def _private(store):
    return store.data_dir.resolve() if store else resolve_data_dir(create=False)


def _plain(path):
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode) and info.st_nlink == 1)):
        raise SnapshotError("unsafe_snapshot_path")
    return info


def policy(root, dependencies=None, store=None):
    from .verify import EXCLUDED_DIRS, EXCLUDED_SUFFIXES, _STATE_FILES
    system = root == memory.ROOT
    names = []
    try:
        for value in dependencies or ():
            if not system or not isinstance(value, str) or not value.startswith("projects/"):
                raise SnapshotError("invalid_snapshot_dependency")
            name = value[len("projects/"):]
            if (not re.fullmatch(r"[\w. -]{1,100}", name) or name.startswith(".")
                    or name.endswith(".") or name.strip() != name or name.lower() in EXCLUDED_DIRS
                    or (os.path.isreserved(name) if hasattr(os.path, "isreserved")
                        else PureWindowsPath(name).is_reserved())):
                raise SnapshotError("invalid_snapshot_dependency")
            path = root / value
            private = _private(store)
            if path.is_relative_to(private) or private.is_relative_to(path):
                raise SnapshotError("private_snapshot_dependency")
            _plain(path.parent)
            if (not stat.S_ISDIR(_plain(path).st_mode) or path.resolve(strict=True) != path
                    or memory.workspace_scope(path) != name):
                raise SnapshotError("invalid_snapshot_dependency")
            names.append(value)
    except SnapshotError:
        raise
    except (OSError, RuntimeError, TypeError, ValueError):
        raise SnapshotError("invalid_snapshot_dependency") from None
    if len(set(map(os.path.normcase, names))) != len(names):
        raise SnapshotError("duplicate_snapshot_dependency")
    rules = digest([RULES, sorted(EXCLUDED_DIRS), sorted(EXCLUDED_SUFFIXES),
                    sorted(_STATE_FILES | STATE_FILES), sorted(STATE_DIRS), sorted(SOURCE)])
    return dict(version=VERSION, system=system, dependencies=sorted(names), rules=rules)


def check(root, spec, store):
    if (not isinstance(spec, dict) or type(spec.get("version")) is not int
            or type(spec.get("system")) is not bool or not isinstance(spec.get("dependencies"), list)
            or spec != policy(root, spec["dependencies"], store)):
        raise SnapshotError("snapshot_policy_changed")


def _call_name(func):
    parts = []
    while isinstance(func, ast.Attribute):
        parts.append(func.attr)
        func = func.value
    if isinstance(func, ast.Name):
        return ".".join([func.id, *reversed(parts)])
    return None


def _static_path(node, source, consumed=None):
    # Fold only literal path operations. Never resolve files on disk.
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return Path(node.value.replace("\\", "/"))
    if isinstance(node, ast.Name) and node.id == "__file__":
        return source
    if isinstance(node, ast.Attribute) and node.attr == "parent":
        base = _static_path(node.value, source)
        return base.parent if base is not None else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        args = [node.left, node.right]
    elif isinstance(node, ast.Call) and not node.keywords:
        func = node.func
        args = node.args
        if isinstance(func, ast.Attribute) and func.attr == "joinpath":
            args = [func.value, *args]
        elif isinstance(func, ast.Attribute) and func.attr == "resolve" and not args:
            return _static_path(func.value, source)
        else:
            name = _call_name(func)
            if name in {"Path.cwd", "pathlib.Path.cwd", "os.getcwd"} and not args:
                return Path(".")
            if name == "os.path.dirname" and len(args) == 1:
                base = _static_path(args[0], source)
                return base.parent if base is not None else None
            if name not in {"Path", "pathlib.Path", "os.path.join"}:
                return None
    else:
        return None
    parts = []
    for arg in args:
        part = _static_path(arg, source)
        if part is None:
            # A dynamic filename can follow a known directory. Never append
            # more components to a partial path or swallow the dynamic subtree.
            if consumed is None or not parts:
                return None
            break
        parts.append(part)
        if consumed is not None:
            consumed.update(ast.walk(arg))
    return Path(*parts)


def _python_refs(text, module_base, source):
    try:
        tree = ast.parse(text)
    except (ValueError, SyntaxError, RecursionError):
        yield from _text_refs(text, module_base)
        return
    docstrings = {node.value for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    consumed = set()
    for node in ast.walk(tree):
        if node in consumed:
            continue
        if isinstance(node, (ast.BinOp, ast.Call, ast.Attribute)):
            # ast.walk visits parents first. Do not reinterpret fragments as CWD paths.
            value = _static_path(node, source, consumed)
            if value is not None:
                if isinstance(node, ast.Attribute):
                    consumed.update(ast.walk(node.value))
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    consumed.update(ast.walk(node.func.value))
                yield value.as_posix()
                continue
        if isinstance(node, ast.ImportFrom) and not node.level:
            if node.module == "projects":
                for alias in node.names:
                    yield module_base(alias.name)
            elif (node.module or "").startswith("projects."):
                yield module_base(node.module.split(".")[1])
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("projects."):
                    yield module_base(alias.name.split(".")[1])
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node not in docstrings:
            yield node.value
        elif isinstance(node, ast.Call):
            if (getattr(node.func, "attr", getattr(node.func, "id", "")) in ("import_module", "__import__")
                    and node.args and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str) and node.args[0].value.startswith("projects.")):
                yield module_base(node.args[0].value.split(".")[1])


def _text_refs(text, module_base, cpp=False, js=False):
    if cpp or js:
        # Preserve quoted literals while removing line and block comments.
        text = re.sub(r""""(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|\x60(?:\\.|[^\x60\\\n])*\x60|//[^\n]*|/\*.*?\*/""",
                      lambda m: " " if m[0].startswith("/") else m[0], text, flags=re.S)
    for line in text.replace("\\", "/").splitlines():
        if cpp and (match := re.match(r'^\s*#\s*include\s*(?:"([^"]+)"|<([^>]+)>)', line)):
            yield match[1] or match[2]
            continue
        if not line.lstrip().startswith(("#", "//", "/*", "*", ";", "<!--")):
            yield from re.findall(r"""["'\x60]([^"'\x60]+)["'\x60]""", line)
            yield from re.findall(r"""(?:^|[\s=:>(])((?:\.\.?/)*(?:projects/|\.\./)[\w./-]+)""", line)
            for name in re.findall(r"""\b(?:import|from|module|include)\b["']?\s*[:=]?\s*["']?projects\.(\w+)""", line):
                yield module_base(name)


def _references(path, raw, spec):
    rel = path.relative_to(memory.ROOT)
    if (path.suffix.lower() not in SOURCE and path.name not in {"Makefile", "Dockerfile", "requirements.txt"}
            or any(part.lower() in {"tests", "test", "__tests__", "fixtures", "examples", "docs"}
                   for part in rel.parts[:-1])
            or path.name.startswith("test_") or path.stem.endswith(("_test", "_e2e")) or ".test." in path.name
            or ".spec." in path.name):
        return
    text = raw.decode("utf-8-sig", "replace")
    if "projects" not in text.lower() and ".." not in text:
        return
    base = memory.ROOT / "projects"
    owner = base / rel.parts[1] if path.is_relative_to(base) else None

    def module_base(name):
        # Only probe the importing project's own package, never a sibling.
        if name.isidentifier() and (owner or suffix == ".py" and path.parent != memory.ROOT):
            for folder in ({owner, path.parent} if owner else (path.parent,)):
                package = folder / "projects"
                try:
                    if not stat.S_ISDIR(_plain(package).st_mode):
                        continue
                except FileNotFoundError:
                    continue
                for candidate, kind in ((package / name, stat.S_ISDIR),
                                        (package / (name + ".py"), stat.S_ISREG)):
                    try:
                        if kind(_plain(candidate).st_mode):
                            return candidate.as_posix()
                    except FileNotFoundError:
                        continue
        return (base / name).as_posix()

    suffix = path.suffix.lower()
    cpp = suffix in {".c", ".cpp", ".h"}
    js = suffix in {".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx"}
    refs = (_python_refs(text, module_base, path) if suffix == ".py"
            else _text_refs(text, module_base, cpp, js))
    allowed = [memory.ROOT / dep for dep in spec["dependencies"]]
    if not spec["system"]:
        allowed.append(base / rel.parts[1])
    for ref in refs:
        ref = ref.strip().replace("\\", "/").removeprefix("file:")
        if not ref or "\n" in ref or "\x00" in ref or ("projects" not in ref.lower() and ".." not in ref):
            continue
        # Python __file__ expressions already yield absolute paths.
        anchor = path.parent
        if suffix == ".py":
            anchor = owner or memory.ROOT
        elif spec["system"] and not owner:
            # Keep explicit ./ imports and includes relative to the source.
            workspace_ref = ref if cpp or js else re.sub(r"^(?:\./+)+", "", ref)
            if os.path.normcase(workspace_ref).startswith(os.path.normcase("projects/")):
                anchor = memory.ROOT
        target = Path(os.path.normpath(anchor / ref))
        if target.is_relative_to(base) and target != base:
            project = base / target.relative_to(base).parts[0]
            if project not in allowed:
                raise SnapshotError("undeclared_snapshot_dependency: declare --snapshot-dependency "
                                    "projects/<name> on the system workspace before execution")


def hash_manifest(spec, files):
    return "sha256:" + digest([spec, files])


def dependency_hash(spec, files):
    if spec["dependencies"]:
        return digest({k: v for k, v in files.items() if k.startswith("projects/")})


def _glob_matches(rel, pattern):
    # Match segments without opening directories. Path.match is suffix-based
    # and Path.full_match is unavailable before Python 3.13.
    if os.fspath(pattern).endswith(("/", os.sep)):
        return False
    segments = Path(pattern).parts
    # Before 3.13 a trailing ** selected directories only.
    if sys.version_info < (3, 13) and segments[-1:] == ("**",):
        return False
    positions = {0}
    parts = rel.parts
    for segment in segments:
        if segment == "**":
            positions = range(min(positions), len(parts) + 1)
        else:
            positions = {i + 1 for i in positions if i < len(parts) and fnmatch(parts[i], segment)}
        if not positions:
            return False
    return len(parts) in positions


def capture(root, spec, store, manifest=None, globs=None):
    from .verify import EXCLUDED_DIRS, EXCLUDED_SUFFIXES, _STATE_FILES
    check(root, spec, store)
    private = _private(store)
    files = {}
    system = spec["system"]
    managed = system or root.parent == memory.ROOT / "projects"

    def walk(folder):
        for path in folder.iterdir():
            name = path.name.lower()
            if name in EXCLUDED_DIRS or name.startswith(".") and name != ".agents":
                continue
            if path.parent == private and (
                    name in STATE_DIRS or name in _STATE_FILES or name in STATE_FILES):
                continue
            info = _plain(path)
            if stat.S_ISDIR(info.st_mode):
                if system and path == root / "projects":
                    continue
                walk(path)
                continue
            rel = path.relative_to(root)
            if path.suffix.lower() in EXCLUDED_SUFFIXES or globs and not any(_glob_matches(rel, g) for g in globs):
                continue
            raw = path.read_bytes()
            if managed:
                _references(path, raw, spec)
            files[rel.as_posix()] = hashlib.sha256(raw).hexdigest()

    try:
        _plain(root)
        walk(root)
        for dep in spec["dependencies"]:
            walk(root / dep)
    except (OSError, RuntimeError):
        raise SnapshotError("snapshot_unavailable") from None
    if manifest is not None:
        manifest.update(files)
    return hash_manifest(spec, files), len(files)
