# Cloudflare Tunnel, WAF and rate limiting (free plan)

Domain: `thedeploymentlab.app` (account zone). Public hostname:
`https://edxso-1.thedeploymentlab.app`. The stack is reachable from the
internet **only** through an outbound Cloudflare Tunnel; no inbound port is
opened on the laptop or router. Everything in this runbook uses the free plan:
one tunnel, the free managed ruleset, one custom WAF rule and one rate-limiting
rule.

> Secrets: the tunnel token is a credential. Put it only in the ignored `.env`
> (never in git, screenshots or chat). If it leaks, delete the tunnel in Zero
> Trust and create a new one.

## 1. Create the tunnel and DNS route

1. Sign in to <https://one.dash.cloudflare.com> and pick the account that owns
   `thedeploymentlab.app`.
2. Go to **Networks → Tunnels → Create a tunnel**.
3. Connector type **Cloudflared**, name it `edxso-1`, save.
4. On the "Install and run a connector" screen, copy the **token** (the long
   value after `--token` in the displayed command). Do not run the displayed
   command; the Compose `cloudflared` service runs the connector.
5. On the same screen (or later under the tunnel's **Public Hostname** tab), add
   a public hostname:
   - Subdomain: `edxso-1` (the site is `https://edxso-1.thedeploymentlab.app`)
   - Domain: `thedeploymentlab.app`
   - Path: leave empty
   - Service type: `HTTP`
   - URL: `web:80`
   - Save.

   `web:80` resolves because `cloudflared` and `web` share the Docker `edge`
   network; `web` proxies `/api/` to `api:8000` on the private network.
6. Put the token in `.env`:

   ```bash
   CLOUDFLARE_TUNNEL_TOKEN=<token from step 4>
   ```

7. Start (or restart) the stack with the tunnel profile:

   ```bash
   ENABLE_TUNNEL=true bash infra/deploy.sh
   # or, if the stack is already deployed and the tunnel container must be recreated:
   export IMAGE_TAG="$(cat infra/.deploy/current_tag)"
   docker compose -f infra/docker-compose.yml --env-file .env \
     --profile tunnel up -d --no-deps cloudflared
   ```

   **Never run a bare `docker compose up` for `api` or `web` without
   `IMAGE_TAG` set to the deployed tag.** Compose defaults to `:dev`, which
   recreates containers from an old local image and silently removes hardening
   controls (see docs/evidence/security/deployment-drift.txt). Verify with:
   `docker inspect edxso-api-1 --format '{{.Config.Image}}'`.

8. Verify:
   - `docker compose -f infra/docker-compose.yml --env-file .env logs --tail 20 cloudflared`
     shows registered connections and no error loop.
   - Zero Trust **Tunnels** shows `edxso-1` as **Healthy**.
   - `curl -sS https://edxso-1.thedeploymentlab.app/healthz` returns
     `{"status":"ok"}`.
   - `https://edxso-1.thedeploymentlab.app/api/jobs` without a token returns `401`.

`deploy.sh` keeps the tunnel running only when `ENABLE_TUNNEL=true`; without
that flag the `cloudflared` container is not started (and
`--remove-orphans` stops an older one). The local loopback port
`127.0.0.1:18080` remains for smoke tests and the k6 load test, which must never
target the Cloudflare hostname.

## 2. One custom WAF rule (free plan)

Goal: block obvious scanner/exploit probes against `/api/` before they reach
Nginx.

> **Status on this zone (2026-12-30): active (F-06 fixed).** The rule
> `edxso-block-api-scanners` was added in the dashboard and retested at
> 12:49:41Z: normal UA `/api/jobs` and `?q=hello` → app `401`; sqlmap UA →
> Cloudflare `403`; normal UA `/api/jobs?file=../../etc/passwd` → Cloudflare
> `403`; Nikto UA → `403`; `/healthz` → `200`; encoded
> `/api/jobs?q=..%2Fetc%2Fpasswd` → app `401` (literal `../` check caveat)
> (`docs/evidence/cloudflare/custom-waf-rule-response.txt`). Earlier Security
> Analytics screenshots (`Custom rules 0`, `Browser integrity check 5`,
> `Rate limiting rules 250`) predate the rule; after adding it the
> `Custom rules` count incremented — the post-rule Security Events screenshot
> is saved as `docs/evidence/cloudflare/waf-block.png` (Rule ID
> `b9f66a1d379a46f0bf2309f47f3482ad`, Service **Custom rules**, Action
> **Block**, five events at 18:17:39/18:19:43 IST, IP column hidden).

1. Zone `thedeploymentlab.app` → **Security → WAF → Custom rules → Create rule**
   (in the current dashboard you can also click **+ Create security rule** on
   **Analytics → Events**).
2. Name: `edxso-block-api-scanners`.
3. Expression (edit in the expression editor):

   ```
   (starts_with(http.request.uri.path, "/api/") and
    (lower(http.user_agent) contains "sqlmap" or
     lower(http.user_agent) contains "nikto" or
     lower(http.user_agent) contains "nmap" or
     lower(http.user_agent) contains "masscan" or
     lower(http.request.uri.query) contains "../" or
     lower(http.request.uri.query) contains "union select" or
     http.request.uri.path contains "/../"))
   ```

4. Action: **Block**. Deploy the rule.
5. Test (from any machine):

   ```bash
   curl -sS -o /dev/null -w '%{http_code}\n' -A 'sqlmap/1.8' https://edxso-1.thedeploymentlab.app/api/jobs
   # expected: 403
   ```

6. Evidence: in the current dashboard the rule is created under **Security →
   WAF → Custom rules** (or the **+ Create security rule** button on the
   Analytics → Events page). To find its events, open **Analytics → Events →
   Security Events** (the view used for `rate-limit-block.png`), clear the
   `Rule ID` filter, click **Filter** and choose Service = custom rules
   (or Action taken = Block), and look for the blocked events. The saved
   example for rule `edxso-block-api-scanners` is
   `docs/evidence/cloudflare/waf-block.png` (Rule ID
   `b9f66a1d379a46f0bf2309f47f3482ad`, Action **Block**, Service
   **Custom rules**, 18:17:39/18:19:43 IST on 2026-12-30; hide the client IP
   column before capturing).

## 3. One rate-limiting rule (free plan)

Goal: coarse protection at the edge, before the app's per-user limiter.

1. Zone → **Security → WAF → Rate limiting rules → Create rule**.
2. Name: `edxso-api-rate-limit`.
3. If incoming requests match:

   ```
   (starts_with(http.request.uri.path, "/api/"))
   ```

4. Rate characteristics (free plan supports the fixed window):
   - Requests: `80` per `10` seconds
   - Characteristics: **IP** (free plan does not allow per-user/JWT keys)
   - Action: **Block**, duration `10` seconds
   - Optional response body: JSON `{"detail":"Rate limited by Cloudflare"}`.
5. Deploy.
6. Test with a short burst (this is your own host; keep it small):

   ```bash
   for i in $(seq 1 120); do
     curl -sS -o /dev/null -w '%{http_code}\n' https://edxso-1.thedeploymentlab.app/api/jobs
   done | sort | uniq -c
   # expected: mostly 401 (unauthenticated) and a block of 429 from Cloudflare
   ```

7. Evidence: Zone → **Security → Events** filter `Action = Block` / rule
   `edxso-api-rate-limit`; screenshot to
   `docs/evidence/cloudflare/rate-limit-block.png`.

Verified active on 2026-12-30: a 240-request burst (40 workers) returned
`124 × 401` and `116 × 429`; a 160-request probe returned `84 × 401` and
`76 × 429`. The first 429 had `server: cloudflare`, `Retry-After: 10`,
`content-type: text/html`, and Cloudflare's error 1015 block page
(`docs/evidence/cloudflare/rate-limit-burst.txt`,
`docs/evidence/cloudflare/rate-limit-429-response.txt`). The dashboard Security
Events screenshot can be added separately by the zone admin.

The edge rule is IP-based and shared across users behind the same NAT, and it
cannot stop a logged-in user collecting slowly. The per-user Redis limiter in
the API (`20/min` generate, `150/min` reads, `120/min` `/api/me`, page size
capped at 50) is the primary scraping control and is tested by
`tests/scraping/scrape_http.py`.

## 4. Managed ruleset (free)

In **Security → Settings** (or **WAF → Managed rules** depending on dashboard
version), confirm the Cloudflare Free Managed Ruleset is enabled. No paid add-on
is required or used.

## 5. Bot Fight Mode / challenges — deliberately not enabled

The brief lists extra bot challenges as the first thing to cut. Only the one
custom WAF rule, the one rate-limiting rule and the free managed ruleset are
configured; Bot Fight Mode is left off so it cannot interfere with the
Playwright synthetic check.

## 6. Troubleshooting

| Symptom | Check |
| --- | --- |
| `502` from Cloudflare | `docker compose ps web cloudflared`; tunnel service must be `http://web:80`; `web` health must be healthy |
| Tunnel unhealthy | Token copied correctly into `.env` (no quotes/newlines); container started with `--profile tunnel`; logs show `Registered tunnel connection` |
| Public hostname 404 | Public hostname hostname/domain mismatch; check Zero Trust tunnel Public Hostname tab |
| WAF rule does not trigger | Rule expression syntax; test with `curl -A sqlmap/1.8`; rule must be deployed |
| Site works on loopback but not public | Nginx proxy or API is down; check `curl -sS http://127.0.0.1:18080/healthz` and `docker compose logs api web` |

