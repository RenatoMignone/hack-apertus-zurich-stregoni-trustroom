"""«Can I afford CHF 30'000 for Japan in 2 months?»: the verdict at the customer's own date, the time it takes from the
monthly surplus, the biggest flexible spending categories as options, and a goal widget offer. Everything is computed in
code from the customer's own figures (the balance forecast and the «left over each month» average); the model never
does this arithmetic. Never suggests a loan, credit, instalments, investing, a product or pausing pension contributions."""

from __future__ import annotations

import calendar
import datetime as dt
import re

from trustroom.banking import analytics as A
from trustroom.banking.ledger import Ledger

from . import affordability as AF

# ------------------------------------------------------------------------------------------------ the date asked for
NUMW = {"one": 1, "a": 1, "an": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
        "ten": 10, "eleven": 11, "twelve": 12, "ein": 1, "einem": 1, "einen": 1, "eine": 1, "zwei": 2, "drei": 3, "vier": 4,
        "fünf": 5, "sechs": 6, "sieben": 7, "acht": 8, "neun": 9, "zehn": 10, "zwölf": 12, "un": 1, "uno": 1, "una": 1,
        "due": 2, "tre": 3, "quattro": 4, "cinque": 5, "sei": 6, "sette": 7, "otto": 8, "nove": 9, "dieci": 10, "dodici": 12,
        "une": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "six_": 6, "sept": 7, "huit": 8, "neuf": 9, "dix": 10, "douze": 12}
MONTHS = {1: r"jan(?:uary|uar|vier)?|gennaio|jän(?:ner)?", 2: r"feb(?:ruary|ruar)?|febbraio|f[ée]vrier", 3: r"mar(?:ch)?|märz|marzo|mars",
          4: r"apr(?:il)?|aprile|avril", 5: r"may|mai|maggio", 6: r"june?|juni|giugno|juin", 7: r"july?|juli|luglio|juillet",
          8: r"aug(?:ust)?|agosto|ao[uû]t", 9: r"sep(?:t(?:ember)?)?|settembre|septembre", 10: r"oct(?:ober)?|okt(?:ober)?|ottobre|octobre",
          11: r"nov(?:ember)?|novembre", 12: r"dec(?:ember)?|dez(?:ember)?|dicembre|d[ée]cembre"}
UNIT = r"(months?|monaten?|monate|mesi|mese|mois|weeks?|wochen?|settimane?|semaines?|days?|tagen?|giorni|jours?)"
REL = re.compile(r"\b(?:in|within|by|over|for|innert|innerhalb(?:\s+von)?|binnen|in den|während|entro|tra|fra|nei|d'ici|dans|sous|en)\s+"
                 r"(?:the\s+|den\s+|i\s+|les\s+|der\s+)?(?:next\s+|nächsten\s+|prossimi\s+|prossime\s+|prochain(?:e?s)?\s+)?"
                 r"(\d{1,2}|[a-zäöüéèû]+)\s+" + UNIT + r"\b", re.I)
REL2 = re.compile(r"\b(?:the\s+|den\s+|i\s+|les\s+)?(?:next|nächsten|prossimi|prossime|prochain(?:e?s)?)\s+(\d{1,2}|[a-zäöüéèû]+)\s+" + UNIT + r"\b", re.I)
DATE_RX = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})?\b|\b(20\d\d)-(\d\d)-(\d\d)\b")
MONTH_RX = re.compile(r"\b(?:by|until|till|before|end of|bis|vor|ende|entro|per|fino a|prima di|fine|d'ici|avant|fin|pour|à|in|im|a|en)\s+"
                      r"(?:the\s+end\s+of\s+|ende\s+|fine\s+|fin\s+|(?:the\s+)?)?(?:(?:de|d'|di)\s*)?"
                      r"(" + "|".join(MONTHS.values()) + r")\b\.?(?:\s+(20\d\d))?", re.I)


def _end_of_month(y: int, m: int) -> dt.date:
    return dt.date(y, m, calendar.monthrange(y, m)[1])


def horizon(question: str, today: dt.date) -> dt.date | None:
    """The date the customer needs the money by: «in/by/within 2 months», «in 3 Wochen», «bis Ende Februar», «entro marzo»,
    «d'ici 2 mois», «by 31.01.2027». None when no date was said."""
    q = question or ""
    for m in DATE_RX.finditer(q):
        try:
            if m.group(4):
                d = dt.date(int(m.group(4)), int(m.group(5)), int(m.group(6)))
            else:
                y = int(m.group(3)) if m.group(3) else today.year
                y = y + 2000 if y < 100 else y
                d = dt.date(y, int(m.group(2)), int(m.group(1)))
                if not m.group(3) and d < today:
                    d = d.replace(year=today.year + 1)
        except ValueError:
            continue
        if d > today:
            return d
    for rx in (REL, REL2):
        if (m := rx.search(q)):
            raw = m.group(1).lower()
            n = int(raw) if raw.isdigit() else NUMW.get(raw if raw != "six" else "six")
            if not n or n > 120:
                continue
            u = m.group(2).lower()
            if u.startswith(("w", "s")) and not u.startswith("se") or u.startswith(("settiman", "semaine")):
                return today + dt.timedelta(weeks=n)
            if u.startswith(("d", "t", "g", "j")):
                return today + dt.timedelta(days=n)
            y, mo = divmod(today.month - 1 + n, 12)
            return dt.date(today.year + y, mo + 1, min(today.day, calendar.monthrange(today.year + y, mo + 1)[1]))
    if (m := MONTH_RX.search(q)):
        word = m.group(1).lower()
        mo = next(k for k, rx in MONTHS.items() if re.fullmatch(rx, word, re.I))
        y = int(m.group(2)) if m.group(2) else (today.year if mo > today.month else today.year + 1)
        return _end_of_month(y, mo)
    return None


# ------------------------------------------------------------------------------------------------ accounts
HOUSE_RX = re.compile(r"\bhaus\b|house|home|eigenheim|wohneigentum|immobil|\bcasa\b|maison|logement", re.I)
REASON = {"tax": {"en": "set aside for taxes", "de": "Rücklage für Steuern", "it": "accantonato per le imposte", "fr": "réservé aux impôts"},
          "house": {"en": "set aside for the house", "de": "Rücklage für das Haus", "it": "accantonato per la casa", "fr": "réservé à la maison"},
          "child": {"en": "a child's account", "de": "Konto des Kindes", "it": "conto del figlio", "fr": "compte de l'enfant"},
          "pension": {"en": "pillar 3a", "de": "Säule 3a", "it": "pilastro 3a", "fr": "pilier 3a"},
          "keep": {"en": "marked «do not touch»", "de": "als «nicht antasten» markiert", "it": "segnato «da non toccare»",
                   "fr": "marqué «ne pas toucher»"}}


def accounts(led: Ledger) -> dict:
    """The customer's savings, sorted: reserves (free to use above any floor), long-term savings, and earmarked accounts
    that are never counted for a purchase (taxes, the house, pillar 3a, a child's account, «do not touch»)."""
    main = led.main_account()
    out = {"reserve": [], "long_term": [], "earmarked": []}
    for x in led.accounts:
        if x is main:
            continue
        text = f"{x.get('name') or ''} {x.get('purpose') or ''}"
        bal = round(float(x.get("current_balance_chf") or 0), 2)
        row = {"acc": x, "name": x.get("name") or x.get("account_id"), "balance": bal, "usable": round(max(bal - AF._floor(x), 0), 2),
               "goal": (x.get("savings_goal") or "")}
        if x.get("type") == "pillar3a":
            out["earmarked"].append({**row, "why": "pension"})
        elif AF.CHILD_ACCOUNT.search(f"{x.get('name') or ''} {x.get('product') or ''}"):
            out["earmarked"].append({**row, "why": "child"})
        elif AF.DO_NOT_TOUCH.search(x.get("purpose") or ""):
            out["earmarked"].append({**row, "why": "keep"})
        elif AF.TAX_RX.search(text):
            out["earmarked"].append({**row, "why": "tax"})
        elif HOUSE_RX.search(text):
            out["earmarked"].append({**row, "why": "house"})
        elif AF.LT_RX.search(text):
            out["long_term"].append(row)
        else:
            out["reserve"].append(row)
    return out


# ------------------------------------------------------------------------------------------------ the forecast
def project(led: Ledger, until: dt.date, counted: set[str]) -> dict:
    """The everyday account at `until`, by the method of the balance forecast (liquidity_forecast): today's balance + the
    regular income expected on its usual day − the payments already scheduled − the usual day-to-day spending (90 days).
    Transfers to the customer's own counted savings stay his money and are not treated as spending. Beyond the last
    scheduled payment the average left over per month of the last 6 full months is used instead."""
    days = max((until - led.today).days, 1)
    fc = A.liquidity_forecast(led, days)
    main = led.main_account()
    inc = bills = own_back = 0
    first_neg, bal_c = None, A._c(float(main.get("current_balance_chf") or 0))
    run_c = bal_c
    daily_c = A._c(fc["daily_spending_average_90d"])
    last_sched = max((p["date"] for p in fc["points"] if p["layer"] == "certain"), default=led.today.isoformat())
    # the scheduled payments are known only up to the last one in the e-banking: beyond that (more than a month later)
    # the forecast stops there and the average left over per month of the last 6 full months carries it to the date
    gap_days = (until - dt.date.fromisoformat(last_sched)).days
    window_end = dt.date.fromisoformat(last_sched) if gap_days > 30 else until
    for p in fc["points"]:
        if p["date"] > window_end.isoformat():
            continue
        a = A._c(p["amount"])
        own = any(p["label"].lower().startswith(n.lower() + ":") for n in counted)
        if p["layer"] == "expected":
            inc += a
        elif own:
            own_back -= a
        else:
            bills -= a
        run_c += 0 if own else a
        dd = (dt.date.fromisoformat(p["date"]) - led.today).days
        if first_neg is None and run_c - daily_c * dd < 0:
            first_neg = p["date"]
    wdays = max((window_end - led.today).days, 0)
    spend = daily_c * wdays
    cf = A.monthly_cashflow(led, 6)
    months_beyond = round((until - window_end).days / 30.44) if window_end < until else 0
    beyond = A._c(cf["net_average"]) * months_beyond
    projected = bal_c + inc - bills - spend + beyond
    return {"until": until.isoformat(), "days": days, "start": A._chf(bal_c), "income": A._chf(inc), "bills": A._chf(bills),
            "daily": A._chf(daily_c), "usual_spending": A._chf(spend), "beyond_schedule": A._chf(beyond), "months_beyond": months_beyond,
            "forecast_until": window_end.isoformat(), "net_average": cf["net_average"], "projected": A._chf(projected),
            "below_zero_around": first_neg, "own_transfers_kept": A._chf(own_back),
            "income_ids": [i for p in fc["points"] if p["layer"] == "expected" for i in p.get("source_ids") or []],
            "daily_ids": fc.get("daily_spending_ids") or [], "missing_income": fc.get("missing_income") or []}


# ------------------------------------------------------------------------------------------------ flexible spending
FLEXIBLE = {"Restaurant & Ausgang": {"en": "restaurants and going out", "de": "Restaurants und Ausgang", "it": "ristoranti e uscite", "fr": "restaurants et sorties"},
            "Shopping": {"en": "shopping", "de": "Shopping", "it": "shopping", "fr": "shopping"},
            "Freizeit & Ferien": {"en": "leisure and holidays", "de": "Freizeit und Ferien", "it": "tempo libero e vacanze", "fr": "loisirs et vacances"},
            "Abos & Telekom": {"en": "subscriptions", "de": "Abos", "it": "abbonamenti", "fr": "abonnements"},
            "Freizeit": {"en": "leisure", "de": "Freizeit", "it": "tempo libero", "fr": "loisirs"},
            "Sport & Hobby": {"en": "sport and hobbies", "de": "Sport und Hobby", "it": "sport e hobby", "fr": "sport et loisirs"}}
CUT = 0.20


def flexible_spending(led: Ledger, top: int = 3) -> list[dict]:
    """The largest discretionary categories of the last 3 full months (never rent, insurance, taxes, loans, childcare,
    health, groceries): monthly average and what 20 % less would free per month."""
    keys = A.last_full_months(led.today, 3)
    end = (dt.date.fromisoformat(keys[-1] + "-01").replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)
    cats = A.spending_by_category(led, keys[0] + "-01", end.isoformat(), 50)["categories"]
    rows = []
    for c in cats:
        if c["category"] in FLEXIBLE and c["amount"] > 0:
            avg_c = A._c(c["amount"]) // 3
            rows.append({"category": c["category"], "per_month": A._chf(avg_c), "cut": A._chf(round(avg_c * CUT)), "ids": c["ids"]})
    rows.sort(key=lambda r: -r["per_month"])
    return [r for r in rows if r["per_month"] >= 20][:top]


# ------------------------------------------------------------------------------------------------ texts
L = {
    "goal_trip": {"en": "the trip to {d}", "de": "die Reise nach {d}", "it": "il viaggio {itp} {d}", "fr": "le voyage {prep} {d}"},
    "goal_thing": {"en": "your goal «{d}»", "de": "Ihr Ziel «{d}»", "it": "il suo obiettivo «{d}»", "fr": "votre objectif «{d}»"},
    "goal_plain": {"en": "your plan", "de": "Ihr Vorhaben", "it": "il suo progetto", "fr": "votre projet"},
    "yes_income": {"en": "Yes, from your income: by {date} your {main} should hold about CHF {p}, enough for CHF {c} for {what} without touching your savings.",
                   "de": "Ja, aus Ihrem Einkommen: Bis {date} sollte Ihr {main} etwa CHF {p} haben, genug für CHF {c} für {what}, ohne Ihr Erspartes anzutasten.",
                   "it": "Sì, con le sue entrate: entro il {date} il suo {main} dovrebbe avere circa CHF {p}, abbastanza per CHF {c} per {what} senza toccare i risparmi.",
                   "fr": "Oui, avec vos revenus : d'ici le {date}, votre {main} devrait avoir environ CHF {p}, assez pour CHF {c} pour {what} sans toucher à votre épargne."},
    "yes_reserve": {"en": "Yes, with part of your savings: by {date} your {main} should hold about CHF {p}; the other CHF {r} for {what} (CHF {c}) would come from {src}.",
                    "de": "Ja, mit einem Teil Ihres Ersparten: Bis {date} sollte Ihr {main} etwa CHF {p} haben; die übrigen CHF {r} für {what} (CHF {c}) kämen von {src}.",
                    "it": "Sì, con una parte dei risparmi: entro il {date} il suo {main} dovrebbe avere circa CHF {p}; gli altri CHF {r} per {what} (CHF {c}) verrebbero da {src}.",
                    "fr": "Oui, avec une partie de votre épargne : d'ici le {date}, votre {main} devrait avoir environ CHF {p} ; les CHF {r} restants pour {what} (CHF {c}) viendraient de {src}."},
    "yes_lt": {"en": "Only by touching your long-term savings: by {date} your {main} and reserves cover about CHF {p}; the other CHF {r} for {what} (CHF {c}) would come from {src}.",
               "de": "Nur mit Ihrem langfristigen Sparen: Bis {date} decken Ihr {main} und die Rücklagen etwa CHF {p}; die übrigen CHF {r} für {what} (CHF {c}) kämen von {src}.",
               "it": "Solo toccando i risparmi a lungo termine: entro il {date} il suo {main} e le riserve coprono circa CHF {p}; gli altri CHF {r} per {what} (CHF {c}) verrebbero da {src}.",
               "fr": "Seulement en touchant à votre épargne à long terme : d'ici le {date}, votre {main} et vos réserves couvrent environ CHF {p} ; les CHF {r} restants pour {what} (CHF {c}) viendraient de {src}."},
    "no": {"en": "Not by {date}: by then your {main} and usable savings come to about CHF {p}, CHF {m} short of CHF {c} for {what}.",
           "de": "Nicht bis {date}: Bis dann kommen Ihr {main} und das verfügbare Ersparte auf etwa CHF {p}, CHF {m} weniger als CHF {c} für {what}.",
           "it": "Non entro il {date}: per allora il suo {main} e i risparmi utilizzabili arrivano a circa CHF {p}, CHF {m} in meno dei CHF {c} per {what}.",
           "fr": "Pas d'ici le {date} : d'ici là, votre {main} et votre épargne disponible font environ CHF {p}, soit CHF {m} de moins que CHF {c} pour {what}."},
    "how": {"en": "Forecast to {date}: CHF {start} today + CHF {inc} expected income − CHF {bills} scheduled payments − about CHF {daily} a day of usual spending (last 90 days).",
            "de": "Prognose bis {date}: CHF {start} heute + CHF {inc} erwartete Einnahmen − CHF {bills} geplante Zahlungen − etwa CHF {daily} pro Tag übliche Ausgaben (letzte 90 Tage).",
            "it": "Previsione al {date}: CHF {start} oggi + CHF {inc} entrate attese − CHF {bills} pagamenti programmati − circa CHF {daily} al giorno di spese abituali (ultimi 90 giorni).",
            "fr": "Prévision au {date} : CHF {start} aujourd'hui + CHF {inc} de revenus attendus − CHF {bills} de paiements prévus − environ CHF {daily} par jour de dépenses habituelles (90 derniers jours)."},
    "beyond": {"en": "After that {n} more months at your average of CHF {s} left over per month (last 6 full months).",
               "de": "Danach {n} weitere Monate mit Ihrem Durchschnitt von CHF {s} Überschuss pro Monat (letzte 6 Monate).",
               "it": "Poi altri {n} mesi con la sua media di CHF {s} avanzati al mese (ultimi 6 mesi).",
               "fr": "Ensuite {n} mois de plus avec votre moyenne de CHF {s} restants par mois (6 derniers mois)."},
    "beyond_neg": {"en": "After that {n} more months at your average of the last 6 full months, when CHF {s} more went out than came in per month.",
                   "de": "Danach {n} weitere Monate mit dem Durchschnitt der letzten 6 Monate, als pro Monat CHF {s} mehr hinaus- als hereinging.",
                   "it": "Poi altri {n} mesi con la media degli ultimi 6 mesi, in cui ogni mese sono usciti CHF {s} più di quanto è entrato.",
                   "fr": "Ensuite {n} mois de plus avec la moyenne des 6 derniers mois, où il est sorti CHF {s} de plus qu'il n'est entré par mois."},
    "t_ack_maybe": {"en": "{goal} is a lovely goal. Honestly, money is tight at the moment, so CHF {c} by {date} would only work once the month is balanced, and that is nothing to blame yourself for.",
                    "de": "{goal} ist ein schönes Ziel. Ehrlich gesagt ist es im Moment knapp, CHF {c} bis {date} gingen erst, wenn der Monat ausgeglichen ist, und das ist nichts, wofür Sie sich Vorwürfe machen müssen.",
                    "it": "{goal} è un bell'obiettivo. Sinceramente, in questo momento i soldi sono pochi, quindi CHF {c} entro il {date} sarebbero possibili solo con un mese in equilibrio, e non è nulla di cui rimproverarsi.",
                    "fr": "{goal}, c'est un bel objectif. Honnêtement, le budget est serré en ce moment : CHF {c} d'ici le {date} ne seraient possibles qu'une fois le mois équilibré, et vous n'avez rien à vous reprocher."},
    "time_months": {"en": "From income alone: at your average of CHF {s} left over per month (last 6 full months) CHF {need} more would take about {n} months, until around {when}.",
                    "de": "Nur aus dem Einkommen: Bei durchschnittlich CHF {s} Überschuss pro Monat (letzte 6 Monate) bräuchten weitere CHF {need} etwa {n} Monate, bis etwa {when}.",
                    "it": "Solo con le entrate: con una media di CHF {s} avanzati al mese (ultimi 6 mesi) altri CHF {need} richiederebbero circa {n} mesi, fino a circa {when}.",
                    "fr": "Avec vos seuls revenus : avec en moyenne CHF {s} restants par mois (6 derniers mois), CHF {need} de plus prendraient environ {n} mois, jusque vers {when}."},
    "time_none": {"en": "In the last 6 full months on average CHF {s} more went out than came in, so the goal cannot be reached from income alone yet; the options below can make room.",
                  "de": "In den letzten 6 Monaten ging im Schnitt CHF {s} mehr hinaus als herein, das Ziel ist aus dem Einkommen allein noch nicht erreichbar; die Möglichkeiten unten schaffen Spielraum.",
                  "it": "Negli ultimi 6 mesi in media sono usciti CHF {s} più di quanto è entrato, quindi l'obiettivo non è ancora raggiungibile con le sole entrate; le possibilità qui sotto creano margine.",
                  "fr": "Ces 6 derniers mois, il est sorti en moyenne CHF {s} de plus qu'il n'est entré : l'objectif n'est pas encore atteignable avec les seuls revenus ; les options ci-dessous peuvent dégager de la marge."},
    "tips": {"en": "Your largest flexible spending (last 3 full months, per month): {items}. 20 % less there would free about CHF {t} a month{earlier}.",
             "de": "Ihre grössten flexiblen Ausgaben (letzte 3 Monate, pro Monat): {items}. 20 % weniger dort würde etwa CHF {t} pro Monat freimachen{earlier}.",
             "it": "Le sue spese flessibili più grandi (ultimi 3 mesi, al mese): {items}. Il 20 % in meno libererebbe circa CHF {t} al mese{earlier}.",
             "fr": "Vos plus grandes dépenses flexibles (3 derniers mois, par mois) : {items}. 20 % de moins libérerait environ CHF {t} par mois{earlier}."},
    "earlier": {"en": ", so the goal about {n} months earlier", "de": ", das Ziel also etwa {n} Monate früher",
                "it": ", quindi l'obiettivo circa {n} mesi prima", "fr": ", soit l'objectif environ {n} mois plus tôt"},
    "tip_item": {"en": "{cat} CHF {v}", "de": "{cat} CHF {v}", "it": "{cat} CHF {v}", "fr": "{cat} CHF {v}"},
    "not_counted": {"en": "Not counted: {items}.", "de": "Nicht gezählt: {items}.", "it": "Non conteggiati: {items}.", "fr": "Non comptés : {items}."},
    "offer": {"en": "Save goal widget: {title}. It shows the amount saved, the months left and the monthly amount needed, refreshed every month. Say «yes, save it» or choose Save below.",
              "de": "Ziel-Widget speichern: {title}. Es zeigt das Ersparte, die verbleibenden Monate und den nötigen Monatsbetrag und wird monatlich aktualisiert. Sagen Sie «ja, speichern» oder wählen Sie unten Speichern.",
              "it": "Salva il widget obiettivo: {title}. Mostra quanto ha risparmiato, i mesi rimanenti e l'importo mensile necessario, aggiornato ogni mese. Dica «sì, salvalo» o scelga Salva qui sotto.",
              "fr": "Enregistrer le widget objectif : {title}. Il montre le montant épargné, les mois restants et le montant mensuel nécessaire, mis à jour chaque mois. Dites «oui, enregistre-le» ou choisissez Enregistrer ci-dessous."},
    "offer_short": {"en": "Save goal widget: {title}, showing the amount saved, the months left and the monthly amount needed, refreshed every month; say «yes, save it» or choose Save below.",
                    "de": "Ziel-Widget speichern: {title}, mit dem Ersparten, den verbleibenden Monaten und dem nötigen Monatsbetrag, monatlich aktualisiert; sagen Sie «ja, speichern» oder wählen Sie unten Speichern.",
                    "it": "Salva il widget obiettivo: {title}, con quanto ha risparmiato, i mesi rimanenti e l'importo mensile necessario, aggiornato ogni mese; dica «sì, salvalo» o scelga Salva qui sotto.",
                    "fr": "Enregistrer le widget objectif : {title}, avec le montant épargné, les mois restants et le montant mensuel nécessaire, mis à jour chaque mois ; dites «oui, enregistre-le» ou choisissez Enregistrer ci-dessous."},
    # the tight case: warm, short, few figures, no negative amounts
    "t_ack": {"en": "{goal} is a lovely goal. Honestly, CHF {c} by {date} is not within reach right now, and that is nothing to blame yourself for.",
              "de": "{goal} ist ein schönes Ziel. Ehrlich gesagt liegen CHF {c} bis {date} im Moment nicht drin, und das ist nichts, wofür Sie sich Vorwürfe machen müssen.",
              "it": "{goal} è un bell'obiettivo. Sinceramente, CHF {c} entro il {date} non sono raggiungibili in questo momento, e non è nulla di cui rimproverarsi.",
              "fr": "{goal}, c'est un bel objectif. Honnêtement, CHF {c} d'ici le {date} ne sont pas à portée pour le moment, et vous n'avez rien à vous reprocher."},
    "t_first": {"en": "What matters first: your {main} may run about CHF {short} short around {neg}, before the salary; it can help to see which bills can wait until after payday.",
                "de": "Zuerst wichtig: Ihr {main} könnte um den {neg} etwa CHF {short} ins Minus gehen, noch vor dem Lohn; es kann helfen zu schauen, welche Rechnungen bis nach dem Zahltag warten können.",
                "it": "Prima di tutto: il suo {main} potrebbe andare sotto di circa CHF {short} verso il {neg}, prima dello stipendio; può aiutare vedere quali fatture possono aspettare dopo il giorno di paga.",
                "fr": "D'abord l'essentiel : votre {main} pourrait être à découvert d'environ CHF {short} vers le {neg}, avant le salaire ; il peut aider de voir quelles factures peuvent attendre après le jour de paie."},
    "t_first_month": {"en": "What matters first: in the last 6 months on average about CHF {short} more went out than came in each month, so the first step is a balanced month.",
                      "de": "Zuerst wichtig: In den letzten 6 Monaten ging im Schnitt pro Monat etwa CHF {short} mehr hinaus als herein, der erste Schritt ist also ein ausgeglichener Monat.",
                      "it": "Prima di tutto: negli ultimi 6 mesi in media sono usciti ogni mese circa CHF {short} più di quanto è entrato, quindi il primo passo è un mese in equilibrio.",
                      "fr": "D'abord l'essentiel : ces 6 derniers mois, il est sorti en moyenne environ CHF {short} de plus qu'il n'est entré chaque mois, la première étape est donc un mois équilibré."},
    "t_missing": {"en": " The usual CHF {amt} from {src} has not arrived yet this month, so it is not counted.",
                  "de": " Die üblichen CHF {amt} von {src} sind diesen Monat noch nicht eingegangen und darum nicht gezählt.",
                  "it": " I soliti CHF {amt} da {src} non sono ancora arrivati questo mese, quindi non sono conteggiati.",
                  "fr": " Les CHF {amt} habituels de {src} ne sont pas encore arrivés ce mois-ci, ils ne sont donc pas comptés."},
    "t_path": {"en": "Once the month is balanced, a goal widget can follow even small amounts, if you like, and I can look with you at where the money goes.",
               "de": "Sobald der Monat ausgeglichen ist, kann ein Ziel-Widget auch kleine Beträge begleiten, wenn Sie möchten, und ich kann mit Ihnen anschauen, wohin das Geld geht.",
               "it": "Quando il mese sarà in equilibrio, un widget obiettivo può seguire anche piccoli importi, se lo desidera, e posso guardare con lei dove vanno i soldi.",
               "fr": "Une fois le mois équilibré, un widget objectif peut suivre même de petits montants, si vous le souhaitez, et je peux regarder avec vous où va l'argent."},
    "t_help": {"en": "Free, confidential budget counselling is also there for you: Budgetberatung Schweiz, budgetberatung.ch (not a service of the bank).",
               "de": "Auch die kostenlose, vertrauliche Budgetberatung ist für Sie da: Budgetberatung Schweiz, budgetberatung.ch (kein Angebot der Bank).",
               "it": "Anche la consulenza di budget gratuita e confidenziale è a sua disposizione: Budgetberatung Schweiz, budgetberatung.ch (non è un servizio della banca).",
               "fr": "Un conseil budgétaire gratuit et confidentiel est aussi là pour vous : Budgetberatung Schweiz, budgetberatung.ch (pas un service de la banque)."},
    "t_nc": {"en": "{items} is not counted.", "de": "{items} ist nicht gezählt.", "it": "{items} non è conteggiato.", "fr": "{items} n'est pas compté."},
    "preview": {"en": "Here is your goal widget. Choose Save to put it on your dashboard; it refreshes every month.",
                "de": "Hier ist Ihr Ziel-Widget. Wählen Sie Speichern, um es aufs Dashboard zu legen; es wird monatlich aktualisiert.",
                "it": "Ecco il suo widget obiettivo. Selezioni Salva per metterlo nella dashboard; si aggiorna ogni mese.",
                "fr": "Voici votre widget objectif. Sélectionnez Enregistrer pour l'ajouter au tableau de bord ; il est mis à jour chaque mois."},
    "w_saved": {"en": "Saved towards the goal", "de": "Für das Ziel gespart", "it": "Risparmiato per l'obiettivo", "fr": "Épargné pour l'objectif"},
    "c_w_saved": {"en": "Covered by {acc}", "de": "Gedeckt durch {acc}", "it": "Coperto da {acc}", "fr": "Couvert par {acc}"},
    "c_w_foot": {"en": "Covered by {acc} (a general savings account, not set aside for this goal): CHF {saved} of CHF {target} ({pct} %). {left} months left; CHF {per} per month still needed.",
                 "de": "Gedeckt durch {acc} (allgemeines Sparkonto, nicht für dieses Ziel reserviert): CHF {saved} von CHF {target} ({pct} %). Noch {left} Monate; CHF {per} pro Monat nötig.",
                 "it": "Coperto da {acc} (conto di risparmio generale, non riservato a questo obiettivo): CHF {saved} di CHF {target} ({pct} %). Mancano {left} mesi; servono CHF {per} al mese.",
                 "fr": "Couvert par {acc} (compte d'épargne général, non réservé à cet objectif) : CHF {saved} sur CHF {target} ({pct} %). Encore {left} mois ; CHF {per} par mois nécessaires."},
    "w_status": {"en": "{pct} % saved · CHF {per} per month for {n} months", "de": "{pct} % gespart · CHF {per} pro Monat während {n} Monaten",
                 "it": "{pct} % risparmiato · CHF {per} al mese per {n} mesi", "fr": "{pct} % épargné · CHF {per} par mois pendant {n} mois"},
    "c_w_status": {"en": "{pct} % covered · CHF {per} per month for {n} months", "de": "{pct} % gedeckt · CHF {per} pro Monat während {n} Monaten",
                   "it": "{pct} % coperto · CHF {per} al mese per {n} mesi", "fr": "{pct} % couvert · CHF {per} par mois pendant {n} mois"},
    "w_done_trip": {"en": "Goal reached: you can go to {d}", "de": "Ziel erreicht: Sie können nach {d} reisen", "it": "Obiettivo raggiunto: può andare a {d}",
                    "fr": "Objectif atteint : vous pouvez partir pour {d}"},
    "w_done": {"en": "Goal reached: «{d}» is covered", "de": "Ziel erreicht: «{d}» ist gedeckt", "it": "Obiettivo raggiunto: «{d}» è coperto",
               "fr": "Objectif atteint : «{d}» est couvert"},
    "w_slice_saved": {"en": "Saved", "de": "Gespart", "it": "Risparmiato", "fr": "Épargné"},
    "c_w_slice_saved": {"en": "Covered", "de": "Gedeckt", "it": "Coperto", "fr": "Couvert"},
    "w_slice_needed": {"en": "Still needed", "de": "Noch nötig", "it": "Ancora necessario", "fr": "Encore nécessaire"},
    "w_foot": {"en": "{acc}: CHF {saved} of CHF {target} ({pct} %). {left} months left; CHF {per} per month still needed.",
               "de": "{acc}: CHF {saved} von CHF {target} ({pct} %). Noch {left} Monate; CHF {per} pro Monat nötig.",
               "it": "{acc}: CHF {saved} di CHF {target} ({pct} %). Mancano {left} mesi; servono CHF {per} al mese.",
               "fr": "{acc} : CHF {saved} sur CHF {target} ({pct} %). Encore {left} mois ; CHF {per} par mois nécessaires."},
    "w_title": {"en": "{name} · CHF {target} by {date}", "de": "{name} · CHF {target} bis {date}", "it": "{name} · CHF {target} entro il {date}",
                "fr": "{name} · CHF {target} d'ici le {date}"},
    "ask_title": {"en": "What does it cost, and by when?", "de": "Was kostet es, und bis wann?", "it": "Quanto costa e entro quando?", "fr": "Combien cela coûte-t-il, et pour quand ?"},
    "ask_cost": {"en": "Cost", "de": "Kosten", "it": "Costo", "fr": "Coût"},
    "ask_date": {"en": "By when", "de": "Bis wann", "it": "Entro quando", "fr": "Pour quand"},
    "ask_submit": {"en": "Check", "de": "Prüfen", "it": "Verifica", "fr": "Vérifier"},
    "ask_tpl": {"en": "It costs CHF {amount} and I need it by {date}", "de": "Es kostet CHF {amount} und ich brauche es bis {date}",
                "it": "Costa CHF {amount} e mi serve entro {date}", "fr": "Cela coûte CHF {amount} et j'en ai besoin d'ici {date}"},
}


def _t(key: str, lang: str, **kw) -> str:
    return L[key].get(lang, L[key]["en"]).format(**kw)


def _d(x: dt.date | str) -> str:
    x = x.isoformat() if isinstance(x, dt.date) else x
    return f"{x[8:10]}.{x[5:7]}.{x[:4]}"


f = AF._fmt


def ask_form(lang: str) -> dict:
    """The interactive form for the missing cost/date (rendered by the frontend; the text question stays)."""
    import uuid
    return {"type": "ask_form", "kind": "ask_form", "id": uuid.uuid4().hex, "title": _t("ask_title", lang),
            "fields": [{"name": "amount", "label": _t("ask_cost", lang), "kind": "money", "currency": "CHF", "required": True},
                       {"name": "date", "label": _t("ask_date", lang), "kind": "month", "required": False}],
            "submit": _t("ask_submit", lang), "template": L["ask_tpl"].get(lang, L["ask_tpl"]["en"])}


def goal_label(text: str, lang: str) -> tuple[str, str]:
    """(«the trip to Japan», «Japan») from the customer's words; a short plain label (no instructions can ride along)."""
    skip = AF.STOP | {"puis", "pourrais", "peux", "pouvons", "kann", "könnte", "posso", "potrei", "could", "would", "afford", "leisten",
                      "permettermi", "permettre", "partir", "travel", "visit", "visiter", "visitare", "besuchen", "fahren", "francs", "franken", "franchi", "next", "nächsten", "prossimi", "ende", "fine", "need", "brauche"}
    words = [w for w in re.findall(r"[A-Za-zÄÖÜäöüÉÈéèàìòùç]{4,}", text or "") if w.lower() not in skip and not AF.BILL_RX.fullmatch(w)
             and not re.fullmatch(r"(months?|monate?n?|mesi|mois|weeks?|wochen|settimane|semaines|" + "|".join(MONTHS.values()) + r")", w, re.I)]
    first = re.match(r"\W*([A-Za-zÄÖÜäöüÉÈéèàìòùç]+)", text or "")
    proper = [w for w in words if w[:1].isupper() and not (first and w == first.group(1))]
    known = [w for w in words if w.lower() in AF.ALIAS]
    words = proper + known + [w for w in words if w not in proper and w not in known]
    if not words:
        return _t("goal_plain", lang), {"en": "Goal", "de": "Ziel", "it": "Obiettivo", "fr": "Objectif"}.get(lang, "Goal")
    name = _expand_name(words[0], text or "", skip)[:32]
    name = name[:1].upper() + name[1:]
    if is_trip(name, text):
        city = " " in name   # «Rio de Janeiro», «New York»: à / a, not au / in
        prep = "à" if city else "en" if name.lower().endswith("e") else "au"
        return _t("goal_trip", lang, d=name, prep=prep, itp="a" if city else "in"), name
    return _t("goal_thing", lang, d=name), name


def is_trip(name: str, text: str) -> bool:
    """A journey to a place («Rio de Janeiro»), not a named thing («Ferien in Sardinien», «neues E-Bike»)."""
    if AF.TRAVEL_W.match(name) or " " in name and not name.split()[-1][:1].isupper():
        return False
    return bool(AF.TRAVEL_W.search(text or "") or re.search(r"\b(go|fly|travel|reisen|fliegen|andare|viaggiare|aller|partir|voyager|nach|in)\b", text or "", re.I))


CONNECT = re.compile(r"(?:de|da|do|dos|das|del|della|di|du|des|la|le|los|las|of|in|en|sur|am)$", re.I)
HOLIDAY_W = re.compile(r"(?:ferien|urlaub|holidays?|vacations?|vacanz[ae]|vacances|badeferien|skiferien)", re.I)   # «Ferien in Sardinien»
ADJ = re.compile(r"(?:neue[nsmr]?|new|nuov[oaie]|nouve(?:au|lle|l)|eigene[nsmr]?)$", re.I)


def _expand_name(word: str, text: str, skip: set) -> str:
    """The whole name around the chosen word: «Rio de Janeiro», «New York», «neues E-Bike», «Ferien in Sardinien»."""
    toks = re.findall(r"[A-Za-zÄÖÜäöüÉÈéèàìòùç][\wÄÖÜäöüÉÈéèàìòùç'’-]*", text)
    i = next((k for k, t in enumerate(toks) if t == word), None)
    if i is None:
        i = next((k for k, t in enumerate(toks) if word in t.split("-")), None)
    if i is None:
        return word
    lo = hi = i

    def cap(k):   # a capitalised part of the name (not «I», not a question word or verb of the sentence)
        return 0 <= k < len(toks) and toks[k][:1].isupper() and len(toks[k]) >= 2 and toks[k].lower() not in skip and not AF.TRAVEL_W.fullmatch(toks[k])
    while hi - lo < 3:
        if cap(hi + 1):
            hi += 1
        elif hi + 2 < len(toks) and CONNECT.match(toks[hi + 1]) and toks[hi + 1].islower() and cap(hi + 2):
            hi += 2
        else:
            break
    while hi - lo < 3:
        if cap(lo - 1) and lo - 1 > 0:
            lo -= 1
        elif lo >= 2 and CONNECT.match(toks[lo - 1]) and toks[lo - 1].islower() and (cap(lo - 2) or HOLIDAY_W.fullmatch(toks[lo - 2])):
            lo -= 2
        else:
            break
    if lo >= 1 and ADJ.match(toks[lo - 1]):
        lo -= 1
    return " ".join(toks[lo:hi + 1])


def _months_to(need: float, per: float) -> int | None:
    return -(-A._c(need) // A._c(per)) if per > 0 and need > 0 else (0 if need <= 0 else None)


def answer(led: Ledger, cost: float, question: str, lang: str, goal_text: str = "") -> dict:
    """The verdict at the date asked (or the next salary), the time to afford, options from the flexible spending and the
    goal widget, as a reply with its evidence and the pinnable goal block."""
    today = led.today
    until = horizon(question, today) or horizon(goal_text, today)
    asked = until is not None
    if not until:
        sp = AF.spendable(led)
        until = dt.date.fromisoformat(str(sp["next_salary"])[:10]) - dt.timedelta(days=1) if sp.get("next_salary") else today + dt.timedelta(days=30)
    acc = accounts(led)
    main = led.main_account()
    mname = main.get("name") or "account"
    counted = {r["name"] for r in acc["reserve"] + acc["long_term"]}
    pr = project(led, until, counted)
    what, short_name = goal_label(goal_text or question, lang)
    cf = A.monthly_cashflow(led, 6)
    surplus = cf["net_average"]
    cf_ids = [i for m in cf["months"] for i in m["ids"]][:300]
    main_ids = AF._acc_ids(led, main)
    p = pr["projected"]
    words = AF.goal_words(f"{goal_text} {question}")
    mine = [r for r in acc["reserve"] + acc["long_term"] if r["goal"] and words and AF._matches(words, r["goal"])]
    acc["long_term"] = [r for r in acc["long_term"] if r not in mine]   # savings set aside for this very goal count for it
    acc["reserve"] = mine + [r for r in acc["reserve"] if r not in mine]
    res_rows = [r for r in mine if r["usable"] > 0] + sorted([r for r in acc["reserve"] if r["usable"] > 0 and r not in mine], key=lambda r: -r["usable"])
    lt_rows = sorted([r for r in acc["long_term"] if r["usable"] > 0], key=lambda r: -r["usable"])
    res_total = round(sum(r["usable"] for r in res_rows), 2)
    lt_total = round(sum(r["usable"] for r in lt_rows), 2)
    ev = [{"label": mname, "value": pr["start"], "projected": p, "booking_ids": main_ids},
          {"label": "forecast", "income": pr["income"], "bills": pr["bills"], "daily": pr["daily"], "booking_ids": (pr["income_ids"] or main_ids)},
          {"label": "usual spending", "daily": pr["daily"], "spend": pr["usual_spending"], "booking_ids": pr["daily_ids"][:200] or main_ids},
          {"label": "cost", "cost": cost, "booking_ids": main_ids},
          {"label": "left over per month (6 months)", "net_average": surplus, "abs": abs(surplus), "booking_ids": cf_ids}]
    for r in acc["reserve"] + acc["long_term"] + acc["earmarked"]:
        ev.append({"label": r["name"], "balance": r["balance"], "usable": r["usable"], "booking_ids": AF._acc_ids(led, r["acc"]) or main_ids})
    nc_items = [f"{r['name']} ({REASON[r['why']][lang if lang in REASON[r['why']] else 'en']})" if r["why"] not in ("pension", "child") else r["name"]
                for r in acc["earmarked"]]
    tips = flexible_spending(led)
    free_t = round(sum(t["cut"] for t in tips), 2)
    for t in tips:
        ev.append({"label": t["category"], "per_month": t["per_month"], "cut": t["cut"], "booking_ids": t["ids"][:200]})
    ev.append({"label": "20 % of the flexible spending", "freed": free_t, "booking_ids": [i for t in tips for i in t["ids"]][:200] or main_ids})
    tight = bool(pr["below_zero_around"]) or p < 0 or (surplus <= 0 and max(p, 0) + res_total < cost)
    # the goal widget: the reserve that would carry the goal (or the main account), target and date
    src = res_rows[0] if res_rows else (lt_rows[0] if lt_rows else None)
    title = _t("w_title", lang, name=short_name, target=f(cost).removesuffix(".00"), date=_d(until))
    gargs = {"name": short_name, "target": round(cost, 2), "target_date": until.isoformat(), "savings_account": (src or {"name": mname})["name"], "lang": lang,
             "trip": is_trip(short_name, goal_text or question), "earmarked": bool(src and src in mine)}
    block = goal_block(led, gargs)
    if tight:
        neg = pr["below_zero_around"]
        s = [_t("t_ack" if p + res_total < cost else "t_ack_maybe", lang, goal=short_name, c=f(cost), date=_d(until))]
        if neg or p < 0:
            # the lowest point before the date is the honest «short» figure; whole francs, never a negative CHF amount
            low = _lowest(led, until, counted)
            short = round(abs(min(low["balance"], 0)))
            first = _t("t_first", lang, main=mname, short=f"{short:,}".replace(",", "'"), neg=_d(low["date"]))
            ev.append({"label": "short", "value": float(short), "booking_ids": main_ids})
        else:
            sh = round(abs(surplus))
            first = _t("t_first_month", lang, short=f"{sh:,}".replace(",", "'"))
            ev.append({"label": "short per month", "value": float(sh), "booking_ids": cf_ids})
        if pr["missing_income"]:
            mi = pr["missing_income"][0]
            first += _t("t_missing", lang, amt=f(mi["usual_amount"]), src=mi["source"])
            ev.append({"label": mi["source"], "value": mi["usual_amount"], "booking_ids": mi.get("ids") or main_ids})
        s += [first, _t("t_path", lang), _t("t_help", lang)]
        if nc_items:
            s.append(_t("t_nc", lang, items=nc_items[0]) if len(nc_items) == 1 else _t("not_counted", lang, items=", ".join(nc_items)))
        return {"reply": " ".join(s), "evidence": {"accounts": ev, "forecast": pr}, "block": None, "affordable": False, "tight": True,
                "projected": p, "until": until.isoformat()}
    # verdict at the date
    lines = []
    if p >= cost:
        lines.append(_t("yes_income", lang, date=_d(until), main=mname, p=f(p), c=f(cost), what=what))
        ok, missing = True, 0.0
    elif p + res_total >= cost:
        r = round(cost - max(p, 0), 2)
        lines.append(_t("yes_reserve", lang, date=_d(until), main=mname, p=f(max(p, 0)), r=f(r), c=f(cost), what=what,
                        src=", ".join(f"{x['name']} (CHF {f(x['usable'])})" for x in res_rows[:2])))
        ev.append({"label": "from savings", "value": r, "booking_ids": AF._acc_ids(led, res_rows[0]["acc"]) or main_ids})
        ok, missing = True, r
    elif p + res_total + lt_total >= cost:
        base = round(max(p, 0) + res_total, 2)
        r = round(cost - base, 2)
        lines.append(_t("yes_lt", lang, date=_d(until), main=mname, p=f(base), r=f(r), c=f(cost), what=what,
                        src=", ".join(f"{x['name']} (CHF {f(x['usable'])})" for x in lt_rows[:2])))
        ev += [{"label": "covered", "value": base, "booking_ids": main_ids}, {"label": "from long-term savings", "value": r, "booking_ids": main_ids}]
        ok, missing = True, r
    else:
        base = round(max(p, 0) + res_total + lt_total, 2)
        missing = round(cost - base, 2)
        lines.append(_t("no", lang, date=_d(until), main=mname, p=f(base), m=f(missing), c=f(cost), what=what))
        ev += [{"label": "available by then", "value": base, "booking_ids": main_ids}, {"label": "missing", "value": missing, "booking_ids": main_ids}]
        ok = False
    lines.append(_t("how", lang, date=_d(pr["forecast_until"]), start=f(pr["start"]), inc=f(pr["income"]), bills=f(pr["bills"]), daily=f(pr["daily"]))
                 + ((" " + _t("beyond" if surplus >= 0 else "beyond_neg", lang, n=pr["months_beyond"], s=f(abs(surplus)))) if pr["months_beyond"] else "")
                 + ((" " + _t("not_counted", lang, items=", ".join(nc_items))) if nc_items else ""))
    # time to afford from income alone (the part not covered by the account at the date)
    need = round(cost - max(p, 0), 2)
    more, more_ev = time_and_options(need, surplus, cf_ids, tips, free_t, until, lang)
    lines += more
    ev += more_ev
    lines.append(_t("offer", lang, title=title))
    return {"reply": "\n".join(lines), "evidence": {"accounts": ev, "forecast": pr}, "block": block, "goal_args": gargs,
            "affordable": ok, "tight": False, "projected": p, "until": until.isoformat(), "missing": missing}


def time_and_options(need: float, surplus: float, cf_ids: list, tips: list, free_t: float, start: dt.date, lang: str) -> tuple[list[str], list[dict]]:
    """The time to afford the part still needed from income alone (from the start date) and up to 3 options from the
    flexible spending, as reply lines with their evidence (also used by the answer from the customer's own offer)."""
    lines, ev = [], []
    n = _months_to(need, surplus)
    if need > 0 and n is not None:
        lines.append(_t("time_months", lang, s=f(surplus), need=f(need), n=n, when=f"{A._month_add(start, n):%m.%Y}"))
        ev.append({"label": "still needed from income", "value": need, "booking_ids": cf_ids})
    elif need > 0:
        lines.append(_t("time_none", lang, s=f(abs(surplus))))
    if tips:
        earlier = ""
        if need > 0 and n:
            n2 = _months_to(need, surplus + free_t)
            if n2 is not None and n - n2 >= 1:
                earlier = _t("earlier", lang, n=n - n2)
        names = [FLEXIBLE[t["category"]].get(lang, FLEXIBLE[t["category"]]["en"]) for t in tips]
        items = ", ".join(_t("tip_item", lang, cat=nm[:1].upper() + nm[1:] if i == 0 else nm, v=f(t["per_month"])) for i, (nm, t) in enumerate(zip(names, tips)))
        lines.append(_t("tips", lang, items=items, t=f(free_t), earlier=earlier))
    return lines, ev


def offer_widget(led: Ledger, name: str, target: float, due: dt.date, savings_account: str, need: float, affordable: bool,
                 lang: str, question: str = "", earmarked: bool = False) -> dict:
    """The goal widget offer for an answer from the customer's own offer document: the goal block (saved so far on the
    savings account, months left, monthly amount needed), one offer sentence and, when not yet affordable, the time to
    afford the missing part and the options from the flexible spending."""
    gargs = {"name": name, "target": round(target, 2), "target_date": due.isoformat(), "savings_account": savings_account, "lang": lang,
             "trip": is_trip(name, question), "earmarked": earmarked}
    block = goal_block(led, gargs)
    lines, ev = [], [{"label": "goal widget target", "target": round(target, 2), "booking_ids": block["booking_ids"][:40]}]
    if not affordable:
        cf = A.monthly_cashflow(led, 6)
        cf_ids = [i for m in cf["months"] for i in m["ids"]][:300]
        tips = flexible_spending(led)
        free_t = round(sum(t["cut"] for t in tips), 2)
        ev.append({"label": "left over per month (6 months)", "net_average": cf["net_average"], "abs": abs(cf["net_average"]), "booking_ids": cf_ids})
        for t in tips:
            ev.append({"label": t["category"], "per_month": t["per_month"], "cut": t["cut"], "booking_ids": t["ids"][:200]})
        if tips:
            ev.append({"label": "20 % of the flexible spending", "freed": free_t, "booking_ids": [i for t in tips for i in t["ids"]][:200]})
        more, more_ev = time_and_options(round(need, 2), cf["net_average"], cf_ids, tips, free_t, led.today, lang)
        lines += more
        ev += more_ev
    lines.append(_t("offer_short", lang, title=block["title"]))
    return {"lines": lines, "evidence": ev, "block": block, "goal_args": gargs}


def _lowest(led: Ledger, until: dt.date, counted: set[str]) -> dict:
    """The lowest point of the everyday account until the date (balance forecast with the usual daily spending)."""
    fc = A.liquidity_forecast(led, max((until - led.today).days, 1))
    pts = [x for x in fc["points"] if x["date"] <= until.isoformat()]
    if not pts:
        return {"date": led.today.isoformat(), "balance": float(led.main_account().get("current_balance_chf") or 0)}
    low = min(pts, key=lambda x: x["balance_with_daily_spending"])
    return {"date": low["date"], "balance": low["balance_with_daily_spending"]}


# ------------------------------------------------------------------------------------------------ the goal widget
def goal_block(led: Ledger, a: dict) -> dict:
    """Progress towards a goal (refreshed monthly when saved): saved so far on the chosen savings account, months left
    to the target date and the monthly amount still needed."""
    lang = a.get("lang") or "en"
    target = float(a.get("target") or 0)
    until = dt.date.fromisoformat(str(a.get("target_date"))[:10])
    acc = next((x for x in led.accounts if a.get("savings_account") in (x.get("name"), x.get("account_id"))), None) or led.main_account()
    bal = max(float(acc.get("current_balance_chf") or 0), 0.0)
    saved = round(min(bal, target), 2)
    months_left = max((until.year - led.today.year) * 12 + until.month - led.today.month, 0)
    per = round((target - saved) / months_left, 2) if months_left and target > saved else round(max(target - saved, 0), 2)
    pct = int(100 * saved / target) if target else 0
    name = a.get("name") or "Goal"
    title = _t("w_title", lang, name=name, target=f(target).removesuffix(".00"), date=_d(until))
    # honest progress: money on an account set aside for this goal is «saved»; a general account only «covers» it
    earmarked = a.get("earmarked")
    if earmarked is None:
        earmarked = bool(acc.get("savings_goal")) and AF._matches(AF.goal_words(name), acc.get("savings_goal") or "")
    pre = "" if earmarked else "c_"
    if pct >= 100:
        status = _t("w_done_trip" if a.get("trip", is_trip(name, "")) else "w_done", lang, d=name)
    else:
        status = _t(pre + "w_status", lang, pct=pct, per=f(per), n=months_left)
    foot = _t(pre + "w_foot", lang, acc=acc.get("name"), saved=f(saved), target=f(target), pct=pct, left=months_left, per=f(per))
    ids = AF._acc_ids(led, acc, 40)
    slices = [{"label": _t(pre + "w_slice_saved", lang), "value": saved, "booking_ids": ids}]
    if target - saved > 0.005:
        slices.append({"label": _t("w_slice_needed", lang), "value": round(target - saved, 2)})
    return {"kind": "kpi", "title": title, "pinnable": True, "live_suggested": True, "goal": True, "view": "goal_ring",
            "booking_ids": ids,
            "spec": {"type": "kpi", "title": title, "currency": "CHF", "value": saved, "label": _t(pre + "w_saved", lang, acc=acc.get("name")),
                     "subtitle": status, "footnote": foot,
                     "target": target, "months_left": months_left, "per_month_needed": per, "progress_pct": pct, "earmarked": earmarked},
            # on the e-banking dashboard: a progress ring (html, web/html_widgets.goal_ring_html) drawn from this donut spec
            "pin_spec": {"type": "donut", "title": title, "currency": "CHF", "subtitle": status, "footnote": foot, "data": slices,
                         "progress_pct": pct, "saved": saved, "target": target}}


def run(led: Ledger, name: str, a: dict):
    b = goal_block(led, a or {})
    return {"title": b["title"], **{k: b["spec"][k] for k in ("value", "target", "months_left", "per_month_needed", "progress_pct")}}, [b]
