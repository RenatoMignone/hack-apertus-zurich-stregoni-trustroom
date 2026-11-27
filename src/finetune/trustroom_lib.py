"""Shared code for the TrustRoom fine-tuning data and evaluation.
Everything that counts as a label is computed here, in code, from the ti&m demo CSVs:
tool implementations (search/aggregate/accounts/upcoming/standing orders/loans/documents/widgets),
rule-based categories, date-phrase resolution and the number-faithfulness check.
No closed model is involved anywhere."""
import csv, datetime as dt, json, os, re, subprocess
from functools import lru_cache

D = os.environ.get("DEMO", os.path.expanduser("~/hack-apertus/zurich-ti8m/starter/resources/Demodaten"))
HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = json.load(open(os.path.join(HERE, "tools.json")))
PERSONAS = {"lukas": "P1_Lukas_Meier", "jana": "P2_Jana_Widmer", "daniela": "P3_Daniela_Ruegg", "marco": "P4_Marco_Baumann"}
DEMO_TODAY = dt.date(2026, 11, 27)
CATS = ["Lebensmittel", "Restaurant & Ausgang", "Mobilität", "Wohnen & Nebenkosten", "Gesundheit", "Versicherungen",
        "Kinder & Familie", "Freizeit & Ferien", "Shopping", "Abos & Telekom", "Steuern & Gebühren", "Sparen & Übertrag",
        "Einkommen", "Bargeld", "Kredite & Leasing", "Spenden", "Sonstiges"]

# ---------------------------------------------------------------- categories (code labels)
KW = [  # order matters: first match wins
    ("Sparen & Übertrag", ["sparkonto", "vorsorgekonto", "säule 3a", "depot 0", "übertrag", "privatkonto"]),
    ("Kredite & Leasing", ["leasing", "ratenwerk", "ratenvertrag", "klarna", "darlehen", "hypothekarzins", "amortisation"]),
    ("Spenden", ["glückskette", "berghilfe"]),
    ("Restaurant & Ausgang", ["uber eats", "restaurant", "take away", "mensa", "tibits", "café", "cafe", "kafi", "bar ", "bar versus", "pizzeria",
                              "trattoria", "ristorante", "gelateria", "eiscafé", "mcdonald", "holy cow", "uber eats", "smood",
                              "foodtruck", "seebeiz", "the bird", "crêperie", "glacier", "taverna", "bistrot", "sous le pont",
                              "kapitel bollwerk", "nooch", "kaufleuten", "clouds", "bierhalle", "rössli", "gasthof", "gerolds", "kraut & kunst", "sumup", "sq *", "hiltl", "selecta"]),
    ("Lebensmittel", ["migros", "coop", "denner", "lidl", "aldi", "volg", "bäckerei", "too good to go", "conad", "sklavenitis",
                      "carrefour", "leclerc", "super u", "intermarch", "despar", "pam", "rewe", "edeka", "panificio", "fournos",
                      "boulangerie", "migrolino", "k kiosk", "7-eleven", "sigma"]),
    ("Versicherungen", ["versicherung", "krankenkasse", "assura", "helsana", "kpt", "mythen", "mobiliar", "axa", "sanitas", "kautionplus"]),
    ("Gesundheit", ["apotheke", "pharmacy", "drogerie", "dm drogerie", "zahnarzt", "praxis", "physiotherapie", "kieferorthop",
                    "dermatologie", "kinderarzt", "fielmann", "amavita", "dropa"]),
    ("Steuern & Gebühren", ["steuer", "serafe", "demo bank", "kartenservice", "strassenverkehrsamt", "universität bern"]),
    ("Abos & Telekom", ["swisscom", "salt mobile", "sunrise", "wingo", "lebara", "spotify", "netflix", "disney", "icloud",
                        "chatgpt", "nzz", "tamedia", "dropbox"]),
    ("Wohnen & Nebenkosten", ["wohnbau", "immobilien", "liegenschaft", "miete", "wohnbaugenossenschaft", "ekz", "elektrizität",
                              "stadtwerk", "energie wasser", "werke und gebühren", "haustechnik", "gartenbau", "malerei",
                              "schreinerei", "elektro brunner", "zügelhilfe", "florian hug"]),
    ("Kinder & Familie", ["kita", "betreuung", "schule wädenswil", "musikschule", "schwimmschule", "kinderturnen",
                          "franz carl weber", "peppers kids", "junioren", "skischule", "kinder"]),
    ("Mobilität", ["sbb", "zvv", "libero", "parkingpay", "bernmobil", "mobility", "easyride", "supercharger", "swisscharge",
                   "ionity", "socar", "avia", "migrol", "eni", "q8", "aral", "totalenergies", "garage", "velo", "trenitalia",
                   "tgv", "ratp", "interrail", "easyjet", "moby lines", "ferries", "uber", "shell", "parkhaus", "bp "]),
    ("Freizeit & Ferien", ["fitness", "kletterhalle", "booking.com", "hostel", "ostello", "camping", "rooms ", "ferienwohnung",
                           "bergbahnen", "europa-park", "alpamare", "zoo", "kino", "ticketcorner", "gurtenfestival", "musée",
                           "reka", "strandbad", "masseria", "segeln", "sprachschule", "lenzerheide", "fc wiedikon", "fotografie"]),
    ("Shopping", ["galaxus", "digitec", "zalando", "h&m", "c&a", "manor", "globus", "loeb", "vinted", "ricardo", "dosenbach",
                  "brockenhaus", "media markt", "brack", "office world", "apple", "orell füssli", "decathlon", "ikea", "micasa",
                  "jumbo", "hornbach", "obi", "fust", "salon", "microspot", "interdiscount"]),
]

def categorize(b):
    t = b["transaction_type"]; amt = float(b["amount"])
    text = (b["counterparty_name"] + " | " + b["booking_text"]).lower()
    if t in ("salary", "dividend") or (t == "interest" and amt > 0): return "Einkommen"
    if t in ("account_transfer", "securities_buy"): return "Sparen & Übertrag"
    if t == "atm": return "Bargeld"
    if t in ("loan_interest", "loan_amortisation"): return "Kredite & Leasing"
    if t == "fee": return "Steuern & Gebühren"
    if amt > 0 and t in ("incoming_transfer", "twint_p2p", "standing_order"):
        return "Sparen & Übertrag" if any(k in text for k in ("übertrag", "dauerauftrag von", "säule 3a")) else "Einkommen"
    for cat, kws in KW:
        if any(k in text for k in kws): return cat
    return "Sonstiges"

# ---------------------------------------------------------------- data
def _rows(p, f): return list(csv.DictReader(open(f"{D}/Daten_CSV/{p}/{f}", encoding="utf-8")))

@lru_cache(None)
def persona(key):
    p = PERSONAS[key]
    cust = _rows(p, "customer.csv")[0]
    acc = _rows(p, "accounts.csv")
    bk = []
    for b in _rows(p, "bookings.csv"):
        if b["transaction_type"] == "card_settlement": continue  # replaced by the card purchases below
        b = dict(b); b["category"] = categorize(b); bk.append(b)
    for c in _rows(p, "card_transactions.csv"):
        b = {"booking_id": c["card_transaction_id"], "account_id": c["card_id"], "booking_date": c["booking_date"],
             "amount": str(-float(c["amount_chf"])), "booking_text": "Kreditkarte " + c["merchant_text"],
             "counterparty_name": c["merchant_name"], "transaction_type": "credit_card", "balance_after": ""}
        b["category"] = categorize(b); bk.append(b)
    bk.sort(key=lambda b: (b["booking_date"], b["booking_id"]))
    raw = _rows(p, "bookings.csv")
    return {"key": key, "folder": p, "customer": cust, "accounts": acc, "bookings": bk, "raw_bookings": raw,
            "upcoming": _rows(p, "upcoming_payments.csv"), "standing": _rows(p, "standing_orders.csv"),
            "loans": _rows(p, "loans.csv"), "docs": documents(p)}

@lru_cache(None)
def documents(p):
    out = {}
    folder = f"{D}/Dokumente/{p}"
    for i, f in enumerate(sorted(os.listdir(folder)) if os.path.isdir(folder) else []):
        if not f.endswith(".pdf"): continue
        txt = subprocess.run(["pdftotext", "-layout", f"{folder}/{f}", "-"], capture_output=True, text=True).stdout
        txt = re.sub(r"[ \t]{2,}", "  ", "\n".join(l.rstrip() for l in txt.splitlines() if l.strip()))
        out[f"DOC-{i + 1}"] = {"file": f, "title": f.rsplit(".", 1)[0].replace("_", " "), "text": txt[:2400]}
    return out

# ---------------------------------------------------------------- tools (executed in code)
def _match(b, q):
    if not q: return True
    hay = (b["booking_text"] + " " + b["counterparty_name"]).lower()
    return all(w in hay for w in q.lower().split())

def _filter(P, today, a):
    f = a.get("date_from") or "0000-00-00"; t = min(a.get("date_to") or "9999-12-31", today.isoformat())
    out = []
    for b in P["bookings"]:
        d = b["booking_date"]; amt = float(b["amount"])
        if not (f <= d <= t): continue
        if a.get("account_id") and b["account_id"] != a["account_id"]: continue
        if a.get("direction") == "debit" and amt >= 0: continue
        if a.get("direction") == "credit" and amt <= 0: continue
        if a.get("category") and b["category"] != a["category"]: continue
        if not _match(b, a.get("q")): continue
        out.append(b)
    return out

def _bk(b): return {"date": b["booking_date"], "amount": round(float(b["amount"]), 2), "text": b["booking_text"][:70],
                    "counterparty": b["counterparty_name"], "account": b["account_id"], "category": b["category"]}

def run_tool(P, today, name, a):
    a = a or {}
    if name == "search_bookings":
        hits = _filter(P, today, a)
        return {"count": len(hits), "bookings": [_bk(b) for b in reversed(hits[-15:])]}
    if name == "aggregate_bookings":
        hits = _filter(P, today, a)
        if a.get("direction") == "debit" and not a.get("category"):
            hits = [b for b in hits if b["category"] != "Sparen & Übertrag"]
        g = a.get("group_by") or "none"
        tot = round(sum(float(b["amount"]) for b in hits), 2)
        key = {"label": "total_spent" if a.get("direction") == "debit" else "total_received" if a.get("direction") == "credit" else "net_total"}
        res = {key["label"]: abs(tot) if a.get("direction") else tot, "count": len(hits),
               "date_from": a.get("date_from"), "date_to": min(a.get("date_to") or "9999", today.isoformat())}
        if g != "none":
            k = {"category": "category", "counterparty": "counterparty_name", "account": "account_id"}.get(g)
            grp = {}
            for b in hits:
                kk = b["booking_date"][:7] if g == "month" else b[k]
                s = grp.setdefault(kk, [0.0, 0]); s[0] += float(b["amount"]); s[1] += 1
            items = [{"key": kk, "total": round(abs(v[0]) if a.get("direction") else v[0], 2), "count": v[1]} for kk, v in grp.items()]
            items.sort(key=(lambda x: x["key"]) if g == "month" else (lambda x: -abs(x["total"])))
            res["groups"] = items[:12]
        return res
    if name == "get_accounts":
        last = {}
        for b in P["raw_bookings"]:
            if b["booking_date"] <= today.isoformat(): last[b["account_id"]] = float(b["balance_after"])
        accs = [{"account_id": x["account_id"], "name": x["name"], "type": x["type"],
                 "balance": round(last.get(x["account_id"], float(x["opening_balance"])), 2), "purpose": x["purpose"],
                 **({"savings_goal": x["savings_goal"]} if x["savings_goal"] else {})} for x in P["accounts"]]
        return {"as_of": today.isoformat(), "accounts": accs, "total_balance": round(sum(x["balance"] for x in accs), 2)}
    if name == "get_upcoming_payments":
        f = a.get("date_from") or today.isoformat(); t = a.get("date_to") or "9999"
        it = [{"due_date": u["due_date"], "payee": u["payee_name"], "amount": float(u["amount"]), "type": u["type"],
               "description": u["description"][:80], "account": u["debit_account_id"]} for u in P["upcoming"]
              if f <= u["due_date"] <= t and (not a.get("account_id") or u["debit_account_id"] == a["account_id"])]
        return {"count": len(it), "total": round(sum(x["amount"] for x in it), 2), "payments": it[:20]}
    if name == "get_standing_orders":
        return {"standing_orders": [{"id": s["standing_order_id"], "payee": s["payee_name"], "amount": float(s["amount"]),
                                     "frequency": s["frequency"], "next_execution": s["next_execution_date"],
                                     "message": s["message"][:90], "end_date": s["end_date"] or None}
                                    for s in P["standing"] if s["status"] == "active"]}
    if name == "get_loans":
        keep = ["loan_id", "product", "number", "rank", "balance", "start_date", "maturity_date", "rate_type", "interest_rate",
                "next_interest_date", "property_name", "remarks"]
        return {"loans": [{k: (float(l[k]) if k in ("balance", "interest_rate") else l[k]) for k in keep if l[k] != ""} for l in P["loans"]]}
    if name == "read_document":
        d = P["docs"].get(a.get("doc_id", ""))
        return {"doc_id": a.get("doc_id"), "title": d["title"], "text": d["text"]} if d else {"error": "unknown doc_id"}
    if name == "create_widget":
        return {"status": "created", "widget_id": "W-" + str(abs(hash(json.dumps(a, sort_keys=True))) % 9000 + 1000),
                "type": a.get("type"), "title": a.get("title")}
    return {"error": f"unknown tool {name}"}

def dumps(x): return json.dumps(x, ensure_ascii=False, separators=(",", ":"))

# ---------------------------------------------------------------- system prompt
WD = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]
def system_prompt(P, today, with_docs=True):
    c = P["customer"]
    acc = "; ".join(f"{a['account_id']} {a['name']}" for a in P["accounts"])
    docs = "; ".join(f"{k} {v['title']}" for k, v in P["docs"].items()) if with_docs and P["docs"] else "keine"
    return (f"Du bist der TrustRoom-Assistent im E-Banking der ti&m Demo Bank. Heute ist {WD[today.weekday()]}, "
            f"{today:%d.%m.%Y} ({today.isoformat()}). Kunde: {c['first_name']} {c['last_name']}. Konten: {acc}. "
            f"Hochgeladene Dokumente: {docs}.\n"
            "Regeln: Hole Kundendaten immer über die Werkzeuge. Nenne nur Zahlen, die exakt in den Werkzeug-Ergebnissen stehen; "
            "rechne nie selbst (Summen über aggregate_bookings). Antworte in der Sprache des Kunden, kurz, freundlich und einfühlsam. "
            "Keine Anlageberatung, keine Werbung für Kredite, keine Zahlungen ausführen.")

# ---------------------------------------------------------------- faithfulness
DATE_RE = re.compile(r"\b\d{1,2}\.\s?\d{1,2}\.\s?\d{2,4}\b|\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{4}\b|(?<![\d'’.,])\b\d{1,2}\.\s?(?=[A-ZÄÖÜa-zäöüéû])")
NUM_RE = re.compile(r"(?<![\w.])-?\d{1,3}(?:['’ ,]\d{3})+(?:[.,]\d{1,2})?|(?<![\w.])-?\d+(?:[.,]\d{1,2})?")

def numbers(s):
    s = DATE_RE.sub(" ", s or "")
    out = []
    for m in NUM_RE.findall(s):
        x = m.replace("'", "").replace("’", "").replace(" ", "")
        if re.search(r",\d{1,2}$", x): x = x.replace(",", ".")
        x = x.replace(",", "")
        try: out.append(float(x))
        except ValueError: pass
    return out

def unfaithful_numbers(answer, sources):
    """Numbers in the answer that appear in none of the sources (tool results, question). Years, small counts and
    day numbers (<= 31) are tolerated."""
    allowed = set()
    for s in sources:
        for n in numbers(s): allowed.add(round(abs(n), 2))
    bad = []
    for n in numbers(answer):
        v = round(abs(n), 2)
        if v in allowed or (v.is_integer() and (v <= 31 or 1990 <= v <= 2035)): continue
        bad.append(n)
    return bad
