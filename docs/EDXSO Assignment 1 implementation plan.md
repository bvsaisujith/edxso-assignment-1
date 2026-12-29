# EDXSO Assignment 1 implementation plan

Dec 29, 2026 · @Sai Sujith BV

## Schedule

Submit by 10:00 PM IST on Thursday, Dec 31. The hard deadline is about 1:30 AM on Friday, Jan 1 (72 hours from the 1:32 AM email on Tuesday).

| When (IST) | Build | Done when |
| --- | --- | --- |
| Tue 5:30–11:30 PM | App, queue, worker, credits, Compose | One job succeeds, one fails, credits are correct |
| Wed 9 AM–1 PM | Metrics, logs, dashboard, alerts | A broken frontend fires an alert within 5 minutes |
| Wed 2–6 PM | Load test, before and after | Both result sets are saved |
| Wed 7–11 PM | Auth, RLS, CI scans | Tests show user A cannot read user B’s job |
| Thu 9 AM–1 PM | Cloudflare, scraping test, findings, retests | Two fixes have before and after evidence |
| Thu 2–8 PM | Diagrams, postmortem, runbooks, README | A fresh clone runs from the README |
| Thu 8–10 PM | Final checks and submission | Form sent, links open in a private window |

If you fall behind, cut in this order, and list each cut under known limitations:

1. Extra dashboard panels and UI styling
2. Image signing, SBOM and other extras the brief does not ask for
3. The browser-driven scraping variant, keeping the HTTP one
4. Cloudflare bot challenges beyond one WAF rule and one rate limit

Keep safe credit handling, the incident alert, the authorization tests and the evidence.

## Stack and design

Use FastAPI, RQ, Redis, Postgres and Docker Compose, with a one-page HTML frontend that calls the relative path `/api`.

![Diagram: Only Cloudflare reaches the app; data services stay private (system architecture)](images/chart-517578c45584f015.png)

*The text below describes the image above and may be incomplete or inexact.*

+ Private Docker network, no published ports · Workers also write job results and credits to Postgres
  + FastAPI · auth, validation, roles
  + Redis queue · API adds jobs
  + RQ workers · workers take jobs
  + Postgres · jobs, credits, RLS
  + Prometheus, Grafana · scrapes all services
  + Alerts · Alertmanager, chat
+ Browser · authenticated user
+ Cloudflare · WAF, rate limit, tunnel
+ Nginx web · static UI, /api proxy
+ Browser → Cloudflare
+ Cloudflare → Nginx web
+ Nginx web → FastAPI
+ FastAPI → Redis queue
+ Redis queue → RQ workers
+ FastAPI → Postgres
+ Prometheus, Grafana → Alerts

Run it on your laptop or a spare free-tier VM, not on your mail server. Never load test anything that shares a machine with real services.

Repository layout:

- `app/`: API, worker, reconciler, migrations
- `web/`: HTML, JavaScript, Nginx config
- `infra/`: `docker-compose.yml`, `deploy.sh`, `rollback.sh`, `.env.example`
- `monitoring/`: Prometheus rules, Grafana dashboard JSON, exporter, synthetic check
- `tests/`: unit, authorization, k6 and scraping scripts
- `docs/`: diagrams, findings, postmortem, runbooks, evidence, AI disclosure
- `.github/workflows/`: CI and security scans

## Part A: production DevOps

### Task 1: queue and safe credits

Tables: `users`, `wallets(balance, reserved)`, `jobs(id, user_id, status, attempt, idempotency_key, heartbeat_at, request_id)` and `credit_ledger(job_id, type)`, unique on job and type.

1. `POST /api/generate` takes an `Idempotency-Key`, unique per user. A repeated key returns the existing job.
2. In one transaction, reserve credits only if `balance - reserved >= cost`, insert the job as `queued` and add a `reserve` ledger row.
3. Enqueue after the commit, then return `202` with the job ID.
4. The worker moves the job from `queued` to `running` with a conditional update, then sleeps 30–90 seconds while sending a heartbeat.
5. On success, one transaction marks it `succeeded` only if the attempt number still matches, then deducts and records `capture`.
6. On error, requeue up to 3 attempts. After that, mark it `failed`, free the reservation and record `release`.
7. A reconciler runs every minute. It re-enqueues queued jobs missing from Redis and recovers running jobs with no heartbeat for 3 minutes.

`GET /api/jobs/{id}` returns status, only to the owner or an admin. Add a `FAIL_RATE` setting to force failures in the demo.

- [ ] Test: same key twice gives one job and one charge
- [ ] Test: a killed worker’s job is recovered
- [ ] Test: a failed job costs nothing
- [ ] Test: parallel requests cannot overspend

### Task 2: infrastructure and deployment

- Compose services: `web`, `api`, `worker`, `reconciler`, `redis`, `postgres`, `cloudflared` and monitoring, each with a health check.
- Separate public and private networks. Publish no database or Redis ports.
- Secrets come from an ignored `.env`. Commit only `.env.example` with placeholders.
- Tag images with the Git commit. `deploy.sh` builds, migrates, starts and runs a smoke test. It restores the previous tag if that test fails.
- Keep migrations backward compatible, so rollback does not need a database restore.

### Task 3: monitoring and alerts

The API exposes request rate, errors and latency. A small exporter reads queue length, oldest job age, failures and live workers from Redis and Postgres. Logs are JSON with `request_id` and `job_id`, passed from API to worker.

| Alert | Fires when |
| --- | --- |
| Generate broken | Browser synthetic check fails for 2 minutes, or reports nothing |
| No workers | Zero live workers for 1 minute |
| Queue stuck | Oldest queued job is over 3 minutes old |
| Errors high | Over 5% of API requests return 5xx for 2 minutes |
| Job failures | Over 10% of jobs fail in 5 minutes |

The synthetic check is a Playwright script that clicks Generate every 60 seconds with a test account. To prove the incident alert, deploy a build pointing at `localhost:8000` and record the time until it fires.

### Task 4: load test

- Run k6 with 50 virtual users on separate test accounts, directly against your own stack, not through Cloudflare.
- Before: 2 workers. After: `--scale worker=25`.
- Expected first bottleneck: the queue. At a 60-second average, 50 jobs take about 25 minutes on 2 workers and 2 minutes on 25.
- Record requests per second, p95 latency, failures, peak queue length, time to drain, machine specs and versions.
- Report measured numbers only. The estimates above are not results.

## Part B: security and IP protection

### Task 5: incident postmortem

Write 2–4 blameless pages and mark the incident as fictional.

- **Root cause:** the production frontend was built with a localhost API address. Manual deployment had no check that caught it.
- **Detection gap:** sign-ups worked, so the site looked healthy. The first complaint came 2 h 20 min after the break.
- **Duration:** 10:20 to 14:10, or 3 h 50 min.
- **Credit assumption:** deduction happened through a separate call that still reached production. State this, because the brief does not explain it.
- **Refunds:** list deductions from 10:05 to 14:10 with no successful job, compare with the 312 failures, refund once per deduction, then tell users.
- **Actions, each with owner and priority:** relative API path, CI check for `localhost` in the bundle, automated deploy with smoke test, synthetic alert, reserve-then-capture credits, one-command rollback.

### Task 6: application security

Tag a baseline commit before hardening, so your before and after evidence is real. If you seed a weakness on purpose, say so.

| Area | Control | Evidence |
| --- | --- | --- |
| Attack surface | List routes, roles, stores, ports and third parties | Map and port scan of your own host |
| Frontend | No secrets or business rules in the bundle | Bundle search and network capture |
| Authorization | Short-lived tokens, owner checks, admin role | User A requests user B’s job and is refused |
| Database | Non-owner app role, forced row level security | Cross-user query returns no rows |
| Files | Private storage, short-lived signed URLs | Unsigned request is refused |
| Edge | Cloudflare Tunnel, free managed rules, one WAF rule | Blocked request in security events |
| Scraping | Per-user limit in Redis, page size cap | Scripted extraction gets `429` and alerts |

The free Cloudflare plan has [one rate limiting rule](https://developers.cloudflare.com/waf/) and only the free managed ruleset. Use that rule on `/api/`, and enforce per-user limits in the app. Edge rules slow bulk abuse, but cannot stop a logged-in user collecting slowly. Cloudflare needs a domain or subdomain you control.

If you skip file storage, say so and leave that row out. Log each finding with severity, asset, evidence, impact, fix, owner and retest.

### Task 7: security automation

| Check | Tool | Blocks release | Warns only |
| --- | --- | --- | --- |
| Tests | pytest | Any failure | None |
| Secrets | Gitleaks | Any finding | None |
| Dependencies | pip-audit | Known vulnerability with a fix | No fix yet, with a recorded reason |
| Images | Trivy | Fixable critical | High and below |
| Bundle | Text search | `localhost` or a key pattern | None |

- Security alerts: repeated `401` or `403` responses, and abnormal request volume per user.
- Runbook: triage, contain, preserve evidence, remediate, recover, communicate.

## Submission checklist

- [ ] Public GitHub repository with code, infrastructure, CI and test scripts
- [ ] System architecture diagram and trust-boundary diagram
- [ ] Dashboard screenshot and one alert firing
- [ ] Attack-surface map or risk heatmap
- [ ] Findings register with two fixed and retested findings
- [ ] Load test report with before and after numbers
- [ ] Security test method and results
- [ ] Postmortem, 2–4 pages
- [ ] Setup, deploy, rollback and incident runbooks, plus known limitations
- [ ] AI disclosure: tool, task and what you verified yourself
- [ ] No secrets or real data in the files or Git history
- [ ] Links set to anyone with the link, tested in a private window
- [ ] Submitted through the form in the email, from the address you applied with

The heaviest marks are DevOps and infrastructure (20%), application and API security (20%), database security (15%) and bot protection (15%). Spend your spare time there.
