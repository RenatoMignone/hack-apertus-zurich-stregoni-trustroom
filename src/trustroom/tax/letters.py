"""Word (.docx) letter drafts: rental termination, request for instalments, dispute of a booking.

Every figure, date and address in a letter comes from code: the earliest termination date from the uploaded rental
contract (documents/analysis.rental), the landlord's address from the contract text, the amount / invoice number /
creditor address from the uploaded bill or reminder (its Swiss QR code first, then the printed text), and the date,
amount and payee of a disputed charge from the customer's own booking. The polite body text is a fixed template per
language (no model wording, so no number can be invented). Each letter is marked «Draft — please check and sign» and
makes no legal-advice claim. Files are stored in the bank's /documents and listed in the archive like the tax PDFs.

  POST /api/letter {context, kind, doc_id?, booking_id?, lang?, conversation_id?} -> {document_id, download_url, …}
"""

from __future__ import annotations

import datetime as dt
import re
from io import BytesIO

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from trustroom.banking.ledger import Ledger
from .export import _archive, _ledger, _store

router = APIRouter(prefix="/api", tags=["letters"])
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

# clear requests only: «write / draft / prepare … letter / Kündigung / Brief» in de/en/it/fr
_WRITE = r"(schreib|verfass|entw[uü]rf|erstell|formulier|write|draft|prepare|compose|scriv|redig|prepar|écri|ecri|rédig)"
KIND_RX = {
    "termination": re.compile(r"(kündigungs?schreiben|kündigungsbrief|termination letter|notice letter|lettera di disdetta|"
                              r"lettre de résiliation|lettre de resiliation|"
                              + _WRITE + r".{0,60}(kündig|terminat|cancel|disdetta|disdire|résili|resili).{0,40}"
                              r"(wohnung|miet|apartment|flat|rent|appartamento|affitto|appartement|logement|bail))", re.I),
    "instalments": re.compile(_WRITE + r".{0,80}(rate|instal+ment|ratenzahlung|teilzahlung|pagamento a rate|rateale|"
                              r"paiement échelonné|paiement echelonne|échelonn|echelonn|mensualit)", re.I),
    "dispute": re.compile(_WRITE + r".{0,80}(dispute|contest|beanstand|reklamation|widerspr|bestreit|anfecht|contestaz|réclamation|reclamation)", re.I),
}
LETTERY = re.compile(r"(letter|brief|schreiben|lettera|lettre|kündigungsschreiben)", re.I)


def detect(question: str) -> str | None:
    q = question or ""
    for kind in ("termination", "instalments", "dispute"):
        if KIND_RX[kind].search(q) and (kind == "termination" or LETTERY.search(q)):
            return kind
    return None


def de_date(d: dt.date) -> str:
    return d.strftime("%d.%m.%Y")


def chf(x: float) -> str:
    return f"CHF {x:,.2f}".replace(",", "'")


# ------------------------------------------------------------------------------------------------ facts from code
def landlord_address(text: str) -> list[str]:
    t = " ".join(text.split())
    m = re.search(r"vertreten durch ([^,]+), ([^,]+?\d+\w?), (\d{4} [A-ZÄÖÜ][\w.-]+)", t)   # one-word town: the tenant's name follows in the contract
    if m:
        owner = re.search(r"(Eigentümerschaft [^,]+)", t)
        return ([owner[1]] if owner else []) + [f"c/o {m[1]}", m[2], m[3]]
    m = re.search(r"Vermieter(?:in)?\s*:?\s*([^,]+), ([^,]+?\d+\w?), (\d{4} [A-ZÄÖÜ][\w.-]+)", t)
    return [m[1], m[2], m[3]] if m else []


def termination_facts(text: str, led: Ledger) -> dict:
    from trustroom.documents import analysis
    f = analysis.rental(text, led, "notice")["facts"]
    opts = f.get("next_possible_termination_dates") or []
    if not opts:
        raise HTTPException(422, "no termination date could be computed from the contract")
    obj = re.search(r"Objekt\s+([^\n]+?\d{4} [A-ZÄÖÜ][\w-]+)", " ".join(text.split()))
    contract = re.search(r"Vertrag Nr\.\s*([\w-]+)", text)
    return {"termination_date": opts[0]["termination_date"], "notice_must_arrive_by": opts[0]["notice_must_arrive_by"],
            "notice_period_months": f.get("notice_period_months"), "recipient": landlord_address(text),
            "object": obj[1].strip() if obj else None, "contract_no": contract[1] if contract else None}


def instalment_facts(text: str, qr: dict | None, led: Ledger) -> dict:
    from trustroom.documents import analysis
    f = analysis.reminder(text, led, "instalments")["facts"]
    cred = (qr or {}).get("creditor") or {}
    rec = [x for x in (cred.get("name"), cred.get("street"), " ".join(y for y in (cred.get("postcode"), cred.get("town")) if y)) if x]
    if not rec and f.get("creditor"):
        rec = [f["creditor"]]
    amount = (qr or {}).get("amount") or f.get("total_due")
    if not amount:
        raise HTTPException(422, "no amount found on the bill")
    return {"recipient": rec, "creditor": cred.get("name") or f.get("creditor"), "amount": float(amount),
            "invoice_no": f.get("invoice_no"), "invoice_date": f.get("invoice_date"), "due_date": f.get("due_date"),
            "reference": (qr or {}).get("reference")}


def find_booking(led: Ledger, question: str, booking_id: str | None = None):
    out = [e for e in led.entries if e.amount < 0 and not e.own_transfer]
    if booking_id:
        return next((e for e in out if e.id == booking_id or booking_id in e.link_ids), None)
    words = [w for w in re.findall(r"[A-Za-zÀ-ÿ][\w&'-]{2,}", question or "") if w.lower() not in STOP]
    amt = re.search(r"(\d+(?:[.,]\d{2}))", question or "")
    best = None
    for e in sorted(out, key=lambda e: e.date, reverse=True):
        hay = (e.counterparty + " " + e.text).lower()
        if any(w.lower() in hay for w in words) and (not amt or abs(abs(e.amount) - float(amt[1].replace(",", "."))) < 0.011):
            best = e
            break
    return best


STOP = {w.lower() for w in """write draft prepare compose letter dispute contest charge booking payment the a an to for my of from on
 about this that with schreib schreibe einen brief beanstandung reklamation buchung zahlung belastung der die das den dem meine mein
 gegen bitte please scrivi lettera contestazione addebito per una mio mia écris lettre réclamation pour une mon ma contester the and
 entwirf verfasse widerspruch bestreiten zur zum vom""".split()}


def dispute_facts(e) -> dict:
    return {"booking_id": e.id, "date": de_date(dt.date.fromisoformat(e.date[:10])), "amount": abs(float(e.amount)),
            "payee": e.counterparty or e.text, "text": e.text, "recipient": [e.counterparty] if e.counterparty else []}


# ------------------------------------------------------------------------------------------------ wording
SUBJ = {
    "termination": {"de": "Kündigung des Mietvertrags{c} – {o}", "en": "Termination of the rental contract{c} – {o}",
                    "it": "Disdetta del contratto di locazione{c} – {o}", "fr": "Résiliation du contrat de bail{c} – {o}"},
    "instalments": {"de": "Rechnung {i}: Bitte um Ratenzahlung", "en": "Invoice {i}: request to pay in instalments",
                    "it": "Fattura {i}: richiesta di pagamento a rate", "fr": "Facture {i} : demande de paiement échelonné"},
    "dispute": {"de": "Beanstandung der Belastung vom {d} über {a}", "en": "Dispute of the charge of {d} for {a}",
                "it": "Contestazione dell'addebito del {d} di {a}", "fr": "Contestation du débit du {d} de {a}"},
}
SAL = {"de": "Sehr geehrte Damen und Herren", "en": "Dear Sir or Madam", "it": "Gentili Signore e Signori", "fr": "Madame, Monsieur,"}
CLOSE = {"de": "Freundliche Grüsse", "en": "Kind regards", "it": "Cordiali saluti", "fr": "Veuillez agréer, Madame, Monsieur, mes salutations distinguées."}
BODY = {
    "termination": {
        "de": ["Hiermit kündige ich den Mietvertrag für die Wohnung {o} fristgerecht auf den {t}.",
               "Bitte bestätigen Sie mir den Eingang dieser Kündigung und das Kündigungsdatum schriftlich. Für die Wohnungsabnahme "
               "und die Rückgabe der Schlüssel stimme ich gerne einen Termin mit Ihnen ab.",
               "Für Ihre Bemühungen danke ich Ihnen."],
        "en": ["I hereby give notice to terminate the rental contract for the apartment {o} with effect from {t}.",
               "Please confirm in writing that you have received this notice and the termination date. I will gladly arrange a "
               "date with you for the handover inspection and the return of the keys.", "Thank you for your help."],
        "it": ["Con la presente disdico il contratto di locazione per l'appartamento {o} per il {t}.",
               "Vi prego di confermarmi per iscritto la ricezione della disdetta e la data di fine locazione. Concorderò volentieri "
               "con voi un appuntamento per la riconsegna dell'appartamento e delle chiavi.", "Vi ringrazio per la collaborazione."],
        "fr": ["Par la présente, je résilie le contrat de bail de l'appartement {o} pour le {t}.",
               "Je vous prie de me confirmer par écrit la réception de cette résiliation et la date de fin du bail. Je conviendrai "
               "volontiers avec vous d'un rendez-vous pour l'état des lieux et la remise des clés.", "Je vous remercie de votre collaboration."],
    },
    "instalments": {
        "de": ["Ich beziehe mich auf Ihre Rechnung {i}{idt} über {a}.",
               "Der Betrag ist für mich im Moment auf einmal schwierig zu bezahlen. Ich bitte Sie deshalb höflich, mir eine Zahlung in "
               "Monatsraten zu ermöglichen. Gerne bespreche ich mit Ihnen einen Ratenplan, der für beide Seiten passt.",
               "Für Ihr Verständnis danke ich Ihnen herzlich und freue mich auf Ihre Rückmeldung."],
        "en": ["I am writing about your invoice {i}{idt} for {a}.",
               "At the moment it is difficult for me to pay this amount at once. I would therefore kindly ask you to allow me to pay "
               "it in monthly instalments. I would be glad to agree with you on a plan that suits both sides.",
               "Thank you very much for your understanding; I look forward to hearing from you."],
        "it": ["Mi riferisco alla vostra fattura {i}{idt} di {a}.",
               "Al momento mi è difficile pagare l'importo in un'unica soluzione. Vi chiedo quindi cortesemente di potermi concedere "
               "un pagamento a rate mensili. Concorderò volentieri con voi un piano adatto a entrambe le parti.",
               "Vi ringrazio per la comprensione e resto in attesa di un vostro riscontro."],
        "fr": ["Je me réfère à votre facture {i}{idt} d'un montant de {a}.",
               "Il m'est actuellement difficile de régler ce montant en une seule fois. Je vous prie donc de bien vouloir m'accorder "
               "un paiement en mensualités. Je conviendrai volontiers avec vous d'un plan qui convienne aux deux parties.",
               "Je vous remercie de votre compréhension et me réjouis de votre réponse."],
    },
    "dispute": {
        "de": ["Auf meinem Konto wurde am {d} ein Betrag von {a} zugunsten von «{p}» belastet.",
               "Diese Belastung kann ich nicht nachvollziehen und beanstande sie hiermit. Bitte prüfen Sie den Vorgang, senden Sie "
               "mir die Belege dazu und schreiben Sie mir den Betrag gut, falls die Belastung nicht berechtigt ist.",
               "Vielen Dank für Ihre rasche Prüfung."],
        "en": ["On {d}, an amount of {a} was debited from my account in favour of «{p}».",
               "I do not recognise this charge and hereby dispute it. Please review the transaction, send me the supporting "
               "documents and refund the amount if the charge is not justified.", "Thank you for looking into this promptly."],
        "it": ["Il {d} sul mio conto è stato addebitato un importo di {a} a favore di «{p}».",
               "Non riconosco questo addebito e lo contesto con la presente. Vi prego di verificare l'operazione, inviarmi i "
               "giustificativi e riaccreditare l'importo se l'addebito non è giustificato.", "Grazie per la rapida verifica."],
        "fr": ["Le {d}, un montant de {a} a été débité de mon compte en faveur de «{p}».",
               "Je ne reconnais pas ce débit et le conteste par la présente. Je vous prie de vérifier l'opération, de m'envoyer les "
               "justificatifs et de me rembourser le montant si le débit n'est pas justifié.", "Merci de votre examen rapide."],
    },
}
DRAFT = {"de": "ENTWURF – bitte prüfen und unterschreiben", "en": "DRAFT — please check and sign",
         "it": "BOZZA – da controllare e firmare", "fr": "PROJET – à vérifier et à signer"}
NOTE = {"de": "Von TrustRoom aus Ihren eigenen Unterlagen erstellt. Keine Rechtsberatung: bitte alle Angaben prüfen.",
        "en": "Prepared by TrustRoom from your own documents and bookings. Not legal advice: please check every detail.",
        "it": "Preparata da TrustRoom dai suoi documenti e movimenti. Non è una consulenza legale: verifichi ogni dato.",
        "fr": "Préparé par TrustRoom à partir de vos propres documents et écritures. Pas un conseil juridique : vérifiez chaque donnée."}
MONTHS = {"de": "Januar Februar März April Mai Juni Juli August September Oktober November Dezember",
          "en": "January February March April May June July August September October November December",
          "it": "gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre novembre dicembre",
          "fr": "janvier février mars avril mai juin juillet août septembre octobre novembre décembre"}
REGISTERED = {"de": "Einschreiben", "en": "Registered mail", "it": "Raccomandata", "fr": "Recommandé"}


def long_date(d: dt.date, lang: str) -> str:
    m = MONTHS[lang].split()[d.month - 1]
    return f"{d.day}. {m} {d.year}" if lang == "de" else (f"{m} {d.day}, {d.year}" if lang == "en" else f"{d.day} {m} {d.year}")


def texts(kind: str, facts: dict, lang: str) -> tuple[str, list[str]]:
    lang = lang if lang in SAL else "de"
    if kind == "termination":
        kw = {"o": facts.get("object") or "", "t": facts["termination_date"],
              "c": f" Nr. {facts['contract_no']}" if facts.get("contract_no") else ""}
    elif kind == "instalments":
        kw = {"i": facts.get("invoice_no") or "", "a": chf(facts["amount"]),
              "idt": {"de": " vom ", "en": " of ", "it": " del ", "fr": " du "}[lang] + facts["invoice_date"] if facts.get("invoice_date") else ""}
    else:
        kw = {"d": facts["date"], "a": chf(facts["amount"]), "p": facts["payee"]}
    return SUBJ[kind][lang].format(**kw), [p.format(**kw) for p in BODY[kind][lang]]


# ------------------------------------------------------------------------------------------------ the .docx
def build_docx(led: Ledger, kind: str, facts: dict, lang: str) -> bytes:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Cm, Pt, RGBColor
    lang = lang if lang in SAL else "de"
    doc = Document()
    for s in doc.sections:
        s.page_height, s.page_width = Cm(29.7), Cm(21.0)
        s.left_margin = s.right_margin = s.top_margin = s.bottom_margin = Cm(2.5)
    st = doc.styles["Normal"]
    st.font.name, st.font.size = "Calibri", Pt(11)
    st.paragraph_format.space_after = Pt(0)

    def para(text="", bold=False, align=None, space=0, color=None, size=None):
        p = doc.add_paragraph()
        r = p.add_run(text)
        r.bold = bold
        if color:
            r.font.color.rgb = RGBColor(*color)
        if size:
            r.font.size = Pt(size)
        if align is not None:
            p.alignment = align
        p.paragraph_format.space_after = Pt(space)
        return p

    para(DRAFT[lang], bold=True, color=(0xB0, 0x00, 0x20), space=10)
    cust = led.customer
    name = " ".join(x for x in (cust.get("first_name"), cust.get("last_name")) if x)
    addr = cust.get("address") or {}
    for line in [name, addr.get("street"), " ".join(x for x in (str(addr.get("zip") or ""), addr.get("city") or "") if x)]:
        if line:
            para(line)
    para(space=18)
    if kind == "termination":
        para(REGISTERED[lang], bold=True)
    for line in facts.get("recipient") or []:
        para(line)
    para(space=18)
    city = addr.get("city") or ""
    para(f"{city + ', ' if city else ''}{long_date(led.today, lang)}", space=14)
    subject, body = texts(kind, facts, lang)
    para(subject, bold=True, space=12)
    para(SAL[lang], space=8)
    for b in body:
        para(b, align=WD_ALIGN_PARAGRAPH.JUSTIFY, space=8)
    para(CLOSE[lang], space=48)            # room for the signature
    para(name)
    para(space=24)
    para(NOTE[lang], size=8, color=(0x66, 0x66, 0x66))
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def figures(kind: str, facts: dict) -> list[str]:
    """The figures a letter must carry (used by the tests and the chat summary)."""
    if kind == "termination":
        return [facts["termination_date"]]
    if kind == "instalments":
        return [chf(facts["amount"])] + ([facts["invoice_no"]] if facts.get("invoice_no") else [])
    return [facts["date"], chf(facts["amount"])]


FILE = {"termination": "Kuendigung_Mietvertrag", "instalments": "Bitte_um_Ratenzahlung", "dispute": "Beanstandung_Belastung"}
TITLE = {"termination": "Letter draft: rental termination", "instalments": "Letter draft: request for instalments",
         "dispute": "Letter draft: dispute of a charge"}


def facts_for(led: Ledger, cid: str, kind: str, question: str, doc_ids: list[str] | None = None,
              booking_id: str | None = None) -> dict | None:
    """The letter's facts from the customer's own documents / bookings, or None when the source is missing."""
    if kind == "dispute":
        e = find_booking(led, question, booking_id)
        return dispute_facts(e) if e else None
    from trustroom.documents import uploads as U
    dtype = "rental_contract" if kind == "termination" else None
    U._ensure()
    rows = []
    for i in doc_ids or []:
        r = U._get(cid, i, exact=True)          # customer-scoped by cid
        if r:
            rows.append(r)
    if not rows:
        from trustroom.persistence import store
        types = ("rental_contract",) if dtype else ("reminder", "invoice", "bill", "qr_bill")
        rows = store._q(f"SELECT * FROM document_texts WHERE customer_id=? AND doc_type IN ({','.join('?' * len(types))}) "
                        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (cid, *types))
    if dtype:
        d = next((r for r in rows if r["doc_type"] == dtype), None)
        return {**termination_facts(d["text"], led), "source": d["filename"]} if d else None
    d = rows[0] if rows else None
    if not d:
        return None
    return {**instalment_facts(d["text"], U.qr_of(cid, d["doc_id"]), led), "source": d["filename"]}


class LetterRequest(BaseModel):
    context: dict
    kind: str
    question: str | None = ""
    doc_id: str | None = None
    booking_id: str | None = None
    lang: str | None = "de"
    conversation_id: int | None = None


@router.post("/letter")
async def letter(req: LetterRequest):
    if req.kind not in FILE:
        raise HTTPException(400, "unknown letter")
    token, led = await _ledger(req.context)
    from trustroom.persistence import store
    cid = store._cid(led)
    facts = facts_for(led, cid, req.kind, req.question or "", [req.doc_id] if req.doc_id else None, req.booking_id)
    if not facts:
        raise HTTPException(404, "the document or booking for this letter was not found")
    data = build_docx(led, req.kind, facts, req.lang or "de")
    filename = f"{FILE[req.kind]}_ENTWURF_{led.today.isoformat()}.docx"
    stored = await _store(token, data, filename, DOCX, f"TrustRoom: {TITLE[req.kind]} (draft, please check and sign)")
    _archive(led, stored, "letter_draft", TITLE[req.kind], led.today.year, len(data), req.conversation_id, DOCX)
    return {**stored, "download_url": f"/api/tax/file/{stored['document_id']}", "size_bytes": stored.get("size_bytes") or len(data)}
