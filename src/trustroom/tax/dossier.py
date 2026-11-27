"""Tax dossier: which of the customer's transactions belong to which line of the tax return.

NO TAX IS EVER CALCULATED HERE. The dossier lists bookings per tax-return item (form + line from
`tax_mapping.json`), with totals in integer centimes and the booking IDs, so the customer can check them.
Caps, deductibles (e.g. 5% for medical costs) and flat maxima are the tax office's business; we only cite them.

Rules are deterministic keyword/transaction-type rules over counterparty + booking text, documented per item
below. Every entry is assigned to AT MOST ONE item (first matching item in ITEM_ORDER wins), so nothing is
counted twice; `controls` re-checks that.

Per-entry status:
  likely      the rule is specific enough (e.g. «ZVV NETZPASS», a Krankenkasse premium, a doctor's invoice)
  to_confirm  plausible but may be private / not deductible (single tickets, pharmacy card purchases, courses)
  confirmed   the customer confirmed it (store.tax_checks)
Rejected entries (customer said no) are removed from totals and listed under `rejected`.
"""

from __future__ import annotations

import json
import os
import re

from trustroom.banking.analytics import _c, _chf, _ids
from trustroom.banking.ledger import Entry, Ledger

MAPPING = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "tax_mapping.json"), encoding="utf-8"))

NOTE = "No tax is calculated. This dossier lists items from your transactions for your tax return; please check them."


def _rx(*words: str) -> re.Pattern:
    return re.compile("|".join(words), re.I)


def _hay(e: Entry) -> str:
    return f"{e.counterparty} | {e.text}"


# ------------------------------------------------------------------------------------------------ canton
# Swiss postal codes → canton, by their first two digits, with three-digit exceptions where a region crosses a
# canton border. Postal regions do not follow canton borders exactly, so this is an approximation for every Swiss
# address (not only the demo customers'); the canton is shown to the customer for checking.
ZIP2_CANTON = {
    "10": "VD", "11": "VD", "12": "GE", "13": "VD", "14": "VD", "15": "VD", "16": "FR", "17": "FR", "18": "VD", "19": "VS",
    "20": "NE", "21": "NE", "22": "NE", "23": "NE", "24": "NE", "25": "BE", "26": "BE", "27": "BE", "28": "JU", "29": "JU",
    "30": "BE", "31": "BE", "32": "BE", "33": "BE", "34": "BE", "35": "BE", "36": "BE", "37": "BE", "38": "BE", "39": "VS",
    "40": "BS", "41": "BL", "42": "BL", "43": "AG", "44": "BL", "45": "SO", "46": "SO", "47": "SO", "48": "AG", "49": "BE",
    "50": "AG", "51": "AG", "52": "AG", "53": "AG", "54": "AG", "55": "AG", "56": "AG", "57": "AG", "58": "AG", "59": "AG",
    "60": "LU", "61": "LU", "62": "LU", "63": "ZG", "64": "SZ", "65": "TI", "66": "TI", "67": "TI", "68": "TI", "69": "TI",
    "70": "GR", "71": "GR", "72": "GR", "73": "GR", "74": "GR", "75": "GR", "76": "GR", "77": "GR",
    "80": "ZH", "81": "ZH", "82": "SH", "83": "ZH", "84": "ZH", "85": "TG", "86": "ZH", "87": "SG", "88": "ZH", "89": "ZH",
    "90": "SG", "91": "AR", "92": "SG", "93": "SG", "94": "SG", "95": "SG", "96": "SG", "97": "SG",
}
ZIP3_CANTON = {
    "187": "VS", "188": "VS", "189": "VS", "606": "OW", "607": "OW", "637": "NW", "638": "NW", "645": "UR", "646": "UR",
    "647": "UR", "648": "UR", "649": "UR", "870": "ZH", "871": "ZH", "875": "GL", "876": "GL", "877": "GL", "878": "GL",
    "884": "SZ", "885": "SZ", "905": "AI", "922": "TG", "932": "TG", "941": "AR", "955": "TG",
}


def canton_of(customer: dict) -> str:
    """The canton from the customer's Swiss postal code (address in the bank profile), else 'unknown'."""
    addr = customer.get("address") or {}
    if str(addr.get("country") or "CH").upper() not in ("CH", "CHE", "SWITZERLAND", "SCHWEIZ"):
        return "unknown"
    z = str(addr.get("zip") or customer.get("zip") or "").strip()
    if len(z) != 4 or not z.isdigit():
        return "unknown"
    return ZIP3_CANTON.get(z[:3]) or ZIP2_CANTON.get(z[:2], "unknown")


# ------------------------------------------------------------------------------------------------ rules
# Each rule: (entry, context) -> None (no match) or "likely" / "to_confirm".

# commute_public_transport
#   Only debits whose counterparty/text names a Swiss public-transport operator or tariff network.
#   «Abo» ALONE never matches (mobile, fitness, newspaper «Abo»s): it only classifies a transport payment.
#   likely     = season ticket by text: Abo, Netzpass, GA / Generalabonnement, Monats-/Jahres(abo|karte), Zonenabo
#   to_confirm = single tickets (may be private trips; the deduction is for the home-work route),
#                Halbtax (discount card, mostly private use), Junior/Kinder abos (the child's, not the commute),
#                cross-border/long-distance tickets (Lyria, TGV).
#   Deviation from the brief: «amount ≥ 50» alone is NOT a season-ticket signal: in the data, day tickets
#   cost 47–178 CHF (Lukas: ZVV/SBB 68.00 day passes, Zürich–München 178.00).
PT_OPERATOR = _rx(r"\bsbb\b", r"\bcff\b", r"\bzvv\b", r"libero", r"bernmobil", r"\bbls\b", r"\bvbz\b", r"postauto",
                  r"stadtbus", r"\bsbb easyride\b", r"\bz-pass\b", r"a-welle", r"ostwind", r"\btnw\b", r"\bpassepartout\b")
PT_SEASON = _rx(r"\babo\b", r"abonnement", r"netzpass", r"\bga\b", r"generalabo", r"monats", r"jahres", r"zonenabo")
PT_PRIVATE_HINT = _rx(r"halbtax", r"junior", r"kinder", r"lyria", r"\btgv\b", r"tageskarte", r"sparbillett")


def r_commute(e: Entry, ctx) -> str | None:
    if e.amount >= 0 or not PT_OPERATOR.search(_hay(e)):
        return None
    if PT_PRIVATE_HINT.search(_hay(e)):
        return "to_confirm"
    return "likely" if PT_SEASON.search(_hay(e)) else "to_confirm"


# childcare_third_party
#   Debits to daycare / after-school care: Kita, Hort, Mittagstisch, Betreuung, Krippe, Tagesfamilie,
#   Tagesschule, Tagesstruktur. Word boundaries so «Kitag Cinemas» or «Kinderzulage» (salary text) never match.
#   Leisure for children (Schwimmschule, Kinderturnen, Musikschule) is NOT childcare.
CHILDCARE = _rx(r"\bkita\b", r"\bhort\b", r"mittagstisch", r"betreuung", r"krippe", r"tagesfamilie", r"tagesschule",
                r"tagesstruktur", r"kinderhort", r"tagesmutter")


def r_childcare(e: Entry, ctx) -> str | None:
    if e.amount < 0 and CHILDCARE.search(_hay(e)):
        return "likely"
    return None


# pillar_3a
#   Count each transfer ONCE:
#   (a) positive entries on an own account of type 'pillar3a' or whose name contains «3a» (the money arriving);
#   (b) negative entries on another account with «3a»/«Säule 3a»/«Vorsorge» in the text ONLY when no matching
#       arrival (same amount, ±3 days) exists on an own 3a account, i.e. the 3a account is at another bank.
#   Interest credited on the 3a account is not a contribution and is excluded (type 'interest').
TEXT_3A = _rx(r"säule 3a", r"saeule 3a", r"\b3a\b", r"pillar 3a", r"vorsorgekonto", r"vorsorgestiftung")


def _is_3a_account(acc: dict | None) -> bool:
    return bool(acc) and (acc.get("type") == "pillar3a" or bool(re.search(r"\b3a\b", acc.get("name") or "", re.I)))


def r_pillar3a(e: Entry, ctx) -> str | None:
    if e.type in ("interest", "fee"):
        return None
    if e.amount > 0 and e.account in ctx["acc3a"]:
        return "likely"
    if e.amount < 0 and e.account not in ctx["acc3a"] and TEXT_3A.search(_hay(e)):
        if any(abs(_c(x.amount) + _c(e.amount)) == 0 and abs(_days(x.date, e.date)) <= 3 for x in ctx["arrivals3a"]):
            return None  # the arrival on the own 3a account is counted instead
        return "likely"
    return None


def _days(a: str, b: str) -> int:
    import datetime as dt
    return (dt.date.fromisoformat(a) - dt.date.fromisoformat(b)).days


# medical_costs
#   Debits only (amount < 0) — a pharmacy that is the EMPLOYER (Daniela: «Apotheke Lindenplatz AG» pays her
#   salary) can never match because salaries/income are positive and of type 'salary'.
#   likely     = invoices of doctors, dentists, orthodontists, hospitals, physio, labs (Arzt, Zahnarzt, Praxis,
#                Spital, Klinik, Physio, Kieferorthopädie, Dental…)
#   to_confirm = pharmacies, drugstores and opticians (card purchases may be cosmetics/non-medical items;
#                Optik/Fielmann: glasses are medical only on prescription).
#   Reimbursements from the health insurer («Leistungsabrechnung», positive) are listed as context only,
#   because only costs NOT reimbursed are deductible — the customer must net them.
MED_SURE = _rx(r"arzt", r"ärzt", r"zahnarzt", r"praxis", r"spital", r"klinik", r"physio", r"kieferorthop", r"dental",
               r"dermatolog", r"psychotherap", r"\blabor\b", r"radiolog", r"hebamme", r"ergotherap", r"chiropra")
MED_MAYBE = _rx(r"apotheke", r"pharmacy", r"pharmacie", r"amavita", r"sunstore", r"drogerie", r"dropa", r"optik",
                r"optiker", r"fielmann", r"visilab", r"mcoptik")
MED_REIMB = _rx(r"leistungsabrechnung", r"rückerstattung krank", r"kostengutsprache")


def r_medical(e: Entry, ctx) -> str | None:
    if e.amount >= 0 or e.type in ("salary", "dividend", "interest"):
        return None
    if MED_SURE.search(_hay(e)):
        return "likely"
    if MED_MAYBE.search(_hay(e)):
        return "to_confirm"
    return None


# insurance_premiums
#   Debits to Swiss health insurers (by name), plus accident / life / 3b premiums by text.
#   Excluded (not on this line): household contents, liability, motor vehicle, building insurance, rent deposit
#   guarantees (Hausrat, Haftpflicht, Motorfahrzeug, Gebäude, Kaution). Positive entries (insurer refunds,
#   or an insurer that is the employer, e.g. Lukas's salary from «Limmatblau Versicherungen AG») never match.
HEALTH_INSURERS = _rx(r"krankenkasse", r"krankenversicherung", r"\bassura\b", r"helsana", r"\bkpt\b", r"\bcss\b",
                      r"swica", r"sanitas", r"visana", r"concordia", r"groupe mutuel", r"\begk\b", r"sympany",
                      r"atupri", r"\bökk\b", r"\boekk\b", r"aquilana", r"agrisano", r"sumiswalder",
                      r"\bluzerner hinterland\b", r"vivao", r"\bsana24\b", r"avenir", r"philos")
INS_OTHER = _rx(r"unfallversicherung", r"lebensversicherung", r"risikoversicherung", r"säule 3b", r"\b3b\b",
                r"todesfallrisiko")
INS_EXCLUDE = _rx(r"hausrat", r"haftpflicht", r"motorfahrzeug", r"gebäude", r"kaution", r"reiseversicherung",
                  r"rechtsschutz", r"tierversicherung")


def r_insurance(e: Entry, ctx) -> str | None:
    if e.amount >= 0 or INS_EXCLUDE.search(_hay(e)):
        return None
    if HEALTH_INSURERS.search(e.counterparty) or (HEALTH_INSURERS.search(e.text) and re.search(r"prämie|praemie", e.text, re.I)):
        return "likely"
    if INS_OTHER.search(_hay(e)):
        return "to_confirm"
    return None


# donations
#   Debits to known Swiss charities (as a whole name, not a substring of a shop/supplier: «WWF Shop» or a
#   «…Stiftung» supplier do not count), OR any debit whose BOOKING TEXT says «Spende» / «Donation» (a word in the
#   counterparty name alone is not enough). Purchases categorised as shopping/restaurant are excluded.
CHARITIES = _rx(r"glückskette", r"glueckskette", r"berghilfe", r"\bcaritas\b", r"\bunicef\b", r"\bsrk\b",
                r"rotes kreuz", r"\bwwf\b", r"helvetas", r"pro juventute", r"pro senectute", r"ärzte ohne grenzen",
                r"médecins sans", r"amnesty", r"greenpeace", r"\bheks\b", r"winterhilfe", r"\brega\b", r"pro natura",
                r"terre des hommes", r"krebsliga", r"swissaid", r"fastenaktion", r"brot für alle", r"heilsarmee",
                r"tierschutz", r"pro infirmis", r"insel spital stiftung")
DONATION_WORD = _rx(r"\bspende", r"\bdonation", r"\bgönner", r"\bgoenner")
DONATION_NOT = _rx(r"\bshop\b", r"\bboutique\b", r"\bladen\b", r"\bbrockenhaus\b")


def r_donations(e: Entry, ctx) -> str | None:
    if e.amount >= 0 or e.category in ("Shopping", "Restaurant & Ausgang", "Lebensmittel") or DONATION_NOT.search(_hay(e)):
        return None
    if CHARITIES.search(e.counterparty) or DONATION_WORD.search(e.text):
        return "likely"
    return None


# debt_interest
#   likely     = transaction type 'loan_interest', or text Hypothekarzins / Schuldzins / Kreditzins / Darlehenszins.
#   NOT counted: amortisation (type loan_amortisation, «Amortisation»), leasing rates, plain repayments of private
#                loans («Rückzahlung Darlehen»: capital, the interest part is unknown) → context only.
#   Mortgage interest still to be debited this year (upcoming payments) and the loans list are given as context.
DEBT_INT = _rx(r"hypothekarzins", r"schuldzins", r"kreditzins", r"darlehenszins", r"baukreditzins")


def r_debt_interest(e: Entry, ctx) -> str | None:
    if e.amount >= 0 or e.type == "loan_amortisation" or re.search(r"amortisation|leasing", _hay(e), re.I):
        return None
    if e.type == "loan_interest" or DEBT_INT.search(_hay(e)):
        return "likely"
    return None


# child_support_received / child_support_paid: Unterhalt / Alimente / Unterhaltsbeitrag in counterparty or text;
#   positive → received (taxable income), negative → paid (deductible). Salary texts never contain these words.
SUPPORT = _rx(r"unterhalt", r"aliment", r"kinderalimente", r"pension alimentaire")


def r_support_in(e: Entry, ctx) -> str | None:
    return "likely" if e.amount > 0 and e.type != "salary" and SUPPORT.search(_hay(e)) else None


def r_support_out(e: Entry, ctx) -> str | None:
    return "likely" if e.amount < 0 and SUPPORT.search(_hay(e)) else None


# further_education: Weiterbildung, CAS/MAS/DAS, Klubschule, Lehrgang, Seminar, Fachhochschule, Kurs…
#   ALWAYS to_confirm: only job-oriented, self-paid education counts (a language course before a holiday may be
#   private). Children's courses (Schwimm-, Kinder-, Junior-, Musikschule; category «Kinder & Familie») excluded.
EDU = _rx(r"weiterbildung", r"\bcas\b", r"\bmas\b", r"\bdas\b", r"klubschule", r"lehrgang", r"\bseminar",
          r"fachhochschule", r"\bzhaw\b", r"\bfhnw\b", r"\bbfh\b", r"\bhslu\b", r"\bkurs(?!\s*[\d.,])", r"intensivkurs", r"sprachschule",
          r"zertifikatskurs", r"\bschulung", r"coursera", r"udemy")
EDU_NOT = _rx(r"schwimm", r"kinder", r"junior", r"musikschule", r"\blina\b", r"skischule")


def r_education(e: Entry, ctx) -> str | None:
    if e.amount >= 0 or e.type in ("atm", "fee") or e.category == "Kinder & Familie" or EDU_NOT.search(_hay(e)):
        return None  # «Kurs 0.9373» in foreign ATM texts is an exchange rate, not a course
    return "to_confirm" if EDU.search(_hay(e)) else None


# Order = priority when an entry matches two items (first wins). Specific/structural items first.
ITEM_RULES = [
    ("pillar_3a", r_pillar3a),
    ("debt_interest", r_debt_interest),
    ("child_support_received", r_support_in),
    ("child_support_paid", r_support_out),
    ("childcare_third_party", r_childcare),
    ("insurance_premiums", r_insurance),
    ("medical_costs", r_medical),
    ("commute_public_transport", r_commute),
    ("donations", r_donations),
    ("further_education", r_education),
]
ITEM_ORDER = [k for k, _ in ITEM_RULES]
INCOME_ITEMS = {"child_support_received"}


# ------------------------------------------------------------------------------------------------ dossier
def _norm_checks(checks) -> dict[str, dict]:
    """Accepts store.tax_checks() rows [{item_key, entry_id, status}] or {entry_id: status}.
    Returns {entry_id: {"status": s, "item_key": k|None}}."""
    out: dict[str, dict] = {}
    if not checks:
        return out
    if isinstance(checks, dict):
        for eid, st in checks.items():
            out[str(eid)] = {"status": st, "item_key": None}
    else:
        for r in checks:
            out[str(r["entry_id"])] = {"status": r["status"], "item_key": r.get("item_key")}
    return out


def tax_dossier(led: Ledger, year: int | None = None, canton: str | None = None, checks=None) -> dict:
    year = int(year or led.today.year)
    canton = (canton or canton_of(led.customer)).upper()
    lines = {m["item_key"]: m for m in MAPPING["cantons"].get(canton, [])}
    chk = _norm_checks(checks)
    ystr = str(year)
    entries = [e for e in led.entries if e.date[:4] == ystr and e.date <= led.today.isoformat()]

    acc3a = {a["account_id"] for a in led.accounts if _is_3a_account(a)}
    ctx = {"acc3a": acc3a, "arrivals3a": [e for e in entries if e.account in acc3a and e.amount > 0]}

    # 1) classify: each entry goes to the first matching item only; other matches are recorded.
    assigned: dict[str, list[tuple[Entry, str]]] = {k: [] for k in ITEM_ORDER}
    also_matched = []
    for e in entries:
        hits = [(k, st) for k, rule in ITEM_RULES if (st := rule(e, ctx))]
        if not hits:
            continue
        k, st = hits[0]
        # a confirmation stored for another item moves the entry there (customer knows best)
        c = chk.get(e.id)
        if c and c.get("item_key") in assigned and c["item_key"] != k and c["status"] == "confirmed":
            k = c["item_key"]
        assigned[k].append((e, st))
        if len(hits) > 1:
            also_matched.append({"id": e.id, "counted_in": k, "also_matched": [h[0] for h in hits[1:]]})

    # 2) build items
    items = []
    for k in ITEM_ORDER:
        m = lines.get(k, {})
        likely, to_conf, rejected = [], [], []
        for e, st in assigned[k]:
            c = chk.get(e.id)
            if c and (c.get("item_key") in (None, k)):
                if c["status"] == "rejected":
                    rejected.append(e)
                    continue
                if c["status"] == "confirmed":
                    st = "confirmed"
            (to_conf if st == "to_confirm" else likely).append((e, st))
        kept = likely + to_conf
        sure_c = sum(abs(_c(e.amount)) for e, _ in likely)
        conf_c = sum(abs(_c(e.amount)) for e, _ in to_conf)
        status = "none" if not kept else ("to_confirm" if to_conf or not likely else "found")
        item = {
            "item_key": k, "form": m.get("form"), "line": m.get("line"), "explanation_en": m.get("explanation_en"),
            "proof_required": m.get("proof_required"), "caps_cited": m.get("caps_cited"),
            "direction": "income" if k in INCOME_ITEMS else "deduction",
            "total": _chf(sure_c),                     # likely + confirmed entries
            "total_to_confirm": _chf(conf_c),          # shown separately, customer must decide
            "total_all": _chf(sure_c + conf_c),
            "count": len(kept), "count_to_confirm": len(to_conf),
            "ids": _ids([e for e, _ in kept]),
            "entries": [{**e.brief(), "amount": abs(e.amount), "signed_amount": e.amount, "entry_status": st,
                         "link_ids": e.link_ids} for e, st in sorted(kept, key=lambda x: (x[0].date, x[0].id))],
            "rejected": [{"id": e.id, "date": e.date, "amount": abs(e.amount), "text": e.text[:70]} for e in rejected],
            "status": status,
        }
        if not m:
            item["note"] = f"No mapping for canton {canton}: line unknown."
        items.append(item)

    _add_context(led, items, entries, year)

    # 3) controls: totals recomputed from the ledger by entry ID, and no entry in two items
    seen: dict[str, list[str]] = {}
    for it in items:
        for x in it["entries"]:
            seen.setdefault(x["id"], []).append(it["item_key"])
    by_id = {e.id: e for e in led.entries}
    direct_c = sum(abs(_c(by_id[i].amount)) for i in seen)
    items_c = sum(_c(it["total_all"]) for it in items)
    double = [{"id": i, "items": ks} for i, ks in seen.items() if len(ks) > 1]
    controls = {
        "sum_of_items": _chf(items_c), "recomputed_from_entries": _chf(direct_c),
        "totals_match": "OK" if items_c == direct_c else "MISMATCH",
        "entries_in_two_items": double, "double_counting": "OK" if not double else "ERROR",
        "matched_several_rules": also_matched,
    }
    form_year = MAPPING.get("tax_year", {}).get(canton)
    return {
        "customer_id": led.customer.get("customer_id"), "year": year, "canton": canton,
        "form_year": form_year,
        "form_year_note": (f"The {canton} forms/lines cited are those of tax year {form_year} (latest published); "
                           f"line numbers may change for {year}.") if form_year and form_year != year else None,
        "items": items,
        "summary": [{"item_key": it["item_key"], "total": it["total"], "total_to_confirm": it["total_to_confirm"],
                     "count": it["count"], "status": it["status"]} for it in items],
        "controls": controls, "note": NOTE,
    }


def _add_context(led: Ledger, items: list[dict], entries: list[Entry], year: int) -> None:
    """Facts that help the customer fill the line but are NOT counted in any total."""
    it = {i["item_key"]: i for i in items}
    # debt interest: loans and interest still scheduled this year
    loans = [{"loan_id": l.get("loan_id"), "product": l.get("product"), "number": l.get("number"),
              "balance": l.get("balance"), "interest_rate": l.get("interest_rate"),
              "next_interest_date": l.get("next_interest_date")} for l in led.loans]
    this_year = [u for u in led.upcoming if str(u.get("due_date", ""))[:4] == str(year)
                 and str(u.get("due_date", "")) >= led.today.isoformat()]
    upcoming = [u for u in this_year if u.get("type") == "loan_interest"
                or DEBT_INT.search(f"{u.get('payee_name', '')} {u.get('description', '')}")]
    up3a = [u for u in this_year if TEXT_3A.search(f"{u.get('payee_name', '')} {u.get('description', '')}")]
    if up3a:
        it["pillar_3a"]["context"] = {"still_scheduled_this_year": [
            {"due_date": u.get("due_date"), "amount": u.get("amount_chf") or u.get("amount"),
             "text": (u.get("description") or "")[:80], "source_id": u.get("source_id")} for u in up3a],
            "note": "Scheduled, not yet booked: not in the total. The 3a certificate of the bank is the proof."}
    private_loans = [e for e in entries if e.amount < 0 and re.search(r"darlehen", e.text, re.I)
                     and e.type not in ("loan_interest", "loan_amortisation") and not DEBT_INT.search(_hay(e))]
    amort = [e for e in entries if e.type == "loan_amortisation"]
    it["debt_interest"]["context"] = {
        "loans": loans,
        "interest_still_scheduled_this_year": [{"due_date": u.get("due_date"), "amount": u.get("amount_chf") or u.get("amount"),
                                                "text": (u.get("description") or "")[:80], "provisional": bool(u.get("provisional"))}
                                               for u in upcoming],
        "amortisation_not_deductible": {"total": _chf(-sum(_c(e.amount) for e in amort)), "ids": _ids(amort)},
        "private_loan_repayments_not_counted": {"total": _chf(-sum(_c(e.amount) for e in private_loans)),
                                                "ids": _ids(private_loans),
                                                "note": "Repayments of a private loan: only an interest part (if agreed) would belong here."} if private_loans else None,
    }
    if loans:
        it["debt_interest"]["context"]["property_note"] = "Owner-occupied property: the Eigenmietwert is declared on the property schedule (not computed here)."
    reimb = [e for e in entries if e.amount > 0 and MED_REIMB.search(_hay(e))]
    if reimb:
        it["medical_costs"]["context"] = {"insurer_reimbursements": {"total": _chf(sum(_c(e.amount) for e in reimb)),
                                          "ids": _ids(reimb), "note": "Only costs not reimbursed by the insurer count."}}


TAX_SOFTWARE = {"ZH": "ZHprivateTax", "BE": "TaxMe-Online (BE-Login)", "TI": "eTax.ticino", "GE": "GeTax", "VD": "VaudTax",
                "FR": "FriTax", "VS": "VSTax", "AG": "EasyTax"}


def import_hint(canton: str | None) -> str:
    """Where the eCH-0196 statement goes in the customer's cantonal tax software (one standard file for all cantons)."""
    c = (canton or "").upper()
    if c == "TI":   # verified by import into eTax.ticino 2025 (27.11.2026)
        return ("How to import: eTax.ticino → form 2 «Elenco dei titoli» → «Estratto fiscale elettronico…» → choose the PDF. "
                "Accounts, interest, debts and securities are filled in; deductions are entered by hand from the dossier.")
    sw = TAX_SOFTWARE.get(c, "your canton's tax software")
    return (f"How to import: in {sw}, list of securities and assets → import e-tax statement (eCH-0196, same file in every canton). "
            "Deductions are entered by hand from the dossier.")
