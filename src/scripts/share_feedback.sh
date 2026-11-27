#!/usr/bin/env bash
# Share your «Good / Bad / Terribly bad answer» clicks with the team via GitHub.
# Copies src/trustroom/data/feedback.jsonl (+ answers.jsonl) to src/eval/feedback/<you>_<date>.jsonl, commits and pushes.
# Synthetic demo data only; no access tokens are ever written to these files.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"; cd "$ROOT"
WHO="$(git config user.name | tr ' ' '_' | tr -cd '[:alnum:]_-')"; [ -n "$WHO" ] || WHO="$(whoami)"
DAY="$(date +%Y-%m-%d)"
SRC="src/trustroom/data"; DST="src/eval/feedback"; mkdir -p "$DST"
[ -s "$SRC/feedback.jsonl" ] || { echo "No feedback yet ($SRC/feedback.jsonl is empty): click Good/Bad under some answers first."; exit 1; }
cp "$SRC/feedback.jsonl" "$DST/${WHO}_${DAY}_feedback.jsonl"
[ -s "$SRC/answers.jsonl" ] && cp "$SRC/answers.jsonl" "$DST/${WHO}_${DAY}_answers.jsonl"
git pull -q --rebase origin main || true
git add "$DST/${WHO}_${DAY}"_*.jsonl
git commit -qm "feedback from ${WHO} (${DAY})" || { echo "Nothing new to share."; exit 0; }
git push -q origin HEAD:main && echo "Shared: $DST/${WHO}_${DAY}_feedback.jsonl  →  python3 src/eval/feedback_report.py $DST/*_feedback.jsonl"
