"""Traceability coverage: how many answers have a link behind EVERY CHF figure, and how many blocks carry booking IDs.

Runs the questions of questions.yaml (all 4 personas) against a running TrustRoom and reads `figure_links` and the
blocks of each /api/chat response. An answer without any CHF figure is counted separately (nothing to trace).

    python3 src/eval/trace_coverage.py --tr http://localhost:3992 --workers 6
    python3 src/eval/trace_coverage.py --tr http://localhost:3992 --persona lukas --json out.json
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import re
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_eval import ROOT, TODAY, load_cases  # noqa: E402

DATE = re.compile(r"\b\d{1,2}\.\s?\d{1,2}\.\s?\d{2,4}\b|\b\d{4}-\d{2}-\d{2}\b")
CHF_FIG = re.compile(r"(?:CHF|Fr\.)\s*-?\d[\d'’]*(?:\.\d{1,2})?|-?\d[\d'’]*(?:\.\d{1,2})?\s*(?:CHF|Fr\.)", re.I)
NUM = re.compile(r"\d[\d'’]*(?:\.\d{1,2})?")
SKIP_BLOCKS = {"advisor", "download"}


def chf_figures(text: str) -> list[tuple[int, int]]:
    """Spans of the number part of every «CHF 1'234.50» / «1'234.50 CHF» in the text (dates masked)."""
    masked = DATE.sub(lambda m: " " * len(m.group(0)), text or "")
    out = []
    for m in CHF_FIG.finditer(masked):
        n = NUM.search(m.group(0))
        if n:
            out.append((m.start() + n.start(), m.start() + n.end()))
    return out


def ask(case: dict, base: str, bank_url: str) -> dict:
    p = case["persona"]
    with httpx.Client(base_url=base, timeout=400) as tr, httpx.Client(base_url=bank_url, timeout=30) as bank:
        token = bank.post("/auth/login", json={"username": p, "password": f"{p}2026"}).json()["token"]
        atts = []
        for up in ([case["upload"]] if isinstance(case.get("upload"), str) else case.get("upload") or []):
            with open(ROOT / up, "rb") as f:
                r = tr.post("/api/documents", files={"file": (Path(up).name, f, "application/pdf")}, data={"access_token": token})
            r.raise_for_status()
            atts.append(r.json()["doc_id"])
        ctx = {"access_token": token, "today": TODAY, "page": {"id": "dashboard"}, **({"attachments": atts} if atts else {})}
        msgs, conv, body = [], None, {}
        for q in case.get("turns") or [case["question"]]:
            msgs.append({"role": "user", "content": q})
            r = tr.post("/api/chat", json={"messages": msgs, "context": ctx, "conversation_id": conv})
            body = r.json() if r.status_code == 200 else {"reply": "", "error": r.status_code}
            msgs.append({"role": "assistant", "content": body.get("reply") or ""})
            conv = body.get("conversation_id")
    reply, links = body.get("reply") or "", body.get("figure_links") or []
    spans = [(l["start"], l["end"]) for l in links if isinstance(l.get("start"), int) and (l.get("ids") or l.get("source") == "document")]
    figs = chf_figures(reply)
    linked = [f for f in figs if any(s < f[1] and f[0] < e for s, e in spans)]
    blocks = [b for b in body.get("blocks") or [] if b.get("kind") not in SKIP_BLOCKS]
    return {"id": case["id"], "persona": p, "reply": reply, "chf_figures": len(figs), "linked": len(linked),
            "unlinked": [reply[a:b] for a, b in figs if (a, b) not in linked],
            "blocks": len(blocks), "blocks_with_ids": sum(1 for b in blocks if b.get("booking_ids")),
            "blocks_without_ids": [f"{b.get('kind')}:{b.get('title')}" for b in blocks if not b.get("booking_ids")]}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tr", default="http://localhost:3001")
    ap.add_argument("--bank", default="http://localhost:8000/api")
    ap.add_argument("--persona", action="append")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--json", help="write every answer's coverage here")
    a = ap.parse_args()
    cases = [c for c in load_cases() if not a.persona or c["persona"] in a.persona]
    with cf.ThreadPoolExecutor(max_workers=a.workers) as ex:
        rs = list(ex.map(lambda c: ask(c, a.tr, a.bank), cases))
    with_figs = [r for r in rs if r["chf_figures"]]
    full = [r for r in with_figs if r["linked"] == r["chf_figures"]]
    nf, nl = sum(r["chf_figures"] for r in rs), sum(r["linked"] for r in rs)
    nb, nbi = sum(r["blocks"] for r in rs), sum(r["blocks_with_ids"] for r in rs)
    pct = lambda x, y: f"{100 * x / y:.0f} %" if y else "n/a"   # noqa: E731
    print(f"{len(rs)} answers, {len(with_figs)} with CHF figures")
    print(f"answers with EVERY CHF figure linked: {len(full)}/{len(with_figs)} ({pct(len(full), len(with_figs))})")
    print(f"CHF figures linked: {nl}/{nf} ({pct(nl, nf)})")
    print(f"blocks with booking IDs: {nbi}/{nb} ({pct(nbi, nb)})")
    missing: dict[str, int] = {}
    for r in rs:
        for b in r["blocks_without_ids"]:
            missing[b] = missing.get(b, 0) + 1
    if missing:
        print("blocks without IDs:", "; ".join(f"{k} ×{v}" for k, v in sorted(missing.items(), key=lambda x: -x[1])[:15]))
    if a.json:
        Path(a.json).write_text(json.dumps(rs, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
