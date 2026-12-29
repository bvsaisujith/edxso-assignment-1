# Postmortem: "Generate" broken in production for 3 h 50 min (fictional incident)

> **Fictional incident.** This postmortem is a written exercise for the EDXSO
> DevOps/Security Intern Assignment. The production system, the people, the event
> numbers and the user data described here are fictional. No real users were affected.
> The remediation actions map to the controls built in this repository.

| | |
| --- | --- |
| **Date** | Tuesday, 15 December 2026 (fictional) |
| **Duration** | 10:20–14:10 UTC (15:50–19:40 IST) — 3 h 50 min |
| **Severity** | SEV-1: core Generate action broken for all users; 327 credit deductions affected |
| **Authors** | On-call DevOps intern, backend lead, support lead |
| **Status** | Resolved; action items tracked below |
| **Detection** | User complaint at 12:40 UTC, 2 h 20 min after the break |
| **Affected** | All signed-in users who clicked "Generate" between 10:05 and 14:10 UTC |

## Summary

At 10:05 UTC a manual production deployment shipped a new frontend build. The build had
been produced with the API base URL set to `http://localhost:8000` instead of the
relative `/api` path used in production. Browsers could load the site and users could
sign up and log in (those flows were served by the existing pages), so the site looked
healthy. Clicking **Generate** called the user's own machine at `localhost:8000`, which
had no server listening, and the request failed. No job was created.

Separately, credit deduction for generation ran through a second API call that still
reached production and was not protected by the idempotent reserve-then-capture flow.
Users who clicked Generate were therefore deducted even though their job never ran.
327 deductions were taken in the incident window with no successful job behind them.
All 327 were refunded once, and affected users were told.

The break lasted from 10:20 (when the broken build replaced the working one) until 14:10
(when the previous image was restored). A synthetic browser check that clicked Generate
every minute would have alerted within about two minutes; at the time there was none.
The first signal was a user complaint at 12:40 UTC.

## Impact

- **Users:** every Generate click between 10:20 and 14:10 failed in the browser. No
  generation job ran for 3 h 50 min.
- **Credits:** 327 deductions between 10:05 and 14:10 UTC had no successful job. Users
  saw their balance drop without receiving output.
- **Data:** no data loss or exposure. The failure was client-side.
- **Revenue/trust:** credits were made whole; user trust was the main cost.

### Credit reconciliation (fictional numbers)

Deductions in the window **10:05–14:10 UTC** were listed with a join against successful
jobs, and compared with the failure records from the worker queue.

| Check | Count | Notes |
| --- | ---: | --- |
| Failed job records (worker queue) | 312 | Jobs that were created and then failed |
| Deductions with no successful job, 10:05–14:10 | 327 | Deductions on wallets in the window |
| — matched to one of the 312 failed jobs | 312 | Refunded once per deduction |
| — matched to no failed job (request failed before a job existed) | 15 | Refunded once per deduction |
| **Total refunded, one per deduction** | **327** | No user was refunded twice for the same deduction |

The 15-deduction gap is explained by clicks where the deduction call succeeded but the
job-creation call did not reach production. That is why the refund was driven by the
**deduction list**, not by the failed-job list: refunding per failed job would have
missed those 15 users, and joining the two naively could have double-refunded a user who
retried several times. Each deduction was refunded exactly once, keyed by its ledger ID.

Illustrative query used to produce the list (run read-only first, then as a single
transaction with a unique refund key per deduction):

```sql
-- 1. Deductions in the window with no successful job.
SELECT l.id AS deduction_id, l.user_id, l.job_id, l.amount, l.created_at
FROM credit_ledger l
LEFT JOIN jobs j ON j.id = l.job_id AND j.status = 'succeeded'
WHERE l.type = 'deduction'
  AND l.created_at >= '2026-12-15 10:05:00+00'
  AND l.created_at <  '2026-12-15 14:10:00+00'
  AND j.id IS NULL
ORDER BY l.created_at;

-- Expected (fictional): 327 rows.

-- 2. Refund once per deduction. The unique key (refund_of_ledger_id) makes a retry a no-op.
INSERT INTO credit_ledger (id, user_id, job_id, type, amount, refund_of_ledger_id, created_at)
SELECT gen_random_uuid(), d.user_id, d.job_id, 'refund', d.amount, d.id, now()
FROM deductions_without_success d
ON CONFLICT (refund_of_ledger_id) DO NOTHING;

UPDATE wallets w
SET balance = w.balance + r.total
FROM (SELECT user_id, SUM(amount) AS total FROM inserted_refunds GROUP BY user_id) r
WHERE w.user_id = r.user_id;
```

The production refund was executed once at 14:55 UTC; a re-run inserted 0 rows due to
the unique constraint. Users received an email and an in-app notice at 15:30 UTC that
listed the refunded amount.

## Timeline (UTC)

| Time | Event |
| --- | --- |
| 10:05 | Deployment starts. New frontend bundle built with `VITE_API_BASE_URL=http://localhost:8000`, a value from the developer's local environment. |
| 10:20 | Manual deployment finishes; broken bundle is live. Deploy checklist has no step that clicks Generate in the deployed environment. |
| 10:21–12:39 | Generate requests from browsers fail at `localhost:8000` and never reach the API. Sign-up and login keep working, so health checks, uptime monitors and the team see green. Deductions continue through the separate deduction call. |
| 12:40 | First user complaint to support: "Generate does nothing and credits went down." |
| 12:52 | Support escalates; on-call engineer reproduces with browser dev tools and sees the request to `http://localhost:8000/api/generate` failing with connection refused. |
| 13:05 | Incident declared SEV-1. **Containment begins:** Generate is disabled via a feature flag on the old API path so no further deductions can occur while the fix is prepared. |
| 13:20 | Root cause confirmed: bundle was built with a localhost API base. The working previous image is still on the host. |
| 13:30 | Rollback decision made. Manual rollback is error-prone because images are untagged (`latest`) and the deploy steps live only in shell history. |
| 13:45 | Previous web image rebuilt from the last known-good commit with the relative `/api` path, tagged `web-2026-12-14`, and pushed. |
| 14:10 | Rollback complete; Generate works again. Verified by a manual browser test and API call. Incident duration ends. |
| 14:20–14:55 | Credit reconciliation: 327 deductions listed, compared with 312 failed jobs, refunded once per deduction in a single transaction. |
| 15:30 | Affected users notified by email and in-app message. |
| 16:30 | Monitoring confirmed no further failures; incident closed. |

## Root cause

1. **The bundle was built with a machine-specific setting.** The frontend read
   `VITE_API_BASE_URL`; a developer's local `.env` set it to `http://localhost:8000`.
   The production build ran in that same shell, and no check rejected a localhost value
   in the output bundle.
2. **The deployment was manual and had no post-deploy check.** A human copied files to
   the web host and confirmed only that the home page loaded. Nothing exercised the
   Generate action end to end, and the pipeline did not run a smoke test.
3. **Deduction was decoupled from job creation.** A separate call deducted credits and
   was not tied to a job record, so it succeeded while generation failed. Credits were
   not reserved before the work and captured only on success.

## Detection gap

- The home page, sign-up and login worked, so uptime checks (HTTP 200 on `/`) stayed
  green. The failure was only visible after a logged-in user clicked Generate.
- There was no synthetic browser check of the core action and no alert on job
  throughput. The first 401/failed request from a real browser was never sent to the
  API, so server-side error-rate alerts would not have fired either.
- The gap between the break (10:20) and the first complaint (12:40) was **2 h 20 min**.

## What went well

- Once reported, the on-call engineer reproduced the failure in 12 minutes using
  browser dev tools.
- Disabling Generate at 13:05 stopped further credit deductions while the fix was
  prepared.
- The refund was driven by the deduction ledger, reconciled against failed jobs, and
  applied exactly once with a unique key. No user was missed or double-refunded.

## What went badly

- A manual deployment with no automated check allowed a localhost build to reach
  production.
- Manual rollback took 40 minutes because images were untagged and the process was
  undocumented.
- Credits were taken before work was guaranteed, violating the "failed jobs cost
  nothing" rule.
- There was no alert for the core user journey; users were the monitoring system.

## Action items

| # | Action | Owner | Priority | Status in this repo |
| --- | --- | --- | --- | --- |
| 1 | Frontend calls the relative `/api` path; no API host in the bundle. | Frontend lead | P0 | Done: `web/app.js` uses relative paths; nginx proxies `/api` |
| 2 | CI check that fails if the built bundle contains `localhost`, `127.0.0.1` or `:8000`. | DevOps | P0 | Done: bundle guard job in CI and the same check in `tests/smoke.py` |
| 3 | Automated deploy with a post-deploy end-to-end smoke test; restore previous tag on failure. | DevOps | P0 | Done: `infra/deploy.sh` builds tag from commit, migrates, smoke-tests, rolls back |
| 4 | Synthetic browser check clicking Generate every 60 s, with an alert if it fails or stops reporting for 2 minutes. | DevOps / SRE | P0 | Done: `monitoring/synthetic/synthetic.py`, `GenerateBroken` alert |
| 5 | Reserve credits before work, capture only on success, release on failure; unique ledger row per job and type. | Backend lead | P0 | Done: `app/credits.py`, `credit_ledger` unique `(job_id, type)` and tests |
| 6 | One-command rollback to the previous tag, documented. | DevOps | P1 | Done: `infra/rollback.sh`, `docs/runbooks/deploy-rollback.md` |
| 7 | Reconcile credits with a read-only query, refund by ledger ID exactly once, and notify users. | Backend lead + Support | P1 | Process documented above; ledger unique keys support idempotent refunds |
| 8 | Retire the separate deduction call; all credit changes go through jobs. | Backend lead | P1 | Done: API has no standalone deduction endpoint |
| 9 | Alert on worker count, queue age, 5xx rate and job failure rate. | DevOps | P1 | Done: `monitoring/prometheus/alerts.yml` |

## Lessons

1. **Test the user journey, not the home page.** Health checks that only prove a page
   loads gave false confidence for 2 h 20 min.
2. **Money must move with the job.** Reserving first and capturing on success makes a
   failed job free by construction, not by after-the-fact refunds.
3. **Make the safe path the easy path.** Relative API paths, a bundle check, a smoke
   test and a one-command rollback remove the manual steps where this incident started.
4. **Reconcile against the ledger.** Refunding per failed job would have missed 15 users;
   refunding without a unique key risks paying twice.
