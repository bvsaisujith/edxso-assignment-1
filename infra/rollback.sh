#!/usr/bin/env bash
# Roll back to a previously deployed image tag (default: the previous tag).
# Migrations are backward compatible, so no database restore is needed.
#
# Usage: infra/rollback.sh [tag]
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/common.sh"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Missing $ENV_FILE." >&2
  exit 1
fi

TARGET="${1:-}"
if [[ -z "$TARGET" && -f "$STATE_DIR/previous_tag" ]]; then
  TARGET="$(cat "$STATE_DIR/previous_tag")"
fi
if [[ -z "$TARGET" ]]; then
  echo "No rollback target. Pass a tag: infra/rollback.sh <tag>" >&2
  exit 1
fi
if ! image_exists "$TARGET"; then
  echo "Image edxso-app:$TARGET is not available locally." >&2
  exit 1
fi

CURRENT=""
if [[ -f "$STATE_DIR/current_tag" ]]; then
  CURRENT="$(cat "$STATE_DIR/current_tag")"
fi

echo "==> Rolling back from ${CURRENT:-unknown} to $TARGET (worker replicas: $WORKER_REPLICAS)"
up_stack "$TARGET"

echo "==> Waiting for readiness at $BASE_URL"
if ! wait_for_ready 60; then
  echo "Readiness failed after rollback" >&2
  exit 1
fi

if ! run_smoke; then
  echo "Smoke test failed after rollback" >&2
  exit 1
fi

if [[ -n "$CURRENT" && "$CURRENT" != "$TARGET" ]]; then
  printf '%s\n' "$CURRENT" >"$STATE_DIR/previous_tag"
fi
printf '%s\n' "$TARGET" >"$STATE_DIR/current_tag"
echo "==> Rollback complete: $TARGET"
