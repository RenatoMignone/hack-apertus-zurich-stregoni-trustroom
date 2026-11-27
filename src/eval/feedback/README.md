# Team feedback
The Good/Bad/Terribly bad clicks of everyone are shared automatically (every 5 minutes while start-demo runs) to the GitHub branch `feedback`, folder `feedback/`.
Summary: `git fetch origin feedback && git worktree add /tmp/fb origin/feedback && python3 src/eval/feedback_report.py /tmp/fb/feedback/*_feedback.jsonl`
