#!/usr/bin/env bash
# Pull the latest code on the VPS, rebuild, and verify. If the smoke test
# fails, roll back to the commit that was running before.
# Run on the server (GitHub Actions calls it over SSH).
# Usage: scripts/redeploy.sh [commit]   (default: latest origin/main)

set -euo pipefail

APP_DIR="${APP_DIR:-$HOME/pulsewatch}"
cd "$APP_DIR"
# shellcheck disable=SC1091
source .env  # for DOMAIN

# Both can be overridden, e.g. to rehearse a deploy against a test server.
COMPOSE="${COMPOSE:-docker compose -f docker-compose.prod.yml}"
SMOKE_URL="${SMOKE_URL:-https://${DOMAIN}}"

TARGET="${1:-origin/main}"

previous=$(git rev-parse HEAD)
git fetch origin main
git reset --hard "$TARGET"
current=$(git rev-parse HEAD)
echo "deploying ${previous:0:7} -> ${current:0:7}"

# `up -d --build` only recreates containers whose image or config changed,
# so unchanged services (and their data) keep running.
$COMPOSE up -d --build

if scripts/smoke-test.sh "$SMOKE_URL"; then
  echo "deploy ok: ${current:0:7}"
  docker image prune -f >/dev/null
  exit 0
fi

echo "smoke test failed, rolling back to ${previous:0:7}" >&2
# Show errors from the failed version (probe logs would drown them out).
$COMPOSE logs --no-log-prefix --tail=500 pulsewatch 2>&1 \
  | grep -E 'ERROR|CRITICAL|Traceback' | tail -20 >&2 || true

git reset --hard "$previous"
$COMPOSE up -d --build

# Verify the rollback too: a rollback that doesn't work needs a human now.
if scripts/smoke-test.sh "$SMOKE_URL"; then
  echo "rollback ok: running ${previous:0:7} again; ${current:0:7} was NOT deployed" >&2
else
  echo "ROLLBACK FAILED: site may be down, see RUNBOOK.md (PulsewatchUnreachable)" >&2
fi
exit 1
