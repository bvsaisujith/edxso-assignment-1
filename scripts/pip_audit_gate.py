#!/usr/bin/env python3
"""Release gate for pip-audit JSON output (Task 7).

Policy (matches docs/security.md and the assignment table):
  * Any known vulnerability that has a fixed version -> BLOCKS the release.
  * A vulnerability with no fixed version -> WARN only, but only when a reason
    is recorded in the allow-list (security/pip-audit-ignore.json). An
    unrecorded no-fix finding blocks so it gets triaged.

Usage:
    pip-audit -r requirements-dev.txt -f json -o pip-audit.json
    python scripts/pip_audit_gate.py pip-audit.json \
        --allow-file security/pip-audit-ignore.json

Exit code 0 = pass (possibly with warnings), 1 = blocked.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _load_allowlist(path: Path | None) -> dict[str, str]:
    if path is None or not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    entries = data.get("ignored", data if isinstance(data, list) else [])
    allowed: dict[str, str] = {}
    for entry in entries:
        reason = (entry.get("reason") or "").strip()
        if not reason:
            continue
        for key in [entry.get("id", ""), *entry.get("aliases", [])]:
            if key:
                allowed[str(key)] = reason
    return allowed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", help="pip-audit JSON report path")
    parser.add_argument("--allow-file", default="security/pip-audit-ignore.json")
    args = parser.parse_args()

    report_path = Path(args.report)
    if not report_path.exists():
        print(f"ERROR: pip-audit report not found: {report_path}", file=sys.stderr)
        return 1
    report = json.loads(report_path.read_text(encoding="utf-8"))
    allow = _load_allowlist(Path(args.allow_file))

    blocking: list[str] = []
    warnings: list[str] = []
    deps = report.get("dependencies") or []
    for dep in deps:
        name = dep.get("name", "?")
        version = dep.get("version", "?")
        for vuln in dep.get("vulns") or []:
            vid = vuln.get("id", "?")
            aliases = vuln.get("aliases") or []
            fixes = [f for f in (vuln.get("fix_versions") or []) if f]
            if fixes:
                blocking.append(f"{name}=={version} {vid} (fix: {', '.join(fixes)})")
                continue
            reason = next((allow[k] for k in [vid, *aliases] if k in allow), None)
            if reason:
                warnings.append(f"{name}=={version} {vid} has no fix; accepted: {reason}")
            else:
                blocking.append(
                    f"{name}=={version} {vid} has no fix and no recorded reason "
                    f"(add it to {args.allow_file} with a reason)"
                )

    print(f"pip-audit gate: {len(deps)} dependencies checked")
    for line in warnings:
        print(f"WARN  {line}")
    for line in blocking:
        print(f"BLOCK {line}")
    if blocking:
        print(f"RESULT: BLOCKED ({len(blocking)} blocking, {len(warnings)} warnings)")
        return 1
    print(f"RESULT: PASS ({len(warnings)} warnings)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
