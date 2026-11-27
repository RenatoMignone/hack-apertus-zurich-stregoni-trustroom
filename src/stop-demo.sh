#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/../starter"
exec docker compose -f docker-compose.yml -f ../src/compose.trustroom.yml --profile example down
