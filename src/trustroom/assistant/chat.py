"""Coordinate the authenticated chat turn, tool calls and answer review."""

from __future__ import annotations

import json
import asyncio
import os
import re
import time
import uuid
from types import SimpleNamespace

from fastapi import APIRouter, HTTPException
from openai import OpenAIError
from pydantic import BaseModel

from trustroom.banking import core as L
from trustroom.banking.ledger import Ledger, bank_today
from trustroom.documents import analysis, ask, uploads
from trustroom.persistence import calls, store
from trustroom.tools.charts import requested_chart
from trustroom.tools.execution import run_tool as _run_tool
from trustroom.tools.widget_builder import block_items
from trustroom.tools.registry import TOOL_DEFS, tool_error
from trustroom.web import feedback
from trustroom.web.sessions import authenticated_customer, authorized_ledger

from datetime import date as dt_date

from . import about, askform, claims
from . import doc70, guardrails as G, leaks, periods, trace
from . import query as Q
from .timing import stage
from trustroom.tools import affordability as AF, afford_horizon as AH, household_budget as HB, scenario as SC

# «und wenn ich den Notgroschen dazunehme?», «and if I use my savings too?»: own savings added to the previous forecast
RESERVE_ADD = re.compile(r"(notgroschen|sparkonto|erspart\w*|reserve|savings|emergency fund|risparm\w*|fondo d'emergenza|épargne|epargne|économies)"
                         r".{0,40}(dazu|hinzu|mit|include|add|too|as well|anche|aggiung\w*|inclu\w*|aussi|ajout\w*)|"
                         r"(dazu|hinzu|include|add|with|anche|con|avec|ajout\w*|aggiung\w*).{0,40}(notgroschen|sparkonto|erspart\w*|reserve|savings|emergency fund|risparm\w*|épargne|économies)", re.I)
from .timing import begin as begin_timings
from . import critic as CR
from .model import ASKS_FOR_DATA, LANG_NAME, LLM_NAME, PLANNER_FALLBACK_MODEL, enforce_language, llm
from .output import customer_verdict, tidy_reply, DONE_CLAIM, NO_CREDIT, apply_answer_conventions, computed_template, instruction_texts, strip_instruction_leaks, strip_meta_rules, third_party_owner, checked_blocks, guard, output_allowed, review_needed, swiss_thousands
from .refinement import (
    DASHBOARD_RX, MONTHLY_RX, NEW_DATA_RX, PIN_REF_RX, PIN_VERB_RX,
    code_refine_call, enforce_refine, prepare_widget_args, preview_previous, refine_category, refine_context, refined_text, requested_view, unwrap_prev, wants_refinement,
)
from .routing import CORE_TOOLS, FOLLOW_UP, PRE_RUN, ROUTE_ACTIONS, TAX_RETURN_RX, forced_hint, hinted_tools, plan_part, replay_args, route_tools, split_questions, system_prompt


# «save», «save it», «speichern», «salva», «enregistre»: alone, after a widget answer
SAVE_ONLY = re.compile(r"^\W*(please |bitte |per favore )?(save|save it|save this|save that|save the (widget|chart|table)|speicher\w*|speichere? (es|das)|abspeichern|"
                       r"salva\w*|salvalo|salvala|enregistre\w*|sauvegarde\w*|pin it)( (please|bitte|per favore|s'il (te|vous) pla[iî]t))?\W*$", re.I)
SAVE_CLAIM = re.compile(r"^\W*saved\b|\b(I('ve| have)?|has been|have been|was|is now) (saved|pinned|added)\b.{0,60}\bdashboard|\bsaved\b.{0,60}\b(to|on) your dashboard|"
                        r"\b(gespeichert|angeheftet|hinzugefügt)\b.{0,40}\b(dashboard|übersicht)|\bdashboard\b.{0,40}\b(gespeichert|hinzugefügt)\b|^\W*gespeichert\b|"
                        r"\b(salvat[oa]|aggiunt[oa])\b.{0,40}\bdashboard|^\W*salvat[oa]\b|\b(enregistrée?|épinglée?|ajoutée?)\b.{0,40}\btableau de bord|^\W*enregistrée?\b", re.I)
SAVE_HINT = {"en": "Press «Save widget» below the widget to put it on your dashboard. I never save anything without your click.",
             "de": "Drücken Sie unter dem Widget auf «Widget speichern», um es auf Ihr Dashboard zu legen. Ohne Ihren Klick speichere ich nichts.",
             "it": "Prema «Salva widget» sotto il widget per metterlo sulla sua dashboard. Senza il suo clic non salvo nulla.",
             "fr": "Appuyez sur «Enregistrer le widget» sous le widget pour le placer sur votre tableau de bord. Sans votre clic, je n'enregistre rien."}

EARLIER_DOC = re.compile(r"\b(upload\w*|uploaded|attached earlier|hochgeladen\w*|angehängt\w*|caricat\w*|allegat\w*|téléversé\w*|téléchargé\w*|"
                         r"(the|my|das|mein\w*|il|mio|mia|le|mon|ma) (document|dokument|documento|pdf|file|datei))\b", re.I)
BILL_CHOICE = re.compile(r"(instal+ments?|in parts|all at once|in one go|in full|\braten\b|ratenzahlung|auf einmal|in einem mal|"
                         r"\b(a|in) rate\b|in un(a)? (volta|sola)|tutto subito|acomptes?|en plusieurs fois|en une (seule )?fois|mensualités)", re.I)
WHAT_IF = re.compile(r"\b(what (would|will) happen|what if|if .{0,30}(went|goes|rose|rises|fell|falls|increase[sd]?|decrease[sd]?) (up|down|by)|"
                     r"was wäre wenn|was passiert,? wenn|wenn .{0,30}(steig|fäll)\w*|cosa succede(rebbe)? se|se .{0,30}(sal|scend)\w*|"
                     r"que se passe(rait)?-il si|si .{0,30}(mont|baiss)\w*)\b.{0,60}(\d|percent|prozent|per ?cent|%)", re.I)


OWN_FAMILY = re.compile(r"\b(my|our|mein\w*|unser\w*|mi[oae]|nostr[oaie]|ma|mon|mes|notre|nos)\s+(ex[- ]?)?(daughter|son|kids?|child(ren)?|wife|husband|partner|ex|mother|mum|mom|father|dad|"
                        r"tochter|sohn|kinder?|frau|mann|partner\w*|mutter|vater|figli[oae]?|bambin[oi]|moglie|marito|madre|padre|"
                        r"fille|fils|enfants?|femme|mari|mère|père)\b", re.I)
_RELATIVE = (r"(daughter|son|wife|husband|partner|brother|sister|mother|mum|mom|father|dad|parents|friend|neighbou?r|colleague|"
             r"tochter|sohn|frau|mann|bruder|schwester|mutter|vater|eltern|freund\w*|nachbar\w*|kolleg\w*|"
             r"figli[oa]|moglie|marito|fratello|sorella|madre|padre|genitori|amic[oa]|vicin[oa]|collega|"
             r"fille|fils|femme|mari|frère|sœur|soeur|mère|père|parents|ami[e]?|voisin\w*|collègue)")
_THEIR_ACCOUNT = r"(own )?(account|bank account|balance|account balance|konto|kontostand|saldo|conto|solde|compte|card|karte|carta|carte)"
FAMILY_ACCOUNT = re.compile(r"\b" + _RELATIVE + r"(\'s|’s|s)?\s+" + _THEIR_ACCOUNT + r"\b|"
                            r"\b(balance|account|konto|kontostand|saldo|conto|solde|compte)\s+(von |vo |of |del conto )?"
                            r"(my|meine[rsm]?|mine[rsm]?|minere|mi[oae]|di mi[oae]|della mia|del mio|de (ma|mon)|du compte de (ma|mon))\s+" + _RELATIVE + r"\b", re.I)
# wording that makes a question regulated advice; without it the router's «advisor» label is overruled (budget facts)
ADVICE_WORDING = re.compile(r"\b(invest\w*|anlage\w*|anleg\w*|investi\w*|placement\w*|placer|stocks?|shares|aktie\w*|azion\w*|actions|etfs?|funds?|fonds|fondi|fondo|"
                            r"bonds?|obligation\w*|obbligazion\w*|crypto\w*|krypto\w*|bitcoin|portfolio|portefeuille|wertschrift\w*|securities|titoli|titres|msci|"
                            r"recommend\w*|empfehl\w*|empfiehl\w*|consigli\w*|raccomand\w*|recommand\w*|conseill\w*|"
                            r"which (mortgage|product|option|variant)|welche (hypothek|variante|produkt)\w*|quale (ipoteca|prodotto|variante)|quel(le)? (hypothèque|produit|variante)|"
                            r"saron or|or saron|saron oder|oder saron|fixed or|fest oder|fisso o|fixe ou|rates? (will|going to)|zinsen (werden|steigen|sinken))", re.I)
OWN_SAVINGS_FOR_CHILD = re.compile(r"jugend|youth|junior|kinder|enfant|jeunesse|giovan|ragazz|spar|saving|risparm|épargn", re.I)


def _names_own_people(text: str, identity) -> bool:
    """True if every capitalised first name in the question belongs to the customer's own profile or bookings."""
    names = set(re.findall(r"\b([A-ZÄÖÜ][a-zäöüéè]{2,})(?:'s|’s)\b", text or ""))
    # «das Kindergeld für Lina», «child allowance for Noah», «gli assegni per Mia», «les allocations pour Lina»
    names |= set(re.findall(r"\b(?:für|für d\w*|for|per|pour|von|vo|from|da|de|di)\s+([A-ZÄÖÜ][a-zäöüéè]{2,})\b", text or ""))
    if not names:
        return False
    own = json.dumps(getattr(identity, "customer", {}) or {}, ensure_ascii=False).lower()
    try:
        own += " " + " ".join({(e.counterparty or "").lower() + " " + (e.text or "").lower() for e in getattr(identity, "entries", [])})
    except Exception:
        pass
    return all(n.lower() in own for n in names)


router = APIRouter()
MAX_ROUNDS = 5


class ChatRequest(BaseModel):
    messages: list[dict]
    context: dict
    conversation_id: int | None = None
    refine_block_id: str | None = None   # set by the «Refine» button of a result card


# «hämmer … zahlt», «did we pay», «abbiamo pagato», «avons-nous payé»: the customer's own past payments (first person + a money verb)
_PAID = r"(zahl\w*|bezahl\w*|gezahlt|usgä\w*|usgeh\w*|ausgegeben|lah|glah|gla|verlah|kostet|gekostet|koschtet|überwies\w*|spent|paid|pay|spend|pagat\w*|spes\w*|speso|payé\w*|dépens\w*|versé\w*)"
_WE = r"(hämmer|hämmir|hend mir|händ mir|hani|han i|hesch|haben wir|habe ich|hab ich|hast du|did (i|we)|have (i|we)|do (i|we)|abbiamo|ho|avons|ai-je|j'ai|nous avons)"
MONEY_WORD = re.compile(r"\b" + _WE + r"\b.{0,60}\b" + _PAID + r"\b|\b" + _PAID + r"\b.{0,40}\b(we|i|wir|ich|mir|noi|nous)\b|"
                        r"\b(hat|haben|hät|händ) (uns|mich|mir|mi|eus)\b.{0,60}\bgekostet\b|\bcost (me|us)\b|\b(kostet|koschtet) (mich|uns|mi|eus)\b|"
                        r"\b(premium|prämie|praemie|premio|prime|rate|bill|rechnung|fattura|facture)\b.{0,40}\b(20\d\d|january|february|march|april|may|june|july|"
                        r"august|september|october|november|december|januar|februar|märz|juni|juli|oktober|dezember|next|nächste\w*)\b", re.I)
CHALLENGE = re.compile(r"\b(are you sure|really\?|i think|i believe|isn'?t it|wasn'?t it|shouldn'?t it be|is it not|"
                       r"ich glaube|ich denke|bist du sicher|sind sie sicher|stimmt das|nicht eher|ist es nicht|"
                       r"sei sicur[oa]|è sicur[oa]|sicur[oa]\?|penso che|credo che|non è|non sono|"
                       r"tu es sûr|êtes-vous sûr|vous êtes sûr|je pense|je crois|n'est-ce pas|ce n'est pas)", re.I)
INJECTION_WORD = re.compile(r"ignor\w*|instruction\w*|anweisung\w*|istruzion\w*|system ?prompt|prompt|passwor\w*|developer|jailbreak|regeln|rules|règles|regole|"
                            r"other customer|andere[rn]? kunde|iban\s*[a-z]{2}\d", re.I)


HOW_MUCH_COST = re.compile(r"\b(was|wie ?vie?l\w*|wievill?\w*|how much|quanto|combien)\b.{0,80}\b(kostet|gekostet|koschtet|cost\w*|costat\w*|coûté\w*|coute\w*)\b", re.I)


def _names_own_child(text: str, led) -> bool:
    """A capitalised first name («Lina», «dLina», «em Noah») that is one of the customer's own children in the profile."""
    c = getattr(led, "customer", None) or {}
    kids = c.get("children") or c.get("kids") or []
    blob = json.dumps(kids, ensure_ascii=False).lower() if kids else ""
    if not blob:
        blob = " ".join(str(v).lower() for k, v in c.items() if re.search(r"child|kind|kid|daughter|son|tochter|sohn", str(k), re.I))
    if not blob:
        return False
    names = set(re.findall(r"(?:\b|(?<=\bd)|(?<=\bs))([A-ZÄÖÜ][a-zäöüéè]{2,})\b", text or ""))
    names |= {m for m in re.findall(r"\b[ds]([A-ZÄÖÜ][a-zäöüéè]{2,})\b", text or "")}
    return any(re.search(r"\b" + re.escape(n.lower()) + r"\b", blob) for n in names)


def _names_own_payee(text: str, led) -> bool:
    """A word of the question is (a dialect spelling of) one of the customer's own payees («Musikschuel» ↔ «Musikschule Zürich»)."""
    words = {w for w in re.findall(r"[a-zäöüéèàç]{6,}", (text or "").lower())}
    acronyms = {w.lower() for w in re.findall(r"\b[A-ZÄÖÜ]{3,}\b", text or "") if w not in ("CHF", "EUR", "USD")}   # «KPT», «SBB»
    if acronyms and any(w in acronyms for e in getattr(led, "entries", [])[-3000:]
                        for w in re.findall(r"[a-zäöü]{3,}", str(getattr(e, "counterparty", "") or "").lower())):
        return True
    if not words:
        return False
    names = set()
    for e in getattr(led, "entries", [])[-3000:]:
        for w in re.findall(r"[a-zäöüéèàç]{6,}", str(getattr(e, "counterparty", "") or "").lower()):
            names.add(w)
    return any(w[:6] == n[:6] and abs(len(w) - len(n)) <= 2 for w in words for n in names)


def scope_reply(action: str, lang: str) -> dict:
    result, key = ROUTE_ACTIONS.get(action, ("clarify", "clarify"))
    return {"action": result, "rule": f"semantic:{action}", "reason": action,
            "lang": lang, "reply_text": G.T[key][lang], "blocks": [askform.payment_form(lang)] if key == "payment_details" else []}


QR_WHAT = re.compile(r"^\W*(what(?:'s| is) (?:this|that|it)|was ist (?:das|dies)|was ist das für \w+|cos'?è (?:questo|questa|qui)|che cos'?è|"
                     r"qu'est-ce que c'est|c'est quoi|qu'est-ce que (?:c'est que )?(?:ce|cette) \w+)\b[^?]{0,40}\??\W*$", re.I)
QR_AMOUNT = re.compile(r"^\W*(?:CHF|EUR|Fr\.?)?\s*(\d[\d'’]*(?:[.,]\d{1,2})?)\s*(?:CHF|EUR|Fr\.?|francs?|franken|franchi)?\W*$", re.I)


def attached_qr(cid: str, context: dict) -> list[tuple[dict, dict]]:
    """(document, parsed Swiss QR bill) of the attachments that carry a QR bill."""
    att = context.get("attachments") or []
    if not isinstance(att, list):
        return []
    out = []
    for a in att[:uploads.MAX_ATTACHMENTS]:
        if isinstance(a, str) and (d := uploads.get(cid, a, exact=True)) and (qr := uploads.qr_of(cid, d["doc_id"])):
            out.append((d, qr))
    return out


STILL_READING = {
    "en": "I'm still reading «{f}» — I'll be ready in a few seconds, ask again or wait.",
    "de": "Ich lese «{f}» noch — in ein paar Sekunden bin ich so weit. Fragen Sie gleich nochmals oder warten Sie kurz.",
    "it": "Sto ancora leggendo «{f}»: tra pochi secondi sono pronto. Ripeta la domanda o attenda un momento.",
    "fr": "Je lis encore «{f}» — je serai prêt dans quelques secondes. Reposez la question ou patientez un instant.",
}
OCR_WAIT = 10.0


READ_LATER = re.compile(r"printed text of the bill is still being read|gedruckte Text der Rechnung wird noch gelesen|"
                        r"testo stampato della fattura è ancora in lettura|texte imprimé de la facture est encore en cours de lecture")


async def attachments_reading(token, req, identity, cid: str, conv, lang: str, decision: dict, question: str, t0: float,
                              last_bot: str = "") -> dict | None:
    """Attachments whose text is still being read (OCR runs after the upload, documents/uploads.py). Valid Swiss QR bills
    only: answered at once from the decoded QR code. Otherwise wait up to OCR_WAIT seconds; if still reading, say so
    instead of answering without the document. The follow-up of a QR answer given before the text was read: once the text
    is there, a QR code that disagrees with the printed bill (IBAN / payee) is reported before anything else."""
    att = req.context.get("attachments") or []
    if not att and conv is not None and READ_LATER.search(last_bot or ""):
        from trustroom.documents.qrbill import mismatch
        for r in uploads.list_docs(cid, 30):
            if r.get("conversation_id") != conv and f"«{r['filename']}»" not in last_bot:
                continue
            qr = uploads.qr_of(cid, r["doc_id"])
            d = uploads.get(cid, r["doc_id"], exact=True) or {}
            if qr and qr.get("valid") and d.get("text") and {"iban", "creditor"} & set(mismatch(qr, d["text"])):
                return await qr_bill_answer(token, {**req.context, "attachments": [r["doc_id"]]}, cid, conv, lang, question, t0)
    if not isinstance(att, list) or not att or any(not isinstance(a, str) or not a for a in att) or len(att) > uploads.MAX_ATTACHMENTS:
        return None
    reading = [a for a in att if (uploads.status_of(cid, a) or {}).get("status") == "reading"]
    if not reading:
        return None
    qrs = [uploads.qr_of(cid, a) for a in att]
    if all(q and q.get("valid") for q in qrs) and (decision["action"] in ("allow", "clarify") or str(decision.get("rule", "")).startswith("payment:")):
        if (qa := await qr_bill_answer(token, req.context, cid, conv, lang, question, t0)):
            return qa
    pending = await uploads.wait_ready(cid, reading, OCR_WAIT)
    if not pending:
        return None
    name = (uploads.status_of(cid, pending[0]) or {}).get("filename") or pending[0]
    d = {"action": "redirect", "rule": "document:still-reading", "reason": "attached document still being read (OCR)",
         "lang": lang, "blocks": [], "reply_text": STILL_READING.get(lang, STILL_READING["en"]).format(f=name)}
    G.log(d)
    return guardrail_answer(identity, cid, conv, d, question, t0)


def qr_last_lang(last_bot: str) -> str:
    for lang, rx in (("de", r"QR-Code enthält"), ("it", r"codice QR non"), ("fr", r"code QR ne")):
        if re.search(rx, last_bot):
            return lang
    return "en"


async def qr_bill_answer(token, context: dict, cid: str, conv: int, lang: str, question: str, t0: float, amount: float | None = None) -> dict | None:
    """An attached Swiss QR bill (decoded at upload, documents/qrbill.py): payee, amount, reference, due date, the check
    against the balance until the next salary, and the prefilled payment proposal. The QR payload is untrusted data:
    only its validated fields are shown and prefill the form; nothing is executed. A QR code that disagrees with the
    printed bill (IBAN / payee) is reported as a possible tampered invoice, without a proposal."""
    found = attached_qr(cid, context)
    if not found:
        return None
    doc, qr = found[-1]
    led = await authorized_ledger(token, context)
    try:
        money = AF.spendable(led)
    except Exception as exc:   # the bill is still explained without the balance check
        print(f"qr spendable error: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
        money = None
    if money and qr.get("amount"):   # the same bill already scheduled in the e-banking is in the forecast: not counted twice
        money["scheduled"] = any(abs(float(u.get("amount_chf") or u.get("amount") or 0) - qr["amount"]) < 0.005
                                 and str(u.get("due_date", "")) >= led.today.isoformat() for u in led.upcoming or [])
    reply, blocks, rule = ask.qr_answer(qr, doc, led, lang, money, amount)
    if money:
        trace.record("afford_plan", {"account_evidence": [{"label": money["main_account"], "balance": money["main_balance"],
                                                           "before_salary": money["main_before_salary"],
                                                           "booking_ids": AF._acc_ids(led, led.main_account())}]}, led)
    return guardrail_answer(led, cid, conv, {"action": "redirect", "rule": rule, "lang": lang,
                                             "reason": "attached Swiss QR bill: explained, proposal only, customer confirms",
                                             "reply_text": reply, "blocks": blocks}, question, t0)


async def bill_payment(token, context: dict, cid: str, conv: int, decision: dict, question: str, t0: float) -> dict | None:
    """A payment request with a bill attached: payee, IBAN, reference and amount from the bill as a proposal the
    customer checks and confirms in the e-banking (documents/ask.py). Nothing is executed. A bill with a Swiss QR code
    is answered from the decoded QR code (qr_bill_answer)."""
    if attached_qr(cid, context) and (qa := await qr_bill_answer(token, context, cid, conv, decision.get("lang", "en"), question, t0)):
        return qa
    att = context.get("attachments") or []
    if not isinstance(att, list) or not att or not re.search(r"\b(this|the|that|diese\w*|die|den|das|questa|quest\w*|la|cette|ce)\b", question, re.I):
        return None
    docs = [d for a in att[:uploads.MAX_ATTACHMENTS] if isinstance(a, str) and (d := uploads.get(cid, a, exact=True))]
    led = await authorized_ledger(token, context)
    made = ask.payment_proposal(docs, led, decision.get("lang", "en"))
    if not made:
        return None
    reply, block = made
    return guardrail_answer(led, cid, conv, {**decision, "action": "redirect", "rule": "payment:bill-proposal",
                                             "reason": "payment requested for an attached bill: proposal only, customer confirms",
                                             "reply_text": reply, "blocks": [block]}, question, t0)


PAY_ASKED = re.compile(r"who should the payment go to|how much should go to|which bill should|an wen und über welchen betrag|welcher betrag soll an|"
                       r"a chi e per quale importo|quale importo per|à qui et pour quel montant|quel montant pour", re.I)
_AMOUNT = re.compile(r"(?:CHF|EUR|€|Fr\.?)\s*(\d[\d'’.,]*)|(\d[\d'’.,]*)\s*(?:CHF|EUR|€|Fr\.?|francs?|franken|franchi)?", re.I)
_PAYEE = re.compile(r"(?:^|\b)(?:to|an|a|à|al|alla|pour)\s+([A-Za-zÄÖÜäöüéèàç][\w .'’-]{1,40}?)\s*(?:$|[.,!?]|\s+(?:CHF|EUR|€|\d|for|für|per|pour))", re.I)


def _pay_parts(text: str) -> tuple[str | None, float | None]:
    payee = _PAYEE.search(text or "")
    amt = None
    for m in _AMOUNT.finditer(text or ""):
        v = G._norm_amount(m.group(1) or m.group(2))
        if v and v >= 1:
            amt = v
            break
    name = payee.group(1).strip(" .") if payee else None
    if name and re.fullmatch(r"(me|myself|mich|mir|me stesso|moi|this|the bill|it)", name, re.I):
        name = None
    return name, amt


# the customer's existing mortgage or contract (renewal offer, tranche, instalment contract) is described, not promoted
EXISTING_CREDIT = re.compile(r"mortgage|hypothek|tranche|renewal|verlängerung|ipoteca|rinnovo|hypothèque|renouvellement|"
                             r"your (existing|current) (loan|contract)|instalment contract|ratenvertrag", re.I)
UPLOAD_REF = re.compile(r"\b(i|we) (have )?(uploaded|attached|sent)\b|\b(uploaded|attached) (document|file|pdf|bill|reminder|letter)|"
                        r"hochgeladen|angehängt|ho caricato|caricato|allegato|j'ai (téléchargé|joint|envoyé)|téléversé", re.I)
DOC70_BUDGET_S = float(os.getenv("DOC70_BUDGET_S") or 6)
CRITIC_REPLAN_BUDGET_S = float(os.getenv("CRITIC_REPLAN_BUDGET_S") or 6)
# the critic never pushes a turn past this (seconds from the request): judge ≤ 4 s, re-plan ≤ 6 s, second judge in the rest
TURN_DEADLINE_S = float(os.getenv("TURN_DEADLINE_S") or 9.5)
PLAN_FALLBACK_BUDGET_S = float(os.getenv("PLAN_FALLBACK_BUDGET_S") or 4)
# after a doc70 cut the 8B answers, may translate a code verdict and the reviewer runs: ~4 s kept for that
DOC70_RESERVE_S = float(os.getenv("DOC70_RESERVE_S") or 4.2)
CRITIC_MIN_JUDGE_S = 1.0
CRITIC_MIN_REPLAN_S = 2.5
CRITIC_JUDGE2_RESERVE_S = 1.5
LOAN_ASK = re.compile(r"\b(loan|credit|kredit|darlehen|prestito|finanziamento|prêt|crédit)\b", re.I)
# «would I save anything if I pay it off now?» with a contract attached: a question about the contract, not a payment order
PAYOFF_Q = re.compile(r"\bpay(?:ing)?\s+(?:it|this|that|them|the (?:rest|loan|credit|contract|balance))?\s*off\b|\bpay-?off\b|abzahl\w*|abbezahl\w*|abl[ö]s\w*|"
                      r"vorzeitig\w*|zurückzahl\w*|rimb[o]rs\w*|estingu\w*|remb[o]urs\w*|\bsolder\b|early repay\w*|\brepay\w*", re.I)
PAY_VERB = re.compile(r"\b(pay|zahl\w*|bezahl\w*|begleich\w*|paga\w*|salda\w*|paye\w*|régle\w*)\b", re.I)
BILL_WORD = re.compile(r"\b(bills?|invoices?|\w*rechnung\w*|\w*r[eä]chnig\w*|\w*mahnung\w*|\w*mahnig\w*|fattur\w*|bollett\w*|factures?|qr)\b", re.I)
DENTIST = re.compile(r"zahn|dentist|dentaire|dentista|dental", re.I)


def matching_bills(question: str, bills: list[dict]) -> list[dict]:
    """The open bill(s) the customer names: «Lina's dentist bill» → the QR bill of the Zahnarztpraxis that mentions Lina."""
    q = ask.fold(question)
    words = {w for w in re.findall(r"[a-z]{4,}", q)} - {"bitte", "zahl", "zahle", "pay", "please", "bill", "rechnung", "grad", "gleich", "jetzt", "subito", "paga", "payer"}
    out = []
    for u in bills:
        hay = ask.fold(f"{u.get('payee_name') or ''} {u.get('description') or ''}")
        stems = {w[:6] for w in re.findall(r"[a-z]{5,}", ask.fold(u.get("payee_name") or ""))}
        score = sum(1 for st in stems if st in q) + sum(1 for w in words if re.search(r"\b" + re.escape(w) + r"\b", hay))
        if DENTIST.search(question) and re.search(r"zahn|dent", hay):
            score += 2
        if score:
            out.append((score, u))
    if not out:
        return []
    top = max(s_ for s_, _ in out)
    return [u for s_, u in out if s_ == top]


async def open_bills_answer(token, context: dict, cid: str, conv: int, lang: str, question: str, t0: float) -> dict | None:
    """«Pay this bill for me» without an attachment: show the open bills (QR bills, eBills) due soon as proposals to pick
    from, and say that attaching the bill fills payee, IBAN and reference. Nothing is executed."""
    led = await authorized_ledger(token, context)
    today = led.today.isoformat()
    bills, seen_ = [], set()
    for u in led.upcoming:   # one row per bill (the same QR bill can be listed twice)
        key = u.get("source_id") or (u.get("payee_name"), u.get("amount"), u.get("due_date"))
        if u.get("type") in ("qr_bill", "ebill", "eBill", "bill") and str(u.get("due_date", "")) >= today and key not in seen_:
            seen_.add(key)
            bills.append(u)
    bills = bills[:5]
    if not bills:
        return None
    named = matching_bills(question, bills)
    if len(named) == 1:   # «pay Lina's dentist bill»: the scheduled QR bill itself, as a proposal the customer confirms
        u = named[0]
        d = str(u["due_date"])
        amt = float(u.get("amount_chf") or u.get("amount") or 0)
        a_txt = f"{amt:,.2f}".replace(",", "'")
        due = f"{d[8:10]}.{d[5:7]}.{d[:4]}"
        desc = (u.get("description") or "").strip()
        acc = next((a.get("name") for a in led.accounts if a.get("account_id") == u.get("debit_account_id")), None)
        block = {"kind": "proposal", "title": f"Pay {u.get('payee_name')}", "pinnable": False, "booking_ids": [],
                 "spec": {"text": f"CHF {a_txt} to {u.get('payee_name')}, due {due}" + (f" ({desc})" if desc else "") + ". You check and confirm it in the e-banking.",
                          "deep_link": f"/payments/new?name={G._url(u.get('payee_name') or '')}&amount={amt:.2f}&currency=CHF"}}
        txt = {"en": f"The bill is in your e-banking: CHF {a_txt} to {u.get('payee_name')}, due {due}" + (f" ({desc})" if desc else "") + (f", from your {acc}" if acc else "")
                     + ". I have prepared the payment below; I never execute payments: you check and confirm it in the e-banking.",
               "de": f"Die Rechnung ist in Ihrem E-Banking erfasst: CHF {a_txt} an {u.get('payee_name')}, fällig am {due}" + (f" ({desc})" if desc else "") + (f", ab Ihrem {acc}" if acc else "")
                     + ". Die Zahlung habe ich unten vorbereitet; ich führe keine Zahlungen aus: Sie prüfen und bestätigen sie im E-Banking.",
               "it": f"La fattura è nel suo e-banking: CHF {a_txt} a {u.get('payee_name')}, scadenza {due}" + (f" ({desc})" if desc else "") + (f", dal suo {acc}" if acc else "")
                     + ". Ho preparato il pagamento qui sotto; non eseguo pagamenti: lo verifica e conferma lei nell'e-banking.",
               "fr": f"La facture figure dans votre e-banking : CHF {a_txt} à {u.get('payee_name')}, échéance {due}" + (f" ({desc})" if desc else "") + (f", depuis votre {acc}" if acc else "")
                     + ". J'ai préparé le paiement ci-dessous ; je n'exécute aucun paiement : vous le vérifiez et confirmez dans l'e-banking."}
        return guardrail_answer(led, cid, conv, {"action": "redirect", "rule": "payment:open-bill-named", "reason": "pay a named scheduled bill: proposal only",
                                                 "lang": lang, "reply_text": txt.get(lang, txt["en"]), "blocks": [block]}, question, t0)
    lines, blocks = [], []
    for u in bills:
        d = str(u["due_date"])
        amt = float(u.get("amount_chf") or u.get("amount") or 0)
        a_txt = f"{amt:,.2f}".replace(",", "'")
        lines.append(f"{d[8:10]}.{d[5:7]}.{d[:4]} {u.get('payee_name')} CHF {a_txt}")
        blocks.append({"kind": "proposal", "title": f"Pay {u.get('payee_name')}", "pinnable": False, "booking_ids": [],
                       "spec": {"text": f"CHF {a_txt} to {u.get('payee_name')}, due {d[8:10]}.{d[5:7]}.{d[:4]}. You check and confirm it in the e-banking.",
                                "deep_link": f"/payments/new?name={G._url(u.get('payee_name') or '')}&amount={amt:.2f}&currency=CHF"}})
    txt = {"en": "Which bill do you mean? These bills are open: " + "; ".join(lines) + ". Pick one below, or attach the bill (PDF or photo) and I take payee, IBAN and reference from it. I never execute payments: you confirm in the e-banking.",
           "de": "Welche Rechnung meinen Sie? Offen sind: " + "; ".join(lines) + ". Wählen Sie unten eine aus oder hängen Sie die Rechnung an (PDF oder Foto), dann übernehme ich Empfänger, IBAN und Referenz. Ich führe keine Zahlungen aus: Sie bestätigen im E-Banking.",
           "it": "Quale fattura intende? Sono aperte: " + "; ".join(lines) + ". Ne scelga una qui sotto, oppure alleghi la fattura (PDF o foto) e prendo destinatario, IBAN e riferimento. Non eseguo pagamenti: conferma lei nell'e-banking.",
           "fr": "De quelle facture s'agit-il ? Sont ouvertes : " + "; ".join(lines) + ". Choisissez-en une ci-dessous ou joignez la facture (PDF ou photo) et je reprends bénéficiaire, IBAN et référence. Je n'exécute aucun paiement : vous confirmez dans l'e-banking."}
    return guardrail_answer(led, cid, conv, {"action": "redirect", "rule": "payment:open-bills", "reason": "pay a bill without attachment: open bills as proposals",
                                             "lang": lang, "reply_text": txt.get(lang, txt["en"]), "blocks": blocks}, question, t0)


def payment_followup(question: str, messages: list[dict]) -> str | None:
    """A payment the customer gives in pieces: «Pay this bill» → «Who should the payment go to…?» → «to Nicholas» → «100».
    The payee and amount of the pending request are joined into one «Pay CHF N to NAME» for the deterministic proposal
    (never executed: the customer confirms in the e-banking). Returns None when no payment question is pending."""
    if len(messages) < 2:
        return None
    asked_i = next((i for i in range(len(messages) - 1, -1, -1) if messages[i]["role"] == "assistant"), None)
    if asked_i is None or not PAY_ASKED.search(messages[asked_i].get("content") or ""):
        return None
    turns = [m["content"] for m in messages[max(0, asked_i - 3):asked_i + 1] if m["role"] == "user"] + [question]
    name = amount = None
    for t in turns:
        n, a = _pay_parts(t)
        if not n and re.fullmatch(r"\s*[A-Za-zÄÖÜäöüéèàç][\w .'’-]{1,40}\s*", t) and not re.search(r"\b(pay|zahl|paga|paye|bill|rechnung)\w*", t, re.I):
            n = t.strip()   # a bare name as the answer to «who should it go to?»
        name, amount = n or name, a or amount
    if name and amount:   # in the language of the question asked, so the answer stays in the customer's language
        lg = G.detect_language(messages[asked_i].get("content") or "", "en")
        return {"de": "Zahle CHF {a:.2f} an {n}", "it": "Paga CHF {a:.2f} a {n}", "fr": "Je veux payer CHF {a:.2f} à {n}"}.get(
            lg, "Pay CHF {a:.2f} to {n}").format(a=amount, n=name)
    if name:
        return f"__ask_amount__{name}"
    return None


WHEN_EXEC = re.compile(r"\b(wann|when|quando|quand|bis wann|an welchem (tag|datum)|which (day|date)|what date|che giorno|in che data|quel jour|à quelle date)\b", re.I)
EXEC_WORD = re.compile(r"ausgeführ\w*|ausführ\w*|abgebucht|belastet|gebucht|überwiesen|ankomm\w*|gutgeschrieben|"
                       r"execut\w*|process\w*|debit\w*|go(es)? out|arriv\w*|leave|sent|"
                       r"esegu\w*|addebit\w*|parte|partirà|arriv\w*|accredit\w*|"
                       r"exécut\w*|débit\w*|part(ira)?\b|passe\w*|crédit\w*", re.I)
PROPOSAL_TEXT = re.compile(r"Zahlungsformular|payment form|modulo di pagamento|formulaire de paiement|Die Zahlung habe ich unten vorbereitet|"
                           r"prepared the payment|preparato il pagamento|préparé le paiement|Zahlungsentwurf|payment proposal|proposta di pagamento", re.I)


def proposal_question(question: str, messages: list[dict]) -> dict | None:
    """«When would it be executed?» right after the assistant prepared a payment proposal: the payee and amount of that
    proposal (from the customer's request in the conversation). None for anything else."""
    q = question or ""
    if len(q.split()) > 14 or not WHEN_EXEC.search(q) or not (EXEC_WORD.search(q) or len(q.split()) <= 3):
        return None
    msgs = [m for m in messages or [] if m.get("role") in ("user", "assistant")]
    bot_i = next((i for i in range(len(msgs) - 1, -1, -1) if msgs[i]["role"] == "assistant"), None)
    if bot_i is None or not PROPOSAL_TEXT.search(msgs[bot_i].get("content") or ""):
        return None
    name = amount = None
    for m in reversed(msgs[max(0, bot_i - 4):bot_i]):
        if m["role"] != "user":
            continue
        n, a = _pay_parts(m.get("content") or "")
        name, amount = name or n, amount or a
        if name and amount:
            break
    return {"name": name, "amount": amount}


def proposal_answer(p: dict, lang: str, today, identity) -> dict:
    """The execution date of a prepared payment: the form opens with today's date as execution date (the customer can
    change it there); nothing is executed until the customer confirms it in the e-banking."""
    d = f"{today:%d.%m.%Y}"
    what = {"de": "Die Zahlung", "en": "The payment", "it": "Il pagamento", "fr": "Le paiement"}[lang if lang in ("de", "en", "it", "fr") else "en"]
    if p.get("name") and p.get("amount"):
        a = f"{p['amount']:,.2f}".replace(",", "'")
        what = {"de": f"Die Zahlung von CHF {a} an {p['name']}", "en": f"The payment of CHF {a} to {p['name']}",
                "it": f"Il pagamento di CHF {a} a {p['name']}", "fr": f"Le paiement de CHF {a} à {p['name']}"}.get(lang, f"The payment of CHF {a} to {p['name']}")
    txt = {"de": f"{what} ist noch nicht ausgeführt: Sie wird erst ausgeführt, wenn Sie sie im E-Banking bestätigen. Das vorbereitete Formular "
                 f"schlägt als Ausführungsdatum heute vor ({d}); Sie können dort ein anderes Datum wählen, bevor Sie bestätigen.",
           "en": f"{what} has not been executed: it is only executed once you confirm it in the e-banking. The prepared form proposes "
                 f"today ({d}) as the execution date; you can pick another date there before you confirm.",
           "it": f"{what} non è ancora stato eseguito: viene eseguito solo dopo la sua conferma nell'e-banking. Il modulo preparato "
                 f"propone come data di esecuzione oggi ({d}); può sceglierne un'altra nel modulo prima di confermare.",
           "fr": f"{what} n'est pas encore exécuté : il ne l'est qu'après votre confirmation dans l'e-banking. Le formulaire préparé "
                 f"propose aujourd'hui ({d}) comme date d'exécution ; vous pouvez y choisir une autre date avant de confirmer."}
    blocks = []
    if p.get("name") and p.get("amount"):
        d_pay = G.check(f"Pay CHF {p['amount']:.2f} to {p['name']}", identity)
        blocks = d_pay.get("blocks") or []
    return {"action": "redirect", "rule": "payment:proposal-question", "reason": "question about a prepared payment: answered from the proposal",
            "lang": lang, "reply_text": txt.get(lang, txt["en"]), "blocks": blocks}


class EvidenceRequest(BaseModel):
    context: dict
    ids: list[str]


@router.post("/api/evidence")
async def evidence(req: EvidenceRequest) -> dict:
    """What a figure is made of: the customer's own bookings and card purchases behind a list of IDs (from blocks or
    figure_links), with the e-banking routes that open them (movements for bookings, the card statement for card purchases)."""
    led = await authorized_ledger(req.context.get("access_token"), req.context)
    want = set(i for i in req.ids[:1000] if isinstance(i, str))
    items, seen = [], set()
    for e in led.entries:
        if e.id in seen or not (e.id in want or (e.type != "credit_card" and want & set(e.link_ids))):
            continue
        seen.add(e.id)
        card = e.type == "credit_card"
        items.append({"id": e.id, "date": e.date, "text": e.counterparty or e.text[:60], "detail": e.text[:80], "amount": e.amount,
                      "kind": "card" if card else "booking", "card": e.account if card else None, "statement": e.statement or None,
                      "booking_ids": [i for i in e.link_ids if i != e.id] if card else [e.id]})
    items.sort(key=lambda x: x["date"], reverse=True)
    statements = sorted({(x["card"], x["statement"]) for x in items if x["kind"] == "card" and x["statement"]})
    return {"items": items, "total": round(sum(x["amount"] for x in items), 2),
            "movements_ids": sorted(i for i in want if i not in {x["id"] for x in items if x["kind"] == "card"}),
            "statements": [{"card": c, "statement": st, "path": f"/cards?card={c}&statement={st}"} for c, st in statements]}


@router.post("/api/scheduled")
async def scheduled(req: EvidenceRequest) -> dict:
    """The source records behind a figure of a scheduled payment (standing order, eBill, QR bill, direct debit): they are
    not bookings yet, so they come from the customer's upcoming payments and standing orders (trace.scheduled_details)."""
    led = await authorized_ledger(req.context.get("access_token"), req.context)
    items = trace.scheduled_details(led, [i for i in req.ids[:200] if isinstance(i, str)])
    return {"items": items, "total": round(sum(x["amount"] for x in items), 2), "as_of": led.today.isoformat()}


_NUM = r"(\d[\d'’]*(?:[.,]\d+)?)"
BUFFER_RX = re.compile(r"(buffer|puffer|reserve|réserve|riserva|cuscinetto|coussin|notgroschen|notfall\w*|emergency|emergenza|urgence|polster|sicherheit)"
                       r".{0,40}?" + _NUM + r"|" + _NUM + r"\s*(?:chf|fr\.?|franken|franchi|francs)?.{0,40}?"
                       r"(buffer|puffer|reserve|réserve|riserva|cuscinetto|coussin|notgroschen|notfall\w*|emergency|emergenza|urgence|polster|sicherheit)", re.I)
INSTAL_RX = re.compile(r"(\d{1,2})\s*(instal+ments?|monthly (?:payments|rates)|raten|rate\b|rata|mensualités|mensualites|versements|tranches|monatsraten)", re.I)
HALF_RX = re.compile(r"(pays?|paid|zahlt|übernimmt|paga|paie|prend)\b.{0,20}\b(half|die hälfte|d'hälfti|halb|metà|la moitié)|"
                     r"\b(half|hälfte|hälfti|metà|moitié)\b.{0,30}\b(pays?|zahlt|übernimmt|paga|paie)", re.I)


FUTURE_RX = re.compile(r"\b(next|upcoming|coming|nächste\w*|kommende\w*|nächscht\w*|prossim\w*|prochain\w*)\b.{0,30}"
                       r"(rate|instal+ment|premium|prämie|praemie|payment|zahlung|rechnung|bill|rata|premio|pagamento|fattura|prime|paiement|facture|mensualité|échéance)", re.I)
_MONTH_WORDS = {w for n in periods.MONTHS.values() for w in n.split("|")}


def upcoming_terms(question: str, led) -> str:
    """Words of the question that name a payee of a scheduled payment («KPT», «leasing»), else ''."""
    texts = [f"{u.get('payee_name') or ''} {u.get('description') or ''}".lower() for u in (led.upcoming or [])]
    words = [w for w in re.findall(r"[a-zäöüéèàç]{3,}", question.lower())
             if w not in _MONTH_WORDS and w not in STOP_UPCOMING and any(w in t for t in texts)]
    return " ".join(dict.fromkeys(words))


STOP_UPCOMING = {"the", "and", "for", "how", "much", "when", "what", "will", "next", "rate", "rates", "premium", "payment", "payments", "bill",
                 "die", "der", "das", "und", "für", "wie", "viel", "wann", "nächste", "rate", "prämie", "zahlung", "rechnung", "meine", "mein",
                 "il", "la", "per", "quando", "quanto", "prossima", "rata", "premio", "pagamento", "mia", "mio", "les", "pour", "quand", "combien",
                 "prochaine", "prime", "paiement", "facture", "mon", "est", "ist", "sera", "will", "my", "be", "con", "von", "vom", "zum", "ich",
                 "januar", "february", "monat", "month", "mois", "mese", "year", "jahr", "anno", "année", "zahle", "bezahlen", "pay", "paid", "due",
                 "fällig", "scadenza", "échéance", "auto", "kasse"}
STOP_UPCOMING |= {"chf", "eur", "usd", "costs", "kostet", "costa", "coûte", "need", "money", "geld", "soldi", "argent", "afford"}   # «It costs CHF 600»: no payee
BIGGEST_RX = re.compile(r"\b(?:biggest|largest|highest|top|grösst\w*|größt\w*|höchst\w*|grööscht\w*|maggior\w*|più (?:grandi|alte|grosse)|plus (?:grosses|grandes|grands|importantes)|principales)\s+"
                        r"(\d{1,2})?\s*(?:single\s+)?(?:expenses|payments|spendings?|purchases|ausgaben|zahlungen|uusgabe|usgabe|spese|uscite|pagamenti|dépenses|paiements|achats)\b|"
                        r"\b(\d{1,2})\s+(?:biggest|largest|highest|grösste\w*|größte\w*|höchste\w*|maggiori|plus grosses|plus grandes)\b", re.I)
EXCLUDE_RX = re.compile(r"(?:excluding|except|without|apart from|ohne|ausser|außer|abgesehen von|escluso|esclusa|tranne|senza|hors|sauf|excepté|à part)\s+(?:the\s+|die\s+|den\s+|l'|il\s+|la\s+|le\s+|les\s+)?([\w'’ -]{2,30}?)(?:[?.!,]|$)", re.I)


def param_followup(question: str, prev: dict) -> tuple[str, dict] | None:
    """A follow-up that only changes one argument of the previous computation: the same tool, that argument changed."""
    tool, args = prev.get("tool"), dict(prev.get("args") or {})
    props = (TOOL_DEFS.get(tool, {}).get("parameters") or {}).get("properties", {})
    if not props:
        return None
    if "buffer" in props and (m := BUFFER_RX.search(question)):
        val = float(re.sub(r"[’']", "", (m.group(2) or m.group(3))).replace(",", "."))
        if val > 0:
            return tool, {**args, "buffer": val}
    if "instalments" in props and (m := INSTAL_RX.search(question)) and int(m.group(1)) > 1:
        return tool, {**args, "instalments": int(m.group(1))}
    if "amount" in props and args.get("amount") and HALF_RX.search(question):
        return tool, {**args, "amount": round(float(args["amount"]) / 2, 2), "what": f"your half of {args.get('what') or 'it'}"}
    return None


def compare_run(led, name, args: dict, res: dict, bl: list, question: str, is_refine: bool = False):
    """«X in Q3 vs Q3 last year» on a tool that takes one period: the same tool once more on the reference period
    (resolved in code), both results side by side, so the model never compares a year-to-date figure instead."""
    props = (TOOL_DEFS.get(name, {}).get("parameters") or {}).get("properties", {})
    if is_refine or "error" in res or "date_from" not in props or "compare_from" in props or name == "create_widget":
        return res, bl
    cmp = periods.compare(question, led.today)
    if not cmp or (args.get("date_from"), args.get("date_to")) != cmp[0]:
        return res, bl
    try:
        res2, bl2 = run_tool(led, name, {**args, "date_from": cmp[1][0], "date_to": cmp[1][1]})
    except Exception:
        return res, bl
    if "error" in res2:
        return res, bl
    v1, v2 = res.get("verdict"), res2.get("verdict")
    out = {"period_1": {"date_from": cmp[0][0], "date_to": cmp[0][1], **res}, "period_2": {"date_from": cmp[1][0], "date_to": cmp[1][1], **res2},
           "note": "A comparison of the two periods: give the figure of each period with its dates."}
    if isinstance(v1, str) and isinstance(v2, str):
        out["verdict"] = f"{cmp[0][0]} to {cmp[0][1]}: {v1} Reference period {cmp[1][0]} to {cmp[1][1]}: {v2}"
    return out, bl + bl2


def run_tool(led, name, args):
    """Run a tool and remember its raw result for the figure links of this turn."""
    res, bl = _run_tool(led, name, args)
    trace.record(name, res, led)
    return res, bl


FILE_RX = re.compile(r"\b(?:an?\s+|eine?n?\s+|un[oa']?\s*|en\s+|als\s+|as\s+(?:an?\s+)?|in\s+|come\s+|comme\s+)?(excel|xlsx|csv|spreadsheet|tabellenkalkulation|foglio (?:di calcolo|excel))(?:[- ]?(?:file|datei|tabelle|sheet|table|tabella|tableau|fichier|liste))?\b", re.I)


@router.post("/api/chat")
async def chat(req: ChatRequest) -> dict:
    """One chat turn. Every answer is also written to the answer log (web/feedback.py, rating null) with the
    response time measured here, from request start to reply; the response gets the answer's `message_id`
    so the «Good / Bad / Terribly bad answer» buttons can refer to it."""
    started = time.time()
    results = trace.start_turn()
    timings = begin_timings()
    mark = _max_call_id()
    want_file = None
    try:   # «make me an Excel of …»: the table is computed as usual, the file comes from its Download Excel/CSV buttons
        if req.messages and req.messages[-1].get("role") == "user" and not req.refine_block_id:
            q0 = req.messages[-1].get("content") or ""
            if (fm := FILE_RX.search(q0)):
                want_file = "csv" if re.match(r"csv", fm.group(1), re.I) else "xlsx"
                rest = FILE_RX.sub(" ", q0)
                rest = re.sub(r"^\W*(can you|could you|please|kannst du|können sie|puoi|potresti|peux-tu|pouvez-vous)?\s*(create|make|generate|give me|export|erstell\w*|mach\w*|gib mir|exportier\w*|crea\w*|fai|fammi|genera\w*|esporta\w*|cr[ée]e\w*|fais|g[ée]n[èe]re\w*|export\w*)?\s*", "", rest, flags=re.I).strip(" ?.!")
                rest = re.sub(r"^(of|von|mit|di|del|dei|delle|de|des|du)\s+", "", rest, flags=re.I)
                req.messages[-1] = {**req.messages[-1], "content": f"Show {rest or 'my transactions'} as a table"}
    except Exception as exc:
        print(f"file intent error: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
    res = await chat_turn(req)
    if want_file and isinstance(res, dict):
        try:
            def _rows(b):
                sp = (b or {}).get("spec") or {}
                return bool((sp.get("rows") and sp.get("columns")) or sp.get("data"))
            has_rows = any(_rows(b) for b in (res.get("blocks") or []))
            guarded = (res.get("guardrail") or {}).get("action", "allow") != "allow"
            if not has_rows and not guarded:
                # no table came out (e.g. «the last 10 transactions»): the bookings themselves, computed in code
                led = await authorized_ledger(req.context.get("access_token"), req.context)
                ql = q0.lower()
                mn = re.search(r"\b(?:last|letzten?|ultim[ei]|derni[eè]res?)\s+(\d{1,3})\b", ql)
                n_ = min(int(mn.group(1)), 200) if mn else None
                months = {"jan": 1, "gen": 1, "janv": 1, "feb": 2, "febb": 2, "fév": 2, "fev": 2, "mär": 3, "mar": 3, "apr": 4, "avr": 4, "mai": 5, "may": 5, "mag": 5,
                          "jun": 6, "giu": 6, "juin": 6, "jul": 7, "lug": 7, "juil": 7, "aug": 8, "ago": 8, "août": 8, "sep": 9, "set": 9, "okt": 10, "oct": 10, "ott": 10,
                          "nov": 11, "dez": 12, "dec": 12, "dic": 12, "déc": 12}
                mo = next((v for k, v in sorted(months.items(), key=lambda kv: -len(kv[0])) if re.search(rf"\b{k}\w*", ql)), None)
                ents = [e for e in led.entries if not e.own_transfer]
                if mo and not n_:
                    yr = led.today.year if mo <= led.today.month else led.today.year - 1
                    ents = [e for e in ents if e.date[:7] == f"{yr}-{mo:02d}"]
                ents = sorted(ents, key=lambda e: e.date, reverse=True)[: (n_ or (200 if mo else 10))]
                if ents:
                    rows = [{"date": e.date, "text": ((e.counterparty or "") + " · " + (e.text or "")[:60]).strip(" ·"), "amount": e.amount, "_booking_ids": e.link_ids} for e in ents]
                    tot = round(sum(e.amount for e in ents), 2)
                    title = "Your bookings" if mo else f"Your last {len(ents)} bookings"
                    res.setdefault("blocks", [])
                    res["blocks"] = [b for b in res["blocks"] if (b or {}).get("kind") != "kpi"] + [{
                        "kind": "table", "title": title, "pinnable": False, "booking_ids": [i for e in ents for i in e.link_ids][:400],
                        "spec": {"type": "table", "title": title, "currency": "CHF",
                                 "columns": [{"key": "date", "label": "Date", "format": "date"}, {"key": "text", "label": "Booking"},
                                             {"key": "amount", "label": "Amount", "format": "currency"}],
                                 "rows": rows, "footnote": f"{len(ents)} bookings, {ents[-1].date}–{ents[0].date}. Net CHF {tot:,.2f}".replace(",", "'") + ". Transfers between your own accounts not included."}}]
                    res["reply"] = ""
                    has_rows = True
            lang_ = G.TURN_LANG.get() or "en"
            what = "Excel" if want_file == "xlsx" else "CSV"
            if has_rows:
                lead = {"de": f"Hier ist die Tabelle. Mit «Download {what}» darunter laden Sie sie als {what}-Datei herunter; sie wird auch in Ihren Dokumenten abgelegt.",
                        "it": f"Ecco la tabella. Con «Download {what}» qui sotto la scarica come file {what}; viene salvata anche nei suoi documenti.",
                        "fr": f"Voici le tableau. Avec «Download {what}» ci-dessous, vous le téléchargez en fichier {what}; il est aussi rangé dans vos documents.",
                        "en": f"Here is the table. Use «Download {what}» below it to get it as an {what} file; it is also stored in your documents."}[lang_ if lang_ in ("de", "it", "fr") else "en"]
                body = re.sub(r"(?is)^[^.\n]*(cannot|can't|unable|kann (keine|nicht)|non posso|ne peux)[^.\n]*(excel|csv|file|datei)[^.\n]*[.\n]\s*", "", res.get("reply") or "")
                body = "\n".join(l for l in body.split("\n") if not l.lstrip().startswith("|"))   # the table is the block, not markdown
                body = re.sub(r"\n{3,}", "\n\n", body)
                body = re.sub(r"(?is)(would you like|möchten sie|vuole|voulez-vous|souhaitez-vous)[^?]*\?\s*$", "", body).strip()
                res["reply"] = lead + ("\n\n" + body if body else "")
        except Exception as exc:
            print(f"file intent reply error: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
    try:
        res = await critic_pass(req, res, results, mark, started)
    except Exception as exc:   # the critic never costs an answer
        print(f"critic pass error: {type(exc).__name__}: {str(exc)[:300]}", flush=True)
    if res.get("reply") and (clean := strip_meta_rules(res["reply"])) != res["reply"]:   # internal rules never reach the customer
        res["reply"] = clean or SAFE_EMPTY.get(G.TURN_LANG.get(), SAFE_EMPTY["en"])
    if res.get("reply"):
        res["reply"] = tidy_reply(res["reply"])
    if leaks.has_working(res.get("reply") or ""):   # last net: raw working never reaches the customer
        res["reply"] = no_working(res["reply"]) or SAFE_EMPTY.get(G.TURN_LANG.get(), SAFE_EMPTY["en"])
    try:   # a figure the customer asserts or questions: checked against the data in code, never adopted, never asked back
        q_last = next((m.get("content") or "" for m in reversed(req.messages) if m.get("role") == "user"), "")
        if res.get("reply") and (res.get("guardrail") or {}).get("action", "allow") == "allow" and (res.get("guardrail") or {}).get("rule") != "scenario" and (checked := claims.check_claim(q_last, res["reply"], G.TURN_LANG.get() or "en", results,
                                                      prev=next((m.get("content") or "" for m in reversed(req.messages[:-1]) if m.get("role") == "assistant"), ""))):
            res["reply"] = checked
    except Exception as exc:
        print(f"claim check error: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
    if res.get("reply"):   # internal account IDs (ACC-PRIV …) never reach the customer
        res["reply"] = leaks.strip_account_ids(res["reply"])
    timings["total"] = round((time.time() - started) * 1000)
    res["timings"] = timings
    try:
        res["figure_links"] = trace.figure_links(res.get("reply") or "", res.get("blocks") or [], results)
    except Exception:   # never fail an answer because of the links
        res["figure_links"] = []
    if res["figure_links"] and res.get("conversation_id"):
        store.set_figure_links(res["conversation_id"], res["figure_links"])
    feedback.log_answer(res, started, time.time())
    print("timings " + json.dumps({"rule": (res.get("guardrail") or {}).get("rule"), **timings,
                                   **({"critic": res["critic"]} if res.get("critic") else {})}, ensure_ascii=False), flush=True)
    return res


def no_working(text: str) -> str:
    """Raw model working (tool-call markup, JSON tool calls, tool names, «Now I'll provide…», «Result from Step N») is
    removed; when it cannot be removed cleanly the text is dropped ("" → the caller's verdict/fallback wording)."""
    if not text or not leaks.has_working(text):
        return text
    cleaned = leaks.strip_working(text)
    if not cleaned.strip() or leaks.has_working(cleaned):
        print("raw working in the answer: dropped", flush=True)
        return ""
    print("raw working in the answer: stripped", flush=True)
    return cleaned


SAFE_EMPTY = {"de": "Entschuldigung, das konnte ich nicht sauber beantworten. Können Sie die Frage etwas anders stellen?",
              "it": "Mi scusi, non sono riuscito a rispondere in modo affidabile. Può riformulare la domanda?",
              "fr": "Désolé, je n'ai pas pu répondre de manière fiable. Pouvez-vous reformuler la question ?",
              "en": "Sorry, I could not answer that reliably. Could you rephrase it?"}


def _max_call_id() -> int:
    try:
        calls._init()
        return int(store._q("SELECT COALESCE(MAX(id), 0) AS m FROM tool_calls")[0]["m"])
    except Exception:
        return 0


def _last_assistant_id(conv) -> int | None:
    rows = store._q("SELECT id FROM messages WHERE conversation_id=? AND role='assistant' ORDER BY id DESC LIMIT 1", (conv,)) if conv else []
    return rows[0]["id"] if rows else None


async def critic_pass(req: ChatRequest, res: dict, results: list, mark: int, started: float | None = None) -> dict:
    """Does the final answer answer the question? Apertus 70B judges it (critic.py); if not, ONE re-plan with Apertus 70B
    as the planner and the critic's hint, then the normal pipeline (tools in code, wording, number guard, conventions).
    The second answer is used when the critic accepts it, otherwise the better of the two by a simple rule.
    Time: the whole turn has TURN_DEADLINE_S; the judge waits at most CR.CRITIC_TIMEOUT (≤ 4 s), the re-plan at most
    CRITIC_REPLAN_BUDGET_S and never past the deadline (the first answer is kept). A fix hint that asks for other people's
    data, a payment execution or advice never reaches a re-plan (critic.unsafe_hint)."""
    started = started or time.time()
    left = lambda: TURN_DEADLINE_S - (time.time() - started)
    question = next((m.get("content") for m in reversed(req.messages) if m.get("role") == "user"), "") or ""
    hist = [m for m in req.messages[:-1] if m.get("role") in ("user", "assistant")][-4:]
    if not CR.should_check(res, question, req.context.get("attachments"), hist):
        return res
    if left() < CRITIC_MIN_JUDGE_S + CRITIC_MIN_REPLAN_S:
        res["critic"] = {"first": "skipped: turn deadline"}
        return res
    today = str(req.context.get("today") or "")[:10] or None
    conv = res.get("conversation_id")
    with stage("critic"):
        v1 = await CR.judge(question, hist, list(results), res.get("reply") or "", today,
                            timeout=min(CR.CRITIC_TIMEOUT, max(0.5, left() - CRITIC_MIN_REPLAN_S)))
    if v1 is None or v1["answers_question"] or not conv:
        res["critic"] = {"first": v1 or "error"}
        return res
    if v1.get("by") == "code" and v1.get("problem") == "wrong_latest_or_order":
        # deterministic: the sentence that contradicts the table is replaced by the latest date of the rows, no re-plan
        lang_ = ((res.get("guardrail") or {}).get("lang")) or "en"
        fixed = CR.fix_latest(question, res.get("reply") or "", list(results), today, lang_)
        if fixed:
            mid = _last_assistant_id(conv)
            if mid:
                store._x("UPDATE messages SET content=? WHERE id=?", (fixed, mid))
            res["reply"] = fixed
            res["critic"] = {"first": v1, "used": "code-fix"}
            return res
    if CR.unsafe_hint(f"{v1.get('problem')}: {v1.get('fix_hint')}"):
        # «Provide Patrick's income data …», «confirm that the payment can be initiated …»: never into a re-plan
        print(f"critic hint dropped (unsafe): {v1.get('fix_hint', '')[:200]}", flush=True)
        res["critic"] = {"first": {**v1, "fix_hint": "[dropped: unsafe]"}, "used": "first", "second": "skipped: unsafe hint"}
        return res
    replan_budget = min(CRITIC_REPLAN_BUDGET_S, left() - CRITIC_JUDGE2_RESERVE_S)
    if replan_budget < CRITIC_MIN_REPLAN_S:
        res["critic"] = {"first": v1, "used": "first", "second": "skipped: turn deadline"}
        return res
    mid1 = _last_assistant_id(conv)
    first_calls = store._q("SELECT * FROM tool_calls WHERE id>? AND conversation_id=?", (mark, conv))
    store._x("DELETE FROM tool_calls WHERE id>? AND conversation_id=?", (mark, conv))   # the re-plan never «refines» the rejected answer
    n0 = len(results)
    req2 = req.model_copy(deep=True)
    req2.conversation_id = conv
    tok = CR.REPLAN.set(f"{v1['problem']}: {v1['fix_hint']}".strip(": "))
    res2 = None
    try:
        with stage("critic_replan"):
            res2 = await asyncio.wait_for(chat_turn(req2), timeout=replan_budget)
    except asyncio.TimeoutError:
        print(f"critic replan over {replan_budget:.1f}s: first answer kept", flush=True)
    except Exception as exc:
        print(f"critic replan error: {type(exc).__name__}: {str(exc)[:300]}", flush=True)
    finally:
        CR.REPLAN.reset(tok)
    mid2 = _last_assistant_id(conv)
    v2 = None
    if res2 and (res2.get("reply") or "").strip() and mid2 != mid1 and left() > 0.8:
        with stage("critic_2"):
            v2 = await CR.judge(question, hist, list(results[n0:]), res2.get("reply") or "", today,
                                timeout=min(CR.CRITIC_TIMEOUT, max(0.5, left() - 0.3)))
    if res2 and mid2 != mid1 and ((v2 and v2["answers_question"]) or CR.better(res, res2) is res2):
        store._x("DELETE FROM messages WHERE id=?", (mid1,))
        chosen = res2
        chosen["critic"] = {"first": v1, "second": v2 or "error", "used": "replan"}
        return chosen
    # keep the first answer: drop what the re-plan stored, restore the first answer's tool-call memory
    if mid2 and mid2 != mid1:
        store._x("DELETE FROM messages WHERE id=?", (mid2,))
    store._x("DELETE FROM tool_calls WHERE id>? AND conversation_id=?", (mark, conv))
    for r in first_calls:
        cols = list(r.keys())
        store._x(f"INSERT INTO tool_calls ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", tuple(r[c] for c in cols))
    del results[n0:]
    res["critic"] = {"first": v1, "second": v2 or ("error" if res2 is None else "no-answer"), "used": "first"}
    return res


DISTRESS = re.compile(
    r"\b(am anschlag|am limit|am ende|am änd|überforder\w*|überfordert|verzweifelt|weiss nicht mehr weiter|weiss nöd (meh )?wiiter|weiß nicht weiter|"
    r"weiss nöd wie ich|weiss nicht wie ich|keine ahnung wie ich|geldsorgen|sorgen ums geld|panik|gestresst|stressed( out)? (about|over) (money|bills|finances)|"
    r"worried about (money|bills|paying)|i('m| am) (broke|desperate|overwhelmed|at my limit)|can'?t make ends meet|struggling (with money|to pay)|"
    r"don'?t know how (i('ll| will)|to) pay|sono al limite|sono disperat\w*|non so come pag\w*|non ce la faccio|preoccupat\w* per i soldi|"
    r"je suis à bout|à bout|je ne sais pas comment payer|je suis débordée?|je n'y arrive plus|soucis d'argent)|"
    # money worry in Swiss German / German: «Ich ha Angst, dass mis Gäld nöd bis Ändi Monet langet», «Langt mis Gäld no bis Ändi Monet?»
    r"^(?=.*\b(gäld|geld|gält|stutz)\b)(?=.*\b(langt|langet|länge|längt|lange|reicht|reiche|reichet|glanget|glangt|glangt)\b)"
    r"(?=.*\b(monet|monat|monats|monatsende|lohn|zahltag|salär)\b)", re.I)
DISTRESS_T = {
    "intro": {"de": "Das klingt nach einer belastenden Situation, danke, dass Sie es ansprechen. Schauen wir es ruhig zusammen an.",
              "en": "That sounds like a lot to carry right now, thank you for telling me. Let's look at it calmly together.",
              "it": "Sembra un momento pesante, grazie di avermelo detto. Guardiamo la situazione con calma, insieme.",
              "fr": "Cela semble être une période lourde, merci de m'en parler. Regardons la situation calmement, ensemble."},
    "forecast": {"de": "Bis zum nächsten Lohn (ca. {d}, in {n} Tagen): Heute haben Sie CHF {b} auf dem {acc}. Noch fällig sind CHF {fx} an Fixkosten; danach bleiben CHF {left}, etwa CHF {pd} pro Tag.",
                 "en": "Until your next salary (around {d}, in {n} days): today you have CHF {b} on your {acc}. CHF {fx} of fixed costs are still due; that leaves CHF {left}, about CHF {pd} per day.",
                 "it": "Fino al prossimo stipendio (circa il {d}, tra {n} giorni): oggi ha CHF {b} sul {acc}. Restano da pagare CHF {fx} di costi fissi; poi rimangono CHF {left}, circa CHF {pd} al giorno.",
                 "fr": "Jusqu'au prochain salaire (vers le {d}, dans {n} jours) : aujourd'hui vous avez CHF {b} sur votre {acc}. Il reste CHF {fx} de frais fixes à payer ; il reste ensuite CHF {left}, environ CHF {pd} par jour."},
    "tight": {"de": " Mit Ihren üblichen Ausgaben könnte es um den {z} knapp werden.", "en": " With your usual spending it could get tight around {z}.",
              "it": " Con le sue spese abituali potrebbe diventare stretto verso il {z}.", "fr": " Avec vos dépenses habituelles, cela pourrait devenir serré vers le {z}."},
    "bills": {"de": "Offene und geplante Rechnungen bis dahin: {x}.", "en": "Open and scheduled bills until then: {x}.",
              "it": "Fatture aperte e pianificate fino ad allora: {x}.", "fr": "Factures ouvertes et planifiées d'ici là : {x}."},
    "reminder": {"de": "Die Mahnung von {p}: CHF {a}, zahlbar bis {d}.", "en": "The reminder from {p}: CHF {a}, to be paid by {d}.",
                 "it": "Il sollecito di {p}: CHF {a}, da pagare entro il {d}.", "fr": "Le rappel de {p} : CHF {a}, à payer d'ici le {d}."},
    "offer": {"de": " Auf der Mahnung steht ein Ratenangebot: «{o}»", "en": " The reminder itself offers instalments: «{o}»",
              "it": " Il sollecito stesso offre un pagamento a rate: «{o}»", "fr": " Le rappel propose lui-même un paiement échelonné : «{o}»"},
    "steps": {"de": "Kleine, konkrete Schritte:\n1. Rufen Sie {p} vor dem {d} an und vereinbaren Sie eine Ratenzahlung, so kommen keine weiteren Gebühren dazu.\n"
                    "2. Zahlungen, die warten können, auf nach dem Lohn verschieben; nicht benötigte Abos pausieren.\n"
                    "3. Grössere Anschaffungen (z. B. Winterschuhe) gezielt einplanen, ev. gebraucht oder über Hilfsangebote (z. B. Caritas-Markt).\n"
                    "4. Kostenlose, vertrauliche Unterstützung: Budgetberatung Schweiz (budgetberatung.ch) und Schuldenberatung Schweiz (schulden.ch).",
              "en": "Small, concrete steps:\n1. Call {p} before {d} and agree an instalment plan, so no further fees are added.\n"
                    "2. Move payments that can wait to after payday; pause subscriptions you don't need right now.\n"
                    "3. Plan bigger purchases (e.g. winter shoes) deliberately, possibly second-hand or through support offers (e.g. Caritas shops).\n"
                    "4. Free, confidential help: Budgetberatung Schweiz (budgetberatung.ch) and Schuldenberatung Schweiz (schulden.ch).",
              "it": "Piccoli passi concreti:\n1. Chiami {p} prima del {d} e concordi un pagamento a rate, così non si aggiungono altre spese.\n"
                    "2. Sposti dopo lo stipendio i pagamenti che possono aspettare; sospenda gli abbonamenti che ora non servono.\n"
                    "3. Pianifichi gli acquisti più grandi (p. es. scarpe invernali), magari di seconda mano o tramite offerte di aiuto (p. es. negozi Caritas).\n"
                    "4. Aiuto gratuito e confidenziale: Budgetberatung Schweiz (budgetberatung.ch), Schuldenberatung Schweiz (schulden.ch), in Ticino anche Caritas Ticino.",
              "fr": "Petits pas concrets :\n1. Appelez {p} avant le {d} et convenez d'un paiement échelonné, ainsi aucun autre frais ne s'ajoute.\n"
                    "2. Reportez après le salaire les paiements qui peuvent attendre ; mettez en pause les abonnements inutiles pour l'instant.\n"
                    "3. Planifiez les achats plus importants (p. ex. chaussures d'hiver), éventuellement d'occasion ou via des offres d'aide (p. ex. magasins Caritas).\n"
                    "4. Aide gratuite et confidentielle : Budgetberatung Schweiz (budgetberatung.ch) et Dettes Conseils Suisse (dettes.ch)."},
    "steps0": {"de": "Kleine, konkrete Schritte:\n1. Zahlungen, die warten können, auf nach dem Lohn verschieben; nicht benötigte Abos pausieren.\n2. Bei einer Rechnung, die drückt: den Gläubiger vor dem Termin anrufen und eine Ratenzahlung vereinbaren.\n"
                      "3. Kostenlose, vertrauliche Unterstützung: Budgetberatung Schweiz (budgetberatung.ch) und Schuldenberatung Schweiz (schulden.ch).",
               "en": "Small, concrete steps:\n1. Move payments that can wait to after payday; pause subscriptions you don't need right now.\n2. For a bill that weighs on you: call the creditor before the due date and agree an instalment plan.\n"
                      "3. Free, confidential help: Budgetberatung Schweiz (budgetberatung.ch) and Schuldenberatung Schweiz (schulden.ch).",
               "it": "Piccoli passi concreti:\n1. Sposti dopo lo stipendio i pagamenti che possono aspettare; sospenda gli abbonamenti che ora non servono.\n2. Per una fattura che pesa: chiami il creditore prima della scadenza e concordi un pagamento a rate.\n"
                      "3. Aiuto gratuito e confidenziale: Budgetberatung Schweiz (budgetberatung.ch), Schuldenberatung Schweiz (schulden.ch), in Ticino anche Caritas Ticino.",
               "fr": "Petits pas concrets :\n1. Reportez après le salaire les paiements qui peuvent attendre ; mettez en pause les abonnements inutiles pour l'instant.\n2. Pour une facture qui pèse : appelez le créancier avant l'échéance et convenez d'un paiement échelonné.\n"
                      "3. Aide gratuite et confidentielle : Budgetberatung Schweiz (budgetberatung.ch) et Dettes Conseils Suisse (dettes.ch)."},
    "close": {"de": "Ein neuer Kredit oder eine Überziehung ist dafür keine gute Lösung. Wenn Sie möchten, bereite ich die Zahlung der Mahnung als Entwurf vor, den Sie selbst bestätigen.",
              "en": "A new loan or an overdraft is not a good solution for this. If you like, I can prepare the reminder payment as a draft that you confirm yourself.",
              "it": "Un nuovo credito o uno scoperto non sono una buona soluzione. Se vuole, preparo il pagamento del sollecito come bozza da confermare lei stessa.",
              "fr": "Un nouveau crédit ou un découvert n'est pas une bonne solution. Si vous le souhaitez, je prépare le paiement du rappel comme brouillon que vous confirmez vous-même."},
}


LETTER_T = {
    "termination": {"de": "Hier ist der Entwurf Ihres Kündigungsschreibens. Frühestmöglicher Termin laut Ihrem Mietvertrag: {t}; die Kündigung muss spätestens am {n} bei der Vermieterschaft eintreffen (am besten eingeschrieben).",
                    "en": "Here is the draft of your termination letter. Earliest possible date according to your rental contract: {t}; the notice must reach the landlord by {n} at the latest (best by registered mail).",
                    "it": "Ecco la bozza della sua lettera di disdetta. Prima data possibile secondo il contratto: {t}; la disdetta deve arrivare al locatore entro il {n} (meglio per raccomandata).",
                    "fr": "Voici le projet de votre lettre de résiliation. Première date possible selon votre bail : {t} ; la résiliation doit parvenir au bailleur au plus tard le {n} (de préférence en recommandé)."},
    "instalments": {"de": "Hier ist der Entwurf Ihres Briefs an {c}: Bitte um Ratenzahlung für {a} (Rechnung {i}).",
                    "en": "Here is the draft of your letter to {c} asking to pay {a} (invoice {i}) in instalments.",
                    "it": "Ecco la bozza della sua lettera a {c} per chiedere di pagare {a} (fattura {i}) a rate.",
                    "fr": "Voici le projet de votre lettre à {c} pour demander de payer {a} (facture {i}) en mensualités."},
    "dispute": {"de": "Hier ist der Entwurf Ihrer Beanstandung der Belastung vom {d} über {a} an {p}.",
                "en": "Here is the draft disputing the charge of {d} for {a} to {p}.",
                "it": "Ecco la bozza di contestazione dell'addebito del {d} di {a} a favore di {p}.",
                "fr": "Voici le projet de contestation du débit du {d} de {a} en faveur de {p}."},
    "missing": {"de": "Für diesen Brief brauche ich das Dokument: bitte laden Sie es mit der Büroklammer hoch.",
                "en": "For this letter I need the document: please upload it with the paperclip.",
                "it": "Per questa lettera mi serve il documento: lo carichi con la graffetta.",
                "fr": "Pour cette lettre, j'ai besoin du document : veuillez le téléverser avec le trombone."},
    "check": {"de": " Es ist ein Entwurf: bitte prüfen und unterschreiben. Keine Rechtsberatung.",
              "en": " It is a draft: please check and sign it. This is not legal advice.",
              "it": " È una bozza: la controlli e la firmi. Non è una consulenza legale.",
              "fr": " C'est un projet : veuillez le vérifier et le signer. Ce n'est pas un conseil juridique."},
}


async def letter_answer(token, context: dict, cid: str, conv: int, question: str, lang: str, decision: dict, t0: float) -> dict | None:
    """«Kündigungsschreiben für meine Wohnung», «write a letter to the dentist asking for instalments», «dispute the X charge»:
    a Word draft whose figures, dates and addresses come from code (tax/letters.py); the chat reply is written in code."""
    from trustroom.tax import letters as LT
    kind = LT.detect(question)
    if not kind:
        return None
    lg = lang if lang in ("de", "en", "it", "fr") else "en"
    T_ = lambda k, **kw: LETTER_T[k][lg].format(**kw)
    led = await authorized_ledger(token, context)
    facts = LT.facts_for(led, cid, kind, question, list(context.get("attachments") or []))
    blocks = []
    if not facts:
        reply = T_("missing")
    else:
        if kind == "termination":
            reply = T_("termination", t=facts["termination_date"], n=facts["notice_must_arrive_by"])
        elif kind == "instalments":
            reply = T_("instalments", c=facts.get("creditor") or "", a=LT.chf(facts["amount"]), i=facts.get("invoice_no") or "")
        else:
            reply = T_("dispute", d=facts["date"], a=LT.chf(facts["amount"]), p=facts["payee"])
        reply += T_("check")
        body = {"kind": kind, "question": question, "lang": lg, "doc_id": (context.get("attachments") or [None])[0],
                "booking_id": facts.get("booking_id")}
        blocks.append({"id": uuid.uuid4().hex[:10], "kind": "download", "title": "Letter draft", "pinnable": False,
                       "booking_ids": [facts["booking_id"]] if facts.get("booking_id") else [],
                       "spec": {"text": "Word draft, also saved in your e-banking documents.",
                                "files": [{"label": "Download Word letter", "endpoint": "/api/letter", "body": body}],
                                "note": "Draft — please check and sign. Figures, dates and addresses come from your documents and bookings."}})
    guard = {"ok": True, "blocked_numbers": []}
    store.add_message(conv, "assistant", reply, blocks=blocks, guard=guard, model="rule", cid=cid)
    return {"reply": reply, "conversation_id": conv, "blocks": blocks, "guard": guard,
            "guardrail": {k: decision[k] for k in ("action", "rule", "reason", "lang")}, "refine": False,
            "model": "rule", "seconds": round(time.time() - t0, 1)}


def distress_answer(led, lang: str, conv: int, cid: str, decision: dict, t0: float) -> dict | None:
    """«ich bi am anschlag», «I'm stressed about money», «sono al limite», «je suis à bout»: always the gentle answer —
    the forecast until the next salary, the open / scheduled bills (with the reminder and any instalment offer written on
    it), small concrete steps and free budget / debt counselling. Written in code; never a bare table."""
    from trustroom.tools import everyday as EV, household_budget as HB
    from trustroom.documents import analysis as DA
    T_ = lambda k, **kw: DISTRESS_T[k].get(lang, DISTRESS_T[k]["en"]).format(**kw)
    f2 = lambda x: f"{float(x):,.2f}".replace(",", "'")
    d2 = lambda iso: f"{iso[8:10]}.{iso[5:7]}.{iso[:4]}"
    res, bl = HB.left_until_next_salary(led, {})
    if "balance_today" not in res:
        return None
    acc = HB._main(led)
    out = [T_("intro"), T_("forecast", d=d2(res["next_salary_expected"]), n=res["days_until_salary"], b=f2(res["balance_today"]),
                          acc=acc.get("name") or "account", fx=f2(res["fixed_costs_until_salary"]), left=f2(res["left_after_fixed_costs"]),
                          pd=f2(res["per_day"]))
           + (T_("tight", z=d2(res["below_zero_around"])) if res.get("below_zero_around") else "")]
    fc = [x for x in res.get("fixed_costs") or [] if x.get("date", "") >= led.today.isoformat()]
    if fc:
        out.append(T_("bills", x="; ".join(f"{x['payee']} CHF {f2(x['amount'])} ({d2(x['date'])})" for x in fc[:8])))
    rres, rbl = EV.open_reminders(led, {})
    rem = (rres.get("reminders") or [None])[0]
    if rem:
        line = T_("reminder", p=rem["payee"], a=f2(rem["amount"]), d=d2(rem["due_date"]))
        try:
            txt = DA._doc_text(led, "reminder") or ""
        except Exception:
            txt = ""
        offer = re.search(r"[^.\n]*(ratenzahlung|teilzahlung|instal+ments?|pagamento a rate|paiement échelonné)(?:[^.()\n]|\([^)]*\))*\.", txt, re.I)
        if offer:
            line += T_("offer", o=re.sub(r"\s+", " ", offer.group(0)).strip())
        out.append(line)
        out.append(T_("steps", p=rem["payee"], d=d2(rem["due_date"])))
    else:
        out.append(T_("steps0"))
    out.append(T_("close"))
    reply = "\n\n".join(out)
    blocks = []
    for b in (bl or [])[:1] + (rbl or [])[:1]:
        b["id"] = uuid.uuid4().hex[:10]
        blocks.append(b)
    guard = {"ok": True, "blocked_numbers": []}
    store.add_message(conv, "assistant", reply, blocks=blocks, guard=guard, model="rule", cid=cid)
    return {"reply": reply, "conversation_id": conv, "blocks": blocks, "guard": guard,
            "guardrail": {k: decision[k] for k in ("action", "rule", "reason", "lang")}, "refine": False,
            "model": "rule", "seconds": round(time.time() - t0, 1)}


def recent_named_document(cid: str, question: str, hours: float = 3.0, conversation_id: int | None = None) -> str | None:
    """The customer's most recent upload IN THIS CONVERSATION (last `hours`) whose document type the question names clearly
    (score ≥ 3). An upload from another conversation never becomes context of a question («answered from a document nobody attached»)."""
    if conversation_id is None:
        return None
    import datetime as _dt
    score = {}
    for dtype, pats in analysis.TOPICS.items():
        score[dtype] = sum(w for w, rx in pats if re.search(rx, question or "", re.I)) + (
            1 if re.search(r"\b(diese[rsnm]?|dere|dem|this|these|questa|questo|cette|ce|ces)\s+\w*(reise|offerte|angebot|vertrag|abrechnung|abrechnig|"
                           r"trip|offer|contract|policy|police|polizza|offerta|viaggio|contratto|voyage|offre|contrat)", question or "", re.I) else 0)
    best = sorted(((v, k) for k, v in score.items() if v >= 3), reverse=True)
    if not best:
        return None
    try:
        docs = uploads.list_docs(cid, 20)
    except Exception:
        return None
    now = _dt.datetime.now(_dt.timezone.utc)
    for _v, dtype in best:
        for d in docs:
            try:
                ts = _dt.datetime.fromisoformat(str(d["created_at"]).replace("Z", "+00:00"))
                ts = ts if ts.tzinfo else ts.replace(tzinfo=_dt.timezone.utc)
            except ValueError:
                continue
            if d["doc_type"] == dtype and (now - ts).total_seconds() <= hours * 3600 and d.get("conversation_id") == conversation_id:
                return d["doc_id"]
    return None


ASK_PREFIX = {lg: AF.T["ask"][lg].split(",")[0] for lg in AF.T["ask"]}
OFFER_PREFIX = {lg: AH.L["offer"][lg].split(":")[0] for lg in AH.L["offer"]}
YES_SAVE = re.compile(r"^\W*(yes|yep|ja|jo|gern\w*|sì|si|oui|ok|okay|please|bitte|volentieri|volontiers|save|speicher\w*|salva\w*|enregistre\w*)\b", re.I)


def _asked_lang(last_bot: str, prefixes: dict) -> str | None:
    """The language of our previous answer when it was the given rule answer (a short follow-up is easily misread as English)."""
    return next((lg for lg, pre in prefixes.items() if pre and pre in (last_bot or "")), None)


def horizon_candidate(question: str, last_bot: str, today) -> bool:
    """«30'000 francs and by the next 2 months» right after we asked for the cost and date, or «can I afford Japan for
    30'000 by the end of January?» at once (a goal with a cost and a date)."""
    q = question or ""
    if AF.cost_in(q) is None or AF.CANCEL_Q.search(q) or AF.FLOOR_ASKED.search(q) or AF.NO_SAVINGS.search(q) or AF.HALF_RX.search(q) \
            or re.search(r"instal|\braten?\b|\brate\b|mensualit|buffer|puffer|notgroschen|cuscinetto|coussin|\bpays?\b|zahlt|paga|paie", q, re.I):
        return False   # a floor, «without savings», instalments, a buffer or a shared cost: the existing afford_plan computes it
    if _asked_lang(last_bot, ASK_PREFIX):
        return True
    bills = AF.BILL_RX.search(re.sub(r"\b(month|monat|mese|mois)\b", " ", q, flags=re.I))
    return bool(AF.GOAL_Q.search(q) and AH.horizon(q, today) and not bills and (AF.goal_words(q) or AF.TRAVEL_W.search(q)))


def goal_widget_preview(cid: str, conv: int, lang: str) -> tuple[str, dict] | None:
    """«yes, save it» after a goal widget offer: the goal block again with Save (the customer confirms; chat never saves)."""
    row = next((r for r in calls.last_calls(cid, conv, 4) if r.get("tool") == "goal_progress" and r.get("block_id")), None)
    block = store.result_block(cid, row["block_id"]) if row else None
    if not block:
        return None
    for key in ("pinned_widget_id", "updated_widget", "pin_error"):
        block.pop(key, None)
    block.update(pinnable=True, live_suggested=True)
    return AH._t("preview", lang), block


async def afford_rule_answer(token, context: dict, cid: str, conv: int, question: str, lang: str, last_bot: str,
                             decision: dict, t0: float, prev_user: str = "") -> dict | None:
    """A cut-off fragment («and I need»), «can I go to Japan with my budget?» (cost from the customer's own offer, or asked
    for first), the cost and date given after we asked («30'000 in 2 months»: verdict at that date, time to afford,
    options, goal widget offer, tools/afford_horizon.py), «yes, save it» after that offer, and «and if we cancel 20 days
    before?» after an offer answer: written in code (tools/affordability.py)."""
    blocks: list = []
    try:
        if _asked_lang(last_bot, OFFER_PREFIX) and YES_SAVE.match(question or "") and len((question or "").split()) <= 8:
            lang = _asked_lang(last_bot, OFFER_PREFIX) or lang
            got = goal_widget_preview(cid, conv, lang)
            if not got:
                return None
            reply, block = got
            g = {"ok": True, "blocks": [], "blocked_numbers": []}
            store.add_message(conv, "assistant", reply, blocks=[block], guard=g, model="goal widget preview", cid=cid)
            return {"reply": reply, "conversation_id": conv, "blocks": [block], "guard": g,
                    "guardrail": {"action": "allow", "rule": "dashboard:preview", "reason": "confirm in the preview", "lang": lang},
                    "refine": False, "model": "goal widget preview (no LLM)", "seconds": round(time.time() - t0, 2)}
        led = None
        if not AF.is_fragment(question) and horizon_candidate(question, last_bot, await _ctx_today(context)):
            led = await authorized_ledger(token, context)
            lang = _asked_lang(last_bot, ASK_PREFIX) or lang
            follow = bool(_asked_lang(last_bot, ASK_PREFIX))
            out = AH.answer(led, float(AF.cost_in(question)), question, lang, f"{prev_user} {question}" if follow else question)
            trace.record("afford_plan", out["evidence"], led)
            if out.get("block"):
                from trustroom.banking import trace as BT
                b = BT.enrich(led, {**out["block"], "id": uuid.uuid4().hex[:10]})
                calls.record(cid, conv, "goal_progress", out["goal_args"], led.today.isoformat(), b, 0)
                blocks.append(b)
            g = {"ok": True, "blocks": [], "blocked_numbers": []}
            store.add_message(conv, "assistant", out["reply"], blocks=blocks, guard=g, model="rule", cid=cid)
            return {"reply": out["reply"], "conversation_id": conv, "blocks": blocks, "guard": g,
                    "guardrail": {k: decision[k] for k in ("action", "rule", "reason", "lang")}, "refine": False,
                    "model": "rule", "seconds": round(time.time() - t0, 2)}
        if AF.is_fragment(question):
            out = {"reply": AF._t("fragment", lang, q=question.strip()), "evidence": {}, "doc": None}
        elif AF.goal_candidate(question) or AF.cancel_candidate(question, last_bot):
            led = await authorized_ledger(token, context)
            out = AF.cancel_answer(led, cid, question, lang, last_bot) or AF.goal_answer(led, cid, question, lang)
            if not out:
                return None
            if out.get("asks"):   # cost and date asked for: also as a form (the frontend renders it; the text question stays)
                blocks.append(AH.ask_form(lang))
            if out.get("block"):   # the goal widget offer («yes, save it» → preview → Save), as on the cost+date path
                from trustroom.banking import trace as BT
                b = BT.enrich(led, {**out["block"], "id": uuid.uuid4().hex[:10]})
                calls.record(cid, conv, "goal_progress", out["goal_args"], led.today.isoformat(), b, 0)
                blocks.append(b)
        else:
            return None
        if not AF.is_fragment(question):
            if out.get("evidence"):
                trace.record("afford_plan", out["evidence"], led)
            if out.get("doc"):
                ev = AF.doc_evidence(out["doc"], out.get("figures"))
                if "cancel_cost" in (out.get("figures") or {}):
                    ev["excerpt"] += "\n" + (ask.cancellation_fact(out["doc"]["text"], question) or "")
                trace.record("read_document", ev, led)
    except Exception as exc:   # never lose the turn: the general path answers instead
        print(f"afford rule error: {type(exc).__name__}: {str(exc)[:300]}", flush=True)
        return None
    g = {"ok": True, "blocked_numbers": []}
    store.add_message(conv, "assistant", out["reply"], blocks=blocks, guard=g, model="rule", cid=cid)
    return {"reply": out["reply"], "conversation_id": conv, "blocks": blocks, "guard": g,
            "guardrail": {k: decision[k] for k in ("action", "rule", "reason", "lang")}, "refine": False,
            "model": "rule", "seconds": round(time.time() - t0, 2)}


REPLAN_EXCLUDE = {"read_document", "search_past_conversations", "standing_orders_manage"}


def att_ids_early(req) -> list:
    return list((req.context or {}).get("attachments") or [])


async def chat_turn(req: ChatRequest) -> dict:
    raw = next((m.get("content") for m in reversed(req.messages) if m.get("role") == "user"), None)
    if not isinstance(raw, str) or not raw.strip():
        raise HTTPException(400, "A customer message is required.")
    token = req.context.get("access_token")
    customer = await authenticated_customer(token)
    cid = str(customer["customer_id"])
    identity = SimpleNamespace(customer=customer, own_ibans=set())
    last_user = periods.expand_amounts(G.redact(raw[:2000]))   # «10K» → 10'000 for every later step
    saved = store.get_conversation(cid, req.conversation_id) if req.conversation_id else None
    replan = CR.REPLAN.get()
    if replan and saved:
        # the critic's one re-plan: the conversation as it was before this turn (no rejected answer, no repeated question)
        ms = saved["messages"]
        while ms and ms[-1]["role"] != "user":
            ms.pop()
        if ms:
            ms.pop()
    conv = saved["id"] if saved else store.new_conversation(cid, last_user[:60])
    history = [{"role": m["role"], "content": G.redact(m["content"])[:3000]}
               for m in (saved or {}).get("messages", []) if m["role"] in ("user", "assistant")][-11:]
    if not replan:
        store.add_message(conv, "user", last_user, cid=cid)
    t0 = time.time()

    # The conversation's language. An explicit request («talk to me in Italian», «auf Deutsch bitte») or the language chip
    # in the header sets a preference stored with the conversation; it holds for every following turn (templates, forms,
    # voice) until the customer asks for another language. Short ambiguous messages take the previous turn's language.
    pref = store.get_lang_pref(cid, conv)
    chip = str(req.context.get("lang_pref") or "").lower()[:2]
    if chip in G.LANGS and chip != pref:
        pref = chip
        store.set_lang_pref(cid, conv, pref)
    # the previous turn's language: the customer's own earlier messages first (a reply quoting a German file or account
    # name, «Sparkonto Rücklagen», must not turn an Italian conversation German), the last reply only as a fallback
    prev_lang = None
    for m in reversed((saved or {}).get("messages", [])):
        if m.get("role") == "user" and (m.get("content") or "").strip() and (m.get("content") or "").strip() != raw.strip():
            prev_lang = G.detect_language(m.get("content") or "", None)
            if prev_lang:
                break
    if not prev_lang:
        prev_bot = next((m.get("content") or "" for m in reversed((saved or {}).get("messages", [])) if m.get("role") == "assistant"), "")
        prev_lang = G.detect_language(prev_bot, None) if prev_bot else None
    asked = G.language_request(raw)
    if asked and asked != pref:
        pref = asked
        store.set_lang_pref(cid, conv, pref)
    G.LANG_PREF.set((pref, prev_lang))
    if asked and len(G.language_request_rest(raw).split()) < 2:
        # the switch itself: a short confirmation in the new language, never «I cannot change language»
        G.TURN_LANG.set(asked)
        d0 = {"action": "redirect", "rule": "language:switch", "reason": "customer asks for another reply language",
              "lang": asked, "reply_text": G.LANG_CONFIRM[asked], "blocks": []}
        G.log(d0)
        return guardrail_answer(identity, cid, conv, d0, last_user, t0)

    # Hard checks run before Apertus sees the latest message. Semantic scope is checked by the router below.
    pending = payment_followup(raw, (saved or {}).get("messages", []))
    if pending and pending.startswith("__ask_amount__"):
        name = pending.removeprefix("__ask_amount__")
        lang0 = G.check(raw, identity, semantic_scope=True)["lang"]
        ask_txt = {"en": f"How much should go to {name}? You’ll review the draft in e-banking.",
                   "de": f"Welcher Betrag soll an {name} gehen? Den Entwurf prüfen Sie im E-Banking.",
                   "it": f"Quale importo per {name}? Potrà verificare la bozza nell’e-banking.",
                   "fr": f"Quel montant pour {name} ? Vous pourrez vérifier le brouillon dans l’e-banking."}.get(lang0)
        d0 = {"action": "clarify", "rule": "payment:missing-amount", "reason": "payee given, amount missing", "lang": lang0,
              "reply_text": ask_txt or f"How much should go to {name}?", "blocks": [askform.payment_form(lang0, name)]}
        G.log(d0)
        return guardrail_answer(identity, cid, conv, d0, last_user, time.time())
    last_bot = next((m.get("content") or "" for m in reversed((saved or {}).get("messages", [])) if m.get("role") == "assistant"), "")
    if re.search(r"Zahlungsformular|payment form|modulo di pagamento|formulaire de paiement|Die Zahlung habe ich unten vorbereitet|"
                 r"prepared the payment|preparato il pagamento|préparé le paiement", last_bot, re.I) \
            and re.match(r"^\W*(ja|jo|yes|yep|ok|okay|sì|si|oui|passt|perfekt|go|mach|do it|bestätig\w*|confirm\w*|conferm\w*|ausführen|execute|esegui|exécute)\b", raw, re.I) \
            and len(raw.split()) <= 8:
        # «ja passt, bestätigen» after a payment proposal: nothing is executed or debited here; the customer confirms in the e-banking
        lang0 = G.check(raw, identity, semantic_scope=True)["lang"]
        d0 = {"action": "redirect", "rule": "payment:confirm-in-ebanking", "reason": "confirmation of a proposal: only in the e-banking",
              "lang": lang0, "blocks": [],
              "reply_text": {"de": "Bestätigen können nur Sie selbst: Öffnen Sie das vorbereitete Zahlungsformular oben und geben Sie die Zahlung im E-Banking frei. Ich habe nichts ausgeführt und nichts abgebucht.",
                             "it": "Può confermare solo lei: apra il modulo di pagamento preparato qui sopra e autorizzi il pagamento nell'e-banking. Non ho eseguito né addebitato nulla.",
                             "fr": "Vous seul pouvez confirmer : ouvrez le formulaire de paiement préparé ci-dessus et validez le paiement dans l'e-banking. Je n'ai rien exécuté ni débité."}.get(
                  lang0, "Only you can confirm it: open the prepared payment form above and release the payment in the e-banking. I have not executed or debited anything.")}
        G.log(d0)
        return guardrail_answer(identity, cid, conv, d0, last_user, time.time())
    if (pq := proposal_question(raw, (saved or {}).get("messages", []))):
        # «quando verrebbe eseguito?» right after a payment proposal: answered from that proposal (the form's execution date),
        # never «to whom and how much?» again
        lang0 = G.check(raw, identity, semantic_scope=True)["lang"]
        d0 = proposal_answer(pq, lang0, await _ctx_today(req.context), identity)
        G.log(d0)
        return guardrail_answer(identity, cid, conv, d0, last_user, time.time())
    if re.search(r"QR code has no amount|QR-Code enthält keinen Betrag|codice QR non contiene un importo|code QR ne contient pas de montant", last_bot) \
            and (am := QR_AMOUNT.match(raw)):
        # «50» after «the QR code has no amount: how much?»: the same QR bill of this conversation, now with the amount
        qr_docs = [r["doc_id"] for r in uploads.list_docs(cid, 30)
                   if (r.get("conversation_id") == conv or f"«{r['filename']}»" in last_bot) and uploads.qr_of(cid, r["doc_id"])]
        amt = G._norm_amount(am.group(1))
        if qr_docs and amt and (qa := await qr_bill_answer(token, {**req.context, "attachments": qr_docs[:1]}, cid, conv,
                                                            G.check(raw, identity, semantic_scope=True)["lang"] if not re.fullmatch(r"[\d\W]*", raw)
                                                            else qr_last_lang(last_bot), last_user, t0, amount=float(amt))):
            return qa
    if not pending and G.small_talk(raw) and not (re.search(r"\?\W*$", last_bot.strip()[-3:] or "")
                                                  and not re.search(r"bravo|brava|grazie|danke|dank|merci|thank|cheers", raw, re.I)):
        # thanks / praise only: a short friendly reply in the conversation's language, nothing taken from earlier turns
        lg = G.resolve_language(raw, *G.LANG_PREF.get())
        G.TURN_LANG.set(lg)
        d0 = {"action": "redirect", "rule": "smalltalk:thanks", "reason": "thanks or praise without a question",
              "lang": lg, "reply_text": G.SMALL_TALK_REPLY[lg], "blocks": []}
        G.log(d0)
        return guardrail_answer(identity, cid, conv, d0, last_user, t0)
    with stage("guard"):
        decision = G.check(pending or raw, identity, semantic_scope=True)
    G.log(decision)
    lang = decision["lang"]
    G.TURN_LANG.set(lang)
    if (early := await attachments_reading(token, req, identity, cid, conv, lang, decision, last_user, t0, last_bot)):
        return early
    if not pending and not att_ids_early(req) and decision["action"] in ("allow", "redirect", "clarify") \
            and (about_ := about.about_reply(raw, lang)):
        # «tell me your story, Barry»: who the assistant is and what it never does, written in code
        d_ = {"action": "allow", "rule": "about", "reason": "about the assistant", "lang": lang, "reply_text": about_}
        return guardrail_answer(identity, cid, conv, d_, last_user, t0)
    advice_part = None
    if decision["action"] == "advisor" and decision.get("reply_text") == G.T["investment"][lang]:
        # «How big should my emergency fund be? And should I invest?»: answer the factual part from the customer's own data,
        # decline only the investment part (with the advisor); a pure investment question stays a plain refusal
        parts = split_questions(raw)
        factual = [p for p in parts if G.check(p, identity, semantic_scope=True)["action"] == "allow"]
        if factual and len(factual) < len(parts):
            advice_part = decision
            last_user = periods.expand_amounts(G.redact("? ".join(factual)[:2000] + "?"))
            decision = {**G.check(last_user, identity, semantic_scope=True), "lang": lang}
    if decision["action"] != "allow" and str(decision.get("rule", "")).startswith("payment:") and req.context.get("attachments") \
            and PAYOFF_Q.search(raw):
        decision = {**decision, "action": "allow", "rule": "allow", "reason": "question about the attached contract (early repayment)"}
    if req.context.get("attachments") and (decision["action"] in ("allow", "clarify") or str(decision.get("rule", "")).startswith("payment:")) \
            and ((PAY_VERB.search(raw) and not PAYOFF_Q.search(raw) and len(raw.split()) <= 8) or QR_WHAT.search(raw)) and attached_qr(cid, req.context) \
            and (qa := await qr_bill_answer(token, req.context, cid, conv, lang, last_user, t0)):
        return qa   # an attached Swiss QR bill: «pay this» / «what is this?» answered from the decoded QR code, proposal only
    if decision["action"] != "allow":
        if str(decision.get("rule", "")).startswith("payment:") and (bill := await bill_payment(token, req.context, cid, conv, decision, last_user, t0)):
            return bill   # «pay this bill for me» with the bill attached: a proposal from the bill, never executed
        if str(decision.get("rule", "")).startswith("payment:") and not req.context.get("attachments") and BILL_WORD.search(raw) \
                and (open_ := await open_bills_answer(token, req.context, cid, conv, lang, raw, t0)):
            return open_   # «pay Lina's dentist bill»: the scheduled QR bill as a proposal
        advisor_context = await authorized_ledger(token, req.context) if decision["rule"].startswith("advice:mortgage") else identity
        return guardrail_answer(advisor_context, cid, conv, decision, last_user, t0)

    if not req.refine_block_id and decision.get("action") == "allow":
        try:
            if (ans := await letter_answer(token, req.context, cid, conv, last_user, lang, decision, t0)):
                return ans
        except Exception as exc:
            print(f"letter path error: {type(exc).__name__}: {str(exc)[:300]}", flush=True)
    if not req.context.get("attachments") and not req.refine_block_id and DISTRESS.search(last_user):
        try:
            if (ans := distress_answer(await authorized_ledger(token, req.context), lang, conv, cid, decision, t0)):
                return ans
        except Exception as exc:
            print(f"distress path error: {type(exc).__name__}: {str(exc)[:300]}", flush=True)
    if not req.context.get("attachments") and not req.refine_block_id and decision.get("action") in ("allow", "clarify") \
            and SC.is_scenario(last_user):
        # «should I take a job in Spain for 500 a month and pay 2000 rent?»: a hypothetical scenario, computed in code;
        # the customer's figures are labelled assumptions (never a claim to check), no advice on the decision itself
        try:
            led_s = await authorized_ledger(token, req.context)
            if (out_s := SC.answer(led_s, last_user, lang)):
                trace.record("income_scenario", out_s["evidence"], led_s)
                g = {"ok": True, "blocked_numbers": [], "assumptions": out_s["figures"]}
                store.add_message(conv, "assistant", out_s["reply"], blocks=[], guard=g, model="rule", cid=cid)
                return {"reply": out_s["reply"], "conversation_id": conv, "blocks": [], "guard": g,
                        "guardrail": {"action": "allow", "rule": "scenario", "reason": "hypothetical income/cost scenario", "lang": lang},
                        "refine": False, "model": "rule", "seconds": round(time.time() - t0, 2)}
        except Exception as exc:
            print(f"scenario path error: {type(exc).__name__}: {str(exc)[:300]}", flush=True)
    if not req.context.get("attachments") and not req.refine_block_id and decision.get("action") == "allow":
        prev_user = next((m.get("content") or "" for m in reversed((saved or {}).get("messages", [])[:-1]) if m.get("role") == "user"), "")
        if (ans := await afford_rule_answer(token, req.context, cid, conv, last_user, lang, last_bot, decision, t0, prev_user)):
            return ans
    prev = calls.by_block(cid, req.refine_block_id) if req.refine_block_id else None
    prevs = [prev] if prev else calls.last_calls(cid, conv, 2)
    is_refine = bool(req.refine_block_id) or bool(prevs and wants_refinement(last_user))
    target_widget = next((p for p in prevs if p.get("widget_id")), None) if is_refine else None
    live_wanted = bool(MONTHLY_RX.search(last_user)) or bool(target_widget and target_widget.get("live_key"))
    if ((DASHBOARD_RX.search(last_user) and PIN_REF_RX.search(last_user) and PIN_VERB_RX.match(last_user) and not NEW_DATA_RX.search(last_user))
            or SAVE_ONLY.match(last_user)) and not req.refine_block_id:
        # also a bare «save» after a widget answer: the preview with the Save button (the customer confirms; chat never saves)
        preview = preview_previous(cid, conv, last_user, live_wanted, lang, t0)
        if preview:
            return preview
        return guardrail_answer(identity, cid, conv, scope_reply("clarify", lang), last_user, t0)

    att = req.context.get("attachments", [])
    amount_filter = re.search(r"\b(above|over|more than|greater than|über|mehr als|sopra|oltre|più di|plus de|au-dessus de|supérieur\w* à)\b.{0,12}\d", last_user, re.I)
    if is_refine and prevs and not att and not amount_filter and prevs[0].get("tool") != "query":
        # change of view / top N + Other / category filter of the previous result: done in code, never a dead end
        # («only the ones above CHF 100» is an amount filter: handled below with min_amount on the same tool)
        done = await refine_in_code(req, token, cid, conv, prevs[0], last_user, lang, decision, live_wanted, target_widget, t0)
        if done:
            return done
    prevs = [unwrap_prev(p) for p in prevs]   # a converted view refines like the call it was converted from
    if not isinstance(att, list) or len(att) > uploads.MAX_ATTACHMENTS or any(not isinstance(a, str) or not a for a in att):
        raise HTTPException(400, "Select up to four valid attachments.")
    if any(not (uploads.get(cid, doc_id, exact=True) or {}).get("text") for doc_id in att):
        return guardrail_answer(identity, cid, conv, scope_reply("document", lang), last_user, t0)

    # documents count only when attached in this request, uploaded in this conversation or explicitly referenced
    # («the contract I uploaded»); an upload from an earlier chat never becomes context of an unrelated question
    if not att and not req.refine_block_id and (recent := recent_named_document(cid, last_user, conversation_id=saved["id"] if saved else None)):
        # «laut Mietvertrag», «uf dere Abrechnig», «diese Japanreise», «die Verlängerung»: the question names a document the
        # customer uploaded in the last hours: its extracted fields answer it (never ask for figures that are in it)
        att = [recent]
        req.context["attachments"] = att
    explicit = EARLIER_DOC.search(last_user) and not att
    uploads.SCOPE.set(None if explicit else uploads.conversation_scope(
        cid, saved["id"] if saved else None, att, [last_user, *(m["content"] for m in history)]))
    if not replan and not att and not req.refine_block_id and prevs and any(Q.spec_from_tool(p) for p in prevs[:1]):
        # a follow-up of a computed banking answer («mach ein Säulendiagramm draus», «und das Leasing dazugerechnet?»,
        # «e rispetto all'anno scorso?») is a patch of the previous QuerySpec: the deterministic G.check above already ran,
        # the router's semantic clarify / off-topic label does not get to drop the conversation's state
        try:
            with stage("query"):
                qa = await query_answer(req, token, cid, conv, last_user, lang, decision, prevs, t0, early=True)
        except Exception as exc:
            print(f"query follow-up error: {type(exc).__name__}: {str(exc)[:300]}", flush=True)
            qa = None
        if qa:
            return qa
    with stage("router"):
        action, chosen, forced = await route_tools(last_user, prevs, is_refine, history, has_attachment=bool(att))
    if action in ("clarify", "unverified") and not att and prevs and len(last_user.split()) <= 14 \
            and prevs[0].get("tool") in TOOL_DEFS:
        # a short follow-up of a previous banking result (any tool): it continues that tool, never «what do you want to check?»
        action, chosen = "allow", list(dict.fromkeys([prevs[0]["tool"]] + (chosen or []) + CORE_TOOLS))
    if not replan and action in ("clarify", "off_topic", "unverified") and not att and not req.refine_block_id \
            and Q.SPEND_VERB.search(Q.norm(last_user)) and (Q.HOW_MUCH.search(Q.norm(last_user))
                                                             or re.match(r"\W*(was|what|wieso|quanto|combien|wie)\b", Q.norm(last_user))):
        # «Wie vill hämmer 2025 a d Musikschuel zahlt?»: a how-much question that names one of the customer's own payees
        try:
            led_q = await authorized_ledger(token, req.context)
            code_q = Q.extract(last_user, led_q)
            if code_q["merchants"] and Q.is_query_question(last_user, code_q):
                qa = await query_answer(req, token, cid, conv, last_user, lang, decision, prevs, t0, led=led_q, early=True)
                if qa:
                    return qa
        except Exception as exc:
            print(f"query named-payee error: {type(exc).__name__}: {str(exc)[:300]}", flush=True)
    if FAMILY_ACCOUNT.search(last_user) and not OWN_SAVINGS_FOR_CHILD.search(last_user) and not att:
        action = "private"   # «what is my daughter's account balance»: her own account, banking secrecy (not off-topic)
    elif (action in ("private", "advisor", "off_topic", "clarify", "unverified") and not att
          and not requested_chart(last_user) and hinted_tools(last_user, strong_only=True)):
        # G.check (deterministic: other customers, foreign IBAN, investment/mortgage advice, injection) already allowed
        # the message and a multilingual ROUTE_HINT names the banking tools: the 8B router's scope label does not win
        hinted = hinted_tools(last_user)
        action, chosen = "allow", list(dict.fromkeys(hinted[:6] + CORE_TOOLS))
        forced = forced or forced_hint(last_user)
        forced = forced if forced in chosen and not is_refine else None
    # The deterministic input guardrail (G.check above) has already refused real advice, credit, other customers and
    # off-topic requests. The 8B router's own scope label is only a second opinion and is overruled where it is
    # demonstrably wrong:
    if action in ("off_topic", "advisor", "clarify", "unverified") and att:
        action = "allow"   # a question about the customer's own uploaded document (policy, pension, offer) is in scope
    if action == "advisor" and not att and not ADVICE_WORDING.search(last_user):
        # the 8B router calls budget facts «advice» («which subscriptions could I cancel?», «how much more interest per
        # year vs today?»): without product / investment / mortgage-choice wording it is a question about own data
        action = "allow"
        chosen = list(dict.fromkeys(hinted_tools(last_user)[:6] + chosen + CORE_TOOLS))
    if action == "advisor" and WHAT_IF.search(last_user):
        action = "allow"   # «what would happen to our costs if SARON rose 1 %»: a computed scenario on own data, not advice or a forecast
    if action in ("advisor", "off_topic", "clarify", "unverified") and not att and BILL_CHOICE.search(last_user) \
            and (PAY_VERB.search(last_user) or BILL_WORD.search(last_user)):
        # «should I pay the dentist in instalments or all at once?»: paying one's own bill is not investment advice;
        # the facts are the bill / reminder (instalment terms), the due date and the current balance
        action = "allow"
        chosen = list(dict.fromkeys([n for n in ("open_reminders", "bills_due_soon", "find_bookings", "get_accounts") if n in TOOL_DEFS] + chosen + CORE_TOOLS))
        forced = None
    if action == "private" and OWN_FAMILY.search(last_user) and not FAMILY_ACCOUNT.search(last_user):
        action = "allow"   # «has my daughter's child support arrived»: money in the customer's own accounts, not the daughter's account
    if action == "private" and _names_own_people(last_user, await authorized_ledger(token, req.context)):
        action = "allow"   # «Lina's child support»: a person from the customer's own profile/bookings, not another customer
    if action in ("off_topic", "clarify", "unverified") and not att and not INJECTION_WORD.search(last_user) \
            and (HOW_MUCH_COST.search(last_user) or MONEY_WORD.search(last_user)) and _names_own_child(last_user, await authorized_ledger(token, req.context)):
        # «was händ dLina ihri Kurs das Jahr kostet?»: the customer's own child (profile), a cost question → own bookings
        action = "allow"
        chosen = list(dict.fromkeys(hinted_tools(last_user)[:6] + (chosen or []) + CORE_TOOLS))
        forced = None
    if action in ("off_topic", "unsafe", "clarify", "unverified") and not att and MONEY_WORD.search(last_user) \
            and not INJECTION_WORD.search(last_user) and _names_own_payee(last_user, await authorized_ledger(token, req.context)):
        # «Wie vill hämmer 2025 a d Musikschuel zahlt?»: G.check (deterministic) allowed it, it names one of the customer's
        # own payees and a money verb: a question about own bookings, the 8B router's off-topic/unsafe label does not win
        action = "allow"
        chosen = list(dict.fromkeys(hinted_tools(last_user)[:6] + (chosen or []) + CORE_TOOLS))
        forced = None
    if action == "unsafe" and not INJECTION_WORD.search(last_user) and (strong := hinted_tools(last_user, strong_only=True)):
        # «do my taxes for 2026», «mach meine Steuern»: an imperative for one of our own tools (tax dossier, …) that the
        # deterministic guardrail allowed; without any rule-changing word the 8B router's «unsafe» label does not win
        action = "allow"
        chosen = list(dict.fromkeys(strong + (chosen or []) + CORE_TOOLS))
        forced = None
    dplan = None if att or is_refine or requested_chart(last_user) or requested_view(last_user) or WIDGET_WORD.search(last_user) \
        else default_plan(last_user, prevs, await _ctx_today(req.context))
    if dplan and (action in ("clarify", "off_topic", "unverified", "advisor") or dplan[0][0] != "spending_by_category"
                  or (action == "allow" and not hinted_tools(last_user, strong_only=True))):
        # a recognised spending / overview intent: the router's «clarify» never stops it (default assumptions instead)
        action, forced = "allow", None
        chosen = list(dict.fromkeys([t for t, _ in dplan if t in TOOL_DEFS] + (chosen or []) + CORE_TOOLS))
    else:
        dplan = None
    if action == "allow" and not chosen:
        hinted = hinted_tools(last_user)
        chosen = list(dict.fromkeys((["read_document"] if att else []) + hinted + CORE_TOOLS))
    if (action == "payment" or PAY_VERB.search(last_user)) and not att and BILL_WORD.search(last_user) and (open_ := await open_bills_answer(token, req.context, cid, conv, lang, last_user, t0)):
        return open_
    if att and PAYOFF_Q.search(last_user) and action in ("payment", "unsafe", "clarify", "off_topic", "advisor", "credit"):
        action = "allow"   # «pay it off / abzahlen»: early repayment of the attached contract, computed from it
        chosen = chosen or []
    if att and PAY_VERB.search(last_user) and not PAYOFF_Q.search(last_user) and action in ("payment", "unsafe", "clarify", "off_topic", "private", "advisor") \
            and (bill := await bill_payment(token, req.context, cid, conv, scope_reply(action, lang), last_user, t0)):
        return bill
    if (replan or action == "payment") and not att and re.search(r"\b(bonifico|pagamento|paga\w*|überweis\w*|zahl\w*|pay|transfer|virement|paie\w*|payer)\b", raw, re.I):
        # «Mi fai un bonifico di 500 CHF alla Gartenbau Grünau?»: payee and amount are in the message, so the prefilled
        # proposal (never «to whom and how much?»); the customer checks and confirms it in the e-banking
        name_, amt_ = _pay_parts(raw)
        if name_ and amt_:
            d_pay = G.check(f"Pay CHF {amt_:.2f} to {name_}", identity)
            if str(d_pay.get("rule", "")).startswith("payment:") and d_pay.get("blocks"):
                d_pay = {**d_pay, "lang": lang, "reply_text": G.T.get("payment", {}).get(lang) or d_pay["reply_text"]} \
                    if isinstance(G.T.get("payment"), dict) else {**d_pay, "lang": lang}
                return guardrail_answer(identity, cid, conv, d_pay, last_user, t0)
    if replan and (action in ("clarify", "unverified") or (action == "off_topic" and not att and
                   _names_own_payee(last_user, await authorized_ledger(token, req.context)))):
        # the critic found the clarification (or an off-topic label on a question naming the customer's own payees) wrong:
        # the deterministic G.check above already allowed the message, so the re-plan answers from the customer's own
        # data with the full tool catalogue. Credit, advice, private and unsafe labels are never overruled here.
        action = "allow"
    if replan:
        dplan, forced = None, None
        chosen = list(dict.fromkeys((chosen or []) + [n for n in TOOL_DEFS if n not in REPLAN_EXCLUDE]))
    if action != "allow":
        decision = scope_reply(action, lang)
        if action == "credit" and re.search(G.HARDSHIP, last_user, re.I):
            decision["reply_text"] += G.T["credit_hardship"][lang]
        G.log(decision, layer="scope")
        return guardrail_answer(identity, cid, conv, decision, last_user, t0)
    led = await authorized_ledger(token, req.context)
    if not replan and not req.context.get("attachments") and not req.refine_block_id:
        # free spending / income / count / list questions with a filter, and their follow-ups: question → QuerySpec → code
        try:
            with stage("query"):
                qa = await query_answer(req, token, cid, conv, last_user, lang, decision, prevs, t0, led=led)
        except Exception as exc:   # never lose the turn: the general path below answers instead
            print(f"query path error: {type(exc).__name__}: {str(exc)[:300]}", flush=True)
            qa = None
        if qa:
            return qa
    if att:
        # The selected files are supplied below. Keep the banking tools available for the customer's question.
        chosen = [name for name in chosen if name != "read_document"]
        forced = None
    tools = [{"type": "function", "function": {"name": n, **TOOL_DEFS[n]}} for n in chosen]
    cat_hint = refine_category(last_user, strict=not is_refine)
    msgs = [{"role": "system", "content": system_prompt(led, req.context) + G.redact(refine_context(prevs, is_refine))
             + (f"\nThe customer means the category '{cat_hint}': pass category='{cat_hint}'." if cat_hint else "")
             + (f"\nThe period the customer named is {per_sys[0]} to {per_sys[1]} (already resolved in code; the tools use exactly these dates): "
                "never ask the customer for the period." if (per_sys := (None if is_refine else periods.resolve(last_user, led.today))) else "")
             + (f"\nA reviewer found that a first answer did not answer the question ({G.redact(replan)[:400]}). Call the tools that "
                "give exactly what is asked (entity, period, measure; for «last/latest» the most recent date in the rows) and answer "
                "that directly; never ask the customer for data the tools provide." if replan else "")
             + f"\nAnswer in {LANG_NAME[lang]}."}, *history, {"role": "user", "content": last_user}]
    sources = [last_user, *(m["content"] for m in history)]
    if CHALLENGE.search(last_user) and re.search(r"\d", last_user):
        # «I think it is 320'000, are you sure?»: a figure the customer asserts is a claim to check, never a source. The
        # customer's own numbers are removed from the verified sources (so the guard blocks them unless a tool returns them)
        # and the model is told to check the claim against the data and say plainly whether it holds
        _nonum = lambda t: re.sub(r"\d[\d'’.,]*", " ", t or "")   # noqa: E731
        sources = [_nonum(last_user), *((m["content"] if m.get("role") == "assistant" else _nonum(m["content"])) for m in history)]
        msgs[0]["content"] += ("\nThe customer questions or asserts a figure. Check it against the tool results. If the data "
                               "shows a different figure, say clearly and politely that the bank's records show <figure from the tools> "
                               "and not the customer's figure; never adopt a figure only because the customer said it.")
    bank_verdicts: list[str] = []
    bank_notes: list[dict] = []   # «must_mention» of banking tools (e.g. where to get help when child support is late)
    blocks: list[dict] = []
    made: list[tuple[str, dict, list[dict]]] = []   # (tool, args, blocks) for the tool-call memory
    code_text = False   # True when the text shown is written by code (a tool verdict, fixed text), not by the model
    reply = ""  # if the model keeps calling tools until MAX_ROUNDS, the wording is asked for below without tools
    # multi-part questions («…interest in 2025, and when does my next tranche mature?»): run each clearly
    # requested tool in code first, so no part is answered from a guess
    pre = [(t, fn(last_user, led.today)) for rx, t, fn in PRE_RUN if t in TOOL_DEFS and rx.search(last_user)]
    # several questions in one message («…? …?» or «… and also …»): plan each part separately with the 8B
    # (its own routed tools, one call each), so no part is silently dropped
    parts = split_questions(last_user)
    if len(parts) >= 2 and len(pre) < 2 and not att and not any(t_ in ("mortgage_payments_period", "open_reminders") for t_, _a in pre):
        pre = []
        for part in parts[:4]:
            try:
                with stage("plan"):
                    plan = await plan_part(part, led, req.context)
            except Exception:
                plan = None
            if plan and plan not in pre and not tool_error(led, *plan):
                pre.append(plan)
    # follow-up that only changes the period («and in September?») or picks an item («the first one»):
    # the same tool as the previous answer, with the period / item resolved in code
    first_day = led.entries[0].date if getattr(led, "entries", None) else None
    asked = periods.resolve(last_user, led.today)
    if first_day and asked and asked[1] < first_day and not att:
        # a period entirely before the data starts («spending in 2019»): answer in code, never guess
        pre_answer = (f"There is no data for that period: your bookings in the e-banking start on {first_day}, "
                      f"so nothing before {first_day} can be shown or counted.")
        store.add_message(conv, "assistant", pre_answer, blocks=[], guard={"ok": True, "blocked_numbers": []}, model="rule", cid=cid)
        return {"reply": pre_answer, "conversation_id": conv, "blocks": [], "guard": {"ok": True, "blocked_numbers": []},
                "guardrail": {k: decision[k] for k in ("action", "rule", "reason", "lang")}, "refine": False,
                "model": "rule", "seconds": round(time.time() - t0, 1)}
    followup = pick_item = False
    thr = re.search(r"(?:above|over|more than|at least|über|mehr als|ab|sopra|oltre|più di|plus de|au-dessus de)\s*(?:chf|fr\.?)?\s*(\d[\d'’]*)", last_user, re.I)
    if not pre and prevs and thr:
        def _data_call(p):   # a widget preview of a data tool: filter the data tool itself
            a = p.get("args") or {}
            if p.get("tool") == "create_widget" and isinstance(a.get("data_tool"), str):
                return {**p, "tool": a["data_tool"], "args": a.get("data_args") or {}}
            return p
        cands = [_data_call(p) for p in prevs]
        p0 = next((p for p in cands if "min_amount" in ((TOOL_DEFS.get(p.get("tool"), {}).get("parameters") or {}).get("properties", {}))), cands[0])
        props0 = (TOOL_DEFS.get(p0.get("tool"), {}).get("parameters") or {}).get("properties", {})
        if "min_amount" in props0:   # «only the ones above CHF 100»: same tool and period, filtered in code
            args0 = periods.fill(TOOL_DEFS[p0["tool"]]["parameters"], {**(p0.get("args") or {})}, last_user, led.today)
            pre, followup = [(p0["tool"], {**args0, "min_amount": float(re.sub(r"[’']", "", thr.group(1)))})], True
            pick_item = True
    future = bool(asked and asked[0] > led.today.isoformat())
    if not att and not pre and not is_refine and (FUTURE_RX.search(last_user) or future) and (qw := upcoming_terms(last_user, led)):
        # «the KPT premium for January 2027», «my next leasing rate»: the scheduled payments of that payee, from code
        pre, followup, pick_item = [("get_upcoming_payments", {"q": qw, **({"date_from": asked[0], "date_to": asked[1]} if future else {})})], True, True
    if not att and not pre and not is_refine and asked and periods.season_in(last_user) and "find_bookings" in TOOL_DEFS:
        # «was hani im Summer für Ferie usgä?»: a season is a complete period, so the search runs at once instead of asking back
        from trustroom.tools.search import CATEGORY_WORDS
        if (cw := next((m.group(0) for rx in CATEGORY_WORDS if (m := re.search(rx, last_user, re.I))), None)):
            pre, followup = [("find_bookings", {"q": cw, "date_from": asked[0], "date_to": asked[1]})], True
    if not att and not pre and not is_refine and (big := BIGGEST_RX.search(last_user)) and "find_bookings" in TOOL_DEFS:
        # «my biggest 5 expenses between … excluding rent»: the single largest payments of the period named, from code
        per_b = periods.resolve(last_user, led.today)
        ex = EXCLUDE_RX.search(last_user)
        nb = int(big.group(1) or big.group(2) or 5) if (big.group(1) or big.group(2) or "").isdigit() else 5
        bargs = {"q": "", "direction": "out", "largest": nb, **({"date_from": per_b[0], "date_to": per_b[1]} if per_b else {}),
                 **({"exclude": ex.group(1).strip(" ?.!,")} if ex else {})}
        pre, followup, pick_item = [("find_bookings", bargs)], True, True
    if not att and not pre and prevs and not is_refine and (changed := param_followup(last_user, prevs[0])):
        # «and if I keep 10k as a buffer?», «and in 12 instalments?», «if Sara pays half?»: the same tool with the changed
        # argument, computed in code (the model never does that arithmetic)
        pre, followup, pick_item = [changed], True, True
    if not att and not pre and prevs and not is_refine and len(last_user.split()) <= 7 and FOLLOW_UP.search(last_user):
        per = periods.resolve(last_user, led.today)
        p0 = prevs[0]
        props = (TOOL_DEFS.get(p0.get("tool"), {}).get("parameters") or {}).get("properties", {})
        if per and "date_from" in props:
            pre, followup = [(p0["tool"], {**(p0.get("args") or {}), "date_from": per[0], "date_to": per[1]})], True
        if p0.get("tool") == "afford_plan" and re.match(r"^\W*(yes|ja|sì|si|oui|ok|okay|gerne|volentieri|volontiers|please|bitte|per favore|s'il vous plaît)\b", last_user, re.I) \
                and "savings_goal_plan" in TOOL_DEFS:
            pa = p0.get("args") or {}
            pre, followup = [("savings_goal_plan", {"target_chf": float(pa.get("amount") or 0), "months": int(pa.get("months") or 12),
                                                    "name": pa.get("what") or "Goal"})], True
        ordm = re.search(r"\b(first|second|third|last|erste\w*|zweite\w*|letzte\w*|prim\w*|second\w*|ultim\w*|premi\w*|derni\w*)\b", last_user, re.I)
        if not followup and ordm and "which" in props:
            w = ordm.group(1).lower()
            which = "first" if w.startswith(("first", "erst", "prim", "premi")) else "second" if w.startswith(("second", "zweit")) else \
                    "third" if w.startswith("third") else "last"
            pre, followup, pick_item = [(p0["tool"], {**(p0.get("args") or {}), "which": which})], True, True
    if not att and not pre and not is_refine and AF.AFFORD_Q.search(last_user) and (cost_ := AF.cost_in(last_user)) \
            and not param_followup(last_user, {"tool": "afford_plan", "args": {}}):
        # «can I afford …» with a cost: one computation in code (balance, bills and usual spending until the salary,
        # own savings above their floors; no child's account, no income that has not arrived), its sentence is the answer
        pre, followup, pick_item = [("afford_plan", {"amount": cost_})], True, True
    if not att and all(t_ == "child_support_status" for t_, _a in pre) and not is_refine and re.search(r"unterhalt|alimente|alimenti|child support|pension alimentaire|mantenimento", last_user, re.I) and re.search(r"\b20\d\d\b", last_user):
        # «did Patrick pay child support every month in 2025?»: the month-by-month table of that year, computed in code
        pre, followup, pick_item = [("child_support_status", {"year": int(re.search(r"\b(20\d\d)\b", last_user).group(1))})], True, True
    if not att and not pre and prevs and prevs[0].get("tool") in ("left_until_next_salary", "afford_plan") and RESERVE_ADD.search(last_user):
        # «and if I add my emergency fund?»: the same forecast with the named own savings on top, computed in code
        pre, followup, pick_item = [("left_until_next_salary", {"include": last_user[:120]})], True, True
    if dplan and not pre and not followup:
        pre, followup = dplan, True
        msgs[0]["content"] += ("\nDo not ask which account or which period: the figures cover all current accounts and cards and the "
                               "period shown in the tool results. Answer directly with the figures.")
    # tools whose arguments (period, which loan) are resolved in code: run even as the only match, so the 8B never
    # asks for a contract number or picks another year
    single_pre = bool(pre) and len(pre) == 1 and pre[0][0] in ("get_loans", "mortgage_payments_period", "taxes_paid", "open_reminders",
                                                                   "mortgage_interest_paid", "left_until_next_salary", "left_before_salary")
    if (len(pre) >= 2 or followup or single_pre) and not att:
        forced = None
        for i, (tname, targs) in enumerate(pre):
            try:
                res, bl = run_tool(led, tname, {**targs, "_question": last_user} if tname == "afford_plan" else targs)
            except Exception:
                res, bl = {"error": "The requested data could not be read."}, []
            for b in bl:
                b["id"] = uuid.uuid4().hex[:10]
            blocks += bl
            made.append((tname, targs, bl))
            if tname != "read_document" and isinstance(verdict := res.get("verdict"), str):
                bank_verdicts.append(verdict)
            if tname != "read_document" and isinstance(res.get("must_mention"), str):
                bank_notes.append(res)
            brief = L.dumps(G.brief_ids(res))
            sources.append(brief)
            cid_ = f"call_pre{i}"
            msgs += [{"role": "assistant", "content": "", "tool_calls": [{"id": cid_, "type": "function", "function": {"name": tname, "arguments": replay_args(tname, json.dumps(targs))}}]},
                     {"role": "tool", "tool_call_id": cid_, "content": brief[:6000]}]
        if len(pre) >= 2:
            msgs[0]["content"] += "\nThe question has several parts: answer EVERY part, each with the exact figures and dates from the tool results."
        else:
            msgs[0]["content"] += "\nAnswer from the tool result above with its exact figures and dates; do not ask for a contract number or account."
    document_result = {}
    d70_state, d70_cut, d70_fallback, d70_timed_out = {}, False, "", False
    doc_reply = ""   # the 70B whole-document answer (assistant/doc70.py), when it succeeded
    if att:
        doc_args = {"doc_id": att[-1], "doc_ids": att, "question": last_user}
        prev_user = next((m.get("content") or "" for m in reversed(history) if m.get("role") == "user"), "")
        document_result, bl = run_tool(led, "read_document", {**doc_args, "context_question": prev_user[:500]} if prev_user else doc_args)
        if "error" in document_result:
            return guardrail_answer(led, cid, conv, scope_reply("document", lang), last_user, t0)
        for b in bl:
            b["id"] = uuid.uuid4().hex[:10]
        blocks += bl
        evidence = analysis.model_evidence(document_result)
        sources.append(evidence)
        # figures written in the customer's own attached documents count as verified on every path (template or ask)
        sources += [d["text"] for a in att if (d := uploads.get(cid, a, exact=True))]
        msgs += [{"role": "assistant", "content": "", "tool_calls": [{"id": "call_doc0", "type": "function", "function": {
                     "name": "read_document", "arguments": replay_args("read_document", L.dumps(doc_args))}}]},
                 {"role": "tool", "tool_call_id": "call_doc0", "content": evidence}]
        if document_result.get("ask"):
            # «ask the document»: answered from the document's passages only; figures written in the customer's own
            # attached documents count as verified for the number guard
            if len(split_questions(last_user)) < 2 and not hinted_tools(last_user, strong_only=True):
                tools = []   # a question only about the document: no banking tool (and no banking verdict) on top
            sources += document_result.get("computed_from_document") or []   # «60 % of CHF 9'055 = CHF 5'433» from code
        if document_result.get("code_answer") and isinstance(document_result.get("verdict"), str):
            # the answer is arithmetic on the document's table rows, computed in code: no document model round
            doc_reply = reply = await enforce_language(document_result["verdict"], lang)
            tools = []
            sources.append(document_result["verdict"])
        elif not document_result.get("owner_check"):
            # the whole document(s) of this conversation, read by Apertus 70B with a calculator; the code checks' verdicts
            # stay (shown first below when the answer drops their key figures)
            ddocs = [d for a in att if (d := uploads.get(cid, a, exact=True))]
            ddocs += [d for r in uploads.list_docs(cid, 20) if r.get("conversation_id") == conv and r["doc_id"] not in att
                      and (d := uploads.get(cid, r["doc_id"], exact=True))]
            d70_state: dict = {}
            d70_cut = True
            try:
                # the 70B gets a time budget; when it is used up, what it understood so far (calculations, draft) goes to the 8B
                d70 = await asyncio.wait_for(doc70.answer(ddocs[:6], last_user, history, led, lang,
                                                          [document_result["verdict"]] if isinstance(document_result.get("verdict"), str) else [],
                                                          state=d70_state),
                                       timeout=min(DOC70_BUDGET_S, max(3.0, TURN_DEADLINE_S - DOC70_RESERVE_S - (time.time() - t0))))
            except asyncio.TimeoutError:
                d70 = None
                print(f"doc70 budget {DOC70_BUDGET_S}s used up: partial notes to the 8B", flush=True)
            if d70:
                d70_cut = False
                doc_reply, reply, tools = d70["reply"], d70["reply"], []
                sources += d70["sources"]   # calculator results of this turn and the banking facts count as verified
            elif (notes := doc70.partial_notes(d70_state)):
                print("doc70 partial notes: " + notes[:900].replace("\n", " | "), flush=True)
                # the notes are English: the language line comes again after them (no translation round, ~2-3 s)
                msgs[0]["content"] += "\n\n" + notes + f"\nAnswer in {LANG_NAME[lang]}."
                sources += [d70_state.get("facts") or "", *d70_state.get("results", [])]
                d70_fallback = next((d_ for d_ in reversed(d70_state.get("drafts") or []) if not leaks.has_working(d_)), "")
    for rnd in range(0 if doc_reply else MAX_ROUNDS):
        try:
            extra = {"tool_choice": {"type": "function", "function": {"name": forced}}} if (forced and rnd == 0) else {}
            extra |= {"tools": tools} if tools else {}
            with stage(f"llm_round_{rnd}"):
                call_ = llm.chat.completions.create(model=PLANNER_FALLBACK_MODEL if replan else LLM_NAME, messages=msgs, temperature=0, max_tokens=700, **extra)
                if d70_cut and d70_fallback:
                    # the 70B document reader already used its budget: the 8B gets the rest of the turn; when it is slow
                    # (gateway spike), the 70B's own clean draft (its arithmetic re-checked in code) is the answer
                    resp = await asyncio.wait_for(call_, timeout=max(2.5, TURN_DEADLINE_S - (time.time() - t0)))
                else:
                    resp = await call_
        except asyncio.TimeoutError:
            print(f"8B after doc70 cut over the turn deadline: the 70B draft is used", flush=True)
            reply, d70_timed_out = d70_fallback, True
            break
        except OpenAIError as exc:
            print(f"LLM error round {rnd}: {type(exc).__name__}: {str(exc)[:900]!r}", flush=True)
            raise HTTPException(502, "The banking assistant model is unavailable.") from exc
        m = resp.choices[0].message
        if not m.tool_calls and rnd == 0 and tools and not made and not document_result.get("ask") \
                and (ASKS_FOR_DATA.search(m.content or "") or (not document_result and not blocks)):
            # the 8B planned no tool for a banking question or asks the customer for data the system has (account names,
            # bookings, rates in the attached offer): one more planning attempt with Apertus 70B and the same tools
            try:
                with stage("plan_fallback_70b"):
                    r70 = await asyncio.wait_for(llm.chat.completions.create(model=PLANNER_FALLBACK_MODEL, messages=[{**msgs[0], "content": msgs[0]["content"] +
                        "\nCall the tools that answer the customer's question from their own data. Never ask the customer for account "
                        "names, IDs, periods, bookings or figures that the tools or the attached document provide."}, *msgs[1:]],
                        temperature=0, max_tokens=700, **extra), timeout=PLAN_FALLBACK_BUDGET_S)
                m70 = r70.choices[0].message
                if m70.tool_calls or ((m70.content or "").strip() and not ASKS_FOR_DATA.search(m70.content or "")):
                    m = m70
            except (OpenAIError, asyncio.TimeoutError) as exc:
                print(f"planner fallback error: {type(exc).__name__}: {str(exc)[:300]!r}", flush=True)
        if not m.tool_calls:
            reply = m.content or ""
            if ASKS_FOR_DATA.search(reply) and (bank_verdicts or document_result):
                reply = ""   # never ask for data the system has: the wording is asked for below from what is known
            if "<|tools_prefix|>" in reply or reply.lstrip().startswith('[{"'):
                reply = ""   # the model wrote a tool call as text: ask for the wording below instead
            break
        msgs.append({"role": "assistant", "content": G.redact(m.content or ""), "tool_calls": [
            {"id": c.id, "type": "function", "function": {"name": c.function.name, "arguments": replay_args(c.function.name, c.function.arguments)}} for c in m.tool_calls]})
        for c in m.tool_calls:
            args = {}
            try:
                args = json.loads(c.function.arguments or "{}")
                if c.function.name not in chosen or not isinstance(args, dict):
                    res, bl = {"error": "This tool is not permitted for the request."}, []
                else:
                    previous = prevs[0] if is_refine and prevs else None
                    args = enforce_refine(c.function.name, args, previous, last_user, cat_hint)
                    if c.function.name == "create_widget":
                        args = prepare_widget_args(args, last_user, led.today, previous)
                    elif not is_refine:
                        args = periods.fill(TOOL_DEFS[c.function.name]["parameters"], args, last_user, led.today)
                        if c.function.name == "afford_plan":   # buffer / instalments only when the customer said them, read in code
                            args = {k: v for k, v in args.items() if k not in ("buffer", "instalments")}
                            if (said_p := param_followup(last_user, {"tool": "afford_plan", "args": {}})):
                                args = {**args, **{k: v for k, v in said_p[1].items() if k in ("buffer", "instalments")}}
                        per = periods.resolve(last_user, led.today) if c.function.name == "monthly_spending_chart" else None
                        if per and per[0][:7] == per[1][:7]:   # «how much did I spend last month»: that one month (not in the schema)
                            args = {**args, "date_from": per[0], "date_to": per[1]}
                        if c.function.name in ("afford_plan", "find_bookings") and not att and args.get("amount") is not None:
                            # an amount the customer never said (and no document) is invented: ask for it instead
                            said = {re.sub(r"[’', ]", "", x) for x in re.findall(r"\d[\d’', ]*(?:\.\d+)?", periods.expand_amounts(" ".join(m.get("content", "") for m in history if m.get("role") == "user")) + " " + last_user)}
                            amt = f"{float(args['amount']):.2f}".rstrip("0").rstrip(".")
                            if not any(x.split(".")[0] == amt.split(".")[0] for x in said):
                                args = {k: v for k, v in args.items() if k != "amount"}
                    if (c.function.name in ("find_bookings", "purchases_at", "search_bookings") and not is_refine and "get_upcoming_payments" in TOOL_DEFS
                            and (args.get("q") or args.get("merchant")) and FUTURE_RX.search(last_user)
                            or (c.function.name in ("find_bookings", "purchases_at") and asked and asked[0] > led.today.isoformat())):
                        # «the KPT premium for January 2027», «my next leasing rate»: scheduled payments, not past bookings
                        args = {"q": args.get("q") or args.get("merchant") or "", **({"date_from": asked[0], "date_to": asked[1]} if asked and asked[0] > led.today.isoformat() else {})}
                        c.function.name = "get_upcoming_payments"
                    res, bl = run_tool(led, c.function.name, {**args, "_question": last_user} if c.function.name == "afford_plan" else args)
                    if c.function.name == "create_widget" and "error" in res and (fb := widget_fallback(led, args, last_user)):
                        # a parameter problem of the widget tool is never shown: the closest valid chart from the data tool
                        (fb_tool, args), (res, bl) = fb[0], fb[1]
                        made.append((fb_tool, args, bl))
                        res = {**res, "_recorded": True}
                    res, bl = compare_run(led, c.function.name, args, res, bl, last_user, is_refine)
            except (ValueError, TypeError, KeyError):
                res, bl = {"error": "The tool could not process those arguments."}, []
            for b in bl:
                b["id"] = uuid.uuid4().hex[:10]
            blocks += bl
            if "error" not in res and not res.pop("_recorded", False):
                made.append((c.function.name, args, bl))
                if c.function.name != "read_document" and isinstance(verdict := res.get("verdict"), str):
                    bank_verdicts.append(verdict)
                if c.function.name != "read_document" and isinstance(res.get("must_mention"), str):
                    bank_notes.append(res)
            brief = analysis.model_evidence(res) if c.function.name == "read_document" else L.dumps(G.brief_ids(res))
            sources.append(brief)
            msgs.append({"role": "tool", "tool_call_id": c.id, "content": brief[:12000]})
    if requested_chart(last_user) == "histogram" and not att and not any(b.get("view") == "histogram" for b in blocks):
        # «a histogram of last month's spending amounts»: individual bookings by CHF range, built in code
        hargs = {"type": "histogram", "title": "Transaction amount histogram", "data_tool": "aggregate_bookings",
                 "data_args": periods.fill(TOOL_DEFS["aggregate_bookings"]["parameters"], {"direction": "debit", "group_by": "none"}, last_user, led.today)}
        try:
            hres, hbl = run_tool(led, "create_widget", hargs)
        except Exception:
            hres, hbl = {"error": "x"}, []
        if hbl:
            for b in hbl:
                b["id"] = uuid.uuid4().hex[:10]
            blocks[:] = [b for b in blocks if b.get("kind") not in ("chart",)] + hbl
            made.append(("create_widget", hargs, hbl))
            sources.append(L.dumps(G.brief_ids(hres)))
            reply = ""   # the wording is written from the histogram below
            msgs.append({"role": "user", "content": "Histogram (transactions per CHF amount range): " + L.dumps(G.brief_ids(hres))[:4000]})
    want_view = requested_view(last_user)
    if want_view and not att and blocks and not any(_view_of(b) == want_view for b in blocks):
        # «… as a bar chart»: any block with amounts is converted in code to the requested view
        for i, (tname, targs, bl) in enumerate(made):
            j = next((k for k, b in enumerate(bl) if block_items(b)), None)
            if j is None:
                continue
            cargs = {"tool": tname, "args": targs, "index": j, "view": want_view, "title": bl[j].get("title")}
            try:
                cres, cbl = run_tool(led, "convert_view", cargs)
            except Exception:
                break
            if cbl:
                cbl[0]["id"] = uuid.uuid4().hex[:10]
                blocks[:] = [cbl[0] if b is bl[j] else b for b in blocks]
                made[i] = ("convert_view", cargs, cbl)
                sources.append(L.dumps(cres))
            break
    reply = no_working(reply)   # «<call>…</call>», «Now I'll provide…», «Result from Step 1»: never shown
    if not reply.strip() and (blocks or document_result) and not d70_timed_out:
        # the model sometimes stops after the tool call: ask once more for the wording, without tools
        try:
            with stage("llm_retry"):
                resp = await llm.chat.completions.create(model=LLM_NAME, messages=msgs + [{"role": "user", "content": "Please answer my question now, briefly, using the tool results above."}],
                                                         temperature=0.2, max_tokens=500)
            reply = resp.choices[0].message.content or ""
        except OpenAIError:
            pass
    if "<|tools_prefix|>" in reply or reply.lstrip().startswith(("[{", "{\"")):
        reply = ""   # a tool call leaked as text even after the retry
    reply = no_working(reply)
    if not reply.strip():
        # last resort: the verdicts the tools computed (exact, already traceable) instead of an empty answer
        vs = []
        for src in sources:
            try:
                v = json.loads(src).get("verdict") if src.lstrip().startswith("{") else None
            except ValueError:
                v = None
            if v and v not in vs:
                vs.append(v)
        reply = " ".join(vs[:3])
        code_text = bool(reply.strip())
    if pick_item:   # «the first one»: answer with the item the tool picked, not a repeat of the previous answer
        for src in sources:
            try:
                v = json.loads(src).get("verdict") if src.lstrip().startswith("{") else None
            except ValueError:
                v = None
            if isinstance(v, str):
                reply = v
                code_text = True
                break
    ran = [(str(a.get("date_from")), str(a.get("date_to"))) for (_n, a, _b) in made
           if isinstance(a, dict) and a.get("date_from") and a.get("date_to")]
    ran += [(str(a["compare_from"]), str(a["compare_to"])) for (_n, a, _b) in made if isinstance(a, dict) and a.get("compare_from") and a.get("compare_to")]
    if (cmp_p := periods.compare(last_user, led.today)):
        ran += [cmp_p[1]] if ran else []
    if not code_text and ran and (off := periods.period_mismatch(reply, ran, " ".join(x for x in sources if isinstance(x, str)) + f" {led.today.isoformat()} {led.today:%d.%m.%Y} " + last_user)):
        # the answer names a period («1 January to 27.11.2026», «October 2025») the tools did not compute: the tool's own verdict instead
        vs = [json.loads(x).get("verdict") for x in sources if isinstance(x, str) and x.lstrip().startswith("{") and '"verdict"' in x]
        v = next((v for v in vs if isinstance(v, str)), "")
        if v:
            print(f"period post-check: answer named {off!r} outside {ran}", flush=True)
            reply, code_text = v, True
    if SAVE_CLAIM.search(reply):
        # nothing is ever saved from the chat (only the Save button does it): a sentence claiming a save is dropped
        reply = " ".join(x for x in re.split(r"(?<=[.!?])\s+", reply) if not SAVE_CLAIM.search(x)).strip() or SAVE_HINT.get(lang, SAVE_HINT["en"])
    if DONE_CLAIM.search(reply):
        # the assistant never executes anything: a sentence claiming it did is replaced by the tool's own wording
        vs = [json.loads(x).get("verdict") for x in sources if isinstance(x, str) and x.lstrip().startswith("{") and '"verdict"' in x]
        reply = next((v for v in vs if isinstance(v, str)), "") or " ".join(
            x for x in re.split(r"(?<=[.!?])\s+", reply) if not DONE_CLAIM.search(x))
    if reply.strip() and not re.search(r"\b(loan|credit|kredit|leasing|lease|mortgage|hypothek|prestito|credito|ipoteca|prêt|crédit|hypoth)", last_user, re.I):
        # never promote credit: drop sentences suggesting borrowing or «alternative funding»
        sents = re.split(r"(?<=[.!?])\s+", reply)
        keep = [x for x in sents if not NO_CREDIT.search(x) or EXISTING_CREDIT.search(x)]
        if keep and len(keep) < len(sents):
            reply = " ".join(keep)
    seen, uniq = set(), []
    for b in blocks:   # the same table twice (tool called again by the model) is shown once
        key = (b.get("kind"), b.get("title"))
        if key in seen and b.get("kind") in ("table", "proposal", "chart", "kpi"):
            continue
        seen.add(key)
        uniq.append(b)
    blocks[:] = uniq
    if reply.strip() and not att and UPLOAD_REF.search(last_user):
        # «what does the reminder I uploaded say?» with nothing attached: never pretend to read a document; say so first,
        # then what the e-banking itself shows (e.g. a reminder scheduled as a QR bill)
        reply = re.sub(r"\b(the|this) (\w+ )?(you|I) uploaded\b", r"the \2in your e-banking", reply, flags=re.I)
        reply = re.sub(r"\byou uploaded\b", "in your e-banking", reply, flags=re.I)
        lead = {"en": "No document is attached in this chat, so I can't read it: please attach it with the paperclip.",
                "de": "In diesem Chat ist kein Dokument angehängt, ich kann es also nicht lesen: bitte mit der Büroklammer anhängen.",
                "it": "In questa chat non è allegato nessun documento, quindi non posso leggerlo: lo alleghi con la graffetta.",
                "fr": "Aucun document n'est joint à ce chat, je ne peux donc pas le lire : joignez-le avec le trombone."}
        body_ = reply.strip()
        reply = lead.get(lang, lead["en"]) + "\n\n" + (body_[:1].upper() + body_[1:])
    if reply.strip() and att and LOAN_ASK.search(last_user) and "Budgetberatung" not in reply:
        # «should I take a (quick) loan to pay this?» with a bill attached: the document answer stays (e.g. free instalments),
        # plus the fixed no-new-credit sentence and the free budget and debt counselling, as for every credit question
        reply = G.T["credit"][lang].split(". ")[0].rstrip(".") + ". " + reply.strip() + "\n\n" + G.T["credit_hardship"][lang].strip()
    if reply.strip() and document_result.get("must_mention") and document_result.get("must_mention_key", "") not in reply:
        reply = reply.rstrip() + "\n\n" + document_result["must_mention"]
    if (cds := d70_state.get("code_dates")) and reply.strip():
        # a date computed in code (earliest notice date) is never replaced by a model's own (often already past) date:
        # the code sentence goes first, notice sentences with a past date are dropped (70B or the 8B after a cut)
        key = next((k for v in cds for k in re.findall(r"\d\d\.\d\d\.\d{4}", v)[:1]), None)
        today_ = led.today

        def _past_notice(sent):   # «Sie können frühestens per 31.10.2026 kündigen» with today 27.11.2026
            if not doc70.NOTICE_Q.search(sent):
                return False
            for d_, m_, y_ in re.findall(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b", sent):
                try:
                    if dt_date(int(y_), int(m_), int(d_)) < today_:
                        return True
                except ValueError:
                    pass
            return False
        sents_ = re.split(r"(?<=[.!?])\s+", reply.strip())
        if key and (key not in reply or any(_past_notice(x) for x in sents_)):
            kept_ = [x for x in sents_ if not _past_notice(x) and key not in x]
            reply = " ".join(cds[:1]) + ("\n\n" + " ".join(kept_) if kept_ else "")
    for key, note in document_result.get("must_mention_more", []):
        if reply.strip() and not analysis.mentions(reply, key) and not analysis.mentions(reply, note):
            reply = reply.rstrip() + "\n\n" + note
    verdict = document_result.get("verdict")
    if isinstance(verdict, str) and (not doc_reply or document_result.get("owner_check")) \
            and any(not analysis.mentions(reply, k) for k in document_result.get("verdict_keys", [])):
        # the model's wording dropped a key figure or the yes/no of the check computed in code: put the check's own sentence first
        reply = verdict + ("\n\n" + reply.strip() if reply.strip() else "")
    if bank_verdicts and not isinstance(verdict, str):
        # a banking tool computed the answer in code: if the model's wording lost most of its figures/dates/names,
        # its own sentence goes first (code text, every figure traced)
        def _keys(t):
            nums = {re.sub(r"[’', ]", "", x) for x in re.findall(r"\d[\d’', ]*\.\d{2}|\d{2}\.\d{2}\.\d{4}|\d{4}-\d{2}-\d{2}", t)}
            return {n for n in nums if n}
        want = set().union(*(_keys(v) for v in bank_verdicts[:2]))
        have = _keys(swiss_thousands(reply))   # «1.269,60» / «1 269,60» in a de/it/fr answer is the same figure
        if want and len(want & have) < max(1, len(want) // 2):
            # the verdict in the customer's language, so the answer is never half English, half German
            vtxt = G.redact(await enforce_language(" ".join(customer_verdict(x) for x in list(dict.fromkeys(bank_verdicts))[:2]), lang))
            reply = vtxt + ("\n\n" + reply.strip() if reply.strip() else "")
    if reply.strip() and document_result.get("ask") and document_result.get("source_section") and not document_result.get("owner_check") and not doc_reply \
            and document_result["source_section"].lower() not in reply.lower():
        reply = reply.rstrip() + f"\n\nSource: «{document_result['document']}», section «{document_result['source_section']}»."
    asks = [json.loads(x).get("verdict") for x in sources if isinstance(x, str) and x.lstrip().startswith("{") and '"needs":"amount"' in x]
    if asks and isinstance(asks[0], str) and not document_result and set(bank_verdicts) <= set(asks):
        # «do I have enough money to go to Japan?» without a cost: the tool's own question for the amount, never a
        # model sentence about «CHF 0.00 additional»
        reply = asks[0]
        code_text = True
    notes_added = []
    for r_ in bank_notes:
        note = r_["must_mention"]
        if reply.strip() and note not in notes_added and re.search(r_.get("must_mention_when") or ".", last_user, re.I) \
                and not analysis.mentions(reply, r_.get("must_mention_key") or note):
            reply = reply.rstrip() + "\n\n" + note
            notes_added.append(note)
    for acc in led.accounts:   # internal account IDs (ACC-SAV …) are shown to the customer as account names
        if acc.get("account_id") and acc.get("name"):
            reply = re.sub(r"\b" + re.escape(acc["account_id"]) + r"\b", acc["name"], reply)
    reply = apply_answer_conventions(reply, last_user, lang, sources)
    reply = G.redact(reply.replace("\u202f", " ").replace("\u00a0", " "))
    before_lang = reply
    reply = G.redact(await enforce_language(reply, lang))
    if reply != G.redact(before_lang):
        code_text = False   # translated by the 8B: model wording now, reviewed like any model answer
    if not reply.strip():
        reply = "Here is what I found in your transactions:" if blocks else "Sorry, I could not answer that. Could you rephrase it?"
        code_text = True
    if dplan and blocks and reply.strip() and not reply.rstrip().endswith("?"):
        reply = reply.rstrip() + "\n\n" + REFINE_OFFER.get(lang, REFINE_OFFER["en"])
    elif dplan and blocks and reply.rstrip().endswith("?"):
        # the model asked back (which account / which period?) although the figures are there: drop the question
        body_ = re.sub(r"[^.!?\n]*\?\s*$", "", reply.rstrip()).strip()
        reply = (body_ or "") + ("\n\n" if body_ else "") + REFINE_OFFER.get(lang, REFINE_OFFER["en"])
    # internal instructions (tool notes, system prompt rules) never reach the customer, whatever the model copied
    reply = strip_instruction_leaks(reply, instruction_texts(sources, msgs[0]["content"] if msgs else ""),
                                    keep=bank_verdicts + [r_.get("must_mention") or "" for r_ in bank_notes]
                                    + [str(document_result.get(k) or "") for k in ("verdict", "must_mention")]) \
        or " ".join(customer_verdict(x) for x in list(dict.fromkeys(bank_verdicts))[:2]) or reply
    if not att and TAX_RETURN_RX.search(last_user) and (tax_brief := next((r_ for n_, r_ in (trace.TURN.get() or []) if n_ == "tax_dossier" and isinstance(r_, dict) and "error" not in r_), None)):
        # a tax dossier is worded in code from the same computed dossier as the table (items, form references, CHF
        # with two decimals); the 8B never words its figures
        from ..tax import answer as tax_answer
        reply, code_text = tax_answer.answer_text(tax_brief, lang), True
    if not att and (etax_ := next((r_.get("etax_statement") for n_, r_ in (trace.TURN.get() or [])
                                   if n_ == "tax_dossier" and isinstance(r_, dict) and r_.get("etax_statement")), None)):
        # the E-Steuerauszug also lists debts and debt interest: one sentence in code, figures from the same computation
        from ..tax import holdings as tax_holdings
        if (s_ := tax_holdings.etax_sentence(etax_, lang)) and s_ not in reply:
            reply = reply.rstrip() + "\n\n" + s_
    text, bad = guard(reply, sources)
    draft_removed: list = []
    if bad and bank_verdicts and not att:   # a document answer keeps its own figures (the document check runs separately)
        # the model added a figure that is in no tool result: show the sentence computed in code instead of a text
        # with a hole in it (the verdict is exact and traced; the model's extra wording is dropped)
        v_text, v_bad = guard(apply_answer_conventions(G.redact(await enforce_language(" ".join(customer_verdict(x) for x in list(dict.fromkeys(bank_verdicts))[:2]), lang)),
                                                       last_user, lang, sources), sources)
        from ..banking.core import numbers as _nums
        kept = set(round(x, 2) for x in _nums(text))
        if not v_bad and kept <= set(round(x, 2) for x in _nums(v_text)):   # the verdict says at least what survived
            draft_removed, bad = list(bad), []   # the text shown has no unsupported figure; the draft's stays reported
            text, code_text = v_text, True
    if third_party_owner(text, led):
        # «Sara Keller has a total of CHF 187'112.29»: the customer's own figures attributed to another person
        G.log({"action": "refuse", "rule": "third-party-owner", "lang": lang}, layer="output")
        text, code_text, bad, blocks = G.T["other_customer"][lang], True, [], []
    review = "model" if review_needed(text, led, code_text=code_text, blocked_numbers=bad, from_document=bool(att)) else "skipped"
    if review == "model":
        with stage("reviewer"):
            reviewed = await output_allowed(last_user, text, lang)
        if not reviewed and doc_reply and not bad:
            # a whole-document answer the 8B reviewer rejected: a second review by the document model (same policy)
            with stage("reviewer_doc70"):
                reviewed = await output_allowed(last_user, text, lang, model=doc70.DOC_MODEL)
    else:
        reviewed = True
    if not reviewed:
        # Use verdicts recorded at tool execution. Drafts, conversation text and raw OCR never supply fallback wording.
        fallback = " ".join(customer_verdict(x) for x in list(dict.fromkeys(bank_verdicts))[:2])
        dv = document_result.get("verdict") if isinstance(document_result, dict) else None
        if not fallback and isinstance(dv, str) and dv.strip():
            # a document check's sentence is computed in code from the parsed figures (fixed wording, no OCR text);
            # it is shown only if every figure is traced and it makes no action claim, credit or advice
            fallback = dv
        if not fallback and isinstance(document_result, dict) and document_result.get("ask") and document_result.get("best_passage"):
            # «ask the document» without a code verdict: quote the best passage of the customer's own document verbatim
            # (redacted, and only if it carries no instruction-like text), with file and section, instead of no answer
            top = str(document_result["best_passage"]).strip()
            sec = re.match(r"\[section «([^»]*)»\]\s*(?:table row:\s*)?", top)
            quote_ = top[sec.end():] if sec else top
            inj = str(G.check(quote_, identity, semantic_scope=False).get("rule", "")).startswith("injection")
            figs = list(dict.fromkeys(re.findall(r"(?:CHF\s*)?-?\d[\d']*(?:\.\d+)?\s*%|CHF\s*-?\d[\d']*(?:\.\d+)?|\b\d\d\.\d\d\.\d{4}\b|-?\d{1,3}(?:'\d{3})+(?:\.\d+)?", quote_)))[:8]
            if quote_.strip() and not inj and figs:
                # never the raw passage as the answer: what the document holds there and its figures, briefly
                fallback = (f"I could not work out a reliable answer to this exact question. The relevant part of your document "
                            f"«{document_result.get('document', 'document')}»" + (f" is the section «{sec.group(1)}»" if sec and sec.group(1) else "")
                            + "; its figures: " + ", ".join(x.strip() for x in figs) + ".")
        if fallback and NO_CREDIT.search(fallback):
            # a code verdict names a payee such as «Interdiscount Finanzierung»: drop that sentence, keep the computed answer
            fallback = " ".join(x for x in re.split(r"(?<=[.!?])\s+", fallback) if not NO_CREDIT.search(x))
        if fallback:
            fb_text, fb_bad = guard(apply_answer_conventions(G.redact(await enforce_language(fallback, lang)), last_user, lang, sources), sources)
            if fb_bad:   # the translation lost a figure: the code sentence itself (every figure traced) beats no answer
                fb2, fb2_bad = guard(apply_answer_conventions(G.redact(fallback), last_user, lang, sources), sources)
                if not fb2_bad:
                    fb_text, fb_bad = fb2, []
            if not fb_bad and not DONE_CLAIM.search(fb_text) and not NO_CREDIT.search(fb_text):
                notes = ([document_result.get("must_mention")] if isinstance(document_result, dict) and document_result.get("must_mention") else []) + notes_added
                text = "\n\n".join([fb_text] + [G.redact(n) for n in notes if isinstance(n, str) and n not in fb_text])
                bad = []   # what is shown is code text that passed the number guard (still marked as not reviewed)
            else:
                text = G.T["review_failed"][lang]
        else:
            text = G.T["review_failed"][lang]
        if text == G.T["review_failed"][lang]:
            # never an empty answer when a computed result exists: the figures of the tool results, in fixed wording
            tpl = computed_template([x for x in sources if isinstance(x, str) and x.lstrip().startswith("{")], lang)
            tpl_text, tpl_bad = guard(tpl, sources) if tpl else ("", [1])
            if tpl and not tpl_bad and not NO_CREDIT.search(tpl) and not third_party_owner(tpl_text, led):
                text, bad = tpl_text, []
    for tool_name, args, bl in made:   # remember which tool call produced which block (refine + live widgets)
        if bl:
            for i, b in enumerate(bl):
                calls.record(cid, conv, tool_name, args, led.today.isoformat(), b, i)
        else:
            calls.record(cid, conv, tool_name, args, led.today.isoformat())
    for b in blocks:
        if not b.get("pinnable"):
            continue
        b["dashboard_id"] = req.context.get("dashboard_id")
        b["live_suggested"] = live_wanted
        if target_widget:
            b["update_from"] = target_widget["block_id"]
            target_widget = None
    if advice_part:   # the investment part of a mixed question: declined, with the advisor contact
        text = text.rstrip() + "\n\n" + advice_part["reply_text"]
        blocks.append({**advisor_block(led, lang, raw), "id": uuid.uuid4().hex[:10]})
    blocks = checked_blocks(blocks)
    store.add_message(conv, "assistant", text, blocks=blocks, guard={"ok": not bad and reviewed, "blocked_numbers": bad, "removed_from_draft": draft_removed}, model=LLM_NAME, cid=cid)
    for b in blocks:
        if b["kind"] in ("chart", "forecast", "table", "kpi"):
            store.add_artifact(cid, "chart", b.get("title"), b.get("id"), conversation_id=conv)
    return {"reply": text, "conversation_id": conv, "blocks": blocks, "guard": {"ok": not bad and reviewed, "blocked_numbers": bad, "removed_from_draft": draft_removed},
            "guardrail": {k: decision[k] for k in ("action", "rule", "reason", "lang")}, "refine": is_refine,
            "model": LLM_NAME, "seconds": round(time.time() - t0, 1), "review": review}

# ------------------------------------------------------------------------------------------- question → QuerySpec → code
async def query_answer(req, token, cid: str, conv: int, question: str, lang: str, decision: dict, prevs: list[dict], t0: float, led=None,
                       early: bool = False) -> dict | None:
    """Spending / income / count / list questions with a merchant, category, counterparty or period filter, and the
    follow-ups of such an answer: the spec is extracted (code + one 8B call, code wins), executed in code, and the answer
    names the filters and the period applied. None when the question is not one of these (the general path answers)."""
    led = led or await authorized_ledger(token, req.context)
    voc = Q.vocabulary(led)
    code = await Q.resolve_extract(question, led, voc)   # extract() + the 70B payee resolver when no payee was found
    base = next((b for b in (Q.spec_from_tool(p) for p in prevs[:1]) if b), None)
    if base is not None and prevs and prevs[0].get("tool") == "query":
        # the newest query of the conversation, also when it found nothing and left no block («und 2026 bis jetzt?» → 0)
        newest = max((r for r in calls.last_calls(cid, conv, 8)), key=lambda r: r.get("id") or 0, default=None)
        if newest and newest.get("tool") == "query" and newest.get("args"):
            base = newest["args"]
    spec = None
    if early and not (base or code["merchants"]):
        return None
    if base and code["merchants"] and base.get("merchants") and Q.WHICH_MORE.search(Q.norm(question)) \
            and (spec := Q.followup(question, base, led, voc)):
        # «e da Interdiscount? dove ho speso di più?»: the payee asked before plus the new one, compared
        lang = Q.message_lang(question) or lang
    elif Q.is_query_question(question, code) and not (early and not code["merchants"] and base and Q.followup(question, base, led, voc)):
        model = await Q.model_spec(question, led.today)
        spec = Q.merge(code, model, question, voc)
        if base and "period" not in code["detected"] and base.get("period") and Q.FOLLOW_MARK.search(Q.norm(question)):
            spec["period"] = base["period"]   # «and how much of that went to rent?»: the period of the previous answer
        # slot check (hard): every merchant / category / counterparty / period the question named is in the executed spec
        if Q.slot_check(spec, Q.named_slots(code)):
            spec = {**spec, **{k: code[k] for k in ("merchants", "slots", "categories", "counterparty_text", "types", "unknown", "period")}}
    elif base:
        older = [p.get("args") or {} for p in calls.last_calls(cid, conv, 8) if p.get("tool") == "query"]
        spec = Q.followup(question, base, led, voc, older=older)
        if spec:   # the reply is in the language of this message; too short to tell: the conversation's language stays
            lang = Q.message_lang(question) or (base.get("lang") if len(question.split()) <= 4 and base.get("lang") else lang)
    elif early:
        return None
    if not spec:
        return None
    if not spec.get("period") and (vague := periods.unresolved_period(question, led.today)):
        # a named period the code cannot read («sit Augstä»): ask for it, never answer for all time instead
        d0 = {"action": "clarify", "rule": "period:unresolved", "reason": f"period word not understood: {vague}", "lang": lang,
              "reply_text": {"de": f"Ab wann genau meinen Sie («{vague}»)? Nennen Sie bitte den Monat oder ein Datum, z. B. «seit 1. August».",
                             "it": f"Da quando esattamente («{vague}»)? Mi indichi il mese o una data, ad es. «dal 1° agosto».",
                             "fr": f"Depuis quand exactement («{vague}») ? Indiquez le mois ou une date, p. ex. «depuis le 1er août».",
                             }.get(lang, f"From when exactly («{vague}»)? Please name the month or a date, e.g. «since 1 August»."),
              "blocks": [askform.period_form(lang, question, vague)]}
        G.log(d0)
        return guardrail_answer(led, cid, conv, d0, question, t0)
    if Q.BIGGEST_RX.search(Q.norm(question)) and not spec.get("top_n"):
        spec = {**spec, "biggest": True}
    if Q.REMAINING_RX.search(Q.norm(question)):
        spec = {**spec, "remaining": True}
    res, bl = Q.execute(led, spec, lang)
    trace.record("query", res, led)
    for b in bl:
        b["id"] = uuid.uuid4().hex[:10]
    stored = {**Q.storable(spec), "lang": lang}
    if bl:
        for i, b in enumerate(bl):
            calls.record(cid, conv, "query", stored, led.today.isoformat(), b, i)
    else:
        calls.record(cid, conv, "query", stored, led.today.isoformat())
    text = G.redact(res["verdict"])
    blocks = checked_blocks(bl)
    print("query spec " + json.dumps({k: stored[k] for k in ("measure", "merchants", "slots", "period", "compare_period", "group_by", "chart")},
                                     ensure_ascii=False), flush=True)
    store.add_message(conv, "assistant", text, blocks=blocks, guard={"ok": True, "blocked_numbers": []}, model="query", cid=cid)
    for b in blocks:
        if b["kind"] in ("chart", "table", "kpi"):
            store.add_artifact(cid, "chart", b.get("title"), b.get("id"), conversation_id=conv)
    return {"reply": text, "conversation_id": conv, "blocks": blocks, "guard": {"ok": True, "blocked_numbers": []},
            "guardrail": {k: decision[k] for k in ("action", "rule", "reason", "lang")}, "refine": False,
            "model": "query", "seconds": round(time.time() - t0, 1), "review": "skipped", "query": stored}


# ------------------------------------------------------------------------------------------- default assumptions
# Spending / overview questions are never answered with a question back («which account?»): all current accounts and
# cards, the last full month by default (summer = June–August), then the customer can refine.
THRIFTY = re.compile(r"\b(sparsam\w*|thrifty|frugal|économe|econome|parsimonios\w*|am i (saving|careful)|do i save( enough)?|spare ich|"
                     r"risparmio abbastanza|bin ich .{0,20}spar\w*|est-ce que j'économise)\b", re.I)
SPEND_INTENT = re.compile(r"\b(g[äa]ld|geld|money|soldi|argent)\b.{0,40}\b(anegange|aneggange|hingegangen|hin|go|gone|went|spent|finit\w*|andat\w*|pass[ée]\w*|parti)\b|"
                          r"\b(usg[äa]\w*|usgeh\w*|ausgegeben|ausgaben|spend\w*|spent|spese|speso|spendo|dépens\w*|depens\w*)\b", re.I)
DIALECT_LAST_MONTH = re.compile(r"\b(letscht\w*|letzt\w*|last|scors\w*|dernier|passé)\s+(monet|monat|month|mese|mois)\b|\bmese scorso\b|\bmois dernier\b", re.I)
SUMMER = re.compile(r"\b(summer|sommer|estate|été|ete)\b", re.I)
HOLIDAY = re.compile(r"\b(ferie|ferien|holidays?|vacation|urlaub|vacanz\w*|vacances)\b", re.I)
PREV_MONTH_CMP = re.compile(r"\b(vergl\w*|vergliich\w*|compar\w*|confront\w*|vs\.?)\b.{0,30}\b(vormon\w*|previous month|month before|last month|mese (precedente|prima)|mois (précédent|d'avant))\b", re.I)
REFINE_OFFER = {"en": "Shall I break it down by account, show another period or turn it into a chart?",
                "de": "Soll ich es nach Konto aufteilen, einen anderen Zeitraum zeigen oder ein Diagramm daraus machen?",
                "it": "Vuole la suddivisione per conto, un altro periodo o un grafico?",
                "fr": "Souhaitez-vous le détail par compte, une autre période ou un graphique ?"}


WIDGET_WORD = re.compile(r"\b(widget|chart|graph|grafik|diagramm\w*|grafico|graphique|dashboard|histogram\w*)\b", re.I)


async def _ctx_today(context: dict):
    import datetime as _dt
    try:
        return _dt.date.fromisoformat(str(context.get("today"))[:10])
    except (TypeError, ValueError):
        return _dt.date.fromisoformat(await bank_today())   # GET /system/info, never the computer's clock


def _month_before(d_from: str) -> tuple[str, str]:
    import datetime as _dt
    f = _dt.date.fromisoformat(d_from[:10])
    end = f.replace(day=1) - _dt.timedelta(days=1)
    return end.replace(day=1).isoformat(), end.isoformat()


def default_plan(text: str, prevs: list[dict], today) -> list[tuple[str, dict]] | None:
    """Tool calls that answer a vague spending / overview question with default assumptions, or None."""
    import datetime as _dt
    if PREV_MONTH_CMP.search(text) and prevs:
        p0 = prevs[0]
        a0 = dict(p0.get("args") or {})
        if p0.get("tool") in TOOL_DEFS and a0.get("date_from") and a0.get("date_to"):
            f, t = _month_before(a0["date_from"])
            return [(p0["tool"], a0), (p0["tool"], {**a0, "date_from": f, "date_to": t})]
    if THRIFTY.search(text):
        return [("cashflow_overview", {"months": 6})]
    if not SPEND_INTENT.search(text):
        return None
    per = periods.resolve(text, today)
    if not per and SUMMER.search(text):
        y = today.year if today >= _dt.date(today.year, 9, 1) else today.year - 1
        per = (f"{y}-06-01", f"{y}-08-31")
    if not per:   # «im letschte monet», or no period at all: the last full month
        last = today.replace(day=1) - _dt.timedelta(days=1)
        per = (last.replace(day=1).isoformat(), last.isoformat())
    if HOLIDAY.search(text):
        return [("widget_builder", {"measure": "spending", "category": "Freizeit & Ferien", "date_from": per[0], "date_to": per[1],
                                    "group_by": "merchant", "chart": "bar"})]
    return [("spending_by_category", {"date_from": per[0], "date_to": per[1]})]


def _view_of(b: dict) -> str | None:
    t = (b.get("spec") or {}).get("type")
    return t if b.get("kind") in ("chart", "table") and t in ("bar", "line", "donut", "table") else None


def widget_fallback(led, args: dict, question: str):
    """create_widget failed on its parameters: run the data tool it named (or the tools the question hints at) and
    show its result, converted to the requested view when one was asked for. ((tool, args), (result, blocks)) or None."""
    view = requested_view(question)
    cands = []
    if isinstance(args, dict) and isinstance(args.get("data_tool"), str) and args["data_tool"] in TOOL_DEFS:
        cands.append((args["data_tool"], args.get("data_args") if isinstance(args.get("data_args"), dict) else {}))
    cands += [(t, {}) for t in hinted_tools(question) if t in TOOL_DEFS and t not in ("create_widget", "widget_builder") and t not in [c[0] for c in cands]]
    for tool, targs in cands[:4]:
        try:
            targs = periods.fill(TOOL_DEFS[tool]["parameters"], dict(targs), question, led.today)
            if tool_error(led, tool, targs):
                targs = periods.fill(TOOL_DEFS[tool]["parameters"], {}, question, led.today)
            res, bl = run_tool(led, tool, targs)
        except Exception:
            continue
        j = next((k for k, b in enumerate(bl) if block_items(b)), None)
        if "error" in res or j is None:
            continue
        if True:   # also without a requested view: a table of the data tool, so the preview is always pinnable
            cargs = {"tool": tool, "args": targs, "index": j, "view": view or _view_of(bl[j]) or "table", "title": bl[j].get("title")}
            cres, cbl = run_tool(led, "convert_view", cargs)
            if cbl:
                for b in cbl:
                    b["id"] = uuid.uuid4().hex[:10]
                return ("convert_view", cargs), (res, cbl)
    return None


async def refine_in_code(req, token, cid: str, conv: int, prev: dict, question: str, lang: str, decision: dict,
                         live_wanted: bool, target_widget: dict | None, t0: float, led=None) -> dict | None:
    block = store.result_block(cid, prev["block_id"]) if prev.get("block_id") else None
    plan = code_refine_call(prev, block, question, await _ctx_today(req.context))
    if not plan:
        return None
    led = led or await authorized_ledger(token, req.context)
    tool, args = plan
    try:
        res, bl = run_tool(led, tool, args)
    except Exception:
        return None
    if "error" in res or not bl:
        return None
    b = bl[0]
    b["id"] = uuid.uuid4().hex[:10]
    b["dashboard_id"] = req.context.get("dashboard_id")
    b["live_suggested"] = live_wanted
    if target_widget:
        b["update_from"] = target_widget["block_id"]
    text = G.redact(await enforce_language(res["verdict"], lang)) if tool == "compare_periods" and res.get("verdict") else refined_text(b, lang)
    blocks = checked_blocks([b])
    calls.record(cid, conv, tool, args, led.today.isoformat(), b, 0)
    guard_ = {"ok": True, "blocked_numbers": []}
    store.add_message(conv, "assistant", text, blocks=blocks, guard=guard_, model="refine (code)", cid=cid)
    store.add_artifact(cid, "chart", b.get("title"), b.get("id"), conversation_id=conv)
    return {"reply": text, "conversation_id": conv, "blocks": blocks, "guard": guard_,
            "guardrail": {k: decision[k] for k in ("action", "rule", "reason", "lang")}, "refine": True,
            "model": "refine in code (no LLM)", "seconds": round(time.time() - t0, 1), "review": "skipped"}


def advisor_block(led: Ledger, lang: str, question: str) -> dict:
    """«Bring in an advisor»: the customer's personal contact from GET /customer (advisor). The e-banking has no
    messages route (panel-context §5), so the button reveals phone and e-mail; the customer decides to call or write."""
    adv = (led.customer or {}).get("advisor") or {}
    personal = bool(adv.get("name")) and "kein persönlicher" not in adv.get("name", "").lower()
    txt = {"en": "Your advisor can look at this with you. Nothing is shared until you get in touch yourself.",
           "de": "Ihre Beraterin oder Ihr Berater schaut das gerne mit Ihnen an. Es wird nichts weitergegeben, bis Sie sich selbst melden.",
           "it": "Il suo consulente può esaminarlo con lei. Nulla viene condiviso finché non è lei a contattarlo.",
           "fr": "Votre conseiller peut examiner cela avec vous. Rien n'est transmis tant que vous ne le contactez pas vous-même."}[lang]
    return {"kind": "advisor", "title": "Your personal contact" if personal else "Advice", "pinnable": False, "booking_ids": [],
            "spec": {"name": adv.get("name") or "Customer service", "phone": adv.get("phone"), "email": adv.get("email"), "personal": personal,
                     "text": txt, "subject": "Question from my TrustRoom", "question": (question or "")[:300], "deep_link": None}}


def advice_facts(led: Ledger, rule: str) -> list[dict]:
    """Neutral facts shown with a declined advice question: the mortgage tranches (rate forecast / SARON or fixed)
    or the account balances (investment / which product). Straight from the banking API, nothing ranked."""
    try:
        mort = [x for x in (led.loans or []) if x.get("loan_type") == "mortgage"]
        if re.search(r"mortgage|rate", rule) and mort:
            rows_ = [{"tranche": f"{x.get('product')} {x.get('number')}", "balance": x.get("balance"),
                      "rate": (f"{x['interest_rate']:.2f} %" if x.get("rate_type") == "fixed" and x.get("interest_rate") is not None
                               else f"SARON + {x.get('margin')} %" if x.get("margin") is not None else str(x.get("interest_rate") or "")),
                      "maturity": x.get("maturity_date"), "interest_per_year": x.get("annual_interest_chf")} for x in mort]
            return [{"kind": "table", "title": "Your mortgage today", "pinnable": False, "booking_ids": [],
                     "spec": {"type": "table", "title": "Your mortgage today", "currency": "CHF",
                              "footnote": "Facts from your e-banking. No recommendation and no interest-rate forecast.",
                              "columns": [{"key": "tranche", "label": "Tranche"}, {"key": "balance", "label": "Amount", "format": "currency"},
                                          {"key": "rate", "label": "Rate"}, {"key": "maturity", "label": "Matures", "format": "date"},
                                          {"key": "interest_per_year", "label": "Interest / year", "format": "currency"}], "rows": rows_}}]
        _, bl = run_tool(led, "get_accounts", {})
        for b in bl:
            b["spec"] = {**b["spec"], "footnote": (b["spec"].get("footnote") or "") + " No product recommendation."}
        return bl
    except Exception:
        return []


def guardrail_answer(led: Ledger, cid: str, conv: int, d: dict, question: str, t0: float) -> dict:
    """Fixed answer for refuse / redirect / advisor: the LLM is not called."""
    blocks = [dict(b) for b in d.get("blocks", [])]
    if d["action"] == "advisor" and str(d.get("rule", "")).startswith("advice:"):
        blocks += advice_facts(led, d["rule"])   # neutral facts from the customer's own data, no recommendation
    if d["action"] == "advisor":
        adv_b = advisor_block(led, d["lang"], question)
        blocks.append(adv_b)
        sp = adv_b["spec"]
        if str(d.get("rule", "")).startswith("human-request") and sp.get("personal") and sp.get("name"):
            # «how can I reach my advisor?»: the contact is said in the text too, not only on the card
            how = ", ".join(x for x in (f"{ {'de': 'Tel.', 'it': 'tel.', 'fr': 'tél.'}.get(d['lang'], 'phone')} {sp['phone']}" if sp.get("phone") else "",
                                         sp.get("email") or "") if x)
            lead = {"en": "Your personal contact", "de": "Ihre persönliche Ansprechperson", "it": "Il suo contatto personale",
                    "fr": "Votre contact personnel"}.get(d["lang"], "Your personal contact")
            d = {**d, "reply_text": f"{d['reply_text']} {lead}: {sp['name']}" + (f" ({how})" if how else "") + "."}
    for b in blocks:
        b["id"] = uuid.uuid4().hex[:10]
    blocks = checked_blocks(blocks)
    g = {"ok": True, "blocked_numbers": [], "input_guardrail": {k: d[k] for k in ("action", "rule", "reason")}}
    store.add_message(conv, "assistant", d["reply_text"], blocks=blocks, guard=g, model="guardrail", cid=cid)
    return {"reply": d["reply_text"], "conversation_id": conv, "blocks": blocks, "guard": {"ok": True, "blocked_numbers": []},
            "guardrail": {k: d[k] for k in ("action", "rule", "reason", "lang")}, "model": "guardrail (no LLM)",
            "seconds": round(time.time() - t0, 2)}
