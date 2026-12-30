#!/usr/bin/env python3
"""HTTP scraping / extraction probe for the EDXSO API.

Simulates a logged-in low-privilege user trying to extract other users' data or
bulk-dump their own data. Run it against the baseline (pre-hardening) stack for
"before" evidence and again after hardening for "after" evidence.

Usage:
    python tests/scraping/scrape_http.py \
        --base-url http://127.0.0.1:18080 \
        --out docs/evidence/scraping/before.json

Exit code is 0 when the probe ran, even if the API was undefended: the report
records ``defended`` (true only when every control held).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from typing import Any
from uuid import uuid4

import httpx


def _register(client: httpx.Client, email: str, password: str) -> dict[str, Any]:
    response = client.post("/api/auth/register", json={"email": email, "password": password})
    response.raise_for_status()
    token = response.json()["access_token"]
    return {"email": email, "token": token, "headers": {"Authorization": f"Bearer {token}"}}


def run(base_url: str, read_requests: int, generate_requests: int) -> dict[str, Any]:
    run_id = uuid4().hex[:8]
    password = "scrape-probe-password-123"
    victim_email = f"scrape-victim-{run_id}@example.com"
    attacker_email = f"scrape-attacker-{run_id}@example.com"
    report: dict[str, Any] = {
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "base_url": base_url,
        "read_requests": read_requests,
        "generate_requests": generate_requests,
    }

    with httpx.Client(base_url=base_url, timeout=15.0) as client:
        victim = _register(client, victim_email, password)
        attacker = _register(client, attacker_email, password)

        # Victim owns one job; the attacker must not be able to read it.
        created = client.post(
            "/api/generate",
            headers={**victim["headers"], "Idempotency-Key": f"victim-{run_id}"},
            json={},
        )
        created.raise_for_status()
        victim_job = created.json()["job_id"]

        unauthenticated = client.get("/api/jobs")
        foreign_job = client.get(f"/api/jobs/{victim_job}", headers=attacker["headers"])
        report["access_control"] = {
            "unauthenticated_list_status": unauthenticated.status_code,
            "attacker_reads_victim_job_status": foreign_job.status_code,
            "attacker_sees_victim_job_body": victim_job
            in json.dumps(foreign_job.json()) + json.dumps(
                client.get("/api/jobs", headers=attacker["headers"]).json()
            ),
        }

        # Scraping guard: ask for an oversized page.
        oversized = client.get("/api/jobs?limit=1000", headers=attacker["headers"])
        report["page_size_cap"] = {
            "requested_limit": 1000,
            "status": oversized.status_code,
            "returned_items": len(oversized.json().get("items", []))
            if oversized.status_code == 200
            else None,
        }

        # Generate flood: same idempotency key so at most one job can be created,
        # every extra request is an idempotent replay that still hits the limiter.
        gen_codes: Counter[int] = Counter()
        gen_retry_after: str | None = None
        for _ in range(generate_requests):
            response = client.post(
                "/api/generate",
                headers={**attacker["headers"], "Idempotency-Key": f"flood-{run_id}"},
                json={},
            )
            gen_codes[response.status_code] += 1
            if response.status_code == 429 and gen_retry_after is None:
                gen_retry_after = response.headers.get("Retry-After")
        report["generate_flood"] = {
            "requests": generate_requests,
            "status_counts": {str(k): v for k, v in sorted(gen_codes.items())},
            "first_retry_after": gen_retry_after,
        }

        # Read flood: bulk extraction through the job list endpoint.
        started = time.monotonic()
        read_codes: Counter[int] = Counter()
        read_retry_after: str | None = None
        for _ in range(read_requests):
            response = client.get("/api/jobs?limit=50", headers=attacker["headers"])
            read_codes[response.status_code] += 1
            if response.status_code == 429 and read_retry_after is None:
                read_retry_after = response.headers.get("Retry-After")
        elapsed = round(time.monotonic() - started, 2)
        report["read_flood"] = {
            "requests": read_requests,
            "elapsed_seconds": elapsed,
            "status_counts": {str(k): v for k, v in sorted(read_codes.items())},
            "first_retry_after": read_retry_after,
        }

    rejected = report["read_flood"]["status_counts"].get("429", 0)
    report["findings"] = {
        "ownership_enforced": report["access_control"]["attacker_reads_victim_job_status"] == 404,
        "unauthenticated_blocked": report["access_control"]["unauthenticated_list_status"] == 401,
        "page_size_capped": report["page_size_cap"]["status"] == 422,
        "generate_rate_limited": gen_codes.get(429, 0) > 0,
        "read_rate_limited": rejected > 0,
        "read_429_count": rejected,
    }
    report["defended"] = all(
        [
            report["findings"]["ownership_enforced"],
            report["findings"]["unauthenticated_blocked"],
            report["findings"]["page_size_capped"],
            report["findings"]["generate_rate_limited"],
            report["findings"]["read_rate_limited"],
        ]
    )
    report["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:18080")
    parser.add_argument("--read-requests", type=int, default=180)
    parser.add_argument("--generate-requests", type=int, default=25)
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    report = run(args.base_url, args.read_requests, args.generate_requests)
    text = json.dumps(report, indent=2, sort_keys=True)
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text + "\n")
    print(text)
    print(f"DEFENDED={str(report['defended']).lower()}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
