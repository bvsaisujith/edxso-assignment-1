# Setup runbook

How to get EDXSO AI Studio running from a fresh clone on a laptop with Docker.

## 1. Prerequisites

| Tool | Version used | Notes |
| --- | --- | --- |
| Docker Engine + Compose v2 | Docker 29.x, Compose v5.x | Docker Desktop on Windows/macOS, or Docker on Linux |
| Git | any recent | Linux line endings are enforced by `.gitattributes` |
| Bash | Git Bash / WSL / system bash | Needed for `infra/deploy.sh`, `infra/rollback.sh` |
| Python | 3.12 (3.10+ works) | Only on the host for `tests/smoke.py`; app runs in containers |
| curl | any | Used by deploy scripts |

Optional for specific tasks:

- `k6` v2.x for the load test (`tests/k6/generate_load.js`).
- `gh` CLI and an authenticated GitHub account to push and open PRs.
- Cloudflare account with a domain on Cloudflare for the public tunnel (Task 5–7).

Give Docker at least 8 GB RAM (Docker Desktop → Settings → Resources). The
Playwright synthetic image plus Grafana/Prometheus need roughly 2.5 GB of disk.

## 2. Clone and configure

```bash
git clone <your-repo-url> edxso
cd edxso
cp .env.example .env
```

Edit `.env` and replace every `change-me`/placeholder value with a random value. Suggested:

```bash
python - <<'PY'
import secrets, string, pathlib, re
p = pathlib.Path(".env")
t = p.read_text()
def rnd(n): return "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(n))
t = re.sub(r"^POSTGRES_PASSWORD=.*$", f"POSTGRES_PASSWORD={rnd(28)}", t, flags=re.M)
t = re.sub(r"^JWT_SECRET=.*$", f"JWT_SECRET={rnd(64)}", t, flags=re.M)
t = re.sub(r"^ADMIN_PASSWORD=.*$", f"ADMIN_PASSWORD={rnd(24)}", t, flags=re.M)
t = re.sub(r"^GRAFANA_ADMIN_PASSWORD=.*$", f"GRAFANA_ADMIN_PASSWORD={rnd(24)}", t, flags=re.M)
t = re.sub(r"^SYNTHETIC_PASSWORD=.*$", f"SYNTHETIC_PASSWORD={rnd(28)}", t, flags=re.M)
t = re.sub(r"^API_DB_PASSWORD=.*$", f"API_DB_PASSWORD={rnd(32)}", t, flags=re.M)
t = re.sub(r"^WORKER_DB_PASSWORD=.*$", f"WORKER_DB_PASSWORD={rnd(32)}", t, flags=re.M)
t = re.sub(r"^EXPORTER_DB_PASSWORD=.*$", f"EXPORTER_DB_PASSWORD={rnd(32)}", t, flags=re.M)
# Keep the owner URL password in sync with POSTGRES_PASSWORD.
pw = re.search(r"^POSTGRES_PASSWORD=(.*)$", t, flags=re.M).group(1)
t = re.sub(r"(^DATABASE_URL=postgresql://edxso:)[^@]*(@)", rf"\g<1>{pw}\g<2>", t, flags=re.M)
p.write_text(t)
PY
chmod 600 .env   # optional on Windows
```

- `.env` is ignored by Git and `.dockerignore`; never commit it.
- `WEB_PORT` defaults to `18080` because `8080` is blocked on some Windows hosts.
- The admin account is created on API startup from `ADMIN_EMAIL`/`ADMIN_PASSWORD`.
- `API_DB_PASSWORD`, `WORKER_DB_PASSWORD` and `EXPORTER_DB_PASSWORD` are used by
  `python -m app.migrate` to create/update the least-privilege roles
  (`edxso_api`, `edxso_worker`, `edxso_exporter`). The role URLs deliberately
  contain no password; it is injected from those variables.
- `DATABASE_URL` (owner role `edxso`) is kept for migrations, admin bootstrap,
  the synthetic wallet top-up and backward-compatible rollback. Its password
  must match `POSTGRES_PASSWORD`.

## 3. Start the stack

Option A — automated deploy (builds images tagged with the commit, migrates, starts,
runs the smoke test):

```bash
bash infra/deploy.sh
```

Option B — plain Compose:

```bash
docker compose -f infra/docker-compose.yml --env-file .env up -d --build --scale worker=2
```

Ensure Windows line endings did not sneak into scripts (Git Bash):

```bash
git config core.autocrlf input
```

## 4. Verify

```bash
docker compose -f infra/docker-compose.yml --env-file .env ps
curl -s http://127.0.0.1:18080/healthz
curl -s http://127.0.0.1:18080/readyz
```

All services should be `healthy`. Then:

| What | URL |
| --- | --- |
| App (local) | <http://127.0.0.1:18080> |
| Grafana (admin / `GRAFANA_ADMIN_PASSWORD`) | <http://127.0.0.1:3000> → dashboard "EDXSO AI Studio — Operations" |
| Prometheus (targets, alerts) | <http://127.0.0.1:9090> |
| Alertmanager | <http://127.0.0.1:9093> |
| Alert chat (webhook sink) | <http://127.0.0.1:9000> |
| Pushgateway | <http://127.0.0.1:9091> |

Only the local web UI, monitoring UIs and webhook are published, all to `127.0.0.1`.
Postgres and Redis publish no ports and sit on an `internal: true` network.

Wait up to one minute for the synthetic check to log in as `SYNTHETIC_EMAIL` and click
Generate; `synthetic_generate_success` should become `1`.

```bash
curl -s http://127.0.0.1:9091/metrics | grep '^synthetic_'
```

## 5. Tests

Unit + integration tests (own database `edxso_test` and Redis DB 1; the Postgres user in
`.env` is a superuser for local dev only — the app connects as a restricted role, see
`docs/security.md`):

```bash
docker compose -f infra/docker-compose.yml --env-file .env --profile test run --rm tests
```

End-to-end smoke test against the running stack:

```bash
python tests/smoke.py
```

## 6. Optional: public access through Cloudflare Tunnel

1. In Cloudflare Zero Trust → Networks → Tunnels, create a tunnel named `edxso-1`.
2. Add public hostname `edxso-1.thedeploymentlab.app` (subdomain `edxso-1`,
   domain `thedeploymentlab.app`), service `http://web:80`.
3. Copy the tunnel token into `.env` as `CLOUDFLARE_TUNNEL_TOKEN=...`.
4. Start the tunnel through the deploy script so `IMAGE_TAG` is set:

   ```bash
   ENABLE_TUNNEL=true bash infra/deploy.sh
   ```

   For a tunnel-only restart while the stack is already deployed, set
   `IMAGE_TAG="$(cat infra/.deploy/current_tag)"` and use
   `docker compose ... --profile tunnel up -d --no-deps cloudflared`.
   Never run a bare `docker compose up` without `IMAGE_TAG`; it defaults to the
   stale `:dev` tag (see `docs/evidence/security/deployment-drift.txt`).

5. Add the one free rate-limiting rule on `/api/` (verified active: 250 blocks
   in Security Analytics; see `docs/security.md` F-05) and the free custom WAF
   rule for scanners/payloads (still pending, F-06 — Browser Integrity Check
   currently blocks sqlmap with 403 error 1010). Steps are in
   `docs/runbooks/cloudflare.md`.

Never expose ports 3000/9090/9093/9100/9000/9091 publicly, and never run the load test
through Cloudflare (it would trip the edge rate limit and load a shared service).

## 7. Stop and clean up

```bash
docker compose -f infra/docker-compose.yml --env-file .env down          # keep data
docker compose -f infra/docker-compose.yml --env-file .env down -v       # delete volumes
```

## 8. Troubleshooting

| Symptom | Check |
| --- | --- |
| `web` will not start on port 8080/18080 | Port blocked or in use → change `WEB_PORT` in `.env` |
| Worker/reconciler marked unhealthy right after start | Health check imports RQ; timeout is 15 s. Check `docker compose logs worker` for real errors |
| Synthetic alert `GenerateBroken` on first boot | Wait 3 minutes for first runs, then `docker compose logs synthetic` |
| Login fails with "Invalid email or password" | Register a new account in the UI; admin credentials come from `.env` |
| `deploy.sh` complains about `\r` | Ensure scripts are checked out with LF (`git config core.autocrlf input`, re-clone) |
| Grafana has no dashboard | Confirm `monitoring/grafana/dashboards/edxso-overview.json` is mounted; restart `grafana` |
