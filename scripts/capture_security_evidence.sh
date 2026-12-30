#!/usr/bin/env bash
# Capture Task 6 HTTP + database access-control evidence for one stack version.
# Run once against the baseline image ("before") and again after deploying the
# hardened image ("after"):
#
#   bash scripts/capture_security_evidence.sh before
#   bash scripts/capture_security_evidence.sh after
#
# Writes:
#   docs/evidence/scraping/<label>.json
#   docs/evidence/security/<label>-db-access.json
set -euo pipefail

LABEL="${1:-}"
if [[ "$LABEL" != "before" && "$LABEL" != "after" ]]; then
  echo "usage: $0 before|after" >&2
  exit 2
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
BASE_URL="${BASE_URL:-http://127.0.0.1:18080}"
API_CONTAINER="${API_CONTAINER:-edxso-api-1}"
OUT_SCRAPING="$ROOT/docs/evidence/scraping/${LABEL}.json"
OUT_DB="$ROOT/docs/evidence/security/${LABEL}-db-access.json"
mkdir -p "$(dirname "$OUT_SCRAPING")" "$(dirname "$OUT_DB")"

PY="$ROOT/.venv/Scripts/python.exe"
if [[ ! -x "$PY" ]]; then
  PY="$(command -v python3 || command -v python)"
fi

echo "==> [$LABEL] HTTP scraping probe against $BASE_URL"
(
  cd "$ROOT"
  "$PY" tests/scraping/scrape_http.py --base-url "$BASE_URL" --out "$OUT_SCRAPING" >/dev/null
)
grep -E '"(defended|read_429_count|generate_rate_limited|read_rate_limited|page_size_capped)"' "$OUT_SCRAPING" || true

echo "==> [$LABEL] Database access probe inside $API_CONTAINER"
MSYS_NO_PATHCONV=1 docker cp "$ROOT/scripts/security_evidence.py" "${API_CONTAINER}:/tmp/security_evidence.py" >/dev/null
MSYS_NO_PATHCONV=1 docker exec -e PYTHONPATH=/app "$API_CONTAINER" python /tmp/security_evidence.py >"$OUT_DB"
grep -E '"(role|rls_enforced|api_role_least_privilege)"' "$OUT_DB" || true

echo "==> saved $OUT_SCRAPING"
echo "==> saved $OUT_DB"
