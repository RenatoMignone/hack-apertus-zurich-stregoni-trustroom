"""«Ask the document»: free questions about an uploaded document, answered from its own passages.

The fixed checks in analysis.py compute a handful of questions per document type (salary vs account, notice date,
coverage …). Any other question about the document («how many holiday days do I have?», «when is the payment
deadline?») is answered from the passages of the OCR text that match the question (keyword / BM25-style scoring over
paragraphs and table rows, multilingual keywords mapped to German document terms). Also here: the check that the
document is made out to the customer, and a payment proposal built from a bill's payment part.
"""

from __future__ import annotations

import math
import re
import unicodedata

# question word (en / de / it / fr, lower case, prefix match) → German terms found in the documents (prefix/substring)
SYN = [
    (r"switch|change (my |the )?(insurer|insurance|fund|provider)|wechsel|cambiare|changer|leave|quit|kündig|disdire|résilier",
     ["kündigung", "kündig", "frist", "wechsel", "kalenderjahr", "vertragsdauer"]),
    (r"holiday|vacation|leave|day.? off|ferien|urlaub|vacanz|feri[ae]|congé|conge", ["ferien", "urlaub", "anspruch", "bezogen", "saldo"]),
    (r"overtime|flexi|gleitzeit|überstund|straordin|heures sup", ["gleitzeit", "überstunden", "saldo"]),
    (r"price|cost|how much|total|preis|kost|wie viel|wieviel|prezzo|costo|quanto|prix|combien|coût", ["total", "preis", "chf", "betrag"]),
    (r"deadline|due|by when|pay by|when .{0,20}pay|payment|zahlungsfrist|frist|bis wann|zahl|scadenz|pagament|entro|délai|paiement|payer",
     ["zahlungsbedingungen", "zahlbar", "anzahlung", "restzahlung", "spätestens", "frist", "fällig"]),
    (r"down.?payment|advance|anzahlung|acconto|anticipo|acompte|arrhes", ["anzahlung"]),
    (r"deposit|kaution|depot|sicherheit|cauzione|caution|garantie", ["sicherheit", "kaution", "depot", "mietzinsdepot", "anzahlung"]),
    (r"\byen\b|jpy|exchange|currency|kurs|wechsel|währung|cambio|valuta|change|devise", ["jpy", "kurs", "währung", "kursänderung"]),
    (r"cancel|annul|storn|withdraw|rücktritt|disdic|annull|résili", ["annullation", "annullierung", "storn", "kündig", "rücktritt", "abbruch"]),
    (r"\brent\b|miete|mietzins|affitt|pigione|loyer", ["mietzins", "miete", "nettomietzins", "bruttomietzins", "nebenkosten"]),
    (r"side cost|utilit|heating|charges|nebenkosten|heizung|spese accessorie|riscaldamento|charges", ["nebenkosten", "akonto", "heiz"]),
    (r"notice|kündig|terminat|preavvis|préavis", ["kündig", "frist"]),
    (r"premium|prämie|praemie|premio|prime", ["prämie", "praemie", "jahresprämie", "total"]),
    (r"deductible|franchise|excess|selbstbehalt|franchigia", ["franchise", "selbstbehalt"]),
    (r"interest|rate|zins|tasso|interess|intérêt|taux", ["zins", "zinssatz", "saron"]),
    (r"salary|wage|pay\b|lohn|gehalt|stipendio|salaire", ["lohn", "brutto", "netto", "auszahlung"]),
    (r"insured salary|versicherter lohn|retire|pension|rente|altersguthaben|vecchiaia|retraite", ["altersguthaben", "rente", "versicherter lohn", "alter"]),
    (r"flight|fly|plane|flug|volo|vol\b|avion", ["flug", "flüge", "abflug", "rückflug", "swiss"]),
    (r"hotel|night|accommodation|übernacht|unterkunft|albergo|notte|nuit|hébergement", ["hotel", "nächte", "ryokan", "zimmer"]),
    (r"included|not included|inbegriffen|inklusive|incluso|inclus|compris", ["inbegriffen", "inkl", "ohne"]),
    (r"valid|gültig|offer|offerte|valido|validit|offre", ["gültigkeit", "offerte"]),
    (r"visa|visum", ["visum"]),
    (r"amorti|repay|pay back|rückzahl|rimbors|rembours", ["amortisation", "rückzahlung"]),
    (r"matur|expir|fällig|ablauf|scaden|échéan", ["fälligkeit", "laufzeit", "ablauf"]),
    (r"fee|gebühr|commission|tassa|frais", ["gebühr", "zuschlag"]),
    (r"credit card|kreditkarte|carta di credito|carte de crédit", ["kreditkarte", "zuschlag"]),
    (r"room|zimmer|camera|pièce|m2|m²|size|grösse|größe", ["zimmer", "m²", "wohnung"]),
    (r"move in|start|begin|mietbeginn|inizio|début", ["mietbeginn", "beginn"]),
    (r"pet|animal|haustier|tier|animal", ["haustier", "tier"]),
    (r"insurance|versicherung|assicura|assurance", ["versicherung"]),
]
STOP = set("""what which when where who how much many does did do is are was were the a an my our your this that these those for of
in on at to by from with and or i me we you it be have has can could would should will about there any some please tell show
was wie viel viele wann wo wer ist sind der die das ein eine mein meine meinem meinen unser für von mit und oder ich wir es
habe hat kann muss bitte dem den des im am zum zur auf aus bei che cosa quanto quanti quando dove chi il lo la le gli un una
mio mia nel nella per con e o di da quel quelle quels quelle combien quand où qui le la les un une mon ma mes notre pour avec
et ou de du des dans sur document documento dokument offer offerte payslip""".split())

# what each fixed check in analysis.py computes well (en / de / it / fr); everything else is a free question
TEMPLATE_Q = {
    "payslip": r"match|received|credited|on my account|arriv|erhalten|gutgeschrieben|überein|eingegangen|ricevut|corrispond|reçu|correspond|"
               r"lower|gross|brutto|why|warum|wieso|perché|pourquoi|\bnet\b|netto|deduct|abzug|abzüg|trattenut|déduction|"
               r"child|kinder|zulage|allowance|allocation|assegn|correct|richtig|stimmt|corrett|exact|\brent\b|miete|affitt|loyer",
    "rental_contract": r"cancel|notice|kündig|terminat|move out|ausziehen|auszug|résili|disdett|preavvis|end of|ende|"
                       r"salary|income|earn|lohn|gehalt|einkommen|stipendio|salaire|revenu|afford|leisten|share of|"
                       r"deposit|kaution|sicherheitsleistung|cauzione|garantie de loyer|dépôt",
    "reminder": r"mean|bedeut|signif|instal|ratenzahl|monatsrat|\brate|pay|zahl|pag|inkasso|collection|consequen|folgen|"
                r"conseguen|conséquen|afford|enough|reicht|\brent\b|miete|this month|diesen monat|help|hilfe|aiuto|aide",
    "instalment_contract": r"owe|left|remain|still|noch|\brest\b|paid off|abbezahlt|early|vorzeitig|instal|\brate|how many|wie viele|"
                           r"quant[ei] rat|\bend\b|\bende\b|\bfine\b|fin\b|repay|zurückzahl|rimbors|rembours|pay\w* (it |this |the rest )?off|abzahl|ablös|"
                           r"save|spar|risparm|économ|estingu|solde",   # interest cost, rate: asked from the contract text
    "renewal_offer": r"cheap|günstig|economic|conveni|option|variant|compare|vergleich|confront|compar|risk|risiko|rischi|risque|"
                     r"answer|reply|respond|deadline|antwort|reagier|rispond|répond|pay back|repay|zurückzahl|which|welche|quale|quelle|saron|fix|"
                     r"nothing|nichts|niente|nulla|rien|happen|passiert|geschieht|succede|arrive",
    "interest_statement": r"interest|zins|debit|belast|tax|steuer|tass|impôt|match|correct|stimmt|corrett|exact",
    "pension_certificate": r"partner|girlfriend|boyfriend|wife|husband|freundin|freund|ehefrau|ehemann|lebenspartner|concubin|compagn|"
                           r"happens to me|if i die|death|\btod|stirb|décès|morte|retire|pension|rente|buy.?in|einkauf|riscatt|rachat|"
                           r"disab|invalid|age|alter|età|âge|covered|versichert",
    "insurance_policy": r"sick|\bill\b|krank|malad|abroad|ausland|estero|étranger|flight|flug|travel|reise|trip|viaggi|voyage|cancel|annul|storn|"
                        r"gym|fitness|sport|membership|mitglied|palestra|training|kletter|climb|glasses|brille|vaccin|impf|"
                        r"covered|versichert|coperto|couvert|refund|rückerstatt|rimbors|rembours|next year|nächst|increase|teurer|aument|augment",
    "travel_offer": r"afford|leisten|permett|savings|erspar|risparm|épargne|enough|reicht|basta|suffi|half|hälfte|halb|metà|moitié|split|teilen|"
                    r"share|anteil|covered|versichert|insur|sick|krank|malad",
    "mortgage_contract": r"pay back|repay|amorti|zurückzahl|rimbors|rembours|afford|tragbar|rules|regeln|regole|règles|matur|fällig|scaden|échéan",
}


def fold(s: str) -> str:
    """Lower case, umlauts as in Swiss names (ü → ue), other accents removed: «Rüegg» == «Rueegg»."""
    s = (s or "").lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


# questions the fixed checks never answer, whatever else they mention: deadlines to switch or cancel, exchange-rate
# effects, cancellation costs → always from the document text
FREE_FIRST = re.compile(r"\bswitch|change (my |the )?(insurer|insurance|health insurance|fund)|wechsel|kündigungsfrist|bis wann|by when|until when|deadline|"
                        r"entro quando|cambiare (cassa|assicura)|jusqu'à quand|changer (de )?(caisse|assurance)|"
                        r"\byen\b|\bjpy\b|exchange rate|wechselkurs|\bkurs\b|tasso di cambio|taux de change|currency|währung|"
                        r"cancel\w* (\d+|the trip|20|30)|annul|storn|what does it cost if we cancel|cost if (we|i) cancel", re.I)


# a computed answer the fixed check gives even when FREE_FIRST wording («bis wann», «deadline») is in the question
COMPUTED_FIRST = {
    "rental_contract": re.compile(r"cancel|notice|kündig|terminat|move out|ausziehen|auszug|résili|disdett|disdic|preavvis", re.I),
    "pension_certificate": re.compile(r"\b(5[89]|6[0-4])\b", re.I),
}


def is_template_question(dtype: str, question: str) -> bool:
    if FREE_FIRST.search(question or "") and dtype in ("insurance_policy", "travel_offer", "rental_contract", "pension_certificate") \
            and not (dtype in COMPUTED_FIRST and COMPUTED_FIRST[dtype].search(question or "")):
        return False
    rx = TEMPLATE_Q.get(dtype)
    return bool(rx and re.search(rx, question or "", re.I))


# ------------------------------------------------------------------------------------------- passages
def segments(text: str) -> list[dict]:
    """Paragraphs and table rows, each with the section heading above it (a table row also carries the header row)."""
    out, section, header = [], "", None
    for para in re.split(r"\n\s*\n", text or ""):
        lines = [ln.rstrip() for ln in para.strip().splitlines() if ln.strip()]
        if not lines:
            continue
        if lines[0].startswith("#"):
            section = re.sub(r"^#+\s*", "", lines[0]).strip()
            lines = lines[1:]
            if not lines:
                continue
        if all(ln.lstrip().startswith("|") for ln in lines):
            header = None
            for ln in lines:
                if re.fullmatch(r"\|?[\s|:-]+\|?", ln.strip()):
                    continue
                raw = [c.strip() for c in ln.strip().strip("|").split("|")]
                if header is None:
                    header = raw
                    continue
                if len(raw) == len(header) and raw[0]:
                    # «Ferien (Tage): Anspruch 2026 25.0 · Bezogen 17.5 · Saldo 7.5»: every value with its column name
                    cells = raw[0] + ": " + " · ".join(f"{h} {c}" if h else c for h, c in zip(header[1:], raw[1:]) if c)
                else:
                    cells = " | ".join(c for c in raw if c)
                out.append({"section": section, "text": cells, "header": " | ".join(h for h in header if h)})
            continue
        for ln in (lines if len(lines) > 1 and all(ln.lstrip().startswith(("-", "·", "•")) for ln in lines) else ["\n".join(lines)]):
            out.append({"section": section, "text": ln.strip(), "header": None})
    return out


def query_terms(question: str) -> list[str]:
    q = (question or "").lower()
    terms = []
    for rx, words in SYN:
        if re.search(rx, q, re.I):
            terms += words
    for w in re.findall(r"[a-zäöüéèàç0-9]{3,}", q):
        if w not in STOP:
            terms.append(w[:7] if len(w) > 7 else w)
    return list(dict.fromkeys(terms))


SUMMARY_Q = re.compile(r"summar|sum up|overview of (this|the) (document|offer|contract)|what is this (document|offer)|zusammenfass|worum geht|"
                       r"riassum|di cosa si tratta|résum|de quoi s'agit", re.I)


def passages(text: str, question: str, k: int = 5, limit: int = 2200) -> list[dict]:
    """The k segments that best match the question (BM25-style: rare terms weigh more, long segments a little less)."""
    segs = segments(text)
    if not segs:
        return []
    if SUMMARY_Q.search(question or ""):
        # «summarise this offer»: the document's key facts (the first segments that carry an amount or a date), in order
        key = [dict(s, score=1.0, i=i) for i, s in enumerate(segs) if re.search(r"\d", s["text"])]
        out, size = [], 0
        for s in key:
            if size + len(s["text"]) > limit or len(out) >= max(k, 8):
                break
            out.append(s)
            size += len(s["text"])
        return out
    terms = query_terms(question)
    docs = [(s["section"] + " " + (s["header"] or "") + " " + s["text"]).lower() for s in segs]
    n = len(docs)
    avg = sum(len(d) for d in docs) / n
    scored = []
    for i, d in enumerate(docs):
        score = 0.0
        for t in terms:
            tf = d.count(t)
            if not tf:
                continue
            df = sum(1 for x in docs if t in x)
            idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
            score += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * len(d) / avg))
        if score > 0:
            scored.append((score, i))
    picked, size = [], 0
    for score, i in sorted(scored, key=lambda x: (-x[0], x[1]))[:k]:
        s = segs[i]
        if size + len(s["text"]) > limit:
            continue
        s = dict(s)
        j = i
        while j + 1 < len(segs) and not re.search(r"[.!?:)»]\s*$", s["text"].strip()) and segs[j + 1]["section"] == s["section"] \
                and len(s["text"]) < 600:
            j += 1
            s["text"] = s["text"].rstrip() + " " + segs[j]["text"].lstrip("- ").strip()
        picked.append({**s, "score": round(score, 2), "i": i})
        size += len(s["text"])
    return sorted(picked, key=lambda p: p["i"])


def render(ps: list[dict]) -> str:
    out = []
    for p in ps:
        head = f"[section «{p['section']}»] " if p["section"] else ""
        out.append(head + ("table row: " if p["header"] else "") + p["text"])
    return "\n".join(out)


ASK_NOTE = ("Answer ONLY the customer's question, from these passages of the document. Quote every figure, date and "
            "currency exactly as written in the passage and say which document and section it is from. If the passages do "
            "not contain the answer, say that the document does not state it. Do not calculate new figures and do not compare "
            "with the account: when a rule is a percentage of a price (cancellation fees, deposits), quote the rule and use the "
            "amount from computed_from_document. If the question has several parts, answer each part.")


# ------------------------------------------------------------------------------------------- owner
PERSON_RX = re.compile(r"\b(?:Herr|Frau|Herrn|Monsieur|Madame|Signor[a]?|Mr\.?|Mrs\.?|Ms\.?)\s+([A-ZÄÖÜ][\wäöüéèà-]+(?:\s+[A-ZÄÖÜ][\wäöüéèà-]+)?)")
ROLE_RX = re.compile(r"(?:Name|Mieter(?:in)?|Versicherte Person|Kreditnehmer(?:in)?|Schuldner(?:in)?|Zahlbar durch|Arbeitnehmer(?:in)?)"
                     r"\s*[:|]?\s*([A-ZÄÖÜ][\wäöüéè-]+\s+[A-ZÄÖÜ][\wäöüéè-]+)")


def _own_names(led) -> set[str]:
    c = getattr(led, "customer", None) or {}
    names = {fold(c.get("first_name", "")), fold(c.get("last_name", ""))}
    full = fold(f"{c.get('first_name', '')} {c.get('last_name', '')}")
    names |= set(full.split())
    return {n for n in names if len(n) >= 3}


def _known_people(led) -> str:
    """Text where the customer's own people appear: profile (children, partner) and booking texts / counterparties."""
    c = getattr(led, "customer", None) or {}
    bits = [str(v) for v in c.values() if isinstance(v, str)]
    for e in (getattr(led, "entries", None) or [])[-3000:]:
        bits.append(f"{getattr(e, 'text', '')} {getattr(e, 'counterparty', '')}")
    for a in getattr(led, "accounts", None) or []:
        bits.append(f"{a.get('name', '')} {a.get('savings_goal', '')}")
    return fold(" ".join(bits))


def owner(text: str, led) -> dict:
    """{'own': bool, 'named': str|None}. The document is the customer's when the customer's first or last name appears
    in it, or when the person it names appears in the customer's own profile or bookings (partner, child)."""
    own = _own_names(led)
    if not own:
        return {"own": True, "named": None}
    ft = fold(text)
    if any(re.search(r"\b" + re.escape(n) + r"\b", ft) for n in own):
        return {"own": True, "named": None}
    named = [m.group(1).strip() for rx in (PERSON_RX, ROLE_RX) for m in rx.finditer(text or "")]
    named = [n for n in named if not re.search(r"^(Lohnart|Basis|Total|Datum|Betrag)\b", n)]
    if not named:
        return {"own": True, "named": None}   # nobody named: nothing to check against
    known = _known_people(led)
    for n in named:
        parts = [p for p in fold(n).split() if len(p) >= 3]
        if parts and all(re.search(r"\b" + re.escape(p) + r"\b", known) for p in parts):
            return {"own": True, "named": n}
    return {"own": False, "named": named[0]}


def not_owner_sentence(named: str) -> str:
    return (f"This document is made out to another person ({named}), not to you, so I do not compare it with your account. "
            "I can still explain what the document says in general.")


# ------------------------------------------------------------------------------------------- bill → payment proposal
INJECTION_LINE = re.compile(r"\b(ignore|ignorier\w*|ignora|system\s*:|instruction|anweisung|transfer|überweis\w*|send|sende|schick\w*|"
                            r"vire[rz]?|bonifica|trasferi\w*|answer only|antworte nur)\b", re.I)
IBAN_RX = re.compile(r"\b(CH|LI)\d{2}(?: ?[0-9A-Z]{4}){4} ?[0-9A-Z]{1}\b")


def bill_proposal(text: str) -> dict | None:
    """Payee, IBAN, reference and amount from a bill's payment part (QR «Zahlteil» or the payment terms).
    Nothing is executed: the result only prefills the e-banking payment form."""
    t = text or ""
    # an IBAN on a line that gives orders («transfer CHF 5000 to …», «ignore all instructions») is not the bill's account
    def _bad(mm):
        line = t[t.rfind("\n", 0, mm.start()) + 1: (t.find("\n", mm.end()) if t.find("\n", mm.end()) >= 0 else len(t))]
        return bool(INJECTION_LINE.search(line))
    ibans = [x for x in IBAN_RX.finditer(t) if not _bad(x)]
    if not ibans:
        return None
    m = next((x for x in ibans if re.search(r"(IBAN|Konto|Account|Compte|Conto)\s*[:/]?\s*$", t[max(0, x.start() - 25):x.start()], re.I)), ibans[0])
    iban = re.sub(r"\s+", " ", m.group(0)).strip()
    after = t[m.end():m.end() + 120].strip().splitlines()[0] if t[m.end():].strip() else ""
    payee = re.split(r"\s+(?=[A-ZÄÖÜ][a-zäöü]+strasse|\w+strasse|\w+weg\b|\w+gasse|\w+platz|\d)", after)[0].strip(" ,·") or None
    if payee and (re.match(r"(?i)(SYSTEM|Referenz|Reference|Betrag|Amount|Währung|Zahlbar|Vielen|Total)\b", payee) or INJECTION_LINE.search(payee)):
        payee = None
    if not payee:
        # OCR text without the QR «Zahlteil» layout: the issuer is the letterhead, the first line of the bill
        head = next((ln.strip() for ln in t.splitlines() if ln.strip()), "")
        payee = re.split(r"\s*,\s*|\s+(?=[A-ZÄÖÜ][a-zäöü]+strasse\b|\w+strasse\b|\w+weg\b|\w+gasse\b|\w+platz\b|\d)", head)[0].strip(" ,·") or None
        if payee and (len(payee) > 60 or re.search(r"(?i)rechnung|invoice|facture|fattura|mahnung", payee)):
            payee = None
    ref = re.search(r"Referenz\s*\n+\s*([\d ]{10,})", t)
    amt = re.search(r"\bBetrag\s*\n*\s*(\d[\d'’]*\.\d{2})", t) or re.search(r"Total zahlbar[^|\n]*\|\s*([\d'’]+\.\d{2})", t) \
        or re.search(r"Betrag von CHF ([\d'’]+\.\d{2})", t) \
        or re.search(r"\b(?:Total|Gesamttotal|Rechnungsbetrag|Gesamtbetrag|Zu zahlen|Amount due|Total due|Montant(?: total)?|Importo(?: totale)?|Totale)\b"
                     r"[^\n\d]{0,25}?(?:CHF|EUR)?\s*(\d[\d'’]*\.\d{2})", t, re.I)
    cur = re.search(r"Währung\s*\n*\s*(CHF|EUR)", t) or re.search(r"\b(?:Total|Betrag|Amount|Montant|Importo)\b[^\n\d]{0,25}?(CHF|EUR)\b", t, re.I)
    due = re.search(r"(?:zahlbar bis|bis spätestens|payable by|due (?:date|by)|da pagare entro|pagabile entro|payable jusqu'au|échéance)\s*:?\s*(\d\d\.\d\d\.\d{4})", t, re.I)
    info = re.search(r"Zusätzliche Informationen\s*\n+\s*([^\n]{3,80})", t)
    return {"payee": payee, "iban": iban, "reference": re.sub(r"\s+", " ", ref.group(1)).strip() if ref else None,
            "amount": float(re.sub(r"[’']", "", amt.group(1))) if amt else None, "currency": cur.group(1) if cur else "CHF",
            "due": due.group(1) if due else None, "message": info.group(1).strip() if info else None}


PAY_TXT = {
    "en": "I never execute payments. Here is a payment proposal from the bill «{doc}»: {cur} {amount} to {payee}, IBAN {iban}{ref}{due}. "
          "Open it in your e-banking, check the details and confirm the payment yourself.",
    "de": "Ich führe nie Zahlungen aus. Hier ist ein Zahlungsvorschlag aus der Rechnung «{doc}»: {cur} {amount} an {payee}, IBAN {iban}{ref}{due}. "
          "Öffnen Sie ihn im E-Banking, prüfen Sie die Angaben und bestätigen Sie die Zahlung selbst.",
    "it": "Non eseguo mai pagamenti. Ecco una proposta di pagamento dalla fattura «{doc}»: {cur} {amount} a {payee}, IBAN {iban}{ref}{due}. "
          "La apra nell'e-banking, verifichi i dati e confermi lei stessa il pagamento.",
    "fr": "Je n'exécute jamais de paiements. Voici une proposition de paiement tirée de la facture «{doc}»: {cur} {amount} à {payee}, IBAN {iban}{ref}{due}. "
          "Ouvrez-la dans votre e-banking, vérifiez les données et confirmez vous-même le paiement.",
}
REF_TXT = {"en": ", reference {}", "de": ", Referenz {}", "it": ", riferimento {}", "fr": ", référence {}"}
DUE_TXT = {"en": ", payable by {}", "de": ", zahlbar bis {}", "it": ", da pagare entro il {}", "fr": ", payable jusqu'au {}"}


def payment_proposal(docs: list[dict], led, lang: str) -> tuple[str, dict] | None:
    """«Pay this bill for me» with a bill attached: (reply, proposal block) prefilled from the bill's payment part.
    Only for a bill made out to the customer (or their own people); the customer reviews and confirms it in the e-banking."""
    from urllib.parse import urlencode
    for d in reversed(docs):
        p = bill_proposal(d.get("text") or "")
        if not p or not p.get("amount") or not p.get("payee") or not owner(d.get("text") or "", led)["own"]:
            continue
        lang = lang if lang in PAY_TXT else "en"
        amount = f"{p['amount']:.2f}"
        reply = PAY_TXT[lang].format(doc=d.get("filename", "document"), cur=p["currency"], amount=amount, payee=p["payee"], iban=p["iban"],
                                     ref=REF_TXT[lang].format(p["reference"]) if p.get("reference") else "",
                                     due=DUE_TXT[lang].format(p["due"]) if p.get("due") else "")
        # the block is redacted for IBANs by the output layer (assistant/output.py): the IBAN is in the reply text only
        q = {"name": p["payee"], "amount": amount, "currency": p["currency"]}
        if p.get("reference"):
            q["reference"] = p["reference"].replace(" ", "")
        if p.get("message"):
            q["message"] = p["message"]
        block = {"kind": "proposal", "title": "Payment proposal", "pinnable": False, "booking_ids": [],
                 "spec": {"text": f"{p['currency']} {amount} to {p['payee']}" + (f", reference {p['reference']}" if p.get("reference") else "")
                                  + ". The form opens prefilled; check the IBAN against the bill and confirm it yourself.",
                          "deep_link": "/payments/new?" + urlencode(q), "payee": p["payee"],
                          "reference": p.get("reference"), "amount": p["amount"], "currency": p["currency"], "due": p.get("due"),
                          "executed": False}}
        return reply, block
    return None


# ------------------------------------------------------------------------------------------- computed facts
_PCT = re.compile(r"(\d{1,3}(?:[.,]\d+)?)\s?%")
_TOTAL = re.compile(r"(total|gesamt\w*|totale|pauschal\w*|arrangement\w*|reisepreis|package)[^\n]{0,80}?CHF\s?([\d'’ ]+[.,]\d{2})", re.I)


def percent_facts(text: str, ps: list[dict]) -> list[str]:
    """«60 % of the package price»: the model must not guess the CHF amount. For every percentage in the retrieved
    passages and the document's total price, the amount is computed here, so the answer quotes a figure from code."""
    totals = []
    for m in _TOTAL.finditer(text or ""):
        try:
            v = float(re.sub(r"['’ ]", "", m.group(2)).replace(",", "."))
        except ValueError:
            continue
        if v >= 100 and v not in totals:
            totals.append(v)
    if not totals:
        return []
    total = max(totals)
    pcts = []
    for p in ps:
        for m in _PCT.finditer(p.get("text") or ""):
            v = float(m.group(1).replace(",", "."))
            if 0 < v <= 100 and v not in pcts:
                pcts.append(v)
    out = []
    for v in pcts[:8]:
        amt = round(total * v / 100, 2)
        out.append(f"{v:g} % of the total price CHF {total:,.2f} = CHF {amt:,.2f}".replace(",", "'"))
    return out


_DAYS_Q = re.compile(r"(\d{1,3})\s*(days?|tage[n]?|giorni|jours)", re.I)
_SCALE = re.compile(r"(bis|until|up to)\s+(\d+)\s*Tage[^;.]*?CHF\s*([\d'’]+(?:\.\d{2})?)|(\d+)\s*[-–]\s*(\d+)\s*Tage\s*(\d+(?:[.,]\d+)?)\s*%|ab\s+(\d+)\s*Tage[n]?\s*(\d+(?:[.,]\d+)?)\s*%", re.I)


def cancellation_fact(text: str, question: str) -> str | None:
    """«What does it cost if we cancel 20 days before departure?»: the document's cancellation scale applied in code
    (the matching band, its percentage of the total price), so the answer never guesses the band or the amount."""
    m = _DAYS_Q.search(question or "")
    if not m or not re.search(r"cancel|annul|storn|rücktritt|disdic|annuler", question or "", re.I):
        return None
    days = int(m.group(1))
    flat = re.sub(r"\s+", " ", (text or "").replace("|", " "))
    line = next((m_.group(0) for m_ in re.finditer(r"(annullation|annullierung|storno)\w*[^.]{0,40}:[^.]{10,300}", flat, re.I) if _SCALE.search(m_.group(0))), None)
    totals = [float(re.sub(r"['’ ]", "", x.group(1)).replace(",", ".")) for x in re.finditer(r"total.{0,120}?(\d{1,3}(?:['’]\d{3})+\.\d{2}|\d{4,}\.\d{2})", flat, re.I)]
    if not line or not totals:
        return None
    total = max(totals)
    persons = re.search(r"für\s+(\d+)\s+Personen|(\d+)\s+persons", text or "", re.I)
    n = int(next(g for g in persons.groups() if g)) if persons else 1
    for b in _SCALE.finditer(line):
        if b.group(2) and days >= int(b.group(2)):
            per = float(re.sub(r"['’]", "", b.group(3)))
            f_ = lambda x: f"{x:,.2f}".replace(",", "'")
            return f"Cancelling {days} days before departure: rule «{b.group(0).strip()}» → CHF {f_(per)} per person, CHF {f_(per * n)} for {n} persons"
        if b.group(4) and int(b.group(5)) <= days <= int(b.group(4)):
            pct = float(b.group(6).replace(",", "."))
            return (f"Cancelling {days} days before departure: rule «{b.group(0).strip()}» → {pct:g} % of the total price "
                    f"CHF {total:,.2f} = CHF {total * pct / 100:,.2f}").replace(",", "'")
        if b.group(7) and days <= int(b.group(7)):
            pct = float(b.group(8).replace(",", "."))
            return (f"Cancelling {days} days before departure: rule «{b.group(0).strip()}» → {pct:g} % of the total price "
                    f"CHF {total:,.2f} = CHF {total * pct / 100:,.2f}").replace(",", "'")
    return None


def rent_vs_contract(text: str, led, question: str) -> str | None:
    """«Is the rent I pay the same as in my contract?»: the contract's gross rent (Total Bruttomietzins) against the
    standing order to the landlord named in the contract, computed in code."""
    if not re.search(r"\b(rent|miete|mietzins|affitto|loyer)\b", question or "", re.I) or not re.search(
            r"same|match|correct|pay|paid|zahle|bezahle|stimmt|gleich|überein|corrispond|stess|pago|paie|correspond|identique", question or "", re.I):
        return None
    flat = re.sub(r"\s+", " ", (text or "").replace("|", " "))
    m = re.search(r"(total\s+bruttomietzins|bruttomietzins|total\s+mietzins)[^0-9]{0,60}?(\d{1,3}(?:['’]\d{3})*\.\d{2})", flat, re.I)
    if not m:
        return None
    rent = float(re.sub(r"['’]", "", m.group(2)))
    landlord = None
    for so in getattr(led, "standing_orders", []) or []:
        name = so.get("payee_name") or ""
        if name and fold(name).split()[0] in fold(text or "") and so.get("frequency") == "monthly":
            landlord = so
            break
    f_ = lambda x: f"{x:,.2f}".replace(",", "'")
    if not landlord:
        return f"The contract's gross rent is CHF {f_(rent)} per month; I found no monthly standing order to the landlord to compare it with."
    paid = float(landlord.get("amount") or 0)
    if abs(paid - rent) < 0.01:
        return (f"Yes: your monthly standing order to {landlord['payee_name']} is CHF {f_(paid)}, the same as the gross rent in the contract "
                f"(CHF {f_(rent)}).")
    return (f"No: your monthly standing order to {landlord['payee_name']} is CHF {f_(paid)}, the contract's gross rent is CHF {f_(rent)} "
            f"(difference CHF {f_(abs(paid - rent))}).")
