#!/usr/bin/env bash
# One command to run OUR TrustRoom inside ti&m's mock e-banking (not ti&m's example TrustRoom).
#   bash src/start-demo.sh          # from the repo root
# Stops ti&m's example TrustRoom, builds our container and points the e-banking at it.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
echo "== code: $(git rev-parse --abbrev-ref HEAD) @ $(git log --oneline -1)"
ENV="$ROOT/src/trustroom/.env"
if [ ! -f "$ENV" ]; then
  cp "$ROOT/src/trustroom/.env.example" "$ENV"
  echo "!! created src/trustroom/.env from the example: set LLM_BASE_URL / LLM_NAME / LLM_API_KEY (CSCS gateway) and run again"
  exit 1
fi
if ! grep -q '^LLM_API_KEY=..' "$ENV"; then
  echo "!! src/trustroom/.env has no LLM_API_KEY: paste the team's Keera key after LLM_API_KEY= and run again"; exit 1
fi
command -v docker >/dev/null || { echo "!! Docker is not installed or not running (start Docker Desktop)"; exit 1; }
docker info >/dev/null 2>&1 || { echo "!! Docker is not running: start Docker Desktop (or colima start) and run again"; exit 1; }
V=$(docker compose version --short 2>/dev/null | sed 's/^v//')
case "$V" in 1.*|2.[0-9].*|2.1[0-9].*|2.2[0-3].*|"") echo "!! docker compose $V is too old (need 2.24+): update Docker Desktop"; exit 1;; esac
cd "$ROOT/starter"
docker compose --profile example stop example-trustroom >/dev/null 2>&1 || true
docker compose -f docker-compose.yml -f ../src/compose.trustroom.yml up -d --build banking-api banking-frontend mcp-server ocr trustroom
for i in $(seq 1 30); do curl -fs http://localhost:3001/api/health >/dev/null && break; sleep 2; done
echo "== TrustRoom: $(curl -fs http://localhost:3001/api/health || echo 'not answering, see: docker logs starter-trustroom-1')"
# permanent dashboard widgets (bills calendar, subscription tracker) for the demo customers
(python3 "$ROOT/src/scripts/setup_dashboards.py" || python "$ROOT/src/scripts/setup_dashboards.py") || true
echo "== open http://localhost:8090  (lukas/lukas2026, jana/jana2026, daniela/daniela2026, marco/marco2026) → TrustRoom, reload with Cmd+Shift+R"
command -v open >/dev/null && open http://localhost:8090 || true
# share the Good/Bad answer clicks with the team every 5 minutes (branch «feedback» on GitHub; never touches your checkout)
if ! pgrep -f "share_feedback_loop" >/dev/null 2>&1; then
  nohup bash -c 'exec -a share_feedback_loop bash -c "while true; do bash \"'"$ROOT"'/src/scripts/share_feedback.sh\" >/dev/null 2>&1; sleep 300; done"' >/dev/null 2>&1 &
  echo "== feedback clicks are shared automatically every 5 minutes (GitHub branch «feedback»)"
fi
