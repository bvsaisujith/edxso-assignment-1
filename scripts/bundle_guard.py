#!/usr/bin/env python3
"""Fail the build if the browser bundle contains a local API URL or a secret.

The postmortem incident (docs/postmortem.md) happened because the shipped
frontend called http://localhost:8000. This check runs in CI over the static
sources and over the files actually copied into the nginx image.

Usage:
    python scripts/bundle_guard.py web/index.html web/app.js web/style.css
    python scripts/bundle_guard.py dist-bundle/
"""

from __future__ import annotations

import argparse
import io
import re
import sys
from pathlib import Path

FORBIDDEN: list[tuple[str, re.Pattern[str]]] = [
    ("local API host 'localhost'", re.compile(r"localhost", re.IGNORECASE)),
    ("loopback IP 127.0.0.1", re.compile(r"127\.0\.0\.1")),
    ("wildcard host 0.0.0.0", re.compile(r"0\.0\.0\.0")),
    ("hard-coded API port :8000", re.compile(r":8000\b")),
    ("secret assignment (JWT_SECRET)", re.compile(r"JWT_SECRET\s*[:=]")),
    ("secret assignment (POSTGRES_PASSWORD)", re.compile(r"POSTGRES_PASSWORD\s*[:=]")),
    ("secret assignment (API_DB_PASSWORD)", re.compile(r"API_DB_PASSWORD\s*[:=]")),
    ("AWS access key id", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GitHub personal access token", re.compile(r"\bghp_[A-Za-z0-9]{36}\b")),
    ("private key block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("JWT-looking token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
]

SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".woff", ".woff2", ".map"}


def _iter_files(paths: list[str]) -> list[Path]:
    files: list[Path] = []
    for raw in paths:
        path = Path(raw)
        if not path.exists():
            raise FileNotFoundError(f"bundle path not found: {path}")
        if path.is_dir():
            files.extend(p for p in sorted(path.rglob("*")) if p.is_file())
        else:
            files.append(path)
    return [p for p in files if p.suffix.lower() not in SKIP_SUFFIXES]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", help="files or directories that make up the browser bundle")
    args = parser.parse_args()

    try:
        files = _iter_files(args.paths)
    except FileNotFoundError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if not files:
        print("ERROR: no files to scan", file=sys.stderr)
        return 1

    violations: list[str] = []
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        for lineno, line in enumerate(io.StringIO(text), start=1):
            for label, pattern in FORBIDDEN:
                match = pattern.search(line)
                if match:
                    violations.append(f"{path}:{lineno}: {label}: {match.group(0)!r}")

    print(f"Bundle guard: scanned {len(files)} file(s): {', '.join(str(f) for f in files)}")
    for violation in violations:
        print(f"BLOCK {violation}")
    if violations:
        print(f"RESULT: BLOCKED ({len(violations)} violation(s))")
        return 1
    print("RESULT: PASS (no localhost URLs or secret patterns in the bundle)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
