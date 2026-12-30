#!/usr/bin/env python3
"""Compute exact-window queue peaks for a load test run from Prometheus.

run_loadtest.sh writes utc_started / utc_finished into
docs/evidence/loadtest/<name>-environment.txt. Because the "after" run happens
right after the "before" run, a fixed max_over_time(...[15m]) window would
include the previous run's peak. This script queries Prometheus for samples
inside the exact start/end window of each run and records:

  * peak postsgres queued jobs (load + synthetic checks)
  * peak RQ queue length
  * peak running jobs
  * first time the queue returned to its post-run baseline

Usage:
    python scripts/loadtest_metrics.py before after
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "docs" / "evidence" / "loadtest"
METRICS = ("edxso_queued_jobs", "edxso_queue_length_rq", "edxso_running_jobs", "edxso_live_workers")


def _parse_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


def _epoch(ts: str) -> float:
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def _query_range(prom: str, query: str, start: float, end: float, step: int = 5) -> list[tuple[float, float]]:
    url = prom.rstrip("/") + "/api/v1/query_range?" + urllib.parse.urlencode(
        {"query": query, "start": start, "end": end, "step": f"{step}s"}
    )
    with urllib.request.urlopen(url, timeout=20) as response:
        payload = json.load(response)
    result = payload["data"]["result"]
    if not result:
        return []
    return [(float(t), float(v)) for t, v in result[0]["values"]]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("names", nargs="+", help="run names, e.g. before after")
    parser.add_argument("--prom", default="http://127.0.0.1:9090")
    args = parser.parse_args()

    summary: dict[str, dict] = {}
    for name in args.names:
        env_file = OUT_DIR / f"{name}-environment.txt"
        env = _parse_env(env_file)
        start, end = _epoch(env["utc_started"]), _epoch(env["utc_finished"])
        run: dict[str, object] = {
            "utc_started": env["utc_started"],
            "utc_finished": env["utc_finished"],
            "wall_seconds": int(env.get("wall_seconds", int(end - start))),
            "workers": env.get("workers"),
            "users": env.get("users"),
        }
        for metric in METRICS:
            samples = _query_range(args.prom, metric, start, end)
            if not samples:
                run[metric] = {"peak": None, "peak_at": None, "first": None, "last": None}
                continue
            peak_t, peak_v = max(samples, key=lambda tv: tv[1])
            run[metric] = {
                "peak": peak_v,
                "peak_at": datetime.fromtimestamp(peak_t, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "first": samples[0][1],
                "last": samples[-1][1],
                "samples": len(samples),
            }
        summary[name] = run
        # Keep the machine-readable block in the evidence directory.
        (OUT_DIR / f"{name}-prometheus-window.json").write_text(
            json.dumps(run, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
