#!/usr/bin/env python3
"""Capture database access-control evidence from inside the API container.

Works on both the pre-hardening baseline image and the hardened image, so the
same probe produces the "before" and "after" evidence files:

    docker cp scripts/security_evidence.py edxso-api-1:/tmp/security_evidence.py
    docker exec edxso-api-1 python /tmp/security_evidence.py \\
        > docs/evidence/security/before-db-access.json
    # ... deploy hardened image, then repeat into after-db-access.json

It registers two throwaway users (A and B) through the API, creates one job for
user A, then inspects what the API's own database pool can see:
  * current_user + role flags (superuser / bypassrls / createrole / createdb)
  * RLS enabled/forced flags for users, wallets, jobs, credit_ledger
  * rows of A's job visible to
      (a) the raw API pool with no user context,
      (b) a transaction with app.user_id set to B,
      (c) a transaction with app.user_id set to A
  * HTTP: B requesting A's job (expected 404)
"""

from __future__ import annotations

import json
import os
import sys
from uuid import uuid4

import urllib.error
import urllib.request

from app.db import get_pool


def _request(method: str, url: str, *, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            raw = response.read().decode("utf-8")
            return response.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        return exc.code, json.loads(raw) if raw else {}


def _api(base_url: str):
    run_id = uuid4().hex[:8]
    password = "evidence-probe-password-123"
    users = {}
    for label in ("a", "b"):
        status, body = _request(
            "POST",
            base_url + "/api/auth/register",
            body={"email": f"evidence-{label}-{run_id}@example.com", "password": password},
        )
        if status != 201:
            raise RuntimeError(f"register {label} failed: HTTP {status}: {body}")
        users[label] = {
            "id": body["user"]["id"],
            "headers": {"Authorization": f"Bearer {body['access_token']}"},
        }
    status, created = _request(
        "POST",
        base_url + "/api/generate",
        headers={**users["a"]["headers"], "Idempotency-Key": f"evidence-{run_id}"},
        body={},
    )
    if status != 202:
        raise RuntimeError(f"generate failed: HTTP {status}: {created}")
    return users, created["job_id"]


def _in_user_context(conn, user_id: str, sql: str, params: tuple = ()):
    """Run ``sql`` in a transaction where app.user_id is set to ``user_id``.

    On the hardened image RLS policies read this transaction-local setting. On
    the baseline image the setting exists but no policy uses it, which is the
    point of the before/after comparison.
    """
    with conn.transaction():
        conn.execute("SELECT set_config('app.user_id', %s, true)", (user_id,))
        return conn.execute(sql, params).fetchone()


def main() -> int:
    base_url = os.environ.get("EVIDENCE_API_URL", "http://127.0.0.1:8000")
    users, job_id = _api(base_url)
    job_a, user_a, user_b = job_id, users["a"]["id"], users["b"]["id"]

    with get_pool().connection() as conn:
        with conn.transaction():
            identity = conn.execute(
                "SELECT current_user AS role, r.rolsuper, r.rolbypassrls, r.rolcreaterole, "
                "r.rolcreatedb FROM pg_roles r WHERE r.rolname = current_user"
            ).fetchone()
            rls = conn.execute(
                "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class "
                "WHERE relname IN ('users','wallets','jobs','credit_ledger') ORDER BY relname"
            ).fetchall()
            roles = conn.execute(
                "SELECT rolname, rolsuper, rolbypassrls FROM pg_roles "
                "WHERE rolname = current_user OR rolname LIKE 'edxso\\_%' ORDER BY rolname"
            ).fetchall()
            raw_visible = conn.execute(
                "SELECT count(*) AS n FROM jobs WHERE id = %s", (job_a,)
            ).fetchone()["n"]
            raw_jobs_total = conn.execute("SELECT count(*) AS n FROM jobs").fetchone()["n"]

        visible_as_b = _in_user_context(
            conn, user_b, "SELECT count(*) AS n FROM jobs WHERE id = %s", (job_a,)
        )["n"]
        jobs_as_b = _in_user_context(conn, user_b, "SELECT count(*) AS n FROM jobs")["n"]
        wallets_as_b = _in_user_context(conn, user_b, "SELECT count(*) AS n FROM wallets")["n"]
        users_as_b = _in_user_context(conn, user_b, "SELECT count(*) AS n FROM users")["n"]
        ledger_as_b = _in_user_context(
            conn,
            user_b,
            "SELECT count(*) AS n FROM credit_ledger l JOIN jobs j ON j.id = l.job_id WHERE j.id = %s",
            (job_a,),
        )["n"]
        visible_as_a = _in_user_context(
            conn, user_a, "SELECT count(*) AS n FROM jobs WHERE id = %s", (job_a,)
        )["n"]

    # Direct HTTP authorization check too.
    foreign_status, foreign_body = _request(
        "GET", base_url + f"/api/jobs/{job_a}", headers=users["b"]["headers"]
    )
    foreign_list_status, foreign_list_body = _request(
        "GET", base_url + "/api/jobs", headers=users["b"]["headers"]
    )

    report = {
        "api_db_identity": dict(identity),
        "roles": [dict(r) for r in roles],
        "rls": {r["relname"]: {"enabled": r["relrowsecurity"], "forced": r["relforcerowsecurity"]} for r in rls},
        "job_visibility": {
            "raw_api_pool_without_user_context_for_job_a": raw_visible,
            "raw_api_pool_total_jobs": raw_jobs_total,
            "user_b_context_for_job_a": visible_as_b,
            "user_b_context_total_jobs": jobs_as_b,
            "user_b_context_total_wallets": wallets_as_b,
            "user_b_context_total_users": users_as_b,
            "user_b_context_ledger_rows_for_job_a": ledger_as_b,
            "user_a_context_for_job_a": visible_as_a,
        },
        "http": {
            "user_b_reads_job_a_status": foreign_status,
            "user_b_reads_job_a_body": foreign_body,
            "user_b_lists_job_a_status": foreign_list_status,
            "user_b_lists_job_a_in_own_jobs": job_a in json.dumps(foreign_list_body),
        },
    }
    report["rls_enforced"] = (
        report["job_visibility"]["raw_api_pool_without_user_context_for_job_a"] == 0
        and report["job_visibility"]["user_b_context_for_job_a"] == 0
        and report["job_visibility"]["user_b_context_total_wallets"] <= 1
        and report["job_visibility"]["user_b_context_total_users"] <= 1
        and report["job_visibility"]["user_b_context_ledger_rows_for_job_a"] == 0
        and report["job_visibility"]["user_a_context_for_job_a"] == 1
    )
    report["api_role_least_privilege"] = (
        not report["api_db_identity"]["rolsuper"]
        and not report["api_db_identity"]["rolbypassrls"]
        and not report["api_db_identity"]["rolcreaterole"]
        and not report["api_db_identity"]["rolcreatedb"]
    )
    print(json.dumps(report, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
