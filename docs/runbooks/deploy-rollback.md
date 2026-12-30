# Deploy and rollback runbook

## Model

- Every release is an image tag equal to the short Git commit (`git rev-parse --short=12 HEAD`):
  `edxso-app:<tag>`, `edxso-web:<tag>`, `edxso-exporter:<tag>`, `edxso-alert-sink:<tag>`,
  `edxso-synthetic:<tag>`.
- `infra/deploy.sh [tag]` builds the images for the tag, starts Postgres/Redis, applies
  migrations (backward compatible, additive only), starts the stack (including monitoring
  and the synthetic check, optionally the Cloudflare tunnel), then runs
  `tests/smoke.py` against the local Nginx port.
- If readiness or the smoke test fails and a previous tag exists locally, `deploy.sh`
  automatically switches the stack back to the previous tag and re-runs the smoke test.
  It exits non-zero either way; `infra/.deploy/current_tag` is updated only on success.
- `infra/.deploy/current_tag` and `infra/.deploy/previous_tag` record what is deployed.
  They are local state and ignored by Git.
- Rollback does not restore the database because migrations are backward compatible
  (new columns are nullable/defaulted, new tables are additive, old code ignores them).

## Prerequisites

- Docker Engine / Docker Desktop with Compose v2 and at least 8 GB RAM.
- Bash (Git Bash on Windows is fine), `curl`, and Python 3.10+ on the host for the smoke test.
- `.env` present at the repository root (copy from `.env.example`).
- Ports 18080, 3000, 9090, 9093, 9091, 9000, 9100 free on loopback only.

## Deploy a new version

```bash
git checkout <release-branch>
git pull --ff-only
bash infra/deploy.sh
```

What you should see:

```text
==> Deploy tag: <tag> (current: <old>, worker replicas: 2)
==> Building images tagged <tag>
==> Ensuring Postgres and Redis are running
==> Applying migrations (backward compatible)
==> Starting stack
==> Waiting for readiness at http://127.0.0.1:18080
smoke: registered synthetic user
smoke: job <id> accepted; waiting up to 150s
smoke: PASS job succeeded attempt=1 balance 100 -> 90
==> Deploy succeeded: <tag>
```

Useful overrides:

| Variable | Default | Purpose |
| --- | --- | --- |
| `WORKER_REPLICAS` | `2` (from `.env`) | Worker count for the deploy (load test uses 25) |
| `ENABLE_TUNNEL` | `false` | Set `true` to start the `cloudflared` service via the `tunnel` profile |
| `BASE_URL` | `http://127.0.0.1:$WEB_PORT` | Where readiness and smoke run |
| `SMOKE_TIMEOUT` | `150` | Seconds the smoke test waits for the job to finish |

Passing an explicit tag (`bash infra/deploy.sh <old-tag>`) re-deploys that image tag.

## Demonstrate the automatic rollback

`deploy.sh` rolls back when the smoke test fails. To test the path safely, deploy a
deliberately failing build on a throwaway tag, or temporarily force smoke failure by
setting `BASE_URL` to a closed port. The simplest reproducible check:

```bash
# Record what is current.
cat infra/.deploy/current_tag

# Break the worker for the deploy, so the smoke job fails after 3 attempts (~4 minutes),
# or use SMOKE_TIMEOUT=5 to fail fast.
FAIL_RATE=1.0 SMOKE_TIMEOUT=5 bash infra/deploy.sh rollback-demo || true

# deploy.sh restores the previous tag automatically; confirm:
cat infra/.deploy/current_tag
```

Note: `FAIL_RATE` is forwarded to the worker only when exported in the environment of
`deploy.sh`; without it the smoker accepts a refunded failure as a pass (`job failed ...
and cost nothing`), so use `SMOKE_TIMEOUT=5` or a deliberately broken image to force the
rollback path.

## Manual rollback

Roll back to the previous tag recorded by the last deploy:

```bash
bash infra/rollback.sh
```

Or to a specific tag:

```bash
bash infra/rollback.sh <tag>
```

`rollback.sh` switches every app image to `<tag>`, waits for `/readyz`, runs the smoke
test, and updates `.deploy/current_tag`/`.deploy/previous_tag` on success.

If the stack is broken, capture evidence first:

```bash
docker compose -f infra/docker-compose.yml --env-file .env ps
docker compose -f infra/docker-compose.yml --env-file .env logs --tail 200 > /tmp/failed-deploy.log
```

## Database migrations

- Migrations live in `app/migrations/` and run automatically at deploy and API startup
  (idempotent, recorded in `schema_migrations`).
- Rules for new migrations: additive only; never drop or rename a column in the same
  release that stops using it; add a new column with a default or backfill before making
  it `NOT NULL`; keep old code working against the new schema so a rollback needs no
  database restore.
- To apply migrations manually:

  ```bash
  docker compose -f infra/docker-compose.yml --env-file .env run --rm api python -m app.migrate
  ```

## Post-deploy verification

```bash
curl -s http://127.0.0.1:18080/readyz
curl -s http://127.0.0.1:18080/healthz
curl -s http://127.0.0.1:9100/metrics | grep -E '^edxso_(live_workers|queue_length_rq|reconciler)'
docker compose -f infra/docker-compose.yml --env-file .env ps
```

- Grafana <http://127.0.0.1:3000> → dashboard **EDXSO AI Studio — Operations**.
- Synthetic check turns `synthetic_generate_success` to 1 within one minute.
- No firing alerts at <http://127.0.0.1:9090/alerts>.
