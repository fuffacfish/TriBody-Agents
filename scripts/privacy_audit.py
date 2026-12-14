#!/usr/bin/env python3
"""Scan tracked repository files to ensure no personal paths, secrets, or private workflow artifacts leak."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("personal_macos_home_path", re.compile(r"/Users/[a-zA-Z0-9._-]+/")),
    ("personal_linux_home_path", re.compile(r"/home/[a-zA-Z0-9._-]+/")),
    ("personal_windows_home_path", re.compile(r"\bC:[\\/]+Users[\\/]+(?!(?:<user>|YourName|runneradmin|Default|Public)[\\/])[^\\/\r\n\"<>]+[\\/]", re.I)),
    ("private_email", re.compile(r"[a-zA-Z0-9._%+-]+@gmail\.com", re.I)),
    ("github_pat", re.compile(r"\b(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("openai_or_anthropic_key", re.compile(r"\b(sk-[A-Za-z0-9]{20,}|sk-ant-[A-Za-z0-9-]{20,})\b")),
    ("private_personal_tool_refs", re.compile(r"\b(notify-bark|StudioCockpit|Seafile|D207|FangCam|fangcam|ChatCut|PrintLab|EricFang404)\b")),
    ("private_chinese_personal_refs", re.compile(r"(阿方个人|发车确认|蓝标|红标|微信发送|飞书派工)")),
]

SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "data", ".pytest_cache"}
SKIP_FILES = {"privacy_audit.py"}
TEXT_SUFFIXES = {".py", ".js", ".css", ".html", ".md", ".json", ".sh", ".ps1", ".cmd", ".bat", ".svg", ".txt", ".yml", ".yaml", ""}


def main() -> int:
    findings: list[str] = []
    scanned = 0
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if path.name in SKIP_FILES:
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        scanned += 1
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for label, pattern in FORBIDDEN_PATTERNS:
            for match in pattern.finditer(text):
                line_no = text.count("\n", 0, match.start()) + 1
                findings.append(f"{rel}:{line_no} [{label}] -> {match.group(0)}")

    if findings:
        print(f"PRIVACY AUDIT FAILED ({len(findings)} finding(s) across {scanned} files):")
        for item in findings:
            print("  -", item)
        return 1

    print(f"PRIVACY AUDIT PASSED ({scanned} files scanned, 0 leaks found).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
