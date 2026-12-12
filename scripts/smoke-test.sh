#!/usr/bin/env bash
# Smoke test a running pulsewatch stack through nginx.
# Usage: scripts/smoke-test.sh [base_url]     (default http://localhost)
# Exits non-zero on the first failed check, so CI and redeploy.sh can react.

set -euo pipefail

BASE_URL="${1:-http://localhost}"
fail() { echo "FAIL: $*" >&2; exit 1; }

# The stack may still be starting: wait up to 60 s for /healthz.
echo "waiting for $BASE_URL/healthz ..."
for i in $(seq 1 30); do
  if curl -fsS --max-time 3 "$BASE_URL/healthz" >/dev/null 2>&1; then
    break
  fi
  [[ "$i" == 30 ]] && fail "/healthz never became healthy"
  sleep 2
done
echo "ok   /healthz"

code=$(curl -s -o /dev/null -w '%{http_code}' "$BASE_URL/")
[[ "$code" == 200 ]] || fail "status page returned $code"
echo "ok   / (status page)"

status=$(curl -fsS "$BASE_URL/status") || fail "/status request failed"
count=$(echo "$status" | python3 -c 'import json,sys; print(len(json.load(sys.stdin)))') \
  || fail "/status is not valid JSON"
(( count > 0 )) || fail "/status lists no targets"
echo "ok   /status ($count targets)"

code=$(curl -s -o /dev/null -w '%{http_code}' "$BASE_URL/metrics")
[[ "$code" == 403 ]] || fail "/metrics should be blocked by nginx, got $code"
echo "ok   /metrics blocked from outside"

code=$(curl -s -o /dev/null -w '%{http_code}' "$BASE_URL/grafana/api/health")
[[ "$code" == 200 ]] || fail "grafana returned $code"
echo "ok   /grafana"

echo "all smoke tests passed"
