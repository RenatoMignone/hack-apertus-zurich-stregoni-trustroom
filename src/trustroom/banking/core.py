"""Shared runtime helpers of the TrustRoom: rule-based spending categories, the base tool contract (tools.json),
the base search/aggregate tools and the output number guard (every number in an answer must appear in a tool
result). Pure functions; everything is computed in code from the customer's ledger, no model is involved."""
import datetime as dt, json, os, re

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = json.load(open(os.path.join(HERE, "tools.json")))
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
    for cat, kws in KW_FALLBACK:   # merchant-type words, only when no specific rule matched (keeps earlier results stable)
        if any(k in text for k in kws): return cat
    return "Sonstiges"


# Merchant-type words for card purchases abroad and shops without a specific rule (checked after KW).
KW_FALLBACK = [
    ("Restaurant & Ausgang", ["ramen", "burger", "kebap", "kebab", "taberna", "osteria", "starbucks", "shake shack", "in-n-out", "dishoom",
                              "kantine", "xampanyet", "lido", "pathe", "pathé", "kino", "cinema", "berghain", "bistro", "brasserie", "sushi"]),
    ("Mobilität", ["gas station", "fuel", "tankstelle", "chevron", "metro", "tram", "mvg", "tmb ", "carris", "taxi", "parking", "parkhaus"]),
    ("Freizeit & Ferien", ["hotel", "tickets", "palace", "museum", "modern", "national park", "skipass", "sagrada", "bergoase", "airbnb", "booking.com"]),
    ("Lebensmittel", ["market", "tesco", "albert heijn", "pingo doce", "vassilopoulos", "whole foods", "viktualienmarkt", "supermarket", "spar "]),
    ("Shopping", ["etsy", "amazon", "aliexpress", "blacksocks", "target", "uniqlo", "jelmoli", "dussmann", "zalando", "galaxus", "digitec", "h&m", "zara"]),
    ("Abos & Telekom", ["strava", "spotify", "netflix", "apple.com", "google"]),
]

# ---------------------------------------------------------------- tools (executed in code)
# generic words the model adds to a search term («Zalando purchases») that never appear in booking texts
STOP = set("""purchase purchases purchased payment payments paid pay spending spend spent transaction transactions booking bookings
order orders buy bought shopping shop at from to the my all of in on for and with costs cost bills bill
kauf käufe einkauf einkäufe einkaufen zahlung zahlungen ausgaben buchung buchungen bei von für meine alle
acquisti acquisto pagamenti pagamento spese spesa transazioni da di per i miei tutti
achats achat paiements paiement dépenses transactions chez de pour mes tous""".split())


def _match(b, q):
    if not q:
        return True
    hay = (b["booking_text"] + " " + b["counterparty_name"]).lower()
    words = [w for w in re.findall(r"[\wäöüéèàç&'.+-]+", q.lower()) if w not in STOP] or q.lower().split()
    return all(w in hay for w in words)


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

# ---------------------------------------------------------------- faithfulness
# dates are not amounts: «31.10.2026», «2026-10-31», «10/2026», «1. Oktober», and also a German/Swiss day.month. without a
# year («vom 1.10. bis 31.10.»: never after «CHF»/«Fr.») and the first day of a range («1.–31. Oktober»)
DATE_RE = re.compile(r"\b\d{1,2}\.\s?\d{1,2}\.\s?\d{2,4}\b|\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{4}\b|(?<![\d'’.,])\b\d{1,2}\.\s?(?=[A-ZÄÖÜa-zäöüéû])|"
                     r"(?<!CHF )(?<!Fr\. )(?<![\d'’.,])\b(?:0?[1-9]|[12]\d|3[01])\.\s?(?:0?[1-9]|1[0-2])\.(?!\d)|"
                     r"(?<![\d'’.,])\b\d{1,2}\.\s?(?=[–-]\s?\d{1,2}\.)")
# thousands separators in every Swiss/European spelling: 1'234.50 · 1’234.50 · 1ʼ234.50 · 1 234,50 (also narrow/no-break
# spaces) · 1,234.50 · 1.234,50 (de/it/fr «decimal comma») · 1.234.567
_SEP = "'’ʼ‘´`    "
NUM_RE = re.compile(r"(?<![\w.])-?\d{1,3}(?:\.\d{3})+,\d{1,2}(?!\d)|(?<![\w.])-?\d{1,3}(?:\.\d{3}){2,}(?![\d,])|"
                    r"(?<![\w.])-?\d{1,3}(?:[" + _SEP + r",]\d{3})+(?:[.,]\d{1,2})?|(?<![\w.])-?\d+(?:[.,]\d{1,2})?")

def numbers(s):
    s = DATE_RE.sub(" ", s or "")
    out = []
    for m in NUM_RE.findall(s):
        x = re.sub("[" + _SEP + "]", "", m)
        if re.fullmatch(r"-?\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?", x) and ("," in x or x.count(".") >= 2):
            x = x.replace(".", "")   # 1.234,50 / 1.234.567: the dots group thousands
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
