#!/usr/bin/env bash
# Load test: 50 k6 VUs, each with its own account and one generation job.
#   before: 2 workers
#   after:  25 workers
# Results and environment details are written to docs/evidence/loadtest/.
#
# Usage: bash scripts/run_loadtest.sh [before|after|both]
# Requirements: k6 on PATH (or K6=/path/to/k6), stack running via deploy.sh.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
COMPOSE_FILE="$ROOT/infra/docker-compose.yml"
ENV_FILE="$ROOT/.env"
COMPOSE=(docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE")
K6="${K6:-k6}"
USERS="${USERS:-50}"
BASE_URL="${BASE_URL:-http://127.0.0.1:18080}"
PROM="${PROM:-http://127.0.0.1:9090}"
OUT="$ROOT/docs/evidence/loadtest"
MODE="${1:-both}"
mkdir -p "$OUT"

# Use the image tag that was actually deployed, not the compose default.
if [[ -z "${IMAGE_TAG:-}" && -f "$ROOT/infra/.deploy/current_tag" ]]; then
  IMAGE_TAG="$(cat "$ROOT/infra/.deploy/current_tag")"
  export IMAGE_TAG
fi
echo "==> Using IMAGE_TAG=${IMAGE_TAG:-dev}"

if ! command -v "$K6" >/dev/null 2>&1; then
  echo "k6 not found (set K6=/path/to/k6)" >&2
  exit 1
fi

record_env() {
  local name="$1"
  {
    echo "label=$name"
    echo "utc_started=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    echo "users=$USERS"
    echo "workers=$2"
    echo "k6_version=$("$K6" version 2>&1 | head -n 1)"
    echo "docker_version=$(docker version --format '{{.Server.Version}}' 2>/dev/null || true)"
    echo "compose_version=$(docker compose version 2>/dev/null || true)"
    if command -v powershell.exe >/dev/null 2>&1; then
      powershell.exe -NoProfile -Command "(Get-CimInstance Win32_Processor | Select-Object -First 1 | ForEach-Object { 'cpu=' + \$_.Name.Trim() + ' cores=' + \$_.NumberOfCores + ' threads=' + \$_.NumberOfLogicalProcessors }); (Get-CimInstance Win32_ComputerSystem | ForEach-Object { 'ram_gb=' + [math]::Round(\$_.TotalPhysicalMemory/1GB,1) }); (Get-CimInstance Win32_OperatingSystem | ForEach-Object { 'os=' + \$_.Caption + ' ' + \$_.Version })" 2>/dev/null | tr -d '\r'
    fi
    docker info --format 'docker_cpus={{.NCPU}} docker_mem_bytes={{.MemTotal}}' 2>/dev/null || true
    echo "work_seconds=$(grep -E '^WORK_MIN_SECONDS=' "$ENV_FILE" | cut -d= -f2)-$(grep -E '^WORK_MAX_SECONDS=' "$ENV_FILE" | cut -d= -f2)"
  } >"$OUT/${name}-environment.txt"
  cat "$OUT/${name}-environment.txt"
}

scale_workers() {
  local count="$1"
  echo "==> Scaling workers to $count"
  "${COMPOSE[@]}" up -d --no-deps --scale "worker=${count}" worker >/dev/null
  for _ in $(seq 1 60); do
    local live
    live="$(curl -fsS "$PROM/api/v1/query" --data-urlencode 'query=edxso_live_workers' | python -c "import sys,json; r=json.load(sys.stdin)['data']['result']; print(int(float(r[0]['value'][1])) if r else 0)" 2>/dev/null || echo 0)"
    if [[ "$live" == "$count" ]]; then
      echo "    live workers = $live"
      return 0
    fi
    sleep 3
  done
  echo "Workers did not reach $count (last live=$live)" >&2
  return 1
}

max_over() {
  local query="$1" range="$2"
  curl -fsS "$PROM/api/v1/query" --data-urlencode "query=max_over_time(${query}[${range}m])" |
    python -c "import sys,json; r=json.load(sys.stdin)['data']['result']; print(r[0]['value'][1] if r else 'n/a')" 2>/dev/null || echo n/a
}

run_once() {
  local name="$1" workers="$2" range="$3"
  scale_workers "$workers"
  record_env "$name" "$workers"
  echo "==> Running k6 ($name, workers=$workers, users=$USERS) at $(date -u +%H:%M:%SZ)"
  local start_epoch end_epoch
  start_epoch="$(date -u +%s)"
  K6_SUMMARY_EXPORT="$OUT/${name}-summary.json" \
    "$K6" run --quiet --summary-export "$OUT/${name}-summary.json" \
      -e "BASE_URL=$BASE_URL" -e "USERS=$USERS" "$ROOT/tests/k6/generate_load.js" \
      >"$OUT/${name}-k6-output.txt" 2>&1 || {
        echo "k6 run failed; see $OUT/${name}-k6-output.txt" >&2
        tail -n 30 "$OUT/${name}-k6-output.txt" >&2
        return 1
      }
  end_epoch="$(date -u +%s)"
  {
    echo "utc_finished=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    echo "wall_seconds=$((end_epoch - start_epoch))"
    echo "peak_postgres_queued=$(max_over edxso_queued_jobs "$range")"
    echo "peak_rq_queue_length=$(max_over edxso_queue_length_rq "$range")"
    echo "peak_running=$(max_over edxso_running_jobs "$range")"
  } >>"$OUT/${name}-environment.txt"
  echo "==> Finished $name in $((end_epoch - start_epoch)) s"
  tail -n 4 "$OUT/${name}-environment.txt"
}

case "$MODE" in
  before) run_once before 2 40 ;;
  after) run_once after 25 15 ;;
  both)
    run_once before 2 40
    run_once after 25 15
    ;;
  *) echo "usage: $0 [before|after|both]" >&2; exit 2 ;;
esac
echo "==> Load test evidence in $OUT"
