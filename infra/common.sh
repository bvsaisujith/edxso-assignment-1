#!/usr/bin/env bash
# Shared helpers for deploy.sh and rollback.sh. Source this file, do not run it.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
COMPOSE_FILE="$ROOT/infra/docker-compose.yml"
ENV_FILE="$ROOT/.env"
STATE_DIR="$ROOT/infra/.deploy"
COMPOSE=(docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE")
mkdir -p "$STATE_DIR"

# Read a key from .env without executing it as shell code.
env_value() {
  local key="$1" default="${2:-}" line
  line="$(grep -E "^${key}=" "$ENV_FILE" 2>/dev/null | tail -n 1 || true)"
  if [[ -z "$line" ]]; then
    printf '%s' "$default"
  else
    printf '%s' "${line#*=}" | tr -d '\r'
  fi
}

WEB_PORT="${WEB_PORT:-$(env_value WEB_PORT 18080)}"
BASE_URL="${BASE_URL:-http://127.0.0.1:${WEB_PORT}}"
WORKER_REPLICAS="${WORKER_REPLICAS:-$(env_value WORKER_REPLICAS 2)}"
ENABLE_TUNNEL="${ENABLE_TUNNEL:-false}"

wait_for_ready() {
  local attempts="${1:-60}" i
  for ((i = 1; i <= attempts; i++)); do
    if curl -fsS --max-time 3 "${BASE_URL}/readyz" >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  return 1
}

run_smoke() {
  local py
  if command -v python >/dev/null 2>&1; then
    py=python
  elif command -v python3 >/dev/null 2>&1; then
    py=python3
  else
    echo "python is required on the host to run tests/smoke.py" >&2
    return 1
  fi
  BASE_URL="$BASE_URL" "$py" "$ROOT/tests/smoke.py"
}

# Start the stack with a specific image tag. Compose interpolates ${IMAGE_TAG}.
up_stack() {
  local tag="$1"
  local args=(up -d --remove-orphans --scale "worker=${WORKER_REPLICAS}")
  if [[ "$ENABLE_TUNNEL" == "true" ]]; then
    args=(--profile tunnel "${args[@]}")
  fi
  IMAGE_TAG="$tag" "${COMPOSE[@]}" "${args[@]}"
}

image_exists() {
  docker image inspect "edxso-app:$1" >/dev/null 2>&1
}
