# EDXSO AI Studio — DevOps & Security Intern Assignment 1

A production-style, single-page AI "studio" demo built for the EDXSO DevOps /
Security Intern Assignment 1. A browser calls the relative `/api` path; a
FastAPI backend reserves credits safely in Postgres, queues generation jobs in
Redis/RQ, and returns them through workers with retries, heartbeats and a
reconciler. The stack runs with Docker Compose, is monitored by Prometheus,
Grafana and Alertmanager (with a chat webhook), and is hardened with row-level
security, per-user rate limiting, CI security gates and a Cloudflare Tunnel
path.

All data is synthetic (`@example.com` accounts, random test data). No real
secrets or personal data are committed; `.env` is ignored.

> **AI use is disclosed** in [docs/AI_DISCLOSURE.md](docs/AI_DISCLOSURE.md).

## Documentation map

| Document | Contents |
| --- | --- |
| [docs/diagrams/architecture.md](docs/diagrams/architecture.md) | System architecture, service inventory, job data flow |
| [docs/diagrams/trust-boundaries.md](docs/diagrams/trust-boundaries.md) | Trust-boundary diagram, boundary controls, trust assumptions |
| [docs/load-test.md](docs/load-test.md) | k6 load test: 50 VUs with 2 workers vs 25 workers, measured numbers |
| [docs/security.md](docs/security.md) | Attack-surface map, controls, test method/results, findings register, residual risk |
| [docs/postmortem.md](docs/postmortem.md) | Fictional incident postmortem (Friday IST timeline, localhost frontend, 3 h 50 min, 312 failed generations, proposed refund plan) |
| [docs/diagrams/security-assessment.md](docs/diagrams/security-assessment.md) | Visual security assessment: attack-surface map, risk heatmap and before/after evidence |
| [docs/runbooks/setup.md](docs/runbooks/setup.md) | Fresh-clone setup, configuration reference, troubleshooting |
| [docs/runbooks/deploy-rollback.md](docs/runbooks/deploy-rollback.md) | Tagged deploys, smoke tests, automatic and manual rollback |
| [docs/runbooks/incident-response.md](docs/runbooks/incident-response.md) | Every alert's triage, containment, evidence, remediation, recovery, communication |
| [docs/runbooks/cloudflare.md](docs/runbooks/cloudflare.md) | Tunnel, one WAF rule, one free rate-limiting rule, evidence capture |
| [docs/evidence/](docs/evidence/) | Raw evidence: alert demo timeline/screenshots, load test reports, scans, security before/after, scraping probes |
| [docs/AI_DISCLOSURE.md](docs/AI_DISCLOSURE.md) | Which AI tool was used, for what, and what was verified by hand |

## Architecture at a glance

```mermaid
flowchart LR
    B[Browser] -->|HTTPS| CF[Cloudflare<br/>managed protections + edge rate-limit rule]
    CF -->|Tunnel| CFD[cloudflared]
    CFD --> W[web: nginx<br/>static UI + /api proxy]
    W --> A[api: FastAPI<br/>edxso_api role, RLS]
    A --> R[(Redis<br/>queue + rate limits)]
    A --> P[(Postgres<br/>FORCE RLS)]
    R --> WK[worker x N<br/>edxso_worker role]
    WK --> P
    RC[reconciler] --> P
    RC --> R
    EX[exporter] --> P
    EX --> R
    PR[Prometheus] --> A
    PR --> EX
    PR --> AM[Alertmanager] --> SINK[alert-sink chat]
    SYN[synthetic Playwright] --> W
    SYN --> PR
    PR --> G[Grafana]
```

Full diagrams: [architecture](docs/diagrams/architecture.md) ·
[trust boundaries](docs/diagrams/trust-boundaries.md) ·
[security assessment visual](docs/diagrams/security-assessment.md).

## Quick start (fresh clone)

Prerequisites: Docker Desktop (Linux containers, Compose v2), Git, Python 3.12
for host helper scripts, optional `k6` and `curl`.

```bash
git clone https://github.com/bvsaisujith/edxso-assignment-1.git edxso && cd edxso
cp .env.example .env
```

Edit `.env`:
- Set `POSTGRES_PASSWORD`, `JWT_SECRET` (>= 32 chars), `ADMIN_PASSWORD`,
  `GRAFANA_ADMIN_PASSWORD`, `SYNTHETIC_PASSWORD` to real random values.
- Set `API_DB_PASSWORD`, `WORKER_DB_PASSWORD`, `EXPORTER_DB_PASSWORD` to three
  long random values (the roles are created by `python -m app.migrate`).
- Keep `WEB_PORT=18080` (8080 is blocked on some hosts) and the loopback-only
  monitoring ports as shipped.
- Optionally set `CLOUDFLARE_TUNNEL_TOKEN` (see
  [docs/runbooks/cloudflare.md](docs/runbooks/cloudflare.md)).

Then deploy (builds commit-tagged images, runs migrations as the owner role,
starts the stack, waits for `/readyz`, runs the end-to-end smoke test, and
automatically rolls back to the previous tag if smoke fails):

```bash
bash infra/deploy.sh
```

Open <http://127.0.0.1:18080> for the UI. Local monitoring:

| URL | Service | Credentials |
| --- | --- | --- |
| <http://127.0.0.1:18080> | Web UI + `/api` | register any `@example.com` account |
| <http://127.0.0.1:3000> | Grafana `edxso-overview` dashboard | `GRAFANA_ADMIN_USER` / `GRAFANA_ADMIN_PASSWORD` |
| <http://127.0.0.1:9090> | Prometheus (targets, alerts, rules) | none (loopback only) |
| <http://127.0.0.1:9093> | Alertmanager | none (loopback only) |
| <http://127.0.0.1:9000> | Alert chat webhook UI | none (loopback only) |
| <http://127.0.0.1:9100/metrics> | Exporter | none (loopback only) |

Cloudflare Tunnel (optional, needs your token):

```bash
ENABLE_TUNNEL=true bash infra/deploy.sh
```

### Run tests

```bash
# 29 integration/unit tests against a throwaway edxso_test DB and Redis DB 1
docker compose -f infra/docker-compose.yml --env-file .env --profile test run --rm tests
```

The tests cover the four Task 1 acceptance criteria (idempotent generate, killed
worker recovery, failed jobs cost nothing, parallel requests cannot overspend),
reconciler behaviour, auth/JWT, security headers, per-user rate limits and
role/RLS isolation (user A cannot read user B's job).

### Load test

```bash
# before: 2 workers, after: 25 workers; results in docs/evidence/loadtest/
K6=/path/to/k6 bash scripts/run_loadtest.sh both
python scripts/loadtest_metrics.py before after
```

### Security probes and scans

```bash
# HTTP scraping probe (429s, page-size cap, ownership)
python tests/scraping/scrape_http.py --base-url http://127.0.0.1:18080 \
  --out docs/evidence/scraping/after.json

# Database access-control evidence from inside the API container
docker cp scripts/security_evidence.py edxso-api-1:/tmp/security_evidence.py
docker exec edxso-api-1 python /tmp/security_evidence.py \
  > docs/evidence/security/after-db-access.json

# CI gates locally
python scripts/bundle_guard.py web/index.html web/app.js web/style.css
gitleaks git . --config .gitleaks.toml --redact --no-banner
pip-audit -r requirements-dev.txt -f json -o pip-audit.json
python scripts/pip_audit_gate.py pip-audit.json
trivy image --format json --output trivy-app.json edxso-app:<tag>
python scripts/trivy_gate.py trivy-app.json
```

### Rollback

```bash
bash infra/rollback.sh                 # previous deployed tag
bash infra/rollback.sh <tag>           # explicit tag
```

Migrations are backward compatible; see
[docs/runbooks/deploy-rollback.md](docs/runbooks/deploy-rollback.md) for the
demonstrated rollback and the pre-hardening image note.

## Repository layout

```
app/                 FastAPI API, RQ worker, reconciler, credits, rate limiting,
                     metrics, DB pools, SQL migrations (001_init, 002_rls)
web/                 One-page HTML/CSS/JS calling relative /api, nginx proxy
infra/               docker-compose.yml, deploy.sh, rollback.sh, common.sh,
                     broken-localhost-demo.yml
monitoring/          Prometheus config + 8 alert rules, Alertmanager, Grafana
                     provisioning/dashboard, exporter, alert-sink chat, synthetic
tests/               pytest suite, smoke.py, k6 load test, scraping probes
scripts/             Load test runner, metrics collector, security evidence,
                     observability screenshots, CI gate scripts, demo script
security/            pip-audit allow-list (fixable findings cannot be listed)
docs/                Diagrams, runbooks, postmortem, security/load reports,
                     evidence, AI disclosure
.github/workflows/   CI: pytest, gitleaks, pip-audit, Trivy, bundle guard
```

## API summary

| Method | Path | Auth | Notes |
| --- | --- | --- | --- |
| `POST` | `/api/auth/register` | none | Email + password (8–128 chars), Argon2 hash, 100 initial credits |
| `POST` | `/api/auth/login` | none | Returns 15-minute HS256 JWT (`iss=edxso`) |
| `GET` | `/api/me` | Bearer | User, wallet (`balance`, `reserved`, `available`), `job_cost`; limit 120/min |
| `POST` | `/api/generate` | Bearer + `Idempotency-Key` | Reserve 10 credits + enqueue atomically; limit 20/min; `Idempotent-Replayed` header |
| `GET` | `/api/jobs` | Bearer | Own jobs (admins: any); `limit` 1–50 (default 20); limit 150/min |
| `GET` | `/api/jobs/{id}` | Bearer | Owner or admin; foreign/missing both return 404; limit 150/min |
| `GET` | `/healthz`, `/readyz`, `/metrics` | none | API health, readiness (DB + Redis); `/metrics` is private and nginx returns 404 for it |

Rate-limited requests return `429` with `Retry-After` and increment
`rate_limit_hits_total{reason="generate|jobs_read|me"}`.

## Credit model

- `wallets.balance` = credits owned, `wallets.reserved` = held for queued/running
  jobs, `available = balance - reserved`.
- `POST /api/generate` in one transaction: lock wallet, check
  `available >= cost`, `reserved += cost`, insert `queued` job and a `reserve`
  ledger row. Unique `(user_id, idempotency_key)` makes replays return the
  existing job.
- Worker: conditional `queued -> running` with `attempt += 1`, heartbeats every
  10 s during 30–90 s simulated work. Success marks `succeeded` only if the
  attempt still matches, then `balance -= cost`, `reserved -= cost` and inserts
  `capture`. Failure requeues up to `MAX_ATTEMPTS=3`; the last failure marks
  `failed`, releases the reservation and inserts `release`. Unique
  `(job_id, type)` on `credit_ledger` makes double capture/release impossible.
- Reconciler every 60 s re-enqueues queued jobs missing from Redis and recovers
  running jobs with no heartbeat for 180 s (requeue, or fail + release if
  attempts are spent).

## Monitoring and alerts

Prometheus rules (`monitoring/prometheus/alerts.yml`):

| Alert | Severity | Fires when |
| --- | --- | --- |
| `GenerateBroken` | critical | Playwright Generate check failing for 2 min, silent > 150 s, or never ran |
| `NoWorkers` | critical | Zero live RQ workers for 1 min |
| `QueueStuck` | warning | Oldest queued job older than 180 s |
| `ErrorsHigh` | critical | > 5% API 5xx for 2 min |
| `JobFailures` | warning | > 10% of finished jobs failed in 5 min (>= 2 finished) |
| `RepeatedAuthFailures` | warning | > 20 auth failures in 5 min (and rate > 0.05/s) |
| `AbnormalRequestVolume` | warning | > 25 req/s total or > 10 req/s on `/api/jobs` for 2 min |
| `ScrapingRateLimited` | warning | > 10 requests rejected with 429 in 5 min |

The GenerateBroken demo (`scripts/demo_broken_bundle.sh`) deployed a web image
built with `http://localhost:8000/api`; the alert fired in **174 s** and resolved
**72 s** after restoring the good image. Evidence (Prometheus rule state, chat
webhook payloads, dashboard/Alertmanager/chat screenshots, timeline):
[docs/evidence/alert-demo/](docs/evidence/alert-demo/).

## Security controls (summary)

| Area | Control | Evidence |
| --- | --- | --- |
| Attack surface | Route/role/store/port map; loopback-only published ports; no DB/Redis ports | [docs/security.md](docs/security.md), port scan evidence |
| Frontend | Relative `/api` only, strict CSP, no inline script, bundle guard in CI/smoke | `scripts/bundle_guard.py`, `tests/smoke.py`, `docs/evidence/scans/bundle-guard.txt` |
| Auth | Argon2 hashes, HS256 JWT 15 min, issuer check, role read from DB each request, 404 for foreign jobs | `tests/test_auth.py`, `tests/test_credits_and_jobs.py` |
| Database | `edxso_api` non-owner `NOBYPASSRLS`, FORCE RLS on all tables, `edxso_worker` cannot read `users`, `edxso_exporter` SELECT-only on `jobs` | `app/migrations/002_rls.sql`, `docs/evidence/security/` |
| Edge | Cloudflare Tunnel (live at `https://edxso-1.thedeploymentlab.app`) + free managed protections (Browser Integrity Check blocked 5 scanner requests, 403 error 1010) + one free edge rate-limiting rule on `/api/` verified (429 with `Retry-After: 10`, error code 1015; 250 blocks in Security Analytics, 255 mitigated total) + custom WAF rule `edxso-block-api-scanners` verified (403 on sqlmap/Nikto UAs and normal-UA `../` traversal query) | [docs/runbooks/cloudflare.md](docs/runbooks/cloudflare.md), `docs/evidence/cloudflare/`, [docs/security.md](docs/security.md) |
| Scraping | Per-user Redis limits (429 + `Retry-After`), page size capped at 50, alerts | `tests/scraping/`, `docs/evidence/scraping/` |
| Files | Not applicable: the app has no file upload/storage feature | Recorded under known limitations |
| CI gates | pytest, gitleaks, pip-audit, Trivy, bundle guard | `.github/workflows/ci.yml`, `docs/evidence/scans/` |

Full details, attack-surface map, findings register and known limitations:
[docs/security.md](docs/security.md).

## Known limitations

- **Cloudflare edge rules are observed through manual dashboard screenshots.**
  The tunnel (`edxso-1` → `https://edxso-1.thedeploymentlab.app`), free managed
  protections, custom WAF rule (`edxso-block-api-scanners`) and free edge
  rate-limiting rule (`edxso-api-rate-limit`, 80 requests/10 s per IP on
  `/api/`) are live and verified by HTTP responses and Cloudflare Security
  Analytics: 240-request burst → 124 × 401 + 116 × 429 (`Retry-After: 10`,
  error 1015); Security Analytics showed 1.29k requests with 255 mitigated
  (250 by Rate limiting rules + 5 by Browser integrity check), action
  `Block 255`, top path `/api/jobs` before the custom rule was added. After
  adding the custom rule (2026-12-30T12:49:41Z retest,
  `custom-waf-rule-response.txt`): normal UA `/api/jobs` and `?q=hello` → 401,
  sqlmap UA → 403, normal UA `/api/jobs?file=../../etc/passwd` → 403, Nikto
  UA → 403, `/healthz` → 200. The rate-limit screenshot (`rate-limit-block.png`),
  post-rule WAF screenshot (`waf-block.png`: Rule ID
  `b9f66a1d379a46f0bf2309f67f3482ad`, Service Custom rules, Action Block,
  18:17:39/18:19:43 IST) and Security Analytics screenshots
  (`security-analytics-*.png`) are saved with client IPs redacted/hidden.
  Dashboard exports are manual because the Wrangler OAuth token lacks WAF API
  scope (`403`). Caveats: literal `../` and `union select` checks do not match
  URL-encoded slashes/spaces (`?q=..%2Fetc%2Fpasswd` → 401); scanner UAs and
  literal traversal are blocked at the edge and app validation/parameterised
  SQL covers encoded payloads. The app-level per-user Redis limiter is
  implemented and tested separately.
- **No file storage feature.** The brief's "Files" control row is skipped.
- **Secrets live in a local `.env`**, not a secret manager. `.env` is ignored;
  `.env.example` has placeholders only.
- **Single-host Compose deployment** (laptop), not a multi-node cluster; the
  Postgres volume and Redis AOF are local Docker volumes.
- **No per-IP login throttling in the API** (there is no user identity before
  login). Brute force is alerted via `RepeatedAuthFailures` and should be
  blocked at Cloudflare; the app-level limiter covers authenticated routes.
- **Rate limiter fails open** if Redis is unavailable (it logs a warning); the
  edge rule remains as a second layer.
- **Synthetic check jobs** run every 60 s and share the RQ queue; the "before"
  load test peak queue therefore includes synthetic jobs (noted in the load
  test report).
- **Bot Fight Mode / interactive challenges** beyond the one WAF rule and one
  rate-limit rule are not enabled (free-plan scope).
- **Postgres/Redis TLS** is not configured inside the private Docker network.
- **Rollback across the hardening release:** migration 002 is backward
  compatible (owner role keeps access via owner policies), but rolling back to a
  pre-hardening image re-exposes the old authorization weaknesses until the
  hardened image is redeployed.

## CI (`.github/workflows/ci.yml`)

| Check | Tool | Blocks release | Warns only |
| --- | --- | --- | --- |
| Tests | pytest (Postgres 16 + Redis 7 services) | Any failure | — |
| Secrets | gitleaks (full git history) | Any finding | — |
| Dependencies | pip-audit + `scripts/pip_audit_gate.py` | Any vulnerability with a fixed version; unrecorded no-fix findings | No-fix findings with a recorded reason in `security/pip-audit-ignore.json` |
| Images | Trivy + `scripts/trivy_gate.py` (app + web images) | Fixable CRITICAL | HIGH and below, unfixable findings |
| Bundle | `scripts/bundle_guard.py` (sources + files copied into nginx image) | `localhost`/loopback/`:8000` or secret patterns | — |
