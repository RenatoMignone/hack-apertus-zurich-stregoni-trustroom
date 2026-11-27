#!/usr/bin/env bash
# Shares your «Good / Bad / Terribly bad answer» clicks (and the answer log) with the team on GitHub, branch `feedback`.
# Runs automatically every 5 minutes while the demo runs (started by start-demo.sh); nobody needs to call it.
# It never touches your checkout or your branches: the files are committed with git plumbing onto `feedback` only.
# Synthetic demo data; no access tokens are ever written to these files.
# Team summary: git fetch origin feedback && git show origin/feedback:feedback/<name>_feedback.jsonl, or
#   python3 src/eval/feedback_report.py <(git show origin/feedback:feedback/<name>_feedback.jsonl)
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"; cd "$ROOT" || exit 0
SRC="src/trustroom/data"
[ -s "$SRC/feedback.jsonl" ] || [ -s "$SRC/answers.jsonl" ] || exit 0
WHO="$(git config user.name | tr ' ' '_' | tr -cd '[:alnum:]_-')"; [ -n "$WHO" ] || WHO="$(whoami)"
git fetch -q origin feedback 2>/dev/null || true
PARENT="$(git rev-parse -q --verify origin/feedback 2>/dev/null || true)"
export GIT_INDEX_FILE="$(mktemp)"; trap 'rm -f "$GIT_INDEX_FILE"' EXIT
if [ -n "$PARENT" ]; then git read-tree "$PARENT"; else git read-tree --empty; fi
for f in feedback answers; do
  [ -s "$SRC/$f.jsonl" ] || continue
  blob="$(git hash-object -w "$SRC/$f.jsonl")"
  git update-index --add --cacheinfo 100644 "$blob" "feedback/${WHO}_${f}.jsonl"
done
TREE="$(git write-tree)"
if [ -n "$PARENT" ] && [ "$TREE" = "$(git rev-parse "$PARENT^{tree}")" ]; then exit 0; fi   # nothing new
COMMIT="$(git commit-tree "$TREE" ${PARENT:+-p "$PARENT"} -m "feedback from ${WHO} $(date '+%Y-%m-%d %H:%M')")"
git push -q origin "$COMMIT:refs/heads/feedback" 2>/dev/null && echo "feedback shared ($WHO)"
