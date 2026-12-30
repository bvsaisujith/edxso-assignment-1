# Trust-boundary diagram

Four trust zones, with the controls that sit on each boundary. Arrows show the
only allowed direction of trust; the private zone has no route to the internet.

```mermaid
flowchart TB
    subgraph Z0["Zone 0 — Untrusted (Internet / end-user browser)"]
        U["Browser or script<br/>untrusted input, can be scripted"]
        Attacker["Attacker / scraper<br/>valid or stolen token"]
    end

    subgraph Z1["Zone 1 — Cloudflare edge (managed, free plan)"]
        CFW["Managed protections (Browser Integrity Check)<br/>custom scanner-block WAF rule<br/>edge rate-limit rule on /api/<br/>TLS termination, DDoS"]
    end

    subgraph Z2["Zone 2 — Docker edge network (reachable only from cloudflared / loopback)"]
        CF["cloudflared<br/>(outbound tunnel only)"]
        NGX["nginx web<br/>CSP, X-Frame-Options, nosniff, no-referrer<br/>/metrics blocked (404)"]
        MON["Monitoring UIs<br/>published on 127.0.0.1 only"]
    end

    subgraph Z3["Zone 3 — Docker private network (internal: true, no internet, no published ports)"]
        API["FastAPI api<br/>JWT HS256 (15 min) · Argon2 hashes<br/>per-user Redis rate limits · owner checks"]
        WRK["worker / reconciler<br/>no users table access"]
        DATA[("Postgres / Redis<br/>roles: edxso_api, edxso_worker,<br/>edxso_exporter (all NOBYPASSRLS)<br/>FORCE RLS + SECURITY DEFINER fns")]
    end

    U -->|"TB1: HTTPS, untrusted input"| CFW
    Attacker -->|"TB1: scripted requests"| CFW
    CFW -->|"TB2: tunnel (no inbound port)"| CF
    CF -->|"TB2: HTTP :80"| NGX
    NGX -->|"TB3: /api proxy only"| API
    API -->|"TB4: SQL as edxso_api, app.user_id GUC"| DATA
    WRK -->|"TB4: SQL as edxso_worker (no users table)"| DATA

    classDef untrusted fill:#ffe0e0,stroke:#c00;
    classDef edge fill:#fff4d6,stroke:#a60;
    classDef priv fill:#e3f2e1,stroke:#260;
    class U,Attacker untrusted;
    class CFW,CF,NGX,MON edge;
    class API,WRK,DATA priv;
```

## Boundary controls

| Boundary | Who crosses it | Controls | Evidence |
| --- | --- | --- | --- |
| **TB1** Internet → Cloudflare | Anyone on the internet | TLS; free managed protections (Browser Integrity Check blocked 5 scanner requests, 403 error 1010); one free edge rate-limiting rule on `/api/` (80 req/10 s per IP, block 10 s; 250 blocks, 429 with `Retry-After: 10`, error code 1015); one custom WAF rule `edxso-block-api-scanners` verified (sqlmap/Nikto UAs and normal-UA `../` traversal → 403; F-06 fixed); Cloudflare hides origin IP (no inbound port on host) | `docs/evidence/cloudflare/security-analytics-*.png`, `docs/evidence/cloudflare/custom-waf-rule-response.txt`, `docs/evidence/cloudflare/waf-block.png` (Rule ID `b9f66a1d379a46f0bf2309f47f3482ad`, Service Custom rules, Action Block), `docs/evidence/cloudflare/waf-block-response.txt`, `docs/evidence/cloudflare/rate-limit-burst.txt`, `docs/evidence/cloudflare/rate-limit-429-response.txt`, `docs/evidence/cloudflare/rate-limit-block.png`, `docs/security.md` F-05/F-06 |
| **TB2** Cloudflare → `cloudflared` → nginx | Only the tunnel | Outbound-only `cloudflared`; no public port; nginx publishes only `127.0.0.1:18080`; nginx strips `/metrics` (404); static-only UI with strict CSP and no inline script | `docker compose ps` ports; `curl` port checks in `docs/security.md` |
| **TB3** nginx → FastAPI | `/api/` and health only | `/api/` proxied to `http://api:8000`; API itself requires JWT on every `/api/*` route except register/login; security headers; `Cache-Control: no-store` on `/api/`; request-id propagation | `tests/test_auth.py`, `tests/test_security.py` |
| **TB4** API/worker → Postgres | App roles | `edxso_api` is non-owner, `NOBYPASSRLS`, RLS forced on all four tables; `edxso_worker` has no users-table privileges; `edxso_exporter` is SELECT-only on `jobs`; owner role `edxso` only used by migrations/admin bootstrap | `docs/evidence/security/*-db-access.json`; `tests/test_security.py` |
| **TB4** API → Redis | Rate limits + queue | Rate-limit keys are scoped per authenticated user id; limiter fails open with a warning (edge rule remains) | `docs/evidence/scraping/after*.json` |

## Trust assumptions and residual risk

- **Cloudflare is trusted for edge filtering.** If a request bypasses Cloudflare it
  still hits nginx on the host loopback only; public exposure requires the tunnel.
- **JWT signing secret** lives only in the ignored `.env`; tokens expire after 15
  minutes; the role is re-read from Postgres on every request, so a demoted admin
  loses access immediately even with an unexpired token.
- **Login and register are not per-user rate limited in-app** (there is no user
  id yet). They are covered by the edge rate-limit rule on `/api/` (coarse
  per-IP 80 req/10 s), the custom WAF rule for scanner UAs/payloads (F-06
  fixed), and brute force is detected by the `RepeatedAuthFailures` alert (more
  than 20 failures in 5 minutes). This is recorded as a known limitation.
- **API role can update its own wallet row** through the tables it needs for
  reserve/capture. This is bounded by RLS to the caller's own wallet and by
  parameterised SQL in the application; no SQL injection sink is known.
- **Monitoring UIs** (Grafana, Prometheus, Alertmanager, alert-sink, exporter)
  listen on `127.0.0.1` only. They are not exposed through the tunnel.
- **No file upload/storage feature** exists in this application, so the brief's
  "Files" control row (private storage, signed URLs) is intentionally skipped and
  recorded under known limitations.
