"""Clarification forms: when the assistant needs details from the customer it adds a small «ask_form» block to the answer.

The block is rendered as a compact card with input fields under the answer; on submit the page fills `template` with the
values and sends it as an ordinary chat message (no new endpoint, typing or voice stay alternatives). The text question
stays in the reply as well (screen readers, voice output, evaluation).

Block contract (other branches emit it through `ask_form(...)`):
    {"type": "ask_form", "id": "<uuid>", "title": "...", "lang": "de|en|it|fr",
     "fields": [{"name": "amount", "label": "Cost", "kind": "money", "currency": "CHF", "required": true, "placeholder": "..."},
                {"name": "date", "label": "By when", "kind": "date" | "month", "required": false},
                {"name": "choice", "label": "...", "kind": "choice", "options": ["…", "…"]},
                {"name": "text", "label": "...", "kind": "text"}],
     "submit": "<button label>", "template": "<follow-up message with {amount} {date} … placeholders>"}

Template conventions (filled by the page): `{a|b}` takes the first non-empty of fields a and b; a part in square brackets
`[ and I need it by {date}]` is dropped when a placeholder inside it is empty. Money is sent as «9'000», a date as
«31.01.2027», a month as «January 2027» (in the block's language). Date and month pickers start today unless the field has "past": true.
"""

from __future__ import annotations

import re
import uuid

LANGS = ("en", "de", "it", "fr")
KINDS = {"money", "date", "month", "choice", "text"}

# common field labels and placeholders: field_label("amount", "de") → «Betrag»
LABELS = {
    "amount":  {"en": "Amount", "de": "Betrag", "it": "Importo", "fr": "Montant"},
    "cost":    {"en": "Cost", "de": "Kosten", "it": "Costo", "fr": "Coût"},
    "by_when": {"en": "By when", "de": "Bis wann", "it": "Entro quando", "fr": "Pour quand"},
    "date":    {"en": "Date", "de": "Datum", "it": "Data", "fr": "Date"},
    "exec_date": {"en": "Payment date (optional)", "de": "Ausführungsdatum (optional)", "it": "Data di esecuzione (facoltativa)",
                  "fr": "Date d'exécution (facultative)"},
    "payee":   {"en": "Payee", "de": "Empfänger", "it": "Beneficiario", "fr": "Bénéficiaire"},
    "period":  {"en": "Period", "de": "Zeitraum", "it": "Periodo", "fr": "Période"},
    "month":   {"en": "Or a specific month", "de": "Oder ein bestimmter Monat", "it": "Oppure un mese preciso", "fr": "Ou un mois précis"},
    "text":    {"en": "Details", "de": "Angaben", "it": "Dettagli", "fr": "Détails"},
}
PLACEHOLDERS = {
    "money": {"en": "e.g. 9'000", "de": "z. B. 9'000", "it": "p. es. 9'000", "fr": "p. ex. 9'000"},
    "payee": {"en": "e.g. Lina Meier", "de": "z. B. Lina Meier", "it": "p. es. Lina Meier", "fr": "p. ex. Lina Meier"},
}
SUBMIT = {
    "check": {"en": "Check it", "de": "Prüfen", "it": "Verifica", "fr": "Vérifier"},
    "prepare": {"en": "Prepare the payment", "de": "Zahlung vorbereiten", "it": "Prepara il pagamento", "fr": "Préparer le paiement"},
    "show": {"en": "Show", "de": "Anzeigen", "it": "Mostra", "fr": "Afficher"},
}
PERIODS = {
    "en": ["this month", "last month", "this year", "last year"],
    "de": ["diesen Monat", "letzten Monat", "dieses Jahr", "letztes Jahr"],
    "it": ["questo mese", "il mese scorso", "quest'anno", "l'anno scorso"],
    "fr": ["ce mois-ci", "le mois dernier", "cette année", "l'année dernière"],
}


def _lang(lang: str | None) -> str:
    return lang if lang in LANGS else "en"


def field_label(key: str, lang: str) -> str:
    return LABELS.get(key, {}).get(_lang(lang)) or key


def field(name: str, kind: str, lang: str, label: str | None = None, required: bool = False, **extra) -> dict:
    """One field with the common label for `name` (or `label`) in the customer's language."""
    f = {"name": name, "label": label or field_label(name, lang), "kind": kind, "required": bool(required)}
    if kind == "money":
        f.setdefault("currency", "CHF")
        f["placeholder"] = PLACEHOLDERS["money"][_lang(lang)]
    f.update({k: v for k, v in extra.items() if v is not None})
    return f


def ask_form(lang: str, title: str, fields: list[dict], submit: str, template: str) -> dict:
    """The «ask_form» block. Fields are checked (known kind, safe name, choice options as strings); a field the template
    does not use is dropped, so the card never asks for something the follow-up message would not carry."""
    clean = []
    for f in fields or []:
        name, kind = str(f.get("name") or ""), f.get("kind")
        if not re.fullmatch(r"[a-z_][a-z0-9_]{0,30}", name) or kind not in KINDS or not re.search(r"\{[^}]*\b" + name + r"\b[^}]*\}", template or ""):
            continue
        g = {"name": name, "label": str(f.get("label") or field_label(name, lang))[:60], "kind": kind, "required": bool(f.get("required"))}
        if kind == "money":
            g["currency"] = str(f.get("currency") or "CHF")[:3]
        if kind == "choice":
            opts = [str(o)[:40] for o in (f.get("options") or []) if str(o).strip()][:8]
            if not opts:
                continue
            g["options"] = opts
        if f.get("placeholder"):
            g["placeholder"] = str(f["placeholder"])[:40]
        if kind in ("date", "month") and f.get("past"):
            g["past"] = True   # a period in the past (spending): no today+ limit on the picker
        clean.append(g)
    return {"type": "ask_form", "id": uuid.uuid4().hex[:10], "lang": _lang(lang), "title": str(title or "")[:160],
            "fields": clean, "submit": str(submit or SUBMIT["check"][_lang(lang)])[:40], "template": str(template or "")[:400]}


def is_ask_form(block) -> bool:
    return isinstance(block, dict) and block.get("type") == "ask_form" and isinstance(block.get("fields"), list) \
        and bool(block["fields"]) and isinstance(block.get("template"), str)


# ------------------------------------------------------------------------------------------ the three places

def afford_form(lang: str) -> dict:
    """«Can I afford a weekend in Paris?» without a cost: cost + by when."""
    lg = _lang(lang)
    title = {"en": "How much would it cost, and by when?", "de": "Wie viel kostet es, und bis wann?",
             "it": "Quanto costa e entro quando?", "fr": "Combien cela coûte-t-il, et pour quand ?"}[lg]
    template = {"en": "It costs CHF {amount}[ and I need the money by {date}]. Can I afford it?",
                "de": "Es kostet CHF {amount}[ und ich brauche das Geld bis {date}]. Kann ich mir das leisten?",
                "it": "Costa CHF {amount}[ e mi servono i soldi entro {date}]. Posso permettermelo?",
                "fr": "Cela coûte CHF {amount}[ et j'ai besoin de l'argent pour {date}]. Puis-je me le permettre ?"}[lg]
    return ask_form(lg, title, [field("amount", "money", lg, label=field_label("cost", lg), required=True),
                                field("date", "month", lg, label=field_label("by_when", lg))],
                    SUBMIT["check"][lg], template)


def payment_form(lang: str, payee: str | None = None) -> dict:
    """«Pay something» without payee/amount: payee + amount + optional date. With the payee known only the amount is asked."""
    lg = _lang(lang)
    if payee:
        title = {"en": f"How much should go to {payee}?", "de": f"Welcher Betrag soll an {payee} gehen?",
                 "it": f"Quale importo per {payee}?", "fr": f"Quel montant pour {payee} ?"}[lg]
        template = {"en": "CHF {amount}", "de": "CHF {amount}", "it": "CHF {amount}", "fr": "CHF {amount}"}[lg]
        return ask_form(lg, title, [field("amount", "money", lg, required=True)], SUBMIT["prepare"][lg], template)
    title = {"en": "Who should the payment go to, and how much?", "de": "An wen und über welchen Betrag?",
             "it": "A chi e per quale importo?", "fr": "À qui et pour quel montant ?"}[lg]
    # the payee is closed by a comma: «Pay CHF 120 to Lina Meier, on 15.12.2026» keeps the date out of the name
    template = {"en": "Pay CHF {amount} to {payee}[, on {date}]",
                "de": "Zahle CHF {amount} an {payee}[, am {date}]",
                "it": "Paga CHF {amount} a {payee}[, il {date}]",
                "fr": "Je veux payer CHF {amount} à {payee}[, le {date}]"}[lg]
    return ask_form(lg, title, [field("payee", "text", lg, required=True, placeholder=PLACEHOLDERS["payee"][lg]),
                                field("amount", "money", lg, required=True),
                                field("date", "date", lg, label=field_label("exec_date", lg))],
                    SUBMIT["prepare"][lg], template)


def period_form(lang: str, question: str, vague: str | None = None) -> dict:
    """A spending question whose period could not be read: the same question again with a chosen period."""
    lg = _lang(lang)
    title = {"en": "Which period do you mean?", "de": "Welchen Zeitraum meinen Sie?",
             "it": "Quale periodo intende?", "fr": "Quelle période voulez-vous dire ?"}[lg]
    q = re.sub(r"\s+", " ", (question or "").replace("{", "(").replace("}", ")").replace("[", "(").replace("]", ")")).strip()
    if vague:   # «… seit Augstä?» → «… ({period|month})?»; the unread word and the «since» before it go
        q = re.sub(r"(?:\b(?:since|seit|sit|sid|dal|dall'|da|depuis)\s+)?" + re.escape(vague) + r"\b", "{period|month}", q, count=1, flags=re.I)
    if "{period|month}" not in q:
        q = q.rstrip(" ?.!") + " – {period|month}" + ("?" if q.endswith("?") else "")
    return ask_form(lg, title, [field("period", "choice", lg, options=PERIODS[lg]),
                                field("month", "month", lg, label=field_label("month", lg), past=True)],
                    SUBMIT["show"][lg], q)
