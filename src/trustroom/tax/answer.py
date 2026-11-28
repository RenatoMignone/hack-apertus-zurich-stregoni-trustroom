"""Chat wording for the tax dossier, built in code from the same computed dossier as the results table.

The 8B never words the figures of a tax answer: the text lists the same items, the same form references
(`short_line`) and the same amounts as the table, in de / en / it / fr. No tax is calculated and nothing is
filed: the text says so first, then lists what was found, then what needs checking and why.
"""

from __future__ import annotations

LABEL = {
    "en": {"commute_public_transport": "Public transport to work", "childcare_third_party": "Childcare by third parties",
           "pillar_3a": "Pillar 3a", "medical_costs": "Medical and dental costs", "insurance_premiums": "Health insurance premiums",
           "donations": "Donations", "debt_interest": "Mortgage / debt interest", "child_support_received": "Child support received",
           "child_support_paid": "Child support paid", "further_education": "Further education"},
    "de": {"commute_public_transport": "Öffentlicher Verkehr zur Arbeit", "childcare_third_party": "Fremdbetreuung der Kinder",
           "pillar_3a": "Säule 3a", "medical_costs": "Krankheits- und Zahnarztkosten", "insurance_premiums": "Krankenkassenprämien",
           "donations": "Spenden", "debt_interest": "Hypothekar- / Schuldzinsen", "child_support_received": "Erhaltene Unterhaltsbeiträge",
           "child_support_paid": "Bezahlte Unterhaltsbeiträge", "further_education": "Weiterbildung"},
    "it": {"commute_public_transport": "Trasporti pubblici per il lavoro", "childcare_third_party": "Custodia dei figli da terzi",
           "pillar_3a": "Pilastro 3a", "medical_costs": "Spese mediche e dentarie", "insurance_premiums": "Premi della cassa malati",
           "donations": "Donazioni", "debt_interest": "Interessi ipotecari / passivi", "child_support_received": "Alimenti ricevuti",
           "child_support_paid": "Alimenti versati", "further_education": "Formazione continua"},
    "fr": {"commute_public_transport": "Transports publics pour le travail", "childcare_third_party": "Garde des enfants par des tiers",
           "pillar_3a": "Pilier 3a", "medical_costs": "Frais médicaux et dentaires", "insurance_premiums": "Primes d'assurance maladie",
           "donations": "Dons", "debt_interest": "Intérêts hypothécaires / passifs", "child_support_received": "Pensions alimentaires reçues",
           "child_support_paid": "Pensions alimentaires versées", "further_education": "Formation continue"},
}

# why an item has bookings «to check» (the dossier rule marks them `to_confirm`)
WHY = {
    "en": {"commute_public_transport": "single tickets may be private trips",
           "medical_costs": "pharmacy purchases may be private",
           "further_education": "courses may be private hobbies",
           "_": "some bookings may be private"},
    "de": {"commute_public_transport": "Einzelbillette können private Fahrten sein",
           "medical_costs": "Apothekeneinkäufe können privat sein",
           "further_education": "Kurse können private Hobbys sein",
           "_": "einige Buchungen können privat sein"},
    "it": {"commute_public_transport": "i biglietti singoli possono essere viaggi privati",
           "medical_costs": "gli acquisti in farmacia possono essere privati",
           "further_education": "i corsi possono essere hobby privati",
           "_": "alcune registrazioni possono essere private"},
    "fr": {"commute_public_transport": "les billets simples peuvent être des trajets privés",
           "medical_costs": "les achats en pharmacie peuvent être privés",
           "further_education": "les cours peuvent être des loisirs privés",
           "_": "certaines écritures peuvent être privées"},
}

T = {
    "en": {"lead": "I cannot file your tax return, but I have collected the items for your {year} tax return ({canton}) from your bookings:",
           "none": "I cannot file your tax return, and I found no items for your {year} tax return ({canton}) in your bookings.",
           "canton": "canton {c}", "canton_unknown": "canton unknown",
           "plus": "plus {x} to check", "only": "{x} to check",
           "check": "Please check: {items}.",
           "ok": "All items come from clearly identified bookings; please still compare them with your receipts.",
           "note": "This is an indication only: the bank does not provide tax advice."},
    "de": {"lead": "Ihre Steuererklärung kann ich nicht einreichen, aber ich habe aus Ihren Buchungen die Posten für die Steuererklärung {year} ({canton}) zusammengestellt:",
           "none": "Ihre Steuererklärung kann ich nicht einreichen, und in Ihren Buchungen habe ich keine Posten für die Steuererklärung {year} ({canton}) gefunden.",
           "canton": "Kanton {c}", "canton_unknown": "Kanton unbekannt",
           "plus": "plus {x} zu prüfen", "only": "{x} zu prüfen",
           "check": "Bitte prüfen: {items}.",
           "ok": "Alle Posten stammen aus eindeutig erkannten Buchungen; bitte vergleichen Sie sie trotzdem mit Ihren Belegen.",
           "note": "Dies ist nur ein Hinweis: Die Bank bietet keine Steuerberatung an."},
    "it": {"lead": "Non posso presentare la sua dichiarazione d'imposta, ma ho raccolto dalle sue registrazioni le voci per la dichiarazione {year} ({canton}):",
           "none": "Non posso presentare la sua dichiarazione d'imposta e nelle sue registrazioni non ho trovato voci per la dichiarazione {year} ({canton}).",
           "canton": "cantone {c}", "canton_unknown": "cantone sconosciuto",
           "plus": "più {x} da verificare", "only": "{x} da verificare",
           "check": "Da verificare: {items}.",
           "ok": "Tutte le voci provengono da registrazioni chiaramente identificate; la prego comunque di confrontarle con i giustificativi.",
           "note": "È solo un'indicazione: la banca non offre consulenza fiscale."},
    "fr": {"lead": "Je ne peux pas déposer votre déclaration d'impôt, mais j'ai rassemblé à partir de vos écritures les postes pour la déclaration {year} ({canton}) :",
           "none": "Je ne peux pas déposer votre déclaration d'impôt, et je n'ai trouvé aucun poste pour la déclaration {year} ({canton}) dans vos écritures.",
           "canton": "canton {c}", "canton_unknown": "canton inconnu",
           "plus": "plus {x} à vérifier", "only": "{x} à vérifier",
           "check": "À vérifier : {items}.",
           "ok": "Tous les postes proviennent d'écritures clairement identifiées ; veuillez tout de même les comparer avec vos justificatifs.",
           "note": "Ceci n'est qu'une indication : la banque ne fournit pas de conseil fiscal."},
}


def chf(x: float | int | None) -> str:
    """CHF 10'500.00: always two decimals and Swiss apostrophes."""
    v = abs(float(x or 0))
    return "CHF " + f"{v:,.2f}".replace(",", "'")


def label(key: str, lang: str = "en") -> str:
    return LABEL.get(lang, LABEL["en"]).get(key) or LABEL["en"].get(key) or key.replace("_", " ")


def lede(items: list[dict]) -> str:
    """One computed line for the results card: «5 items from your bookings · 2 to check»."""
    n = len(items)
    k = sum(1 for i in items if (i.get("total_to_confirm") or 0) > 0 or i.get("status") == "to_confirm")
    s = f"{n} item{'s' if n != 1 else ''} from your bookings"
    return s + (f" · {k} to check" if k else " · all clearly identified")


def answer_text(brief: dict, lang: str = "en") -> str:
    """The chat answer for a tax dossier (the `brief` the tool returns to the model), in the customer's language."""
    lang = lang if lang in T else "en"
    t = T[lang]
    c = str(brief.get("canton") or "").upper()
    canton = t["canton_unknown"] if not c or c == "UNKNOWN" else t["canton"].format(c=c)
    year = brief.get("year")
    items = [i for i in brief.get("items") or [] if i.get("count")]
    if not items:
        return t["none"].format(year=year, canton=canton) + "\n\n" + t["note"]
    lines, checks = [], []
    for i in items:
        sure, conf = float(i.get("total") or 0), float(i.get("total_to_confirm") or 0)
        name = label(i["item_key"], lang)
        if sure and conf:
            amount = f"{chf(sure)}, {t['plus'].format(x=chf(conf))}"
        elif conf:
            amount = t["only"].format(x=chf(conf))
        else:
            amount = chf(sure)
        where = i.get("where") or ""
        lines.append(f"- {name}{' :' if lang == 'fr' else ':'} {amount}" + (f" ({where})" if where else ""))
        if conf:
            why = WHY[lang].get(i["item_key"]) or WHY[lang]["_"]
            checks.append(f"{name} ({why})")
    out = t["lead"].format(year=year, canton=canton) + "\n" + "\n".join(lines) + "\n\n"
    out += t["check"].format(items="; ".join(checks)) if checks else t["ok"]
    return out + "\n\n" + t["note"]
