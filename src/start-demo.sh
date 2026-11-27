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
cd "$ROOT/starter"
docker compose --profile example stop example-trustroom >/dev/null 2>&1 || true
docker compose -f docker-compose.yml -f ../src/compose.trustroom.yml up -d --build banking-api banking-frontend mcp-server ocr trustroom
for i in $(seq 1 30); do curl -fs http://localhost:3001/api/health >/dev/null && break; sleep 2; done
echo "== TrustRoom: $(curl -fs http://localhost:3001/api/health || echo 'not answering, see: docker logs starter-trustroom-1')"
echo "== open http://localhost:8090  (lukas/lukas2026, jana/jana2026, daniela/daniela2026, marco/marco2026) → TrustRoom, reload with Cmd+Shift+R"
command -v open >/dev/null && open http://localhost:8090 || true
