"""Summarise the answer feedback of the TrustRoom (feedback.jsonl written by POST /api/feedback).

    python src/eval/feedback_report.py /data/feedback.jsonl            # counts + bad answers
    python src/eval/feedback_report.py feedback.jsonl --json > cases.json   # bad answers as draft eval cases

Also accepts the JSON downloaded from GET /api/feedback/export. A changed choice is a new line in the log:
only the latest rating per answer (customer, conversation, message) counts.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

LABELS = {"good": "Good answer", "bad": "Bad answer", "terrible": "Terribly bad answer"}


def load(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8")
    if text.lstrip().startswith("{") and '"exported_at"' in text[:2000]:
        try:
            return json.loads(text).get("feedback", [])   # export download
        except ValueError:
            pass
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            print(f"skipping line {n}: not JSON", file=sys.stderr)
    return out


def latest(records: list[dict]) -> list[dict]:
    by_answer: dict[tuple, dict] = {}
    for r in records:
        if r.get("rating") is None:
            continue
        key = (r.get("customer_id"), r.get("conversation_id"), r.get("message_id"))
        if key not in by_answer or str(r.get("ts")) >= str(by_answer[key].get("ts")):
            by_answer[key] = r
    return sorted(by_answer.values(), key=lambda r: str(r.get("ts")))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", type=Path, help="feedback.jsonl or an /api/feedback/export download")
    ap.add_argument("--json", action="store_true", help="print the bad / terribly bad answers as draft eval cases (JSON)")
    ap.add_argument("--all-clicks", action="store_true", help="count every click, not only the latest rating per answer")
    a = ap.parse_args()

    records = load(a.file)
    rated = [r for r in records if r.get("rating")] if a.all_clicks else latest(records)
    bad = [r for r in rated if r.get("rating") in ("bad", "terrible")]
    if a.json:
        cases = [{"id": f"fb-{r.get('conversation_id')}-{r.get('message_id')}", "rating": r.get("rating"),
                  "question": r.get("question"), "bad_answer": r.get("answer"),
                  "history": [m for m in (r.get("conversation") or [])[:-2]],
                  "tools": [{"tool": c.get("tool"), "args": c.get("args")} for c in r.get("tool_calls") or []],
                  "model": r.get("model"), "guardrail": r.get("guardrail"), "expected": None} for r in bad]
        json.dump(cases, sys.stdout, ensure_ascii=False, indent=2)
        print()
        return

    counts = Counter(r.get("rating") for r in rated)
    print(f"{a.file}: {len(records)} lines, {len(rated)} rated answers" + (" (every click)" if a.all_clicks else " (latest rating per answer)"))
    for k, label in LABELS.items():
        print(f"  {label:<22} {counts.get(k, 0):>4}")
    secs = [r["response_seconds"] for r in rated if isinstance(r.get("response_seconds"), (int, float))]
    if secs:
        secs.sort()
        print(f"  response time: median {secs[len(secs) // 2]:.1f} s, max {secs[-1]:.1f} s")
    if not bad:
        print("\nNo bad or terribly bad answers.")
        return
    print(f"\nBad / terribly bad answers ({len(bad)}), worst first:")
    for r in sorted(bad, key=lambda r: (r.get("rating") != "terrible", str(r.get("ts")))):
        tools = ", ".join(f"{c.get('tool')}({json.dumps(c.get('args'), ensure_ascii=False)})" for c in r.get("tool_calls") or []) or "none"
        g = r.get("guardrail") or {}
        print("\n" + "-" * 100)
        print(f"[{LABELS.get(r.get('rating'), r.get('rating'))}] {r.get('ts')}  customer {r.get('customer_id')}  "
              f"conversation {r.get('conversation_id')}  message {r.get('message_id')}  model {r.get('model')}  "
              f"{r.get('response_seconds')} s  guardrail {g.get('action')}/{g.get('rule')}")
        print(f"Q: {r.get('question')}")
        print(f"A: {r.get('answer')}")
        print(f"tools: {tools}")
        if r.get("blocks"):
            print("blocks: " + "; ".join(f"{b.get('kind')}: {b.get('title')}" for b in r["blocks"]))
        if r.get("comment"):
            print(f"comment: {r['comment']}")


if __name__ == "__main__":
    main()
