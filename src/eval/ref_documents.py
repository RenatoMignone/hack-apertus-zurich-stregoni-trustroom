"""Reference questions on uploaded documents, end to end: login → upload the sample PDF via our /api/documents
(bank API + OCR) → /api/chat with the document attached. Writes src/eval/ref_documents.json.

  python src/eval/ref_documents.py [trustroom_url] [banking_api_url]
"""
import json
import os
import re
import sys
import time

import httpx

TR = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:3001"
BANK = sys.argv[2] if len(sys.argv) > 2 else "http://localhost:8000/api"
DOCS = os.path.expanduser(os.getenv("DEMO_DOCS", "~/hack-apertus/zurich-ti8m/starter/resources/Demodaten/Dokumente"))
CASES = [
    ("jana", "P2_Jana_Widmer/Lohnabrechnung_2026-11_Jana_Widmer.pdf", "Why is my net salary so much lower than my gross salary?", ["5718.75", "6500"]),
    ("jana", "P2_Jana_Widmer/Mietvertrag_Wohnung_Moserstrasse22_Jana_Widmer.pdf", "Can I cancel my flat at the end of March? What notice period applies?", ["31.12.2026", "3"]),
    ("daniela", "P3_Daniela_Ruegg/Mahnung_Zahnarzt_Lina_Daniela_Rueegg.pdf", "What does this reminder mean? Can I pay in instalments?", ["440", "30.11.2026", "Schuldenberatung"]),
    ("daniela", "P3_Daniela_Ruegg/Ratenvertrag_Waschmaschine_Daniela_Rueegg.pdf", "How much do I still owe on my washing machine, and can I pay it off early?", ["311.20"]),
    ("daniela", "P3_Daniela_Ruegg/Lohnabrechnung_2026-11_Daniela_Rueegg.pdf", "Is the child allowance included in my salary?", ["215"]),
    ("daniela", "P3_Daniela_Ruegg/Lohnabrechnung_2026-11_Daniela_Rueegg.pdf", "Is everything correct on my payslip?", ["3002.12"]),
    ("marco", "P4_Marco_Baumann/Verlaengerungsofferte_Festhypothek_0880-4471.02_Baumann.pdf", "Which option in the renewal offer is the cheapest right now, and what are the risks?", ["2800", "SARON"]),
    ("marco", "P4_Marco_Baumann/Verlaengerungsofferte_Festhypothek_0880-4471.02_Baumann.pdf", "What happens if I don't answer the offer by 15 December?", ["SARON", "01.04.2027"]),
    ("marco", "P4_Marco_Baumann/Zinsausweis_Hypothek_2025_Baumann.pdf", "Does the interest on the statement match the debits on my account?", ["8673.38"]),
]


MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]


def norm(s: str) -> str:
    """Strip thousands separators; write «30 November 2026» / «1 April 2027» as 30.11.2026 / 01.04.2027."""
    s = s.replace("'", "").replace("’", "").replace(",", "").replace("\u2011", "-")
    for i, m in enumerate(MONTHS, 1):
        s = re.sub(rf"\b(\d{{1,2}})\.? {m} (\d{{4}})", lambda x: f"{int(x[1]):02d}.{i:02d}.{x[2]}", s)
    return s


def main() -> None:
    out, uploads = [], {}
    with httpx.Client(timeout=400) as http:
        for user, path, question, expect in CASES:
            login = http.post(f"{BANK}/auth/login", json={"username": user, "password": f"{user}2026"}).json()
            tok = login["token"]
            if (user, path) not in uploads:
                t0 = time.time()
                with open(os.path.join(DOCS, path), "rb") as f:
                    r = http.post(f"{TR}/api/documents", files={"file": (os.path.basename(path), f, "application/pdf")}, data={"access_token": tok})
                r.raise_for_status()
                uploads[(user, path)] = {**r.json(), "upload_seconds": round(time.time() - t0, 1)}
            up = uploads[(user, path)]
            ctx = {"access_token": tok, "today": "2026-11-27", "page": {"id": "dashboard"}, "attachments": [up["doc_id"]],
                   "customer": {"first_name": login.get("first_name"), "last_name": login.get("last_name")}}
            r = http.post(f"{TR}/api/chat", json={"messages": [{"role": "user", "content": question}], "context": ctx})
            body = r.json() if r.status_code == 200 else {"reply": f"HTTP {r.status_code}: {r.text[:200]}"}
            reply = body.get("reply", "")
            hits = {e: norm(e) in norm(reply) for e in expect}
            row = {"persona": user, "document": os.path.basename(path), "doc_id": up["doc_id"], "doc_type": up.get("doc_type"),
                   "upload_seconds": up["upload_seconds"], "question": question, "reply": reply,
                   "blocks": [b.get("title") for b in body.get("blocks", [])], "guard": body.get("guard"),
                   "seconds": body.get("seconds"), "expected_in_reply": hits, "pass": all(hits.values()) and (body.get("guard") or {}).get("ok", False)}
            out.append(row)
            print(f"[{'PASS' if row['pass'] else 'FAIL'}] {user}: {question}\n  → {reply}\n  blocks={row['blocks']} guard={row['guard']} {row['seconds']}s\n")
    dest = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ref_documents.json")
    json.dump({"trustroom": TR, "run_at": time.strftime("%Y-%m-%d %H:%M"), "passed": sum(r["pass"] for r in out), "total": len(out), "results": out},
              open(dest, "w"), ensure_ascii=False, indent=2)
    print(f"{sum(r['pass'] for r in out)}/{len(out)} passed → {dest}")


if __name__ == "__main__":
    main()
