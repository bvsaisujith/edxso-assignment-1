#!/usr/bin/env python3
"""End-to-end smoke test used by deploy.sh / rollback.sh.

Uses only the standard library so it can run on the host without a venv.
Checks: static UI, health/readiness, register, auth, idempotent generate,
worker completion and the final wallet balance.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid

BASE_URL = os.environ.get("BASE_URL", "http://127.0.0.1:18080").rstrip("/")
TIMEOUT = int(os.environ.get("SMOKE_TIMEOUT", "150"))


def request(method: str, path: str, *, body: dict | None = None, headers: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE_URL + path, data=data, method=method)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            raw = response.read().decode("utf-8", errors="replace")
            return response.status, dict(response.headers), raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        return exc.code, dict(exc.headers), raw
    except Exception as exc:  # connection refused, timeout, ...
        return 0, {}, f"{type(exc).__name__}: {exc}"


def fail(message: str) -> None:
    print(f"SMOKE FAIL: {message}", flush=True)
    sys.exit(1)


def json_or_fail(status: int, raw: str, what: str) -> dict:
    if status < 200 or status >= 300:
        fail(f"{what} returned HTTP {status}: {raw[:300]}")
    try:
        return json.loads(raw)
    except Exception:
        fail(f"{what} did not return JSON: {raw[:300]}")
        raise AssertionError("unreachable")


def main() -> int:
    print(f"smoke: target {BASE_URL}", flush=True)

    status, _, raw = request("GET", "/healthz")
    if status != 200:
        fail(f"/healthz HTTP {status}: {raw[:200]}")

    status, _, raw = request("GET", "/readyz")
    ready = json_or_fail(status, raw, "/readyz")
    if not (ready.get("db") and ready.get("redis")):
        fail(f"/readyz not ready: {ready}")

    status, _, raw = request("GET", "/")
    if status != 200 or "EDXSO AI Studio" not in raw:
        fail(f"/ did not serve the web UI (HTTP {status})")

    # Metrics must not be exposed through the public proxy.
    status, _, _ = request("GET", "/metrics")
    if status != 404:
        fail(f"/metrics should be 404 through nginx, got {status}")

    # The shipped frontend bundle must call the relative /api path, never a
    # hard-coded localhost address. This is the exact failure from the
    # postmortem (a production bundle built against localhost:8000).
    status, _, bundle = request("GET", "/app.js")
    if status != 200:
        fail(f"/app.js returned HTTP {status}")
    lowered = bundle.lower()
    for needle in ("localhost", "127.0.0.1", "0.0.0.0", ":8000"):
        if needle in lowered:
            fail(f"/app.js contains forbidden hard-coded API address marker {needle!r}")

    email = f"smoke-{uuid.uuid4().hex[:10]}@example.com"
    status, _, raw = request(
        "POST",
        "/api/auth/register",
        body={"email": email, "password": f"Smoke-{uuid.uuid4().hex[:12]}!"},
    )
    auth = json_or_fail(status, raw, "register")
    token = auth["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    print("smoke: registered synthetic user", flush=True)

    status, _, raw = request("GET", "/api/me", headers=headers)
    me = json_or_fail(status, raw, "/api/me")
    wallet_before = me["wallet"]
    cost = me["job_cost"]
    if wallet_before["available"] < cost:
        fail(f"smoke account has insufficient credits: {wallet_before} cost={cost}")

    key = str(uuid.uuid4())
    gen_headers = {**headers, "Idempotency-Key": key}
    status, _, raw = request("POST", "/api/generate", body={}, headers=gen_headers)
    created = json_or_fail(status, raw, "generate")
    job_id = created["job_id"]
    if created.get("created") is not True:
        fail(f"first generate should create a job: {created}")

    status, _, raw = request("POST", "/api/generate", body={}, headers=gen_headers)
    replay = json_or_fail(status, raw, "generate replay")
    if replay.get("job_id") != job_id or replay.get("created") is not False:
        fail(f"idempotent replay returned a different job: {replay}")

    print(f"smoke: job {job_id} accepted; waiting up to {TIMEOUT}s", flush=True)
    deadline = time.monotonic() + TIMEOUT
    job: dict = {}
    while time.monotonic() < deadline:
        status, _, raw = request("GET", f"/api/jobs/{job_id}", headers=headers)
        if status == 0:
            time.sleep(2)
            continue
        job = json_or_fail(status, raw, "/api/jobs/{id}")
        if job["status"] in ("succeeded", "failed"):
            break
        time.sleep(3)
    else:
        fail(f"job {job_id} did not finish within {TIMEOUT}s (last status: {job.get('status')})")

    status, _, raw = request("GET", "/api/me", headers=headers)
    me_after = json_or_fail(status, raw, "/api/me")
    wallet_after = me_after["wallet"]

    if job["status"] == "succeeded":
        expected_balance = wallet_before["balance"] - cost
        if wallet_after["balance"] != expected_balance or wallet_after["reserved"] != 0:
            fail(f"wallet after success wrong: before={wallet_before} after={wallet_after}")
        print(
            f"smoke: PASS job succeeded attempt={job['attempt']} "
            f"balance {wallet_before['balance']} -> {wallet_after['balance']}",
            flush=True,
        )
        return 0

    # A failed job must cost nothing and release its reservation.
    if wallet_after["balance"] != wallet_before["balance"] or wallet_after["reserved"] != 0:
        fail(f"wallet after failure wrong: before={wallet_before} after={wallet_after}")
    print(
        f"smoke: PASS job failed attempt={job['attempt']} and cost nothing "
        f"(error: {job.get('error')})",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
