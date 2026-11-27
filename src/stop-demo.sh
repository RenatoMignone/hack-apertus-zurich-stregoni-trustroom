#!/usr/bin/env bash
set -euo pipefail

pkill -f share_feedback_loop >/dev/null 2>&1 || true   # feedback upload loop of earlier start-demo.sh versions
cd "$(dirname "$0")/../starter"
exec docker compose -f docker-compose.yml -f ../src/compose.trustroom.yml --profile example down
