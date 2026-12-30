#!/usr/bin/env bash
# Build images tagged with the Git commit, migrate, start, smoke test.
# If the smoke test fails, restore the previous tag.
#
# Usage: infra/deploy.sh [tag]
# Environment: WORKER_REPLICAS (default 2), ENABLE_TUNNEL=true to start cloudflared,
#              BASE_URL, SMOKE_TIMEOUT.
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Missing $ENV_FILE. Copy .env.example to .env and fill in the values." >&2
  exit 1
fi
if [[ ! -f "$ROOT/tests/smoke.py" ]]; then
  echo "Missing tests/smoke.py" >&2
  exit 1
fi

TAG="${1:-$(git -C "$ROOT" rev-parse --short=12 HEAD)}"
PREVIOUS=""
if [[ -f "$STATE_DIR/current_tag" ]]; then
  PREVIOUS="$(cat "$STATE_DIR/current_tag")"
fi

echo "==> Deploy tag: $TAG (current: ${PREVIOUS:-none}, worker replicas: $WORKER_REPLICAS)"

export IMAGE_TAG="$TAG"

echo "==> Building images tagged $TAG"
"${COMPOSE[@]}" build api web exporter alert-sink synthetic

echo "==> Ensuring Postgres and Redis are running"
"${COMPOSE[@]}" up -d postgres redis

echo "==> Applying migrations (backward compatible)"
"${COMPOSE[@]}" run --rm api python -m app.migrate

echo "==> Starting stack"
up_stack "$TAG"

echo "==> Waiting for readiness at $BASE_URL"
SMOKE_OK=0
if wait_for_ready 90 && run_smoke; then
  SMOKE_OK=1
fi

if [[ "$SMOKE_OK" -eq 1 ]]; then
  if [[ -n "$PREVIOUS" && "$PREVIOUS" != "$TAG" ]]; then
    printf '%s\n' "$PREVIOUS" >"$STATE_DIR/previous_tag"
  fi
  printf '%s\n' "$TAG" >"$STATE_DIR/current_tag"
  echo "==> Deploy succeeded: $TAG"
  exit 0
fi

echo "==> Smoke test failed for tag $TAG" >&2
if [[ -n "$PREVIOUS" && "$PREVIOUS" != "$TAG" ]] && image_exists "$PREVIOUS"; then
  echo "==> Rolling back to previous tag $PREVIOUS" >&2
  up_stack "$PREVIOUS"
  if wait_for_ready 60 && run_smoke; then
    echo "==> Rolled back to $PREVIOUS (current_tag stays $PREVIOUS)" >&2
  else
    echo "==> Rollback started but its smoke test also failed; manual attention needed" >&2
  fi
else
  echo "==> No usable previous image to roll back to; stack left for inspection" >&2
fi
exit 1
