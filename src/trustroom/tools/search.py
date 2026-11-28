"""find_bookings: one general search-and-sum over the customer's bookings AND credit-card purchases.

Free text is matched against booking text, counterparty and category, with multilingual synonyms for the
everyday concepts customers ask about («groceries / Lebensmittel / spesa / courses» → the supermarkets;
«electricity / Strom / corrente / électricité» → the electricity works; riding, rent, insurance, doctor,
dentist, orthodontist, cash, childcare, pillar 3a …). Optional exact amount (± 0.50), amount range, period,
direction, account (ID, name or type: «house savings», «3a», «youth account») and card.

Spending totals use the same definition as the monthly spending chart: net of refunds, transfers between own
accounts, securities, card settlement and amortisation excluded. Accounts are resolved by name or type, so the
customer is never asked for an internal ID."""

from __future__ import annotations

import re

from trustroom.banking import analytics as A
from trustroom.banking.core import STOP
from trustroom.banking.ledger import Ledger

REFUND_TEXT = re.compile(r"rückerstattung|retoure|gutschrift retour|rückvergütung|remboursement|rimborso|refund", re.I)

# concept: (customer words in en/de/gsw/it/fr, words that appear in Swiss booking texts / categories)
CONCEPTS = {
    "groceries": (r"grocer\w*|food shopping|supermarket\w*|lebensmittel\w*|einkäufe im|wocheneinkauf|poschte|kommissione|"
                  r"\bspesa\b|alimentari|supermercat\w*|\bcourses\b|épicerie|supermarché\w*|alimentation",
                  ["migros", "coop", "denner", "aldi", "lidl", "volg", "spar", "landi", "manor food"]),
    "electricity": (r"electricity|power bill|\bpower\b|\bstrom\w*|elektrizität|elettricità|\bcorrente\b|\bluce\b|électricité|\bcourant\b|\benergy\b|energie",
                    ["strom", "elektrizit", "ekz", "ewz", "energie", "stadtwerk", "bkw", "ckw", "axpo", "groupe e", "romande energie", "aet", "ew"]),
    "riding": (r"\bridin\w*|\bhorse\w*|\breit\w*|pferd\w*|equitazion\w*|cavall\w*|équitation|\bcheva\w*",
               ["reit", "pferd", "equit", "ranch", "cavall", "cheval"]),
    "climbing": (r"climb\w*|boulder\w*|kletter\w*|arrampic\w*|escalade", ["kletter", "boulder", "climb", "escalade", "arrampic"]),
    "rent": (r"\brent\b|\bmiete\w*|\bmieti\b|mietzins|affitt\w*|pigione|\bloyers?\b", ["miete", "mietzins", "loyer", "affitto", "pigione"]),
    "insurance": (r"insurance|versicherung\w*|krankenkasse|krankechasse|assicurazion\w*|cassa malati|assurance\w*|prämie\w*|\bpremi\b|primes?\b",
                  ["versicherung", "krankenkasse", "assura", "helsana", "kpt", "css", "sanitas", "swica", "visana", "concordia",
                   "groupe mutuel", "mobiliar", "axa", "generali", "allianz", "baloise", "atupri", "sympany", "assicura", "assurance"]),
    "orthodontist": (r"orthodont\w*|kieferorthop\w*|ortodon\w*|zahnspange|braces", ["kieferortho", "orthodont", "ortodon"]),
    "dentist": (r"dentist\w*|zahnarzt\w*|zahnärzt\w*|dental|zahn\b|dentiste", ["zahnarzt", "zahnärzt", "dental", "dentist", "zahnmedizin"]),
    "doctor": (r"\bdoctor\w*|\barzt\b|ärztin|hausarzt|\bmedic[oi]\b|médecin|physio\w*|hospital|spital|klinik|clinic\w*|pharmac\w*|apothek\w*|farmaci\w*",
               ["arzt", "ärzt", "praxis", "medic", "médecin", "physio", "spital", "klinik", "clinic", "apothek", "pharm", "farmaci"]),
    "cash": (r"\bcash\b|bargeld|\batm\b|bancomat|geldautomat|contant\w*|prelev\w*|prelievo|espèces|liquide|retrait\w*",
             ["bargeldbezug", "bancomat", "geldautomat", "atm"]),
    "childcare": (r"childcare|daycare|nursery|\bkita\b|krippe|\bhort\b|betreuung|tagesschule|garderie|crèche|asilo nido|\bnido\b|doposcuola|accueil parascolaire",
                  ["kita", "krippe", "hort", "betreuung", "tagesschule", "tagesstruktur", "garderie", "crèche", "nido"]),
    "child_allowance": (r"child allowance|family allowance|kinderzulage|familienzulage|assegn\w* (famil|per i figli)|allocation\w* familiale\w*",
                        ["kinderzulage", "familienzulage", "allowance", "assegn", "allocation"]),
    "salary": (r"\bsalary\b|paycheck|\bwages?\b|\blohn\b|salär|gehalt|stipendio|salaire|\bpay\b(?= in)", ["lohn", "salär", "gehalt", "salaire", "stipendio"]),
    "telecom": (r"\bphone\b|mobile|handy|\btelefon\w*|internet|téléphone", ["swisscom", "salt", "sunrise", "wingo", "yallo", "lebara", "quickline", "init7"]),
    "fitness": (r"\bgym\b|fitness|palestra|salle de sport", ["fitness", "gym", "activ fitness", "update fitness", "migros fitness"]),
    "pillar3a": (r"\b3a\b|säule 3|saeule 3|dritte säule|3\. säule|third pillar|pillar 3|terzo pilastro|3° pilastro|pilastro 3|pilier 3|3e pilier|troisième pilier",
                 ["säule 3a", "saeule 3a", "3a"]),
}
CATEGORY_WORDS = {  # customer word → booking category of banking/core.py
    r"\bhealth\b|gesundheit|salute|santé": "Gesundheit",
    r"\bmobility\b|transport|mobilität|trasport\w*": "Mobilität",
    r"restaurant\w*|eating out|ausgang|ristorant\w*": "Restaurant & Ausgang",
    r"\bleisure\b|freizeit|holiday\w*|ferien|\bferie\b|vacanz\w*|vacances|tempo libero|loisirs": "Freizeit & Ferien",
    r"\bhousing\b|nebenkosten|wohnen|abitazione|logement": "Wohnen & Nebenkosten",
}
EXTRA_STOP = set("""how much what did do does i we our us was were is are did cost costs paid pay spend spent money total in last month
year this that week october november december january february march april may june july august september
wie viel was habe hab hani hat haben wir ich mich mir uns im letzten monat jahr dieses diesem den dem der die das gekostet bezahlt ausgegeben zahlt
quanto quanti ho abbiamo ha pagato speso costato mese anno scorso questo questa nel nella al alla di del della a
combien ai j'ai avons dépensé payé coûté mois année dernier dernière ce cette le la les en au aux
gross total insgesamt totale tout big large""".split())

ACCOUNT_TYPES = [  # (customer words, predicate on the account)
    (r"\b3a\b|säule|saeule|pillar|pilastro|pilier|vorsorge|prévoyance|previdenza", lambda a: a.get("type") == "pillar3a"),
    (r"\bh(a|u)u?s\w*|house|home|casa|maison|immobil", lambda a: re.search(r"haus|house|casa|maison|immobil", a.get("name", ""), re.I)),
    (r"jugend|youth|junior|kid|child|kind|figli|ragazz|enfant|jeune", lambda a: re.search(r"jugend|youth|junior|kid|kind|enfant", f"{a.get('name', '')} {a.get('account_id', '')}", re.I)),
    (r"steuer|tax|tasse|impôt|impost", lambda a: re.search(r"steuer|tax", a.get("name", ""), re.I)),
    (r"rücklage|reserve|riserv|réserve", lambda a: re.search(r"rücklage|reserve", a.get("name", ""), re.I)),
    (r"notgroschen|emergency|emergenza|urgence", lambda a: re.search(r"notgroschen|emergency", a.get("name", ""), re.I)),
    (r"famil", lambda a: re.search(r"famil", a.get("name", ""), re.I)),
    (r"langfrist|long.?term|lungo termine|long terme", lambda a: re.search(r"langfrist", a.get("name", ""), re.I)),
    (r"privat|current|everyday|giro|main|corrente|courant|lohnkonto", lambda a: a.get("type") == "current"),
    (r"spar|saving|risparm|épargne|epargne", lambda a: a.get("type") == "savings"),
]


def resolve_account(led: Ledger, value) -> str | None:
    """An account ID from an ID, an account name («Sparkonto Haus») or a type («house savings», «3a», «youth account»).
    Only this customer's accounts; None when nothing (or nothing unambiguous) matches."""
    if not isinstance(value, str) or not value.strip():
        return None
    v = value.strip().lower()
    ids = {a["account_id"].lower(): a["account_id"] for a in led.accounts}
    if v in ids:
        return ids[v]
    for a in led.accounts:   # the account's own name, in either direction («Sparkonto Haus» / «haus sparkonto»)
        name = (a.get("name") or "").lower()
        if name and (name in v or v in name or set(re.findall(r"\w+", name)) <= set(re.findall(r"\w+", v))):
            return a["account_id"]
    for rx, pred in ACCOUNT_TYPES:
        if re.search(rx, v, re.I):
            hits = [a["account_id"] for a in led.accounts if pred(a)]
            if hits:
                return hits[0]
    return None


def resolve_card(led: Ledger, value) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    v = value.strip().lower()
    cards = sorted({e.account for e in led.entries if e.type == "credit_card"})
    for c in cards:
        if c.lower() == v or c.lower().replace("card-", "") in v:
            return c
    if re.search(r"credit|kredit|carta di credito|crédit|visa|master|amex", v) and len(cards) == 1:
        return cards[0]
    if re.search(r"debit|maestro|bancomat|ec\b", v):
        return "debit"
    return None


def concepts_in(q: str) -> list[str]:
    return [k for k, (rx, _) in CONCEPTS.items() if re.search(rx, q or "", re.I)]


def _hay(e) -> str:
    return f"{e.counterparty} | {e.text}".lower()


def _matcher(led: Ledger, q: str):
    """(predicate on an entry, description, concept names) for the free text."""
    q = (q or "").strip()
    if not q:
        return (lambda e: True), "", []
    found = [c for c in concepts_in(q) if c != "pillar3a"]
    if "orthodontist" in found and "dentist" in found:
        found.remove("dentist")
    if found:
        words = [w for c in found for w in CONCEPTS[c][1]]
        cash = "cash" in found
        rx = re.compile("|".join(r"(?<![a-zäöüéèàç])" + re.escape(w.strip()) for w in words))

        def pred(e, rx=rx):   # words match at a word start: «reit» in «Reitschule», never in «Bern Breite»
            return bool(rx.search(_hay(e))) or (cash and e.type == "atm")
        return pred, ", ".join(found), found
    for rx, cat in CATEGORY_WORDS.items():
        if re.search(rx, q, re.I):
            return (lambda e, cat=cat: e.category == cat), cat, []
    words = [w for w in re.findall(r"[\wäöüéèàç&'.+-]+", q.lower()) if w not in STOP and w not in EXTRA_STOP and not w.isdigit()]
    if not words:
        return (lambda e: True), "", []
    rxs = [re.compile(r"(?<![a-zäöüéèàç])" + re.escape(w)) for w in words]
    return (lambda e, rxs=rxs: all(r.search(_hay(e)) for r in rxs)), " ".join(words), []


def _fmt(x: float) -> str:
    return f"{x:,.2f}".replace(",", "'")


def find_bookings(led: Ledger, a: dict) -> tuple[dict, list[dict]]:
    a = a or {}
    q = str(a.get("q") or a.get("query") or a.get("text") or "").strip()
    today = led.today.isoformat()
    f, t = str(a.get("date_from") or "0000-01-01"), min(str(a.get("date_to") or today), today)
    acc = resolve_account(led, a.get("account") or a.get("account_id"))
    if not acc and q and "pillar3a" in concepts_in(q):
        acc = resolve_account(led, "3a")
    acc_row = led.account(acc) if acc else None
    if (a.get("account") or a.get("account_id")) and not acc:
        names = "; ".join(f"{x.get('name')} ({x['type']})" for x in led.accounts)
        return {"error": f"No account matches «{a.get('account') or a.get('account_id')}». The customer's accounts are: {names}. "
                         "Pick one of these yourself; never ask the customer for an account ID."}, []
    card = resolve_card(led, a.get("card") or a.get("card_id"))
    pred, what, found = _matcher(led, q if not (acc_row and acc_row.get("type") != "current" and "pillar3a" in concepts_in(q)) else "")
    if acc_row and acc_row.get("type") != "current" and not found:
        pred, what = (lambda e: True), ""   # «how much is in / went into my 3a / house account»: the account itself
    amount = a.get("amount")
    lo, hi = a.get("min_amount"), a.get("max_amount")
    direction = (a.get("direction") or "").lower()
    if direction not in ("in", "out", "any"):
        direction = "in" if (acc_row and acc_row.get("type") != "current") or any(c in ("salary", "child_allowance") for c in found) else \
                    ("any" if amount is not None else "out")
    own_ok = bool(acc_row and acc_row.get("type") != "current")   # transfers into a savings / 3a account are the point

    def keep(e, f=f, t=t):
        if not (f <= e.date <= t):
            return False
        if acc and e.account != acc:
            return False
        if card == "debit" and e.type != "debit_card":
            return False
        if card and card != "debit" and e.account != card:
            return False
        if not own_ok and (e.own_transfer or e.type in ("securities_buy", "securities_sell", "card_settlement", "loan_amortisation")):
            return False
        x = abs(e.amount)
        if amount is not None and abs(x - float(amount)) > 0.5:
            return False
        if lo is not None and x < float(lo) or hi is not None and x > float(hi):
            return False
        return pred(e)

    hits = [e for e in led.entries if keep(e)]
    widened = ""
    if not hits and (a.get("date_from") or a.get("date_to")) and (q or amount is not None):
        hits = [e for e in led.entries if keep(e, "0000-01-01", today)]
        if hits:
            widened = f"Nothing in {f} to {t}; over your whole history: "
            f, t = "0000-01-01", today
    period = f"{f} to {t}" if f != "0000-01-01" else "your whole history"
    label = what or q or (acc_row or {}).get("name") or (f"CHF {float(amount):.2f}" if amount is not None else "all bookings")
    bal = ""
    if acc_row:
        bal = f"Balance of {acc_row.get('name')} ({acc_row['type']}): CHF {_fmt(float(acc_row.get('current_balance_chf') or acc_row.get('current_balance') or 0))} (booked up to {acc_row.get('balance_date') or today}). "
    if not hits:
        return {"verdict": bal + f"No bookings or card purchases found for «{label}» in {period}.", "count": 0, "total": 0.0,
                **({"account": acc_row.get("name")} if acc_row else {})}, []
    if direction == "in":
        sel = [e for e in hits if e.amount > 0]
        total_c = sum(A._c(e.amount) for e in sel)
        kind = "received / paid in"
    elif direction == "out":
        out = [e for e in hits if e.amount < 0]
        refunds = [e for e in hits if e.amount > 0 and (e.id.startswith("CTX") or REFUND_TEXT.search(f"{e.text} {e.counterparty}"))]
        sel = out + refunds
        total_c = -sum(A._c(e.amount) for e in sel)
        kind = "spent (net of refunds)" if refunds else "spent"
        if total_c < 0:   # only refunds in the period: money came back, nothing was spent
            kind = "REFUNDED to you (a refund / money back, not a purchase: nothing was spent net)"
    else:
        sel = hits
        total_c = sum(A._c(e.amount) for e in sel)
        kind = "net"
    total = A._chf(total_c)
    sel = sel or hits
    if a.get("largest") and direction == "out":
        # «my biggest 5 expenses (excluding rent)»: the single largest payments of the period, computed in code
        nbig = max(1, min(int(a["largest"]), 20))
        ex_pred = _matcher(led, str(a["exclude"]))[0] if a.get("exclude") else (lambda e: False)
        big = sorted([e for e in hits if e.amount < 0 and not ex_pred(e)], key=lambda e: e.amount)[:nbig]
        if big:
            lst = "; ".join(f"{i}. {e.date} {e.counterparty or e.text[:40]} CHF {_fmt(-e.amount)}" for i, e in enumerate(big, 1))
            verdict = (widened + f"Your {len(big)} biggest single expenses {period}" + (f" (without «{a['exclude']}»)" if a.get("exclude") else "")
                       + f": {lst}.")
            rows = [{"date": e.date, "text": (e.counterparty or "") + " · " + e.text[:60], "amount": e.amount, "_booking_ids": e.link_ids} for e in big]
            return {"verdict": verdict, "period": period, "count": len(big), "items": [{"date": e.date, "counterparty": e.counterparty, "amount": e.amount,
                                                                                      "booking_id": e.id} for e in big]}, [
                {"kind": "table", "title": f"Biggest {len(big)} expenses", "pinnable": True, "booking_ids": A._ids(big),
                 "spec": {"type": "table", "title": f"Biggest {len(big)} expenses", "currency": "CHF",
                          "columns": [{"key": "date", "label": "Date", "format": "date"}, {"key": "text", "label": ""},
                                      {"key": "amount", "label": "Amount", "format": "currency"}],
                          "rows": rows, "footnote": f"{period}; transfers between your own accounts and card settlements are not counted."}}]
    top = sorted(sel, key=lambda e: -abs(e.amount))[:8]
    items = [{"date": e.date, "counterparty": e.counterparty, "text": e.text[:70], "amount": e.amount, "account": e.account,
              "category": e.category, "booking_id": e.id} for e in top]
    n = len([e for e in sel if (e.amount > 0) == (direction == "in")]) if direction in ("in", "out") else len(sel)
    lead = ""
    if len(sel) <= 3:
        lead = " " + "; ".join(f"{e.date} {e.counterparty or e.text[:40]} CHF {_fmt(e.amount)}" for e in sel) + "."
    verdict = (widened + bal + f"«{label}» {period}: CHF {_fmt(abs(total))} {kind}, {n} booking(s)." + lead)
    ids = A._ids(sel)
    rows = [{"date": e.date, "text": (e.counterparty or "") + " · " + e.text[:60], "amount": e.amount, "_booking_ids": e.link_ids}
            for e in sorted(sel, key=lambda e: e.date, reverse=True)[:60]]
    block = {"kind": "table", "title": f"«{label}»", "pinnable": True, "booking_ids": ids[:400],
             "spec": {"type": "table", "title": f"«{label}»", "currency": "CHF",
                      "columns": [{"key": "date", "label": "Date", "format": "date"}, {"key": "text", "label": ""},
                                  {"key": "amount", "label": "Amount", "format": "currency"}],
                      "rows": rows, "footnote": f"{len(sel)} bookings, {period}."}}
    res = {"verdict": verdict, "total": abs(total), "count": n, "period": period, "top_items": items, "booking_ids": ids[:200]}
    if acc_row:
        res["account"] = {"name": acc_row.get("name"), "type": acc_row["type"],
                          "balance": float(acc_row.get("current_balance_chf") or acc_row.get("current_balance") or 0)}
    return res, [block]


DATE = {"type": "string", "description": "YYYY-MM-DD"}
TOOL_DEFS = {
    "find_bookings": {
        "description": ("Search AND sum the customer's bookings and credit-card purchases by free text (shop, payee, category or concept in any "
                        "language: «Migros», «groceries», «Strom», «corrente», «riding lessons», «dentist», «cash», «3a»), exact amount, "
                        "amount range, period, direction, account or card. Use it for «how much did I spend/pay at/for X», «what was the "
                        "payment of CHF 1240», «did I take out cash», «how much went into my 3a», and for an account named by the customer "
                        "(«house savings», «youth account»): accounts are resolved by name or type, so never ask the customer for an "
                        "account ID or booking ID. Returns total, count, the biggest items and the booking IDs."),
        "parameters": {"type": "object", "properties": {
            "q": {"type": "string", "description": "what to look for, in the customer's words (shop, payee, category, concept)"},
            "largest": {"type": "integer", "description": "only for «my N biggest expenses»: N"},
            "exclude": {"type": "string", "description": "with largest: what to leave out, e.g. «rent»"},
            "amount": {"type": "number", "description": "exact amount in CHF (matched ± 0.50)"},
            "min_amount": {"type": "number"}, "max_amount": {"type": "number"},
            "date_from": DATE, "date_to": DATE,
            "direction": {"type": "string", "enum": ["out", "in", "any"], "description": "out = money spent (default), in = received"},
            "account": {"type": "string", "description": "account name or type in the customer's words, e.g. 'house savings', '3a'"},
            "card": {"type": "string", "description": "e.g. 'credit card', 'Visa', 'debit card'"}}},
    },
}


def run(led: Ledger, name: str, a: dict) -> tuple[dict, list[dict]]:
    if name == "find_bookings":
        return find_bookings(led, a or {})
    return {"error": f"unknown tool {name}"}, []
