"""Hypothetical income/cost scenarios («if I earned 4000 a month and paid 1800 rent», «should I take a job in Spain for
500 francs a month with 2000 rent?», «kann ich mit 4000 Lohn und 1800 Miete leben?»): computed in code, never a claim to
check and never advice on the life decision. The customer's figures are written back only as labelled assumptions; the
other usual spending comes from the customer's own data (last 6 full months, own transfers and the current housing
costs left out); a negative result is set against the freely available savings (same counted / not counted rules as
the afford logic: tax reserves, pillar 3a, a child's account, house-earmarked and «do not touch» accounts never count)."""

from __future__ import annotations

import math
import re

from trustroom.banking.analytics import _c, _chf, external, last_full_months
from trustroom.banking.ledger import Ledger
from . import afford_horizon as AH

HYPO = re.compile(
    r"\bif i\b|\bwhat if\b|\bsuppose\b|\bimagine\b|\bshould i\b|\bwould i\b|\bcould i\b|\bcan i live\b|\bwere\b|\bwould be\b|"
    r"\bwenn ich\b|\bfalls ich\b|\bangenommen\b|\bkann ich mit\b|\bkönnte ich\b|\bsollte ich\b|\bsoll ich\b|\bwürde\b|\bwäre\b|"
    r"\bse (io )?(guadagnassi|prendessi|avessi|lavorassi|pagassi|andassi|accettassi)\b|\bdovrei\b|\bposso vivere\b|\bpotrei\b|\bsarebbe\b|\bse il mio\b|"
    r"\bsi je\b|\bsi mon\b|\bdevrais-je\b|\bpuis-je vivre\b|\bpourrais-je\b|\bserait\b|\bet si\b", re.I)
INCOME_W = re.compile(
    r"earn\w*|salary|income|wage|pay(?:s|ing)? me|job|work\w*|\blohn\b|lohn|gehalt|salär|verdien\w*|einkommen|stelle|arbeit\w*|"
    r"stipendio|guadagn\w*|reddito|lavor\w*|impiego|salaire|gagn\w*|revenu|travail\w*|emploi|poste\b", re.I)
COST_W = re.compile(
    r"rent|miete|mietzins|affitto|pigione|loyer|costs?|kosten|spese|frais|charges|insurance|versicherung|assicurazion\w*|"
    r"assurance|leasing|krankenkasse|cassa malati|caisse maladie|pay\b|paid|paying|zahl\w*|pagass\w*|pagare|payer|payais", re.I)
YEAR_W = re.compile(r"^\W{0,3}(?:chf|fr\.?|francs?|franken|franchi)?\s*(?:a|per|pro|al|par|all')\s*(?:year|jahr|anno|an)\b|^\W{0,3}(?:chf\s*)?(?:jährlich|yearly|annual)", re.I)
AMT = re.compile(r"(?<![\w.'’])(\d{1,3}(?:['’ ]\d{3})+|\d+)(?:[.,](\d{1,2}))?(?![\d'’])\s*(k\b)?", re.I)
STRONG_W = re.compile(r"\bjob\b|\bstelle\b|\blavoro\b|\bemploi\b|\bposte\b|earn\w*|salary|income|wage|lohn|gehalt|salär|verdien\w*|einkommen|stipendio|guadagn\w*|reddito|salaire|gagn\w*|revenu", re.I)
PERIOD_W = re.compile(r"\W{0,3}(?:chf|fr\.?|francs?|franken|franchi)?\s*(?:a|per|pro|al|im|par|each|every|ogni)\s*(?:month|monat|mese|mois|year|jahr|anno|an)\b|\W{0,3}(?:chf\s*)?(?:monatlich|netto|brutto|net|gross)\b", re.I)
RENT_W = re.compile(r"rent|miete|mietzins|affitto|pigione|loyer", re.I)
HOUSING_CAT = re.compile(r"wohnen|miete|hypothek|mortgage|rent\b|affitto|loyer", re.I)
SALARY_CAT = re.compile(r"^lohn|salär|salary|gehalt", re.I)


def _amounts(q: str) -> list[tuple[float, int, int]]:
    out = []
    for m in AMT.finditer(q):
        v = float(re.sub(r"['’ ]", "", m.group(1))) + (float("0." + m.group(2)) if m.group(2) else 0)
        if m.group(3):
            v *= 1000
        money = re.match(r"\s*(chf|fr\b|fr\.|francs?|franken|franchi|\.-|per|pro|a month|al mese|par mois|im monat|monatlich|"
                         r"of rent|rent|miete|lohn|gehalt|di affitto|d'affitto|de loyer|loyer)", q[m.end():], re.I) \
            or re.search(r"(chf|fr\.?)\s*$", q[:m.start()], re.I)
        if v < 50 or (re.fullmatch(r"20[0-4]\d", m.group(1)) and not m.group(3) and not money):
            continue   # years, ages, tiny numbers
        out.append((v, m.start(), m.end()))
    return out


def parse(question: str) -> dict | None:
    """The stated monthly income and costs, or None when the message is not a hypothetical income scenario."""
    q = question or ""
    if not HYPO.search(q) or not INCOME_W.search(q):
        return None
    amts = _amounts(q)
    if not amts:
        return None
    income, costs = None, []
    for v, s, e in amts:
        win_b, win_a = q[max(0, s - 45):s], q[e:e + 30]
        def dist(rx):
            ds = [len(win_b) - m.end() for m in rx.finditer(win_b)] + [m.start() for m in rx.finditer(win_a)]
            return min(ds) if ds else 999
        di, dc = dist(INCOME_W), dist(COST_W)
        near = win_b + " " + win_a
        cost_word = (RENT_W.search(near) or COST_W.search(near) or re.match("", "")).group(0)
        yearly = bool(YEAR_W.search(win_a))
        mv = round(v / 12, 2) if yearly else v
        strong = STRONG_W.search(win_b[-30:] + " " + win_a[:20]) or PERIOD_W.match(win_a)
        if income is None and di < 999 and di <= dc and strong:
            income = {"amount": mv, "yearly": v if yearly else None}
        else:
            costs.append({"amount": mv, "what": cost_word.lower()})
    if income is None:
        return None
    return {"income": income, "costs": costs}


def is_scenario(question: str) -> bool:
    return parse(question) is not None


def other_spending(led: Ledger, months: int = 6, skip_housing: bool = True) -> dict:
    keys = last_full_months(led.today, months)
    picked = [e for e in external(led) if e.amount < 0 and e.date[:7] in keys
              and not (skip_housing and (HOUSING_CAT.search(e.category or "") or HOUSING_CAT.search(e.text or "")))]
    housing = [e for e in external(led) if e.amount < 0 and e.date[:7] in keys and e not in picked]
    total = -sum(_c(e.amount) for e in picked)
    return {"average": _chf(total // max(len(keys), 1)), "period": f"{keys[0]} to {keys[-1]}", "months": len(keys),
            "ids": list(dict.fromkeys(i for e in picked for i in e.link_ids)),
            "housing_average": _chf(-sum(_c(e.amount) for e in housing) // max(len(keys), 1)),
            "housing_ids": list(dict.fromkeys(i for e in housing for i in e.link_ids))}


def current_salary(led: Ledger, months: int = 6) -> dict | None:
    keys = last_full_months(led.today, months)
    sal = [e for e in external(led) if e.amount > 0 and e.date[:7] in keys
           and (e.type == "salary" or SALARY_CAT.search(e.category or ""))]
    if not sal:
        return None
    n = len({e.date[:7] for e in sal}) or 1
    return {"average": _chf(sum(_c(e.amount) for e in sal) // n), "ids": list(dict.fromkeys(i for e in sal for i in e.link_ids))}


def _f(x: float) -> str:
    return f"{x:,.2f}".replace(",", "'")


L = {
    "intro": {"en": "Here is the scenario you describe, computed with your own figures. Your assumptions: income CHF {inc} per month{yr}{costs}.",
              "de": "Hier Ihr Szenario, gerechnet mit Ihren eigenen Zahlen. Ihre Annahmen: Einkommen CHF {inc} pro Monat{yr}{costs}.",
              "it": "Ecco lo scenario che descrive, calcolato con i suoi dati. Le sue ipotesi: reddito CHF {inc} al mese{yr}{costs}.",
              "fr": "Voici le scénario que vous décrivez, calculé avec vos propres chiffres. Vos hypothèses : revenu CHF {inc} par mois{yr}{costs}."},
    "yr": {"en": " (CHF {y} a year)", "de": " (CHF {y} pro Jahr)", "it": " (CHF {y} all'anno)", "fr": " (CHF {y} par an)"},
    "cost": {"en": ", {w} CHF {a} per month", "de": ", {w} CHF {a} pro Monat", "it": ", {w} CHF {a} al mese", "fr": ", {w} CHF {a} par mois"},
    "cost_w": {"rent": {"en": "rent", "de": "Miete", "it": "affitto", "fr": "loyer"},
               "other": {"en": "costs", "de": "Kosten", "it": "costi", "fr": "frais"}},
    "other": {"en": "From your own data: your other usual spending was on average CHF {o} per month (last {n} full months, without your current housing costs and transfers between your own accounts).",
              "de": "Aus Ihren eigenen Daten: Ihre übrigen üblichen Ausgaben betrugen im Schnitt CHF {o} pro Monat (letzte {n} vollen Monate, ohne Ihre heutigen Wohnkosten und Überträge zwischen Ihren eigenen Konten).",
              "it": "Dai suoi dati: le altre spese abituali sono state in media di CHF {o} al mese (ultimi {n} mesi completi, senza i costi attuali dell'abitazione e i trasferimenti tra i suoi conti).",
              "fr": "D'après vos propres données : vos autres dépenses habituelles étaient en moyenne de CHF {o} par mois ({n} derniers mois complets, sans vos frais de logement actuels ni les virements entre vos propres comptes)."},
    "result": {"en": "Result per month: CHF {inc}{c} − CHF {o} = CHF {r}.",
               "de": "Ergebnis pro Monat: CHF {inc}{c} − CHF {o} = CHF {r}.",
               "it": "Risultato al mese: CHF {inc}{c} − CHF {o} = CHF {r}.",
               "fr": "Résultat par mois : CHF {inc}{c} − CHF {o} = CHF {r}."},
    "short_cost": {"en": "The stated costs alone are CHF {s} more than the stated income.",
                   "de": "Allein die genannten Kosten liegen CHF {s} über dem genannten Einkommen.",
                   "it": "Già i soli costi indicati superano di CHF {s} il reddito indicato.",
                   "fr": "Les seuls frais indiqués dépassent de CHF {s} le revenu indiqué."},
    "cover": {"en": "That is a gap of CHF {g} per month. Your freely available savings of CHF {sv} ({accs}) would cover it for about {m} months.",
              "de": "Das ist eine Lücke von CHF {g} pro Monat. Ihre frei verfügbaren Ersparnisse von CHF {sv} ({accs}) würden sie etwa {m} Monate decken.",
              "it": "È un ammanco di CHF {g} al mese. I suoi risparmi liberamente disponibili di CHF {sv} ({accs}) lo coprirebbero per circa {m} mesi.",
              "fr": "Cela fait un manque de CHF {g} par mois. Votre épargne librement disponible de CHF {sv} ({accs}) le couvrirait pendant environ {m} mois."},
    "nocover": {"en": "That is a gap of CHF {g} per month, and you have no freely available savings to cover it.",
                "de": "Das ist eine Lücke von CHF {g} pro Monat, und Sie haben keine frei verfügbaren Ersparnisse, die sie decken.",
                "it": "È un ammanco di CHF {g} al mese, e non ha risparmi liberamente disponibili per coprirlo.",
                "fr": "Cela fait un manque de CHF {g} par mois, et vous n'avez pas d'épargne librement disponible pour le couvrir."},
    "plus": {"en": "That leaves CHF {r} per month.", "de": "Damit bleiben CHF {r} pro Monat.",
             "it": "Restano quindi CHF {r} al mese.", "fr": "Il reste donc CHF {r} par mois."},
    "not_counted": {"en": "Not counted: {items}.", "de": "Nicht gezählt: {items}.", "it": "Non conteggiati: {items}.", "fr": "Non comptés : {items}."},
    "close": {"en": "TrustRoom does not tell you whether to take the job: that decision is yours. If you like, I can compare this scenario with your current salary (on average CHF {sal} per month in your data).",
              "de": "Ob Sie die Stelle annehmen, entscheidet TrustRoom nicht: Das ist Ihre Entscheidung. Wenn Sie möchten, vergleiche ich das Szenario mit Ihrem heutigen Lohn (laut Ihren Daten im Schnitt CHF {sal} pro Monat).",
              "it": "TrustRoom non le dice se accettare il lavoro: la decisione è sua. Se vuole, posso confrontare questo scenario con il suo stipendio attuale (in media CHF {sal} al mese nei suoi dati).",
              "fr": "TrustRoom ne vous dit pas s'il faut accepter le poste : cette décision vous appartient. Si vous le souhaitez, je peux comparer ce scénario avec votre salaire actuel (en moyenne CHF {sal} par mois selon vos données)."},
    "close0": {"en": "TrustRoom does not tell you whether to take the job: that decision is yours. If you like, I can compare this scenario with your current income.",
               "de": "Ob Sie die Stelle annehmen, entscheidet TrustRoom nicht: Das ist Ihre Entscheidung. Wenn Sie möchten, vergleiche ich das Szenario mit Ihrem heutigen Einkommen.",
               "it": "TrustRoom non le dice se accettare il lavoro: la decisione è sua. Se vuole, posso confrontare questo scenario con il suo reddito attuale.",
               "fr": "TrustRoom ne vous dit pas s'il faut accepter le poste : cette décision vous appartient. Si vous le souhaitez, je peux comparer ce scénario avec votre revenu actuel."},
}


def _t(k: str, lang: str, **kw) -> str:
    d = L[k]
    return d.get(lang, d["en"]).format(**kw)


def free_savings(led: Ledger, lang: str) -> tuple[float, list, list]:
    acc = AH.accounts(led)
    rows = [r for r in acc["reserve"] + acc["long_term"] if r["usable"] > 0]
    nc = [f"{r['name']} ({AH.REASON[r['why']].get(lang, AH.REASON[r['why']]['en'])})" for r in acc["earmarked"]]
    return round(sum(r["usable"] for r in rows), 2), rows, nc


def answer(led: Ledger, question: str, lang: str) -> dict | None:
    p = parse(question)
    if not p:
        return None
    lang = lang if lang in L["intro"] else "en"
    inc = p["income"]["amount"]
    costs = p["costs"]
    c_total = round(sum(c["amount"] for c in costs), 2)
    cw = lambda w: L["cost_w"]["rent" if re.match(r"rent|miet|affitt|pigion|loyer", w or "") else "other"].get(lang, "costs")
    cost_txt = "".join(_t("cost", lang, w=cw(c["what"]), a=_f(c["amount"])) for c in costs)
    yr = _t("yr", lang, y=_f(p["income"]["yearly"])) if p["income"].get("yearly") else ""
    os_ = other_spending(led)
    other = float(os_["average"])
    res = round(inc - c_total - other, 2)
    out = [_t("intro", lang, inc=_f(inc), yr=yr, costs=cost_txt), _t("other", lang, o=_f(other), n=os_["months"]),
           _t("result", lang, inc=_f(inc), c=(f" − CHF {_f(c_total)}" if c_total else ""), o=_f(other), r=_f(res))]
    ev_rows = [{"label": "other usual spending per month (6 months)", "average": other, "booking_ids": os_["ids"][:400]}]
    sv, rows, nc = free_savings(led, lang)
    months = None
    if res < 0:
        gap = -res
        if inc - c_total < 0:
            out[-1] += " " + _t("short_cost", lang, s=_f(c_total - inc))
        if sv > 0:
            months = math.floor(sv / gap)
            out.append(_t("cover", lang, g=_f(gap), sv=_f(sv), m=months,
                          accs=", ".join(f"{r['name']} CHF {_f(r['usable'])}" for r in rows)))
        else:
            out.append(_t("nocover", lang, g=_f(gap)))
        if nc:
            out.append(_t("not_counted", lang, items=", ".join(nc)))
        for r in rows:
            ev_rows.append({"label": r["name"], "balance": r["balance"], "usable": r["usable"],
                            "booking_ids": [e.id for e in led.entries if e.account == r["acc"].get("account_id")][-20:]})
    else:
        out[-1] += " " + _t("plus", lang, r=_f(res))
    sal = current_salary(led)
    if sal:
        ev_rows.append({"label": "current salary per month (6 months)", "average": sal["average"], "booking_ids": sal["ids"]})
        out.append(_t("close", lang, sal=_f(sal["average"])))
    else:
        out.append(_t("close0", lang))
    return {"reply": "\n\n".join(out), "evidence": {"accounts": ev_rows},
            "figures": {"income": inc, "costs": c_total, "other": other, "result": res, "savings": sv, "months": months,
                        "salary": (sal or {}).get("average")}}
