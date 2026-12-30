#!/usr/bin/env bash
# Incident-alert demo: deploy a web bundle that calls http://localhost:8000
# (the postmortem failure), measure how long until the GenerateBroken alert
# fires and reaches the chat webhook, then restore the working web image and
# measure how long until it resolves.
#
# Usage: bash scripts/demo_broken_bundle.sh
# Output: timeline on stdout, alert snapshots in docs/evidence/alert-demo/
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
COMPOSE_FILE="$ROOT/infra/docker-compose.yml"
OVERRIDE_FILE="$ROOT/infra/broken-localhost-demo.yml"
ENV_FILE="$ROOT/.env"
COMPOSE=(docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE")
PROM="http://127.0.0.1:9090"
SINK="http://127.0.0.1:9000"
EVIDENCE="$ROOT/docs/evidence/alert-demo"
mkdir -p "$EVIDENCE"

now_iso() { date -u +"%Y-%m-%dT%H:%M:%SZ"; }
now_epoch() { date -u +%s; }

CURRENT_TAG="$(cat "$ROOT/infra/.deploy/current_tag" 2>/dev/null || true)"
if [[ -z "$CURRENT_TAG" ]]; then
  echo "No infra/.deploy/current_tag; run infra/deploy.sh first." >&2
  exit 1
fi

# --- 1. Build the deliberately broken bundle in a temp context --------------
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/web"
cp "$ROOT/web/nginx.conf" "$ROOT/web/index.html" "$ROOT/web/style.css" "$TMP/web/"
sed 's|const API = "/api";|const API = "http://localhost:8000/api";|' "$ROOT/web/app.js" >"$TMP/web/app.js"
if ! grep -q 'http://localhost:8000/api' "$TMP/web/app.js"; then
  echo "Failed to create broken bundle (API constant moved?)" >&2
  exit 1
fi
cp "$ROOT/web/Dockerfile" "$TMP/web/Dockerfile"
echo "==> Building edxso-web:broken-localhost-demo"
docker build -q -f "$TMP/web/Dockerfile" -t edxso-web:broken-localhost-demo "$TMP" >/dev/null

# --- 2. Deploy broken web and wait for the alert ----------------------------
echo "==> Deploying broken web at $(now_iso)"
BROKEN_AT="$(now_epoch)"
"${COMPOSE[@]}" -f "$OVERRIDE_FILE" up -d --no-deps web >/dev/null

fired=0
for _ in $(seq 1 60); do
  sleep 10
  prom_state="$(curl -fsS "$PROM/api/v1/alerts" | python -c "import sys,json; d=json.load(sys.stdin)['data']['alerts']; print(next((a['state'] for a in d if a['labels'].get('alertname')=='GenerateBroken'),'inactive'))" 2>/dev/null || echo unknown)"
  sink_state="$(curl -fsS "$SINK/alerts" | python -c "import sys,json; d=json.load(sys.stdin); print(next((a['status'] for a in reversed(d) if a['labels'].get('alertname')=='GenerateBroken'),'none'))" 2>/dev/null || echo unknown)"
  elapsed=$(( $(now_epoch) - BROKEN_AT ))
  echo "[$elapsed s] prometheus=$prom_state chat_webhook=$sink_state"
  if [[ "$prom_state" == "firing" && "$sink_state" == "firing" ]]; then
    fired=1
    break
  fi
done
FIRED_AT="$(now_epoch)"
if [[ "$fired" -eq 1 ]]; then
  echo "==> ALERT FIRED in $((FIRED_AT - BROKEN_AT)) s after the broken deploy"
  curl -fsS "$PROM/api/v1/alerts" >"$EVIDENCE/prometheus-alerts-firing.json"
  curl -fsS "$SINK/alerts" >"$EVIDENCE/chat-webhook-firing.json"
else
  echo "!! Alert did not fire within 600 s" >&2
  cp "$EVIDENCE/chat-webhook-firing.json" "$EVIDENCE/chat-webhook-firing.failed.json" 2>/dev/null || true
fi

# --- 3. Restore the working web image and wait for resolution ---------------
echo "==> Restoring working web (tag $CURRENT_TAG) at $(now_iso)"
RESTORED_AT="$(now_epoch)"
IMAGE_TAG="$CURRENT_TAG" "${COMPOSE[@]}" up -d --no-deps web >/dev/null

resolved=0
for _ in $(seq 1 40); do
  sleep 10
  prom_state="$(curl -fsS "$PROM/api/v1/alerts" | python -c "import sys,json; d=json.load(sys.stdin)['data']['alerts']; print(next((a['state'] for a in d if a['labels'].get('alertname')=='GenerateBroken'),'inactive'))" 2>/dev/null || echo unknown)"
  sink_state="$(curl -fsS "$SINK/alerts" | python -c "import sys,json; d=json.load(sys.stdin); print(next((a['status'] for a in reversed(d) if a['labels'].get('alertname')=='GenerateBroken'),'none'))" 2>/dev/null || echo unknown)"
  elapsed=$(( $(now_epoch) - RESTORED_AT ))
  echo "[$elapsed s after restore] prometheus=$prom_state last_chat_status=$sink_state"
  if [[ "$prom_state" == "inactive" && "$sink_state" == "resolved" ]]; then
    resolved=1
    break
  fi
done
RESOLVED_AT="$(now_epoch)"
if [[ "$resolved" -eq 1 ]]; then
  echo "==> ALERT RESOLVED $((RESOLVED_AT - RESTORED_AT)) s after restoring the good image"
  curl -fsS "$PROM/api/v1/alerts" >"$EVIDENCE/prometheus-alerts-resolved.json"
  curl -fsS "$SINK/alerts" >"$EVIDENCE/chat-webhook-resolved.json"
else
  echo "!! Alert did not resolve within 400 s" >&2
fi

cat >"$EVIDENCE/timeline.txt" <<EOF
broken_deployed_at=$(date -u -d "@$BROKEN_AT" +"%Y-%m-%dT%H:%M:%SZ")
alert_fired_at=$(date -u -d "@$FIRED_AT" +"%Y-%m-%dT%H:%M:%SZ")
time_to_fire_seconds=$((FIRED_AT - BROKEN_AT))
restored_at=$(date -u -d "@$RESTORED_AT" +"%Y-%m-%dT%H:%M:%SZ")
alert_resolved_at=$(date -u -d "@$RESOLVED_AT" +"%Y-%m-%dT%H:%M:%SZ")
time_to_resolve_seconds=$((RESOLVED_AT - RESTORED_AT))
fired=$fired
resolved=$resolved
EOF
echo "==> Evidence saved in $EVIDENCE"
[[ "$fired" -eq 1 && "$resolved" -eq 1 ]]
