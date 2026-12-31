# Postmortem: "Generate" broken in production for 3 h 50 min (fictional incident)

> **Fictional incident.** This postmortem is a written exercise for the EDXSO
> DevOps/Security Intern Assignment. The production system, people, dates, event
> numbers and user data described here are fictional. No real users were affected.
> The timeline and the 312 failed generations come from the assignment brief. Items
> that are not in the brief are explicitly labelled **assumption** or **proposed**.

| | |
| --- | --- |
| **Date** | Friday, 18 December 2026 (fictional; times are IST) |
| **Duration** | 10:20–14:10 IST — 3 h 50 min |
| **Severity** | SEV-1: core Generate Video action broken for all signed-in users |
| **Authors** | On-call DevOps intern, backend lead, support lead (fictional roles) |
| **Status** | Service restored manually at 14:10 IST; credit reconciliation and refunds are **proposed, not yet completed** |
| **Detection** | First customer complaint at 12:40 IST, 2 h 20 min after failures began |
| **Affected** | All signed-in users who clicked Generate Video between 10:20 and 14:10 IST; 312 failed generations (per the brief) |

## Summary

On Friday morning at **10:05 IST**, a new frontend version was deployed manually.
The deployed frontend was calling `http://localhost:8000/api` instead of the
production API path. By **10:20 IST**, sign-ups and login were still working, so
the site looked healthy, but every **Generate Video** click failed because the
browser tried to reach a server on the user's own machine (`localhost:8000`).

Credits were still deducted during the failure. The brief does not explain how
deduction worked when the browser request failed; **assumption:** credit deduction
ran through a separate call that still reached production and was not tied to a
successful generation job. We state this explicitly because the brief leaves the
mechanism unspecified.

The first customer complaint arrived by WhatsApp at **12:40 IST**. At **13:30
IST**, a developer found that the production frontend was calling
`http://localhost:8000/api`. At **14:10 IST**, the old version was restored
manually. The brief records **312 failed generations** in the incident and states
that credits had **not yet been refunded** at 14:10. Credit reconciliation,
refunds and user notification are therefore written below as a **proposed plan**,
not as completed work.

## Impact

- **Users:** every Generate Video click between 10:20 and 14:10 IST failed. Sign-up
  and login continued to work, which masked the outage. The brief reports **312
  failed generations**.
- **Credits:** credits were still deducted during the failure window. At 14:10 IST
  the deductions had not been refunded, so affected users had paid for output they
  did not receive.
- **Data:** no data loss or exposure is reported in the brief. The failure was in
  the frontend's API destination.
- **Trust:** users were charged for failed generations and the outage was detected
  by a customer rather than by monitoring.

### What "312 failed generations" means

The brief gives 312 failed generations but does not specify whether those were
worker job rows, generation attempts, or records in another system. This
postmortem does not claim that 312 worker jobs ran: the frontend's own Generate
request was aimed at `localhost:8000`. For reconciliation, the 312 failures are
treated as the authoritative failure count to compare against the credit ledger,
and both counts are investigated if they differ.

## Timeline (IST, from the brief)

| Time (IST) | Event |
| --- | --- |
| **10:05** | A new frontend version is deployed manually on Friday morning. |
| **10:20** | Sign-ups continue, but every Generate Video click fails. Credits are still deducted. |
| **12:40** | First customer complaint arrives by WhatsApp. |
| **13:30** | Developer finds the production frontend is calling `http://localhost:8000/api`. |
| **14:10** | Old version is restored manually. 312 generations have failed; credits have not yet been refunded. |

## Root cause

1. **Wrong API destination in the frontend.** The production bundle called
   `http://localhost:8000/api`. That address resolves to the user's own device, not
   the production API, so Generate failed in the browser.
2. **Manual deployment without a user-journey check.** The deployment was performed
   by hand. Checks confirmed that the site loaded, but nothing exercised the core
   Generate action against the deployed environment.
3. **Deduction was decoupled from generation success** (assumption stated above).
   A separate deduction call could succeed while the browser's generation request
   failed, so users lost credits without receiving output. The system did not
   reserve credits first and capture only on success.

## Detection gap

- The site's public pages, sign-up and login still worked, so a simple "is the
  homepage up?" check stayed green. The break was only visible when a signed-in
  user clicked Generate Video.
- There was no synthetic browser check of the Generate action and no alert on
  failed generation rate or failed user journeys.
- The gap between failures starting (10:20) and the first complaint (12:40) was
  **2 h 20 min**. The gap between deployment (10:05) and complaint was 2 h 35 min.

## Credit reconciliation and refund plan (proposed)

At 14:10 IST credits had **not** been refunded. The following plan identifies
affected users, reconciles credits and refunds each affected deduction once. It is
a proposed procedure for the fictional incident, not a claim that it was already
executed.

1. **Freeze the evidence window.** Use 10:05–14:10 IST (the deployment start to the
   restore) as the search window; the failure period in the brief is 10:20–14:10.
2. **List deductions without a successful generation.** Select every credit
   deduction in the window that has no successful generation job attached. Keep
   the unique deduction/ledger ID, user ID, job ID if any, amount and timestamp.
3. **Compare with the 312 failures.** Match the deduction list against the 312
   failed-generation records. Investigate any deduction with no matching failure
   (for example, a deduction call that succeeded before a job record existed) and
   any failure with no deduction. Do not assume the two sets are identical.
4. **Refund once per unique deduction.** Insert one refund keyed uniquely by the
   original deduction ID so a retry is a no-op. Update the wallet balance in the
   same transaction and verify the ledger totals afterwards.
5. **Notify affected users.** Send an email and in-app notice listing the refunded
   amount, and record the reconciliation query, counts and approver in the incident
   ticket.

Illustrative SQL for the assumed legacy deduction table (this repository's schema
uses a different reserve/capture/release ledger, so table names are illustrative):

```sql
-- 1. Read-only list of deductions in the incident window with no successful job.
SELECT d.id AS deduction_id, d.user_id, d.job_id, d.amount, d.created_at
FROM billing_deductions d
LEFT JOIN jobs j ON j.id = d.job_id AND j.status = 'succeeded'
WHERE d.created_at >= TIMESTAMPTZ '2026-12-18 10:05:00+05:30'
  AND d.created_at <  TIMESTAMPTZ '2026-12-18 14:10:00+05:30'
  AND j.id IS NULL
ORDER BY d.created_at;

-- 2. After review, refund once per deduction ID.
INSERT INTO billing_refunds (id, deduction_id, user_id, amount, created_at)
SELECT gen_random_uuid(), d.deduction_id, d.user_id, d.amount, now()
FROM reviewed_deductions d
ON CONFLICT (deduction_id) DO NOTHING;
```

## What went well

- The customer complaint at 12:40 gave support a concrete symptom: Generate fails
  and credits go down.
- Once the developer inspected the frontend at 13:30, the wrong
  `http://localhost:8000/api` destination was identified directly.
- Restoring the previous version at 14:10 brought the old, working frontend back
  within 40 minutes of root cause being found.

## What went badly

- A manual deployment with no end-to-end check allowed a build pointing at
  `localhost:8000` to reach production.
- Sign-up/login working gave false confidence; the core Generate journey was not
  monitored.
- Credits were deducted without a successful generation and were still not
  refunded when service was restored.
- Detection took 2 h 20 min after failures began, and recovery took 40 min after
  root cause was known.

## Corrective actions

Actions marked **Proposed** are recommendations for the fictional incident;
actions marked **Implemented in this repo** map to controls built for this
assignment.

| # | Action | Owner | Priority | Status |
| --- | --- | --- | --- | --- |
| 1 | Frontend uses the relative `/api` path; no API host or localhost value in the bundle. | Frontend lead | P0 | Implemented in this repo: `web/app.js`, nginx `/api` proxy |
| 2 | CI check blocks `localhost`, `127.0.0.1`, `0.0.0.0` or `:8000` in the frontend bundle. | DevOps | P0 | Implemented in this repo: `scripts/bundle_guard.py`, CI bundle job |
| 3 | Automated deploy runs an end-to-end smoke test; restore the previous image tag on failure. | DevOps | P0 | Implemented in this repo: `infra/deploy.sh`, `tests/smoke.py` |
| 4 | Synthetic browser check clicks Generate every 60 s; alert if it fails or stops reporting for 2 minutes. | DevOps / SRE | P0 | Implemented in this repo: `monitoring/synthetic/`, `GenerateBroken` alert (demo fired in 174 s) |
| 5 | Reserve credits before work, capture only on success, release on failure; one ledger row per job and type. | Backend lead | P0 | Implemented in this repo: `app/credits.py`, unique `credit_ledger(job_id, type)` |
| 6 | One-command rollback to the previous release tag, documented. | DevOps | P1 | Implemented in this repo: `infra/rollback.sh`, `docs/runbooks/deploy-rollback.md` |
| 7 | Reconcile affected deductions against failed generations, refund once per unique deduction, and notify users. | Backend lead + Support | P0 | **Proposed** plan above; not executed in this fictional exercise |
| 8 | Retire the separate deduction call; every credit change must be tied to a job state transition. | Backend lead | P1 | Implemented in this repo: no standalone deduction endpoint |
| 9 | Alert on repeated auth failures, abnormal request volume, worker count, queue age, 5xx rate and job failure rate. | DevOps | P1 | Implemented in this repo: `monitoring/prometheus/alerts.yml` and incident-response runbook |

## Lessons

1. **Test the user journey, not the home page.** Health checks that prove only a
   page loads missed a fully broken Generate action for 2 h 20 min.
2. **Money must move with the job.** Reserving first and capturing only on success
   makes a failed generation free by construction, instead of relying on
   after-the-fact refunds.
3. **Make the safe path the easy path.** Relative API paths, a bundle guard, an
   automated smoke test, a synthetic check and a one-command rollback remove the
   manual steps where this incident started.
4. **Reconcile against the ledger, then refund once.** Match deductions to failed
   generations, investigate gaps, and key each refund to a unique deduction ID so
   retries cannot pay a user twice.
