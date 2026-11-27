#!/usr/bin/env bash
# macOS: double-click in Finder. Updates to the latest main and starts OUR TrustRoom.
cd "$(dirname "$0")/.." || exit 1
git checkout main && git pull --ff-only origin main
bash src/start-demo.sh
echo; read -n 1 -s -r -p "Press any key to close"
