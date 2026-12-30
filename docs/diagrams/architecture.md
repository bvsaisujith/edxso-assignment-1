# System architecture

Synthetic demo deployment of EDXSO AI Studio. Only Nginx is published, on loopback
(`127.0.0.1:18080`); public traffic is meant to arrive through a Cloudflare Tunnel.
Postgres and Redis publish no ports and sit on an internal Docker network.

```mermaid
flowchart LR
    subgraph Internet["Untrusted: Internet"]
        Browser["Browser<br/>authenticated user"]
    end

    subgraph EdgeCloud["Cloudflare (free plan, external)"]
        WAF["Free managed protections<br/>(Browser Integrity Check etc.)<br/>+ custom scanner-block WAF rule<br/>+ edge rate-limit rule on /api/"]
        Tunnel["Cloudflare Tunnel<br/>edxso-1.thedeploymentlab.app"]
        WAF --> Tunnel
    end

    subgraph EdgeNet["Docker network: edge"]
        CF["cloudflared<br/>(profile: tunnel)"]
        Web["web: nginx<br/>static UI + /api proxy<br/>127.0.0.1:18080"]
        MonUI["Monitoring UIs (loopback only)<br/>Grafana :3000 · Prometheus :9090<br/>Alertmanager :9093 · alert-sink :9000<br/>exporter :9100 · pushgateway :9091"]
    end

    subgraph PrivNet["Docker network: private (internal: true, no published ports)"]
        API["api: FastAPI<br/>auth, validation, credits<br/>role: edxso_api"]
        Worker["worker x N: RQ<br/>role: edxso_worker"]
        Reconciler["reconciler<br/>requeues missing/stale jobs"]
        PG[("Postgres 16<br/>users, wallets, jobs,<br/>credit_ledger, FORCE RLS")]
        Redis[("Redis 7<br/>RQ queue + rate limits")]
        Exporter["exporter<br/>role: edxso_exporter"]
        Prom["Prometheus<br/>scrape + alert rules"]
        AM["Alertmanager"]
        Sink["alert-sink<br/>chat webhook UI"]
        Synthetic["synthetic<br/>Playwright click Generate / 60s"]
    end

    K6["k6 load test<br/>(local, direct to :18080)"]:::test

    Browser -->|HTTPS| WAF
    Tunnel --> CF
    CF -->|http://web:80| Web
    K6 -->|"HTTP 127.0.0.1:18080"| Web
    Web -->|"proxy_pass http://api:8000"| API
    API -->|enqueue after commit| Redis
    Redis -->|dequeue| Worker
    API -->|"SQL as edxso_api (RLS)"| PG
    Worker -->|"claim/complete as edxso_worker"| PG
    Reconciler -->|"scan queued/stale as edxso_worker"| PG
    Reconciler -->|re-enqueue| Redis
    Exporter -->|"counts as edxso_exporter"| PG
    Exporter -->|"queue/worker stats"| Redis
    Prom -->|"scrape /metrics, exporter, pushgateway"| API
    Prom --> Exporter
    Prom -->|"fire alerts"| AM
    AM -->|"webhook"| Sink
    Synthetic -->|"Playwright UI check"| Web
    Synthetic -->|push result| Prom
    Grafana["Grafana dashboard"] -->|PromQL| Prom
```

## Service inventory

| Service | Network(s) | Published port | Health check | Purpose |
| --- | --- | --- | --- | --- |
| `web` | edge, private | `127.0.0.1:18080` | nginx `/healthz` via Dockerfile | Static UI; proxies `/api/` to `api:8000` |
| `api` | private | none | `GET /readyz` (DB + Redis) | FastAPI: auth, jobs, credits, `/metrics` |
| `worker` (default 2, load test scales to 25) | private | none | registered in Redis (`Worker.all`) | RQ job execution + heartbeats |
| `reconciler` | private | none | Redis `reconciler:heartbeat` | Re-enqueue missing queued jobs, recover stale running jobs |
| `postgres` | private | none | `pg_isready` | Durable state, credits, ledger, RLS |
| `redis` | private | none | `redis-cli ping` | RQ queue, rate-limit counters, reconciler heartbeat |
| `cloudflared` | edge | none | `cloudflared version` (distroless image; liveness only, tunnel state is in Zero Trust) | Outbound-only tunnel to Cloudflare (profile `tunnel`) |
| `exporter` | private, edge | `127.0.0.1:9100` | `/metrics` | Queue/job/worker Prometheus metrics |
| `pushgateway` | private, edge | `127.0.0.1:9091` | `/-/healthy` | Stores synthetic check metrics |
| `prometheus` | private, edge | `127.0.0.1:9090` | `/-/healthy` | Metrics + 8 alert rules |
| `alertmanager` | private, edge | `127.0.0.1:9093` | `/-/healthy` | Routes alerts to the webhook |
| `alert-sink` | private, edge | `127.0.0.1:9000` | `/healthz` | Webhook receiver + chat UI, persists alerts |
| `grafana` | private, edge | `127.0.0.1:3000` | `/api/health` | Provisioned `edxso-overview` dashboard |
| `synthetic` | private, edge | none | heartbeat file < 180 s old | Playwright Generate check every 60 s |

Monitoring UIs/exporter are published on **loopback only**. Docker does not route
published ports on `internal: true` networks, so those services join both
networks; the `edge` network still has no inbound path from the internet except
through Nginx/cloudflared.

## Data flow: one generation job

1. Browser sends `POST /api/generate` with `Idempotency-Key` and JWT.
2. `api` validates the token, reads the user's role from Postgres (never from
   the token), checks the per-user Redis rate limit, then in one transaction as
   `edxso_api` reserves credits, inserts the job and a `reserve` ledger row.
3. After commit, `api` enqueues `{job_id}-a1` into Redis; a failed enqueue is
   recovered by the reconciler from Postgres.
4. A worker claims `queued -> running` with a conditional update, sleeps 30–90 s
   while writing heartbeats every 10 s, then either captures credits once
   (success) or requeues/fails and releases them (after up to 3 attempts).
5. The reconciler runs every 60 s: queued jobs missing from Redis are
   re-enqueued; running jobs with no heartbeat for 180 s are requeued or failed
   with a release.
6. `GET /api/jobs` and `GET /api/jobs/{id}` return only the caller's jobs
   (admins may read any job); foreign job IDs return the same 404 as missing ones.
