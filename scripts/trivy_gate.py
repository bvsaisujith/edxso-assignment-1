#!/usr/bin/env python3
"""Release gate for Trivy JSON image scan output (Task 7).

Policy (matches docs/security.md and the assignment table):
  * A CRITICAL vulnerability with a fixed version available -> BLOCKS release.
  * Everything else (HIGH and below, and unfixable findings) -> WARN only.

Usage:
    trivy image --format json --output trivy-app.json edxso-app:ci
    python scripts/trivy_gate.py trivy-app.json [more.json ...]

Exit code 0 = pass (possibly with warnings), 1 = blocked.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

_SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="+", help="Trivy JSON report path(s)")
    parser.add_argument("--max-warn-print", type=int, default=10)
    args = parser.parse_args()

    blocking: list[str] = []
    warnings: list[str] = []
    counts: Counter[str] = Counter()
    for report_path in args.reports:
        path = Path(report_path)
        if not path.exists():
            print(f"ERROR: Trivy report not found: {path}", file=sys.stderr)
            return 1
        report = json.loads(path.read_text(encoding="utf-8"))
        for result in report.get("Results") or []:
            target = result.get("Target", "?")
            for vuln in result.get("Vulnerabilities") or []:
                vid = vuln.get("VulnerabilityID", "?")
                pkg = vuln.get("PkgName", "?")
                installed = vuln.get("InstalledVersion", "?")
                fixed = (vuln.get("FixedVersion") or "").strip()
                severity = (vuln.get("Severity") or "UNKNOWN").upper()
                fixable = bool(fixed)
                counts[f"{severity}{'_fixable' if fixable else ''}"] += 1
                line = f"{path.name}: {severity} {vid} {pkg} {installed}" + (
                    f" (fixed in {fixed})" if fixable else " (no fix yet)"
                )
                if severity == "CRITICAL" and fixable:
                    blocking.append(line)
                else:
                    warnings.append(line)

    print("Trivy gate: findings by severity/fixability")
    for key in sorted(counts):
        print(f"  {key}: {counts[key]}")
    for line in warnings[: args.max_warn_print]:
        print(f"WARN  {line}")
    if len(warnings) > args.max_warn_print:
        print(f"WARN  ... and {len(warnings) - args.max_warn_print} more warnings in the JSON report")
    for line in blocking:
        print(f"BLOCK {line}")
    if blocking:
        print(f"RESULT: BLOCKED ({len(blocking)} fixable critical, {len(warnings)} warnings)")
        return 1
    print(f"RESULT: PASS ({len(warnings)} warnings, 0 fixable critical)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
