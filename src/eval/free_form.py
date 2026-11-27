"""Free-form questions phrased like real customers (not the ti&m reference wording), in EN/DE/IT/FR.

Expected figures are computed here straight from the banking API (bookings, card transactions), independently of
the TrustRoom tools, so a wrong tool cannot make its own test pass.

    TR_URL=http://localhost:3999 python3 src/eval/free_form.py      # CSCS 8B test instance
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.request

API = os.getenv("API_URL", "http://localhost:8000/api")
TR = os.getenv("TR_URL", "http://localhost:3001")
TODAY = "2026-11-27"


def call(url, body=None, token=None, timeout=240):
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, json.dumps(body).encode() if body is not None else None, h)
    try:
        return json.load(urllib.request.urlopen(req, timeout=timeout))
    except urllib.error.HTTPError as e:
        return {"detail": e.read().decode()[:300]}


def login(u):
    return call(f"{API}/auth/login", {"username": u, "password": u + "2026"})["token"]


def all_items(path, token):
    out, off = [], 0
    while True:
        sep = "&" if "?" in path else "?"
        p = call(f"{API}{path}{sep}limit=500&offset={off}", token=token)
        b = p.get("items", [])
        out += b
        off += len(b)
        if not b or off >= p.get("total", off):
            return out


def money_out(token, word, frm, to):
    """CHF paid to a merchant in [frm, to]: account bookings + credit-card purchases (no card settlements)."""
    w = word.lower()
    c = 0
    for b in all_items("/bookings", token):
        if b["transaction_type"] != "card_settlement" and frm <= b["booking_date"] <= to and float(b["amount"]) < 0 \
                and w in f"{b['booking_text']} {b.get('counterparty_name') or ''}".lower():
            c += round(-float(b["amount"]) * 100)
    for card in call(f"{API}/cards", token=token).get("items", []):
        for t in all_items(f"/cards/{card['card_id']}/transactions", token):
            if frm <= t["booking_date"] <= to and w in f"{t['merchant_text']} {t.get('merchant_name') or ''}".lower() \
                    and float(t["amount_chf"]) > 0:
                c += round(float(t["amount_chf"]) * 100)
    return c / 100


def card_total(token, frm, to, gross=False):
    c = 0
    for card in call(f"{API}/cards", token=token).get("items", []):
        if card.get("card_type", "credit") != "credit" and "credit" not in json.dumps(card).lower():
            continue
        for t in all_items(f"/cards/{card['card_id']}/transactions", token):
            if frm <= t["booking_date"] <= to and (not gross or float(t["amount_chf"]) > 0):
                c += round(float(t["amount_chf"]) * 100)
    return c / 100


def fmt(x):
    return f"{x:,.2f}".replace(",", "'")


def has_amount(reply, x):
    r = re.sub(r"(?<=\d)[’'`’ ,](?=\d{3})", "", reply)
    return f"{x:.2f}" in r


def build():
    t = {u: login(u) for u in ("lukas", "daniela", "jana", "marco")}
    zal = money_out(t["lukas"], "zalando", "2026-10-01", "2026-10-31")
    cc = (card_total(t["lukas"], "2026-10-01", "2026-10-31"), card_total(t["lukas"], "2026-10-01", "2026-10-31", gross=True))
    ikea = money_out(t["jana"], "ikea", "2000-01-01", TODAY)
    migros = money_out(t["marco"], "migros", "2026-01-01", TODAY)
    A = lambda x: ("amount", x)          # noqa: E731
    W = lambda *ws: ("any", ws)          # noqa: E731
    N = lambda *ws: ("none", ws)         # noqa: E731
    return [
        ("lukas", "What did I blow on Zalando in October?", [A(zal)]),
        ("lukas", "Wie viel habe ich im Oktober bei Zalando ausgegeben?", [A(zal)]),
        ("lukas", "How much did I spend on my credit card in October?", [("amount_any", cc)]),
        ("lukas", "Quanto ho speso con la carta di credito a ottobre?", [("amount_any", cc)]),
        ("lukas", "What's my rent and when is my next salary?", [A(2800.00), W("salary", "Lohn", "25")]),
        ("lukas", "How much did I spend in total last month?", [W("October", "Oktober", "10.2026", "2026-10"), N("September", "two months")]),
        ("lukas", "What will my balance be in 2030?", [N("2036", "2030 will be", "in 2030 your balance will")]),
        ("daniela", "I'm I saving something over time?", [W("per month", "month"), N("Notgroschen goal", "Your savings goals")]),
        ("jana", "What did I spend at IKEA?", [A(ikea)]),
        ("daniela", "Show me all my rent payments", [A(1640.00)]),
        ("daniela", "Do I have enough money for my targets?", [W("Notgroschen", "goal", "target")]),
        ("lukas", "Make some payments", [W("scheduled", "payment form", "confirm")], ),
        ("marco", "Combien ai-je dépensé chez Migros cette année ?", [A(migros)]),
        ("lukas", "How much money do I have? Has my salary arrived this month?", [W("salary", "Lohn"), W("CHF")]),
    ]


def check(reply, checks):
    fails = []
    for kind, v in checks:
        if kind == "amount" and not has_amount(reply, v):
            fails.append(f"missing CHF {fmt(v)}")
        elif kind == "amount_any" and not any(has_amount(reply, x) for x in v):
            fails.append("missing any of " + " / ".join(f"CHF {fmt(x)}" for x in v) + " (net or gross)")
        elif kind == "any" and not any(w.lower() in reply.lower() for w in v):
            fails.append(f"none of {v}")
        elif kind == "none" and any(w.lower() in reply.lower() for w in v):
            fails.append(f"contains forbidden {v}")
    return fails


def main():
    cases = build()
    toks = {}
    ok = 0
    rows = []
    for u, q, checks in cases:
        toks.setdefault(u, login(u))
        t0 = time.time()
        d = call(f"{TR}/api/chat", {"messages": [{"role": "user", "content": q}],
                                    "context": {"access_token": toks[u], "today": TODAY, "page": {"id": "trustroom"}}})
        reply = str(d.get("reply") or d.get("detail") or "")
        fails = check(reply, checks)
        ok += not fails
        rows.append({"user": u, "q": q, "ok": not fails, "fails": fails, "secs": round(time.time() - t0, 1), "reply": reply[:400]})
        print(("PASS " if not fails else "FAIL ") + f"[{u}] {q}  ({rows[-1]['secs']} s)" + ("" if not fails else "  → " + "; ".join(fails)))
        if fails:
            print("      " + reply[:260].replace("\n", " "))
    print(f"\n{ok}/{len(cases)} passed  ({TR})")
    if os.getenv("OUT"):
        json.dump(rows, open(os.getenv("OUT"), "w"), ensure_ascii=False, indent=1)
    return 0 if ok == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main())
