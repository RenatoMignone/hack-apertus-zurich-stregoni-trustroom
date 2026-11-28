"""Serve account alerts, saved conversations, the local audit view and voice transcription."""

from __future__ import annotations

import datetime as dt
import os
import re

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from trustroom.assistant import guardrails as G
from trustroom.banking import analytics as A, trace
from trustroom.persistence import store

from .sessions import authenticated_customer, authorized_ledger


router = APIRouter()


class CtxRequest(BaseModel):
    context: dict
    conversation_id: int | None = None


def _ch(n: float) -> str:
    return f"{float(n):,.2f}".replace(",", "'")


@router.post("/api/suggestions")
async def suggestions(req: CtxRequest) -> dict:
    """Up to 4 starter questions for the welcome screen, chosen in code from what the signed-in customer actually has
    (a mortgage, savings goals, a credit card, regular income that is late, a tight month), not from who they are."""
    token = req.context.get("access_token")
    await authenticated_customer(token)
    led = await authorized_ledger(token, req.context)
    out = []
    for m in A.missing_income(led)[:1]:   # same wording as the alert, naming the payer from the customer's bookings
        out.append(f"Has the payment from {m['source']} arrived this month?")
    main = led.main_account()
    due = sum(float(u.get("amount_chf") or u.get("amount") or 0) for u in led.upcoming
              if led.today.isoformat() <= u.get("due_date", "") <= (led.today + dt.timedelta(days=30)).isoformat())
    if due and due >= 0.6 * float(main.get("current_balance_chf") or 0):
        out.append("Will my money last until the next salary?")
    if led.loans:
        out += ["When does my next mortgage tranche mature?", f"How much mortgage interest did we pay in {led.today.year - 1}?"]
    if any(a.get("savings_goal") for a in led.accounts):
        out.append("Am I on track with my savings goals?")
    if any(e.type == "credit_card" for e in led.entries):
        out.append("Which of my subscriptions got more expensive?")
    out += ["Where did my money go last month?", "Which bills are due in the next 30 days?",
            "Show my income and spending for the last 6 months"]
    return {"questions": list(dict.fromkeys(out))[:4]}


class TraceRequest(BaseModel):
    context: dict
    ids: list[str] = []


@router.post("/api/trace")
async def trace_items(req: TraceRequest) -> dict:
    """«Show transactions»: the exact items behind a result (account bookings and card purchases), their total and the
    e-banking pages that show them. Only IDs in the signed-in customer's own ledger are resolved."""
    token = req.context.get("access_token")
    await authenticated_customer(token)
    led = await authorized_ledger(token, req.context)
    return trace.items(led, [i for i in req.ids[:2000] if isinstance(i, str)])


# ---------------------------------------------------------------- proactive hints (POST /api/alerts)
# Texts in the four languages; every figure is filled in from banking/analytics.py (computed in code, with booking IDs).
_ALERT_T = {
    "missing-income": {
        "title": {"en": "{src} has not arrived yet", "de": "{src} ist noch nicht eingegangen",
                  "it": "{src} non è ancora arrivato", "fr": "{src} n'est pas encore arrivé"},
        "text": {"en": "Usually CHF {amt} by day {day} of the month; last received {last}.",
                 "de": "Normalerweise CHF {amt} bis zum {day}. des Monats; zuletzt erhalten am {last}.",
                 "it": "Di solito CHF {amt} entro il giorno {day} del mese; ultimo accredito il {last}.",
                 "fr": "D'habitude CHF {amt} d'ici le {day} du mois; dernière réception le {last}."},
        "question": {"en": "Has the payment from {src} arrived this month?", "de": "Ist die Zahlung von {src} diesen Monat eingegangen?",
                     "it": "Il pagamento di {src} è arrivato questo mese?", "fr": "Le paiement de {src} est-il arrivé ce mois-ci?"},
    },
    "below-zero": {
        "title": {"en": "{acc} may go below zero", "de": "{acc} könnte unter null fallen",
                  "it": "{acc} potrebbe scendere sotto zero", "fr": "{acc} pourrait passer sous zéro"},
        "text": {"en": "With your usual spending, expected around {date}. A few small steps can help.",
                 "de": "Mit Ihren üblichen Ausgaben etwa um den {date}. Ein paar kleine Schritte können helfen.",
                 "it": "Con le sue spese abituali, verso il {date}. Qualche piccolo passo può aiutare.",
                 "fr": "Avec vos dépenses habituelles, vers le {date}. Quelques petits pas peuvent aider."},
        "question": {"en": "Will my money last until the next salary?", "de": "Reicht mein Geld bis zum nächsten Lohn?",
                     "it": "I miei soldi bastano fino al prossimo stipendio?", "fr": "Mon argent suffira-t-il jusqu'au prochain salaire?"},
    },
    "bills-due": {
        "title": {"en": "{n} payment{s} due in the next 7 days", "de": "{n} Zahlung{s_de} in den nächsten 7 Tagen fällig",
                  "it": "{n} pagament{s_it} in scadenza nei prossimi 7 giorni", "fr": "{n} paiement{s} à échéance dans les 7 prochains jours"},
        "text": {"en": "CHF {amt} in total, next: {payee} on {date}.", "de": "Insgesamt CHF {amt}, als Nächstes: {payee} am {date}.",
                 "it": "CHF {amt} in totale, il prossimo: {payee} il {date}.", "fr": "CHF {amt} au total, prochain: {payee} le {date}."},
        "question": {"en": "Which payments are due in the next 7 days?", "de": "Welche Zahlungen sind in den nächsten 7 Tagen fällig?",
                     "it": "Quali pagamenti scadono nei prossimi 7 giorni?", "fr": "Quels paiements arrivent à échéance dans les 7 prochains jours?"},
    },
    "missing-payment": {
        "title": {"en": "No payment to {payee} this month", "de": "Diesen Monat keine Zahlung an {payee}",
                  "it": "Nessun pagamento a {payee} questo mese", "fr": "Aucun paiement à {payee} ce mois-ci"},
        "text": {"en": "Usually CHF {amt} to {payee} by day {day}; nothing this month yet — maybe it was forgotten.",
                 "de": "Normalerweise CHF {amt} an {payee} bis zum {day}. des Monats; diesen Monat noch nichts — vielleicht ging es vergessen.",
                 "it": "Di solito CHF {amt} a {payee} entro il giorno {day}; questo mese ancora niente — forse è stato dimenticato.",
                 "fr": "D'habitude CHF {amt} à {payee} d'ici le {day} du mois; rien encore ce mois-ci — peut-être un oubli."},
        "question": {"en": "Have I paid {payee} this month?", "de": "Habe ich {payee} diesen Monat bezahlt?",
                     "it": "Ho pagato {payee} questo mese?", "fr": "Ai-je payé {payee} ce mois-ci?"},
    },
    "card-country": {
        "title": {"en": "Card payment in {where}", "de": "Kartenzahlung in {where}", "it": "Pagamento con carta in {where}",
                  "fr": "Paiement par carte {where}"},
        "text": {"en": "Card payment of CHF {amt} at {merchant} in {where} on {date}; you rarely pay there — please check it's yours.",
                 "de": "Kartenzahlung von CHF {amt} bei {merchant} in {where} am {date}; dort zahlen Sie selten — bitte prüfen Sie, ob sie von Ihnen ist.",
                 "it": "Pagamento con carta di CHF {amt} presso {merchant} in {where} il {date}; lì paga raramente — controlli che sia suo.",
                 "fr": "Paiement par carte de CHF {amt} chez {merchant} {where} le {date}; vous y payez rarement — vérifiez qu'il est bien de vous."},
        "question": {"en": "Show my card payment at {merchant} on {date}", "de": "Zeige meine Kartenzahlung bei {merchant} am {date}",
                     "it": "Mostra il mio pagamento con carta presso {merchant} del {date}", "fr": "Montre mon paiement par carte chez {merchant} du {date}"},
    },
    "left-before-salary": {
        "title": {"en": "Money left before the salary", "de": "Geld übrig vor dem Lohn", "it": "Soldi rimasti prima dello stipendio",
                  "fr": "Argent restant avant le salaire"},
        "text": {"en": "On average CHF {amt} was still on your {acc} the day before the salary (last {n} months).",
                 "de": "Im Durchschnitt waren am Tag vor dem Lohn noch CHF {amt} auf Ihrem {acc} (letzte {n} Monate).",
                 "it": "In media il giorno prima dello stipendio sul suo {acc} c'erano ancora CHF {amt} (ultimi {n} mesi).",
                 "fr": "En moyenne, la veille du salaire, il restait encore CHF {amt} sur votre {acc} (les {n} derniers mois)."},
        "question": {"en": "How much is usually left before my salary?", "de": "Wie viel bleibt normalerweise vor meinem Lohn übrig?",
                     "it": "Quanto mi rimane di solito prima dello stipendio?", "fr": "Combien me reste-t-il d'habitude avant mon salaire?"},
    },
}
# country names for the card hint (ISO code as fallback); a debit-card booking without a country shows its currency
_COUNTRY = {
    "DE": ("Germany", "Deutschland", "Germania", "en Allemagne"), "FR": ("France", "Frankreich", "Francia", "en France"),
    "IT": ("Italy", "Italien", "Italia", "en Italie"), "AT": ("Austria", "Österreich", "Austria", "en Autriche"),
    "ES": ("Spain", "Spanien", "Spagna", "en Espagne"), "PT": ("Portugal", "Portugal", "Portogallo", "au Portugal"),
    "GR": ("Greece", "Griechenland", "Grecia", "en Grèce"), "NL": ("the Netherlands", "den Niederlanden", "Olanda", "aux Pays-Bas"),
    "GB": ("the United Kingdom", "Grossbritannien", "Regno Unito", "au Royaume-Uni"), "IE": ("Ireland", "Irland", "Irlanda", "en Irlande"),
    "US": ("the USA", "den USA", "USA", "aux États-Unis"), "LI": ("Liechtenstein", "Liechtenstein", "Liechtenstein", "au Liechtenstein"),
    "TH": ("Thailand", "Thailand", "Thailandia", "en Thaïlande"), "JP": ("Japan", "Japan", "Giappone", "au Japon"),
    "TR": ("Turkey", "der Türkei", "Turchia", "en Turquie"), "HR": ("Croatia", "Kroatien", "Croazia", "en Croatie"),
    "BE": ("Belgium", "Belgien", "Belgio", "en Belgique"), "PL": ("Poland", "Polen", "Polonia", "en Pologne"),
    "CZ": ("Czechia", "Tschechien", "Cechia", "en Tchéquie"), "HU": ("Hungary", "Ungarn", "Ungheria", "en Hongrie"),
    "AE": ("the United Arab Emirates", "den Vereinigten Arabischen Emiraten", "Emirati Arabi Uniti", "aux Émirats arabes unis"),
}
_CUR = {"en": "{c} (foreign currency)", "de": "{c} (Fremdwährung)", "it": "{c} (valuta estera)", "fr": "en {c} (devise étrangère)"}
_LG_IDX = {"en": 0, "de": 1, "it": 2, "fr": 3}


def _date(iso: str, lg: str) -> str:
    """dd.mm.yyyy in every language (Swiss bank customers read dates this way, also in English)."""
    if not iso or len(iso) < 10 or iso[4] != "-":
        return iso
    y, m, d = iso[:10].split("-")
    return f"{d}.{m}.{y}"


def _where(row: dict, lg: str) -> str:
    if row.get("country"):
        name = _COUNTRY.get(row["country"])
        w = name[_LG_IDX[lg]] if name else row["country"]
        return w if (name or lg != "fr") else "en " + w   # French entries carry their preposition: «en France», «au Japon»
    return _CUR[lg].format(c=row.get("currency") or "?")


def _alert(aid: str, kind: str, level: str, lg: str, ids: list[str], **f) -> dict:
    t = _ALERT_T[kind]
    return {"id": aid, "kind": kind, "level": level, "title": t["title"][lg].format(**f), "text": t["text"][lg].format(**f),
            "question": t["question"][lg].format(**f), "booking_ids": ids}


def alert_language(context: dict, stored_pref: str | None = None) -> str:
    """The language of the hints: the language chip of the request, else the conversation's stored preference, else the
    page's language (context.language / lang / locale), else English (the TrustRoom's default UI language)."""
    for v in (context.get("lang_pref"), stored_pref, context.get("language"), context.get("lang"), context.get("locale")):
        lg = str(v or "").lower()[:2]
        if lg in G.LANGS:
            return lg
    return "en"


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40] or "x"


# importance: what may cost money or needs a check now first (warn), then the calm facts
_ORDER = ["below-zero", "missing-income", "card-country", "missing-payment", "bills-due", "left-before-salary"]


def build_alerts(led, lg: str = "en") -> list[dict]:
    """All proactive hints for a ledger, ordered by importance (warn first), at most 3. Pure: no LLM, no I/O."""
    lg = lg if lg in G.LANGS else "en"
    out = []
    for m in A.missing_income(led)[:1]:
        out.append(_alert("missing-income", "missing-income", "info" if m.get("late_but_within_usual_range") else "warn", lg,
                          m.get("ids", []), src=m["source"], amt=_ch(m["usual_amount"]), day=m["usually_by_day"],
                          last=_date(m["last_received"], lg)))
    try:
        f = A.liquidity_forecast(led, 45)
        neg = f.get("first_negative")
        if neg:
            out.append(_alert("below-zero", "below-zero", "warn", lg, f.get("daily_spending_ids", [])[:50],
                              acc=f["account_name"], date=_date(neg["date"], lg)))
    except Exception:
        pass
    for r in A.unusual_card_countries(led)[:1]:
        out.append(_alert(f"card-country-{r['booking_id']}", "card-country", "warn", lg, r["ids"], where=_where(r, lg),
                          amt=_ch(r["amount"]), merchant=r["merchant"], date=_date(r["date"], lg)))
    for r in A.missing_regular_payments(led)[:1]:
        out.append(_alert(f"missing-payment-{_slug(r['payee'])}-{led.today.strftime('%Y-%m')}", "missing-payment", "warn", lg,
                          r["ids"][-6:], payee=r["payee"], amt=_ch(r["usual_amount"]), day=r["usually_by_day"]))
    t7 = (led.today + dt.timedelta(days=7)).isoformat()
    due = [u for u in led.upcoming if led.today.isoformat() <= u["due_date"] <= t7]
    if due:
        tot = sum(A._c(float(u.get("amount_chf") or u["amount"])) for u in due)
        n = len(due)
        out.append(_alert("bills-due", "bills-due", "info", lg, [str(u.get("source_id")) for u in due if u.get("source_id")],
                          n=n, s="s" if n != 1 else "", s_de="en" if n != 1 else "", s_it="i" if n != 1 else "o",
                          amt=_ch(A._chf(tot)), payee=due[0]["payee_name"], date=_date(due[0]["due_date"], lg)))
    b = A.balance_before_salary(led, 6)
    if b and b["average"] >= 1000:
        out.append(_alert("left-before-salary", "left-before-salary", "info", lg, b["ids"], amt=_ch(b["average"]),
                          acc=b["account_name"], n=b["months"]))
    out.sort(key=lambda a: (a["level"] != "warn", _ORDER.index(a["kind"])))
    return out[:3]


@router.post("/api/alerts")
async def alerts(req: CtxRequest) -> dict:
    """Up to 3 calm, proactive hints when the TrustRoom opens, computed in code (no LLM): regular income that has not
    arrived, balance going below zero, a card payment in a country the customer rarely pays in, a regular payment not
    made yet this month, bills due in the next 7 days, money usually left before the salary. In the request's language."""
    token = req.context.get("access_token")
    cust = await authenticated_customer(token)
    led = await authorized_ledger(token, req.context)
    stored = None
    if req.conversation_id:
        try:
            stored = store.get_lang_pref(str(cust["customer_id"]), req.conversation_id)
        except Exception:
            stored = None
    lg = alert_language(req.context, stored)
    return {"alerts": build_alerts(led, lg), "today": led.today.isoformat(), "lang": lg}


@router.get("/api/guardrail-log")
async def guardrail_log(request: Request, limit: int = 50) -> dict:
    """Recent guardrail decisions (for the technical report / demo). Contains decision codes only."""
    if (request.client.host if request.client else "") .split(".")[0] not in ("127", "172", "::1", "localhost"):   # host or docker bridge
        raise HTTPException(403, "local only")
    return {"rules": G.RULES_DOC, "decisions": list(G.LOG)[-limit:]}


@router.post("/api/conversations")
async def conversations(req: CtxRequest) -> dict:
    cid = str((await authenticated_customer(req.context.get("access_token")))["customer_id"])
    if req.conversation_id:
        return {"conversation": store.get_conversation(cid, req.conversation_id)}
    return {"conversations": store.list_conversations(cid), "artifacts": store.list_artifacts(cid, limit=50)}


@router.post("/api/transcribe")
async def transcribe(request: Request):
    """Proxy the recorded clip to the self-hosted Whisper service (src/voice/stt_server.py)."""
    auth = request.headers.get("authorization", "")
    await authenticated_customer(auth.removeprefix("Bearer ") if auth.startswith("Bearer ") else None)
    stt_url = os.environ.get("STT_URL", "http://127.0.0.1:18030/transcribe")
    form = await request.form()
    up = form.get("audio")
    if up is None or not hasattr(up, "read"):
        raise HTTPException(400, "missing multipart field 'audio'")
    data = await up.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024:
        raise HTTPException(413, "Audio clip is too large.")
    files = {"audio": (up.filename or "audio.webm", data, up.content_type or "application/octet-stream")}
    # optional faster server first (e.g. a GPU Whisper), the local CPU container as fallback
    urls = [u for u in (os.environ.get("STT_FAST_URL"), stt_url) if u]
    r = None
    for i, url in enumerate(urls):
        try:
            async with httpx.AsyncClient(timeout=8 if i < len(urls) - 1 else 60) as client:
                r = await client.post(url, files=files)
            if r.status_code == 200:
                break
        except httpx.HTTPError:
            r = None
    if r is None:
        raise HTTPException(503, f"speech-to-text service unreachable at {stt_url}")
    if r.status_code != 200:
        raise HTTPException(r.status_code if r.status_code < 500 else 502, f"speech-to-text error: {r.text[:300]}")
    return r.json()
