#!/usr/bin/env python3
"""Fail when public project files contain common secrets or private infrastructure data."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SELF = Path(__file__).resolve()
EXCLUDED_PARTS = {
    ".git",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".release-audit",
    "__pycache__",
    ".agentic-delivery-state",
}
TEXT_SUFFIXES = {
    "",
    ".env",
    ".json",
    ".md",
    ".py",
    ".toml",
    ".txt",
    ".yaml",
    ".yml",
}


PATTERNS = {
    "private key material": re.compile(
        r"-{5}BEGIN\s+(?:[A-Z]+\s+)*PRIVATE\s+KEY-{5}", re.IGNORECASE
    ),
    "plaintext credential": re.compile(
        r"(?i)\b(?:password|passwd|pwd|api[_-]?key|client[_-]?secret|access[_-]?token)"
        r"\s*[:=]\s*['\"]?[A-Za-z0-9_./+=-]{12,}"
    ),
    "authorization header": re.compile(r"(?i)\bauthorization\s*:\s*bearer\s+[A-Za-z0-9._-]{12,}"),
    "private IPv4 address": re.compile(
        r"\b(?:10|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b"
    ),
    "personal Windows path": re.compile(r"(?i)\b[A-Z]:\\Users\\(?!user(?:\\|$))[^\\\s]+\\"),
    "long Feishu identifier": re.compile(r"\b(?:ou|oc|om|omt)_[A-Za-z0-9]{16,}\b"),
}


def public_files() -> list[Path]:
    files: list[Path] = []
    for path in ROOT.rglob("*"):
        if not path.is_file() or path.resolve() == SELF:
            continue
        if any(part in EXCLUDED_PARTS for part in path.relative_to(ROOT).parts):
            continue
        if path.suffix.lower() in TEXT_SUFFIXES or path.name == ".env.example":
            files.append(path)
    return sorted(files)


def main() -> int:
    findings: list[tuple[Path, int, str]] = []
    for path in public_files():
        try:
            lines = path.read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeDecodeError) as exc:
            print(f"ERROR: cannot scan {path.relative_to(ROOT)}: {exc}", file=sys.stderr)
            return 2
        for line_number, line in enumerate(lines, start=1):
            for label, pattern in PATTERNS.items():
                if pattern.search(line):
                    findings.append((path.relative_to(ROOT), line_number, label))

    if findings:
        print("Security scan failed. Potential sensitive data:")
        for path, line_number, label in findings:
            print(f"- {path}:{line_number}: {label}")
        return 1

    print(f"Security scan passed: {len(public_files())} public text files checked.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
