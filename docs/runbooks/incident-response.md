# Incident response runbook

Scope: alerts from `monitoring/prometheus/alerts.yml`, delivered by Alertmanager to
the chat webhook (`monitoring/alert_sink.py`, UI at <http://127.0.0.1:9000>).

All commands run from the repository root. Define a helper once:

```bash
dc() { docker compose -f infra/docker-compose.yml --env-file .env "$@"; }
```

Dashboards: Grafana <http://127.0.0.1:3000> (dashboard **EDXSO AI Studio — Operations**),
Prometheus <http://127.0.0.1:9090/alerts>, Alertmanager <http://127.0.0.1:9093>.

## Common first five minutes

1. **Acknowledge** the alert in chat and note the start time (UTC and IST).
2. **Assess user impact**: is Generate failing, are jobs stuck, is money/credits wrong?
   Never change wallet balances by hand without a ledger entry (see [Credits](#credits-repair)).
3. **Preserve evidence before changing anything**: copy relevant logs, the alert payload
   from <http://127.0.0.1:9000/alerts>, and a Grafana screenshot into `docs/evidence/`.
4. **Mitigate**, then fix the root cause. If a deploy caused it, prefer
   `infra/rollback.sh` over ad-hoc edits.
5. **Record** timestamps in the incident log; they feed the postmortem.

Useful one-liners:

```bash
dc ps
dc logs --tail 100 api
dc logs --tail 100 worker
dc logs --tail 100 reconciler
dc logs --tail 100 web
curl -s http://127.0.0.1:18080/readyz
curl -s http://127.0.0.1:9100/metrics | grep '^edxso_'
```

Logs are JSON. Filter by `request_id` or `job_id`:

```bash
dc logs --no-log-prefix api | grep '"request_id":"<id>"'
dc logs --no-log-prefix worker | grep '"job_id":"<id>"'
```

---

## Generate broken

**Alert:** `GenerateBroken` (critical) — browser synthetic check fails for 2 minutes, or
stops reporting (no push for more than 150 s).

**Likely causes:** frontend built with a wrong API base (for example `localhost`), nginx
cannot reach `api`, `/api/generate` returns an error, synthetic container crashed, or the
test account is out of credits / cannot register.

**Triage**

```bash
dc ps synthetic web api
dc logs --tail 50 synthetic          # "synthetic check" lines carry success/error
curl -s http://127.0.0.1:18080/api/health || true
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:18080/
curl -s http://127.0.0.1:9091/metrics | grep synthetic
```

Check the browser bundle for a hard-coded API host:

```bash
docker run --rm edxso-web:<tag> sh -c "grep -RnoE 'localhost|127\.0\.0\.1|:8000' /usr/share/nginx/html || echo clean"
```

**Mitigate**

- Wrong bundle / bad release → `infra/rollback.sh` (restores the previous image tag).
- `api` unhealthy → check `dc logs api`; restart with `dc restart api` only after capturing logs.
- Test account problem → `dc logs synthetic`; reset with a new `SYNTHETIC_EMAIL` in `.env`
  and `dc up -d synthetic`, or give the wallet credits via the synthetic top-up (it tops up
  itself on the next run when available credits are below cost).

**Verify:** next synthetic run logs `"success": true`, Grafana shows
`synthetic_generate_success = 1`, and the resolved notification arrives in chat.

---

## No workers

**Alert:** `NoWorkers` (critical) — `edxso_live_workers == 0` for 1 minute.

**Impact:** no job progresses; queued jobs pile up.

**Triage**

```bash
dc ps worker
dc logs --tail 80 worker
dc logs --tail 40 api | grep -i redis
```

Common causes: worker container exited (bad image, missing env var), Redis unreachable, or
scaling to zero.

**Mitigate**

```bash
dc up -d --scale worker=2 worker
```

If it crash-loops, fix the config error shown in logs, or `infra/rollback.sh <previous-tag>`.
Jobs already queued are safe: once a worker is registered, RQ picks them up; the reconciler
re-enqueues any job missing from Redis within a minute.

**Verify:** `curl -s http://127.0.0.1:9100/metrics | grep edxso_live_workers` is `2`.

---

## Queue stuck

**Alert:** `QueueStuck` (warning) — oldest queued job age over 180 s.

**Triage**

```bash
curl -s http://127.0.0.1:9100/metrics | grep -E 'edxso_(oldest|queued|queue_length|running|live_workers)'
dc logs --tail 80 worker
dc logs --tail 80 reconciler
```

- No workers → follow [No workers](#no-workers).
- Few workers and a long queue → add workers: `dc up -d --scale worker=25 worker`
  (load test runbook covers this).
- Workers idle but jobs stay `queued` → reconciler should re-enqueue within 60 s; check
  `reconciler` logs and `reconciler:heartbeat` in Redis.
- Running jobs stuck with no heartbeat → the reconciler requeues them after 3 minutes.

**Verify:** oldest queued age drops to 0 once the queue drains.

---

## Errors high

**Alert:** `ErrorsHigh` (critical) — more than 5% of API requests return 5xx for 2 minutes.

**Triage**

```bash
dc logs --tail 150 api | grep -E '"level":"(ERROR|CRITICAL)"|traceback'
dc ps api postgres redis
curl -s http://127.0.0.1:18080/readyz
```

Find one failing `request_id` in the logs and trace it through `api` and `worker`.

**Mitigate**

- Recent deploy → `infra/rollback.sh`.
- Postgres/Redis unhealthy → `dc logs postgres` / `dc logs redis`; restart the dependency,
  then the API. Do **not** delete volumes unless data loss is accepted.
- Bad configuration → fix `.env` and recreate the affected service.

**Verify:** 5xx ratio panel back below 5%, resolved alert in chat.

---

## Job failures

**Alert:** `JobFailures` (warning) — more than 10% of jobs failed in the 5-minute window
(at least 2 finished jobs).

**Triage**

```bash
curl -s http://127.0.0.1:9100/metrics | grep -E 'edxso_jobs_(failed|finished)'
dc logs --tail 120 worker | grep -E 'job (attempt failed|failed|succeeded)'
dc exec worker printenv FAIL_RATE
```

- `FAIL_RATE` set to `1.0` for a demo → set back to `0.0` in `.env` and
  `dc up -d --force-recreate worker`.
- Real upstream/generation error → fix the dependency, then re-run failed jobs by asking
  the user to submit again (failed jobs are refunded automatically: reservation released,
  `balance` unchanged, ledger has `reserve` + `release`).

**Credit safety check:** every failed job must have `reserved = 0` for that job and no net
deduction. Query the ledger:

```sql
SELECT j.id, j.status, j.attempt,
       COALESCE(SUM(CASE l.type WHEN 'capture' THEN j.cost WHEN 'release' THEN -j.cost ELSE 0 END), 0) AS net_charged,
       w.balance, w.reserved
FROM jobs j
JOIN wallets w ON w.user_id = j.user_id
LEFT JOIN credit_ledger l ON l.job_id = j.id
WHERE j.id = '<job-id>'
GROUP BY j.id, w.balance, w.reserved;
```

For a failed job `net_charged` must be 0.

---

## Repeated auth failures

**Alert:** `RepeatedAuthFailures` (warning) — more than 20 failed logins or rejected tokens
in 5 minutes.

**Triage**

```bash
dc logs --no-log-prefix api | grep -c '"status": 401'
dc logs --no-log-prefix api | grep '"status": 401' | tail -20
curl -s http://127.0.0.1:9090/api/v1/query?query=auth_failures_total
```

Identify whether it is one account (credential stuffing against a known email) or many
tokens from one source.

**Contain**

- If a single account is targeted, temporarily lock it:

  ```sql
  UPDATE users SET is_active = false WHERE email = '<email>';
  ```

  and tell the owner to reset the password (re-enable after reset).
- If the traffic arrives through Cloudflare, add the source IP/ASN to a WAF block rule or
  tighten the `/api/` rate-limiting rule in the Cloudflare dashboard.
- Rotate `JWT_SECRET` in `.env` and `dc up -d api` to invalidate **all** issued tokens if
  you suspect token theft (users must log in again).

**Preserve:** keep the API logs for the window; record counts and source IPs.

---

## Abnormal request volume

**Alert:** `AbnormalRequestVolume` (warning) — total API request rate above 25 req/s for
2 minutes, or `/api/jobs` 2xx polling above 10 req/s.

**Triage**

```bash
curl -s 'http://127.0.0.1:9090/api/v1/query?query=sum+by+(route)+(rate(http_requests_total[2m]))'
dc logs --no-log-prefix api | grep -E 'rate limit|429' | tail -20
```

A single user polling jobs in a tight loop shows up as high `/api/jobs` volume; a scraper
shows broad route coverage. Check the Redis per-user limiter keys (bucket counters are
short-lived) and nginx access logs.

**Contain**

- Application limiter: per-user limits in Redis return `429` with `Retry-After`.
- Edge: Cloudflare rate-limiting rule on `/api/` (free plan: one rule).
- For a confirmed scraper account: `UPDATE users SET is_active = false WHERE email = '<email>';`
  and block the session.

---

## Scraping rate limited

**Alert:** `ScrapingRateLimited` (warning) — more than 10 requests rejected with `429` in
5 minutes.

**Triage**

```bash
dc logs --no-log-prefix api | grep '429' | tail -20
curl -s 'http://127.0.0.1:9090/api/v1/query?query=sum+by+(reason)+(rate(rate_limit_hits_total[5m]))'
```

Check whether the 429s come from one user (credential/account abuse) or many (distributed).
Confirm the limiter is not blocking normal UI polling (the UI polls one job every 2 s).

**Contain / remediate**

- Normal client hitting a limit → increase the bucket only if the traffic is legitimate.
- Abuse → disable the account, add a Cloudflare WAF rule, keep the app limiter in place.
- Verify the response includes `Retry-After` and that pagination limits are enforced
  (`limit` capped at 50).

---

## Credits repair

Never edit `wallets.balance` or `wallets.reserved` by hand without a matching ledger row.
If a job is stuck:

1. Confirm the job is `failed` or `succeeded` in `jobs`.
2. Check `credit_ledger` for the job. Valid sequences:
   - success: `reserve`, `capture`
   - failure: `reserve`, `release`
   - in flight: `reserve` only (reservation held)
3. If a terminal job is missing `capture`/`release`, stop the worker and reconciler first,
   then fix it in a single transaction that inserts the missing ledger row (the unique
   `(job_id, type)` constraint prevents duplicates) and updates the wallet accordingly.
4. Record the incident and the SQL you ran in the postmortem.

## Escalation and communication

- Update the user-facing status message (or reply to the affected user) within 30 minutes
  of a critical alert.
- State what is broken, what users should do, and when the next update will come.
- Never include secrets, tokens, or personal data in chat alerts or status updates.

## After the incident

- Write a timeline with UTC timestamps and add it to `docs/`.
- Add a regression test or alert for the failure mode.
- Confirm the alert resolved and chat received the resolved notification.
