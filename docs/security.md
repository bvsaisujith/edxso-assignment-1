# Security review: method, controls, findings and retests

Scope: the EDXSO AI Studio demo running on this host (`D:\projects\edxso`),
its Docker Compose stack, the public hostname
`https://edxso-1.thedeploymentlab.app`, and its CI gates. Testing was limited to
this host and the user-owned Cloudflare zone with synthetic accounts
(`@example.com`); no third-party systems were tested. The only seeded/known
weakness is that the pre-hardening baseline was deliberately kept as commit
`8bff839f198e` and its old `:dev` image remained locally while hardening was
built, so the before/after probes are real; no vulnerability was planted in the
hardened code.

Evidence files are under [`docs/evidence/`](evidence/). All after-captures were
taken against the final deployed tag **`4274ff2b7cb4`** (app code identical to
`d43c1d5862fd`, plus the nginx base-image upgrade) unless noted.

## 1. Attack surface map

### HTTP routes and authentication

| Route | Method | Auth | Role / limit | Purpose and notes |
| --- | --- | --- | --- | --- |
| `/`, `/app.js`, `/style.css` | GET | none | static, nginx | One-page UI. No API base URL or secret in the bundle. |
| `/healthz` (nginx + API) | GET | none | static / API | Liveness only: `{"status":"ok"}`. |
| `/readyz` | GET | none | API | DB + Redis readiness booleans; not cached. |
| `/metrics` | GET | none | API, **internal only** | Prometheus scrape; nginx returns 404 on the public web port (see port scan). |
| `/api/auth/register` | POST | none | validation, Argon2 | Creates user + wallet via `register_user` SECURITY DEFINER function. No per-user limit exists before authentication (limitation). |
| `/api/auth/login` | POST | none | Argon2 + dummy hash | Issues HS256 JWT (15 min, issuer `edxso`). Failed attempts increment `auth_failures_total` and feed `RepeatedAuthFailures`. |
| `/api/me` | GET | Bearer JWT | user / admin; 120 req/min per user | Returns own profile, wallet, `job_cost`. Role is read from Postgres on every request. |
| `/api/generate` | POST | Bearer JWT + `Idempotency-Key` | user; 20 req/min per user | Reserves credits, inserts job + ledger row in one DB transaction, then enqueues RQ job. |
| `/api/jobs` | GET | Bearer JWT | user; 150 req/min per user | Own jobs only (admin sees all). `limit` is capped at 50 (`le=50`; `limit=1000` → 422). |
| `/api/jobs/{job_id}` | GET | Bearer JWT | user; 150 req/min per user | Own job or admin; foreign/missing ID both return `404 {"detail":"Job not found"}`. |

Non-HTTP surfaces: RQ/Redis queue and rate-limit keys (private network only),
PostgreSQL (private network only), Prometheus/Grafana/Alertmanager/alert-sink
webhooks (loopback only), Docker socket not mounted into application containers,
and the outbound `cloudflared` connector (no inbound host port).

### Roles and data stores

| Identity | Where | Privilege |
| --- | --- | --- |
| Anonymous | Internet | Only register/login/health/public static files. |
| `user` | JWT `sub`, loaded from DB per request | Own wallet, jobs and ledger rows via RLS; foreign job → 404. |
| `admin` | `users.role = 'admin'` in DB | Additional read access to any job through RLS policy and app check. |
| `edxso_api` | API container DB pool | `NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS`; `SELECT` on users; `SELECT/INSERT/UPDATE` on wallets/jobs; `SELECT/INSERT` on credit_ledger; EXECUTE on 3 helper functions; **no** direct users/wallets INSERT; no `schema_migrations` access. |
| `edxso_worker` | worker + reconciler DB pool | `NOBYPASSRLS`; jobs/wallets/credit_ledger DML only; **no privileges on `users`**. |
| `edxso_exporter` | exporter DB pool | `NOBYPASSRLS`; `SELECT` on `jobs` only. |
| `edxso` (owner/bootstrap) | migrations, admin bootstrap, synthetic top-up | Superuser/table owner; kept only for migrations/admin and backward-compatible rollback; never used by API/worker/reconciler/exporter. |

Stores: Postgres 16 (users, wallets, jobs, credit_ledger, schema_migrations;
**FORCE RLS** on the four application tables), Redis 7 (RQ queue, per-user
rate-limit counters, reconciler heartbeat), browser `sessionStorage`
(`edxso_token` JWT), JSON logs, Prometheus metrics, Alertmanager + alert-sink
(chat webhook/SQLite volume), Grafana dashboard.

Third parties: Cloudflare (DNS, TLS, proxy, Tunnel, WAF/free managed rules,
free rate-limit rule), Docker Hub (base images), PyPI/OS package repositories
(scan inputs), GitHub Actions CI, Playwright Chromium inside the synthetic
container. No analytics, CDN script, or external API is called by the frontend.

### Port scan and network exposure

Source: [`docs/evidence/security/port-scan.txt`](evidence/security/port-scan.txt)
(captured 2026-12-30T11:31:26Z against the final stack).

| Service | Networks | Host publication | Externally reachable? |
| --- | --- | --- | --- |
| `web` (nginx) | edge, private | `127.0.0.1:18080 -> 80` | Only through Cloudflare Tunnel |
| `cloudflared` | edge | none | Outbound connector only |
| `api` | private | none | No |
| `worker` ×2 | private | none | No |
| `reconciler` | private | none | No |
| `postgres` | private (`internal: true`) | none | No; `127.0.0.1:5432` refused |
| `redis` | private (`internal: true`) | none | No; `127.0.0.1:6379` refused |
| `exporter` | edge, private | `127.0.0.1:9100` | Loopback only |
| `prometheus` | edge, private | `127.0.0.1:9090` | Loopback only |
| `pushgateway` | edge, private | `127.0.0.1:9091` | Loopback only |
| `alertmanager` | edge, private | `127.0.0.1:9093` | Loopback only |
| `alert-sink` | edge, private | `127.0.0.1:9000` | Loopback only |
| `grafana` | edge, private | `127.0.0.1:3000` | Loopback only |
| `synthetic` | edge, private | none | No |

Host listener checks confirmed only loopback listeners on 3000, 9000, 9090,
9091, 9093, 9100 and 18080; 5432, 6379 and 8000 are not listening on the host
and `GET http://127.0.0.1:18080/metrics` returns 404 from nginx.

### Visual security assessment (attack-surface map, risk heatmap and retest evidence)

![Security assessment: attack surface, risk heatmap and before/after evidence](diagrams/security-assessment.png)

The visual links each asset group to its threats, controls, evidence and residual
risk, and shows the findings risk heatmap plus before/after retests for F-01, F-02,
F-05 and F-06. See
[`docs/diagrams/security-assessment.md`](diagrams/security-assessment.md) for the
reading guide; the editable source is
[`docs/diagrams/security-assessment.html`](diagrams/security-assessment.html).

## 2. Controls and test results by area

### 2.1 Frontend bundle and network capture

- **Static bundle search** (`scripts/bundle_guard.py`): scans `web/index.html`,
  `web/app.js`, `web/style.css` and the nginx image copy for `localhost`,
  `127.0.0.1`, `0.0.0.0`, `:8000`, secret assignments, AWS/GitHub keys, private
  key blocks and JWT-shaped tokens. Result: **PASS, 3 files, 0 violations**
  ([`scans/bundle-guard.txt`](evidence/scans/bundle-guard.txt)).
- **Network capture** (`scripts/frontend_capture.py` in the Playwright
  synthetic container against the deployed web service,
  [`frontend/network-capture.json`](evidence/frontend/network-capture.json),
  screenshot [`frontend/frontend.png`](evidence/frontend/frontend.png)):
  - 13 requests total, **0 cross-origin**, **0 loopback**, 0 console errors;
  - requests are only `/`, `/style.css`, `/app.js`, `/api/auth/register`,
    `/api/me`, `/api/jobs?limit=20`, `/api/generate`;
  - 9 requests carry an `Authorization` header, all to same-origin `/api/*`;
    register/login do not carry a token;
  - browser storage keys: `localStorage` empty, `sessionStorage = ["edxso_token"]`
    (probe password redacted in the saved JSON);
  - `app.js` uses relative `const API = "/api"` and reads credit cost from
    `GET /api/me` rather than hard-coding business rules.
- Security headers observed on responses (`before-headers.txt`,
  `after-headers.txt`): `Content-Security-Policy` with `script-src 'self'`,
  `frame-ancestors 'none'`; `X-Content-Type-Options: nosniff`;
  `X-Frame-Options: DENY`; `Referrer-Policy: no-referrer`;
  `Permissions-Policy: camera=(), microphone=(), geolocation=()`. The API
  middleware also sets `nosniff`, `no-referrer`, `DENY` and `Cache-Control:
  no-store` on `/api/*` itself (`tests/test_security.py`).

### 2.2 Authorization and authentication

Method: register two throwaway users A and B through the live API, have A create
a job, then as B request A's job ID and list B's jobs
([`scripts/security_evidence.py`](../scripts/security_evidence.py),
[`scraping/before.json`](evidence/scraping/before.json),
[`scraping/after.json`](evidence/scraping/after.json)). Result in both baseline
and hardened states:

- unauthenticated `GET /api/jobs` → `401`;
- user B `GET /api/jobs/{A_job}` → `404 {"detail":"Job not found"}`;
- user B's job list does not contain A's job ID (`false`);
- admin can read another user's job and a demoted/deleted user's token is
  rejected (covered by `tests/test_auth.py` and
  `tests/test_credits_and_jobs.py::test_owner_or_admin_can_read_job_others_get_404`).

JWT: HS256, 15-minute expiry, issuer `edxso`, secret ≥32 chars loaded from
ignored `.env`; password hashing Argon2; role is read from `users` on every
request, not trusted from the token. Access token is stored in
`sessionStorage`, not `localStorage`.

### 2.3 Database least privilege and row level security

Migration [`app/migrations/002_rls.sql`](../app/migrations/002_rls.sql) creates
the three application roles, grants only required tables/functions, enables and
**forces** RLS on `users`, `wallets`, `jobs` and `credit_ledger`, and defines:

- API policies scoped to `app_user_id()` (transaction-local `app.user_id` GUC)
  with `app_is_admin()` for admin reads;
- worker policies on jobs/wallets/ledger only (no `users` privilege or policy);
- exporter SELECT policy on `jobs` only;
- SECURITY DEFINER `register_user(...)`, `auth_get_user_by_email(...)`,
  `app_is_admin()` and `app_user_id()` with `search_path = public, pg_temp` and
  PUBLIC execute revoked.

**Before** ([`security/before-db-access.json`](evidence/security/before-db-access.json),
captured from the baseline image): `current_user = edxso`, `rolsuper=true`,
`rolbypassrls=true`, `api_role_least_privilege=false`, `rls_enforced=false`;
the raw API pool saw A's job and B's context saw **288 jobs, 167 users and 167
wallets**. **After**
([`security/after-db-access.json`](evidence/security/after-db-access.json)):
`current_user = edxso_api`, `rolsuper=false`, `rolbypassrls=false`,
`rolcreatedb=false`, `rolcreaterole=false`, `api_role_least_privilege=true`,
`rls_enforced=true`; raw pool sees **0 jobs**; B's context sees **0 jobs, 0
ledger rows for A, 1 user and 1 wallet** (B's own); A's context sees A's job
(1).

Automated checks in [`tests/test_security.py`](../tests/test_security.py):
cross-user rows hidden even when the query has no `WHERE user_id` filter; admin
policy; API role has no DDL/superuser privileges; worker role cannot read
`users`; exporter role is read-only on `jobs`; security headers.

### 2.4 Scraping, per-user rate limits and alerting

Implementation: [`app/ratelimit.py`](../app/ratelimit.py) uses a per-user
anchored fixed window in Redis (`ratelimit:{bucket}:{user_id}`, `INCR` + TTL),
limits: generate 20/min, jobs reads 150/min, `/api/me` 120/min
(`RATE_LIMIT_*` in `.env.example`). Over-limit returns HTTP `429` with
`Retry-After` and increments `rate_limit_hits_total{reason="generate|jobs_read|me"}`.
If Redis is unavailable the limiter fails open and logs a warning (documented
limitation). Page size is capped at 50 (`limit=1000` → 422).

Scripted probe (`tests/scraping/scrape_http.py`, 180 read requests and 25
generate requests with one idempotency key):

| Metric | Before (`scraping/before.json`) | After (`scraping/after.json`) |
| --- | --- | --- |
| Generate flood | 25 × 202, **0 × 429** | 20 × 202, **5 × 429**, `Retry-After: 58` |
| Read flood | 180 × 200, **0 × 429** | 148 × 200, **32 × 429**, `Retry-After: 51` |
| Page cap (`limit=1000`) | 422 | 422 |
| Ownership / unauth | 404 / 401 | 404 / 401 |
| `defended` flag | `false` | `true` |

The after run also fired the real alert:
[`scraping/prometheus-alerts.json`](evidence/scraping/prometheus-alerts.json)
shows `ScrapingRateLimited` **firing** at `2026-12-30T11:25:54Z` with value
~15.61 (> 10), and
[`scraping/alertmanager-alerts.json`](evidence/scraping/alertmanager-alerts.json)
shows it active and routed to `receivers: chat`. Screenshots:
[`alertmanager.png`](evidence/scraping/alertmanager.png),
[`alert-chat.png`](evidence/scraping/alert-chat.png),
[`dashboard.png`](evidence/scraping/dashboard.png). Alert rule:
`sum(increase(rate_limit_hits_total[5m])) > 10` (warning, `category=security`)
in [`monitoring/prometheus/alerts.yml`](../monitoring/prometheus/alerts.yml).

Other security alerts configured: `RepeatedAuthFailures` and
`AbnormalRequestVolume` (401/403 and abnormal request volume), plus
`GenerateBroken`, `NoWorkers`, `QueueStuck`, `ErrorsHigh`, `JobFailures`.
The `GenerateBroken` demo alert fired in 174 s and resolved in 72 s with
evidence in [`alert-demo/`](evidence/alert-demo/). Alert triage steps are in
[`runbooks/incident-response.md`](runbooks/incident-response.md).

### 2.5 Edge: Cloudflare Tunnel, WAF and rate limiting

- **Tunnel/DNS**: Cloudflare Tunnel `edxso-1`
  (ID `bcf2b227-4deb-4dc9-911d-89377979f833`) runs as the Compose `cloudflared`
  service on the `edge` network; public hostname
  `https://edxso-1.thedeploymentlab.app` routes to `http://web:80`.
  `/healthz` through the public hostname returns `{"status":"ok"}` (HTTP 200);
  unauthenticated `/api/jobs` returns `401`; container logs show four registered
  QUIC tunnel connections.
- **Scanner block evidence and attribution (corrected)**: `curl -A 'sqlmap/1.8'
  https://edxso-1.thedeploymentlab.app/api/jobs` → **HTTP 403** with Cloudflare
  `error code: 1010` ([`cloudflare/waf-block-response.txt`](evidence/cloudflare/waf-block-response.txt)),
  while a normal `Mozilla/5.0` request reaches the app and gets `401`
  (`public-authz.txt`). Public headers are saved in
  [`cloudflare/public-headers.txt`](evidence/cloudflare/public-headers.txt).
  The Cloudflare **Security Analytics** screenshots
  ([`security-analytics-overview.png`](evidence/cloudflare/security-analytics-overview.png),
  [`security-analytics-products.png`](evidence/cloudflare/security-analytics-products.png),
  [`security-analytics-clients.png`](evidence/cloudflare/security-analytics-clients.png);
  window "Today 17:45 IST", captured 2026-12-30) show `Custom rule requests 0`,
  `Managed rule requests 0`, `Rate limiting requests 250` and `Browser
  integrity check 5`, all action `Block`. The five scanner blocks are therefore
  attributed to Cloudflare's **Browser Integrity Check** (a free managed
  security product), not to a custom WAF rule. An earlier draft credited a
  custom rule `edxso-block-api-scanners`; analytics shows no custom-rule
  matches, so that claim is corrected and the custom WAF rule was tracked as
  finding **F-06**. The candidate then added the rule `edxso-block-api-scanners`
  on 2026-12-30; a retest at 12:49:41Z
  ([`cloudflare/custom-waf-rule-response.txt`](evidence/cloudflare/custom-waf-rule-response.txt))
  shows normal UA `GET /api/jobs` and `GET /api/jobs?q=hello` → app `401`,
  **normal UA `GET /api/jobs?file=../../etc/passwd` → Cloudflare `403`**,
  sqlmap UA → Cloudflare `403`, Nikto UA → Cloudflare `403`, and normal UA
  `GET /healthz` → `200`. The benign-normal-UA traversal query is the
  discriminating signal for the custom rule (the earlier five BIC hits were
  scanner user agents), and F-06 is fixed. Caveats: literal `contains "../"`
  does not match URL-encoded slashes (`?q=..%2Fetc%2Fpasswd` → app `401`), and
  the literal `contains "union select"` check does not match URL-encoded
  spaces (`%20`/`+`), so query-string SQLi payloads still rely on app
  validation/parameterised SQL. Scanner UAs and literal `../` traversal are
  blocked at the edge. The post-rule **Security Events** screenshot is saved as
  [`cloudflare/waf-block.png`](evidence/cloudflare/waf-block.png): Rule ID
  `b9f66a1d379a46f0bf2309f67f3482ad`, Service **Custom rules**, Action
  **Block**, five sampled events at 18:17:39 and 18:19:43 IST
  (12:47:39/12:49:43 UTC, matching the retest requests above); the client IP
  column is hidden in the Cloudflare logs settings for the capture.
- **Rate-limiting rule verified active (F-05 fixed)**: the free rule
  `edxso-api-rate-limit` (80 requests / 10 s per IP on `/api/`, block 10 s) was
  added in the Cloudflare dashboard and retested on 2026-12-30. The previous
  240-request burst over ~8 s had returned `240 × 401` and no edge block
  ([`cloudflare/rate-limit-burst-before.txt`](evidence/cloudflare/rate-limit-burst-before.txt));
  after the rule was live, a repeat burst (240 requests / 40 workers,
  `2026-12-30T11:59:21Z–11:59:30Z`) returned **124 × 401 and 116 × 429**
  ([`cloudflare/rate-limit-burst.txt`](evidence/cloudflare/rate-limit-burst.txt)).
  A second probe (160 requests / 40 workers, `12:01:56Z–12:02:02Z`) returned
  **84 × 401 and 76 × 429**; the first 429
  ([`cloudflare/rate-limit-429-response.txt`](evidence/cloudflare/rate-limit-429-response.txt))
  came from `server: cloudflare` with `Retry-After: 10`, `Content-Type:
  text/html`, and Cloudflare's "Access denied … used Cloudflare to restrict
  access" block page (error code **1015**). Security Analytics corroborates the
  edge blocks: 1.29k requests, **255 mitigated (19.78%)** — **250 by Rate
  limiting rules** (matching the 58 + 76 + 116 edge 429s from the probes) and
  **5 by Browser integrity check** — 5 served by Cloudflare, 1.03k served by
  origin, action `Block 255`, top mitigated path **`/api/jobs`**
  ([`security-analytics-overview.png`](evidence/cloudflare/security-analytics-overview.png),
  [`security-analytics-products.png`](evidence/cloudflare/security-analytics-products.png),
  [`security-analytics-clients.png`](evidence/cloudflare/security-analytics-clients.png);
  top mitigated client IPs redacted in the committed copy). The edge rule is
  coarse per-IP protection (including `/api/auth/*`); the app-level per-user
  Redis limiter remains the primary scraping control and is tested separately.
- **Dashboard Security Events evidence**: the rate-limit blocks are captured in
  [`cloudflare/rate-limit-block.png`](evidence/cloudflare/rate-limit-block.png)
  (saved 2026-12-30): Cloudflare **Analytics → Events → Security Events**
  filtered to Rule ID `aabf58ed1f4e4fd1af70bf250f209c81` shows five `Block`
  events with Service **Rate limiting rules** at 17:32 IST (12:02 UTC),
  matching the 160-request probe above. The source IP column is redacted in the
  committed copy. The Security Analytics screenshots above add the aggregate
  view (255 mitigated: 250 rate-limit + 5 Browser Integrity Check, top path
  `/api/jobs`, captured before the custom rule was added), with the top-client
  IPs redacted. The custom rule added later is verified by HTTP retest
  (`custom-waf-rule-response.txt`, 403 on scanner UAs and normal-UA traversal)
  and by the post-rule Security Events screenshot
  [`cloudflare/waf-block.png`](evidence/cloudflare/waf-block.png) (Rule ID
  `b9f66a1d379a46f0bf2309f67f3482ad`, Service **Custom rules**, Action
  **Block**, 18:17:39/18:19:43 IST; IP column hidden in dashboard settings).
  Dashboard exports remain manual because the Wrangler OAuth token lacks zone
  analytics/WAF API scope (`403 Forbidden` on the zones API).

### 2.6 Database security extras and known limitations

- **Files row skipped deliberately**: this app has no file upload/storage or
  signed-URL feature. The brief's Files control row (private storage, short-lived
  signed URLs, unsigned request refused) is therefore not implemented; no
  claim is made for it.
- **Custom WAF rule (F-06 fixed, with caveats)**: `edxso-block-api-scanners`
  is active and retested on 2026-12-30 (sqlmap/Nikto UAs and normal-UA literal
  `../` traversal query → Cloudflare 403; normal UA `/api/jobs` and `?q=hello`
  → app 401; `/healthz` → 200). The literal checks do not match URL-encoded
  slashes/spaces (`?q=..%2Fetc%2Fpasswd` → 401, `%20`/`+` in `union select`),
  so encoded payloads rely on app validation/parameterised SQL; scanner UAs
  and literal `../` traversal are blocked at the edge. Browser Integrity Check
  remains an additional managed layer.
- **Login/register are not rate limited in-app** (there is no authenticated
  user id yet); they rely on the Cloudflare edge rate-limit rule, the custom
  WAF rule for scanner UAs/payloads, Browser Integrity Check, plus
  `RepeatedAuthFailures` alerting. This is a known limitation.
- **Redis rate limiter fails open** on Redis outage (warning logged) so a Redis
  blip does not take down the API; with the edge rate-limit rule on `/api/` a
  coarser per-IP limit still applies during fail-open, but there is no per-user
  limit then.
- The **synthetic check** still uses the owner `DATABASE_URL` for wallet top-up
  (it is not exposed externally and has no published port); this is a residual
  risk recorded rather than changed during the assignment.
- `edxso` owner superuser credentials remain in the ignored `.env` for
  migrations/admin; not used by runtime services. Rotate/remove from `.env` for
  any real deployment.
- Cloudflare Tunnel token is stored only in ignored `.env`; delete and recreate
  the tunnel if it leaks.
- `JWT` is in `sessionStorage`; an XSS bug could read it. Mitigations are strict
  CSP, no inline scripts, static vanilla JS using `textContent`, and the bundle
  guard; this is a browser residual risk.
- Rate limiting is an anchored fixed window (not sliding); bursts at window
  edges can exceed the nominal per-minute amount by up to one window's worth for
  a well-behaved client, and an attacker can add at most one extra window burst.
- Monitoring UIs and exporter are loopback-only; a local user on the host can
  reach them (no authentication on Prometheus/Alertmanager/exporter beyond
  loopback binding; Grafana requires admin login).

## 3. Findings register

Severity uses High/Medium/Low; each finding lists asset, evidence, impact, fix,
owner and retest.

| ID | Severity | Asset | Evidence | Impact | Fix | Owner | Retest |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **F-01** | **High** | Postgres / API runtime | `security/before-db-access.json` → `security/after-db-access.json` | API connected as superuser table owner `edxso` (`rolsuper=true`, `rolbypassrls=true`); even with RLS enabled, the app pool could read every job/user/wallet. A single missing `WHERE user_id` or SQL bug would expose all user data. | Added migration `002_rls.sql`: three `NOBYPASSRLS` roles, forced RLS on users/wallets/jobs/credit_ledger, API/worker/exporter policies, SECURITY DEFINER helpers, API uses `user_connection()` with `SET LOCAL app.user_id`. Hardening commit `d43c1d5862fd`. | Platform/AppSec (candidate) | **Fixed** — final tag `4274ff2b7cb4`: `role=edxso_api`, `rolsuper=false`, `rolbypassrls=false`, `rls_enforced=true`, raw pool sees 0 jobs, B sees 0 jobs/0 ledger rows, A sees 1; automated RLS tests pass (29 tests). |
| **F-02** | **High** | API scraping / abuse | `scraping/before.json` → `scraping/after.json`, `scraping/prometheus-alerts.json`, `scraping/alertmanager-alerts.json`, alert screenshots | No per-user rate limit in the baseline: a logged-in script could issue unlimited `/api/generate` (25/25 accepted) and bulk-read `/api/jobs` (180/180 HTTP 200) with no 429 and no scraping alert. Combined with 50-row page size, an attacker could poll continuously and enumerate own data. | Added Redis anchored fixed-window limiter per user (generate 20/min, reads 150/min, me 120/min), 429 + `Retry-After`, `rate_limit_hits_total{reason}` metric, and verified `ScrapingRateLimited` alert fires and notifies chat. Commit `d43c1d5862fd`. | Platform/AppSec (candidate) | **Fixed** — after probe: 5×429 on generate (Retry-After 58), 32×429 on reads (Retry-After 51), `defended=true`; `ScrapingRateLimited` fired 2026-12-30T11:25:54Z (value ~15.61) and routed to `chat`; `tests/test_security.py` rate-limit tests pass. |
| **F-03** | **Medium** | Web container image / release pipeline | `scans/trivy-gate.txt` (blocked run then PASS), `scans/trivy-web.json`, `scans/trivy-app.json` | Trivy gate **BLOCKED** the first hardened web image (`nginx:1.27-alpine`) on 3 fixable critical vulnerabilities: CVE-2026-111497 (`brotli-libs 1.1.0-r2`, fixed `1.1.1-r0`), CVE-2026-31789 (`libcrypto3` and `libssl3 3.3.3-r0`, fixed `3.3.7-r0`). Shipping it would have released a known-critical image. | Upgraded `web/Dockerfile` to `nginx:1.31-alpine`; rebuilt/redeployed as tag `4274ff2b7cb4`; re-scanned app+web images. Commit `4274ff2b7`. | Platform/AppSec (candidate) | **Fixed** — `scripts/trivy_gate.py` PASS: 0 fixable critical across `edxso-app:4274ff2b7cb4` and `edxso-web:4274ff2b7cb4` (274 warnings, all high/medium/low or unfixable per policy, listed in `trivy-gate.txt`). |
| **F-04** | **High** (operational) | Public deployment / release process | `security/deployment-drift.txt`, `scraping/before.json`, container image inspection | A bare `docker compose --profile tunnel up -d cloudflared` without `IMAGE_TAG` recreated api/web from the stale local `:dev` image after the first hardened deploy, so the public hostname served pre-hardening code (no rate limit, API as superuser owner) until detected during evidence capture. | Standardized on `ENABLE_TUNNEL=true bash infra/deploy.sh` (exports `IMAGE_TAG` and includes tunnel profile); updated `docs/runbooks/cloudflare.md` with an explicit warning and `--no-deps` + `IMAGE_TAG=$(cat infra/.deploy/current_tag)` for tunnel-only restarts; added image-tag verification to deploy checks. | Platform/AppSec (candidate) | **Fixed** — final deploy tag `4274ff2b7cb4`: verified `edxso-api-1`, `edxso-web-1`, `edxso-worker-1`, `edxso-reconciler-1`, `edxso-exporter-1`, `edxso-synthetic-1` all use `:<tag>`; after scrape `defended=true`; after DB probe `edxso_api`/`rls_enforced=true`; public `/healthz` 200. |
| **F-05** | **Medium** | Cloudflare edge | Before: `cloudflare/rate-limit-burst-before.txt` (240/240 HTTP 401, no 429); after: `cloudflare/rate-limit-burst.txt` (retest), `cloudflare/rate-limit-429-response.txt`, `cloudflare/rate-limit-block.png`, `cloudflare/security-analytics-*.png`; `cloudflare/waf-block-response.txt` (403 error 1010, attributed to Browser Integrity Check — see F-06) | The free Cloudflare rate-limit rule on `/api/` was not configured, so an unauthenticated or multi-account attacker could send high request volume against login/register/API (login/register have no per-user app limiter). | Added the single free rate-limiting rule `edxso-api-rate-limit` in the Cloudflare dashboard: match `starts_with(http.request.uri.path, "/api/")`, 80 requests / 10 s per IP, block 10 s. | User/Cloudflare admin + candidate | **Fixed** — retest burst (240 requests / 40 workers, 2026-12-30T11:59:21Z–11:59:30Z): 124 × 401 + **116 × 429**; probe (160 requests / 40 workers, 12:01:56Z–12:02:02Z): 84 × 401 + **76 × 429**; first 429 from `server: cloudflare`, `Retry-After: 10`, error code 1015. Scanner sqlmap block (403 error 1010) verified and attributed to Browser Integrity Check (F-06). Dashboard Security Events screenshot of the rate-limit blocks saved as `cloudflare/rate-limit-block.png` (Rule ID `aabf58ed1f4e4fd1af70bf250f209c81`, Action Block, Service Rate limiting rules, 17:32 IST; source IP column redacted); Security Analytics screenshots show 255 mitigated = 250 rate limiting + 5 Browser Integrity Check, top path `/api/jobs` (client IPs redacted). |
| **F-06** | **Low** | Cloudflare edge / WAF custom rule | Before: `cloudflare/security-analytics-overview.png` / `security-analytics-products.png` (`Custom rule requests 0`, `Managed rule requests 0`, `Rate limiting requests 250`, `Browser integrity check 5`), `waf-block-response.txt`; after: `cloudflare/custom-waf-rule-response.txt` | The brief asks for one custom WAF rule plus one rate-limiting rule. Analytics showed the earlier sqlmap 403s were blocked by the default Browser Integrity Check, not a custom rule; an explicit rule blocking scanner user agents and traversal patterns on `/api/` was missing. Residual impact was limited because the edge rate-limit rule blocks bursts (250 blocks) and the app validates input and enforces auth/RLS. | Added one free custom WAF rule `edxso-block-api-scanners` in Cloudflare **Security → WAF → Custom rules** (or the **+ Create security rule** button on Analytics → Events): match `/api/` with scanner user agents (`sqlmap`, `nikto`, `nmap`, `masscan`) or query/path traversal / `union select` patterns, action **Block**. | User/Cloudflare admin + candidate | **Fixed** — after the rule was added, retest 2026-12-30T12:49:41Z (`custom-waf-rule-response.txt`): normal UA `GET /api/jobs` and `?q=hello` → app `401`; **normal UA `GET /api/jobs?file=../../etc/passwd` → Cloudflare `403`**; sqlmap UA → `403`; Nikto UA → `403`; `/healthz` → `200`; encoded `?q=..%2Fetc%2Fpasswd` → `401`. Caveats: literal `../`/`union select` checks do not match URL-encoded `%2F`/`%20`/`+` (app validation/parameterised SQL covers that case). Post-rule Security Events screenshot `cloudflare/waf-block.png`: Rule ID `b9f66a1d379a46f0bf2309f67f3482ad`, Service **Custom rules**, Action **Block**, five events at 18:17:39/18:19:43 IST (IP column hidden). |

Notes on F-01/F-02/F-04: the before probe for F-01 was captured while the
hardened migration was already applied to the database but the baseline image
was running as `edxso`; it still shows the real baseline failure mode
(superuser/BYPASSRLS bypasses forced RLS and `api_role_least_privilege=false`).
F-04 explains why the pre-hardening image was what the earlier before capture
hit; both before files are preserved unchanged.

## 4. Security automation gates (Task 7)

CI definition: [`.github/workflows/ci.yml`](../.github/workflows/ci.yml) runs on
push/PR for `main`, `dev`, `sprint/**`, `feature/**`, `hot-fix/**` with
`permissions: contents: read`.

| Check | Tool / script | Blocks release | Warns only | Local evidence |
| --- | --- | --- | --- | --- |
| Tests | `pytest` | Any failure | none | **29 passed, 1 warning in 34.32 s** in container (`docs/evidence/tests/pytest-after.txt`); covers Task 1 acceptance, auth, reconciler, RLS/roles, rate limits, headers. `tests/conftest.py` derives the test Redis DB 1 URL from `REDIS_URL`, so the same suite passes in Compose (`redis`) and GitHub Actions (`localhost`). |
| Secrets | Gitleaks 8.30.1 (`gitleaks git . --config .gitleaks.toml --redact --exit-code 1`, full history) | Any finding | none | `docs/evidence/scans/gitleaks.json` (no leaks; 0 findings). `.gitleaks.toml` extends the default ruleset and has one narrow allowlist entry: the public Python base-image `GPG_KEY` fingerprint embedded in Trivy's `trivy-app.json` metadata (path-scoped and exact-match; all default secret rules remain active). |
| Dependencies | pip-audit 2.10.1 + `scripts/pip_audit_gate.py` | Any known vulnerability **with a fix**; no-fix finding **without** a recorded reason blocks | No-fix finding with reason in `security/pip-audit-ignore.json` | `docs/evidence/scans/pip-audit.json` — "No known vulnerabilities found"; gate PASS, 45 dependencies checked, 0 warnings; allowlist currently empty (`ignored: []`). Self-tests confirmed fixable blocks, unrecorded no-fix blocks, recorded no-fix warns. |
| Images | Trivy 0.77.0 + `scripts/trivy_gate.py` | **Fixable CRITICAL** | HIGH and below; unfixable critical also warns | Before upgrade: BLOCKED 3 fixable critical in `edxso-web` (F-03). Final: `docs/evidence/scans/trivy-gate.txt` — **PASS**, 0 fixable critical, 274 warnings across `trivy-app.json` and `trivy-web.json`. Self-tests confirmed fixable critical blocks; unfixable critical and fixable high warn. |
| Bundle | `scripts/bundle_guard.py` text search | `localhost`, `127.0.0.1`, `0.0.0.0`, `:8000`, secret assignments, AWS/GitHub key, private key, JWT-shaped token | none | `docs/evidence/scans/bundle-guard.txt` — PASS, 3 source files scanned; CI also builds the web image and scans the files actually copied into it. |

CI also has `password`/secret hygiene: `.env` is git-ignored and only
`.env.example` is committed; `GITLEAKS` scans the full history, not just the
tip. Branch policy: work stays on `feature/1-core-app` and is proposed to
`sprint/1-assignment` via PR; `main` and `dev` are protected and not pushed to
directly.

## 5. Verification checklist (what was actually run)

- [x] Baseline (`8bff839f198e` / stale `:dev`) before probes captured for
      authorization, DB role/RLS, scraping, headers.
- [x] Hardening deployed through `deploy.sh` with tunnel profile; final tag
      `4274ff2b7cb4` verified on all custom containers.
- [x] 29-test container suite passing; output saved.
- [x] After probes: `defended=true`; `edxso_api` least privilege + forced RLS
      yields 0 cross-user rows; B gets HTTP 404.
- [x] Frontend bundle guard PASS and Playwright network capture same-origin only.
- [x] Port scan and host listener checks; Postgres/Redis/API not reachable on
      host loopback.
- [x] `ScrapingRateLimited` alert fired and notified chat.
- [x] Gitleaks (full history, with narrow base-image `GPG_KEY` allowlist), pip-audit gate, bundle guard, Trivy scans + gate saved.
- [x] Scanner block response captured (403 Cloudflare error 1010), attributed
      via Security Analytics to Browser Integrity Check (5 blocks).
- [x] Cloudflare Security Events screenshot saved for the rate-limit blocks
      (`docs/evidence/cloudflare/rate-limit-block.png`, source IP redacted) and
      Security Analytics overview/product/client screenshots saved
      (`security-analytics-*.png`, top-client IPs redacted): 255 mitigated =
      250 rate limiting + 5 Browser Integrity Check, top path `/api/jobs`.
- [x] Custom WAF rule created and verified by HTTP retest (F-06 fixed):
      sqlmap/Nikto UAs and a normal-UA literal `../` traversal query →
      Cloudflare 403; normal UA `/api/jobs` and `?q=hello` → app 401;
      `/healthz` → 200; encoded `..%2F` → 401
      (`docs/evidence/cloudflare/custom-waf-rule-response.txt`). Post-rule
      Security Events screenshot saved as
      `docs/evidence/cloudflare/waf-block.png` (Rule ID
      `b9f66a1d379a46f0bf2309f67f3482ad`, Service Custom rules, Action Block,
      18:17:39/18:19:43 IST; IP column hidden).
- [x] Cloudflare free edge rate-limit rule verified active (F-05 fixed):
      burst returned 116 × 429 of 240, 429 headers/body saved.
- [x] Files row explicitly skipped (no file storage feature).
- [x] Known limitations listed above and in README.
