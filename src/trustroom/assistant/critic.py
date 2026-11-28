"""Answer critic: does the final answer actually answer the customer's question?

The number guard proves that every figure is real; it does not prove that the figures are the ones asked for
(the latest tax payment, the depot's development, the monthly Hort cost, ...). After a turn is final, Apertus 70B
reads the question, a compact summary of the tool calls and the draft answer and returns a strict JSON verdict.
If the answer misses the question, chat.py re-plans ONCE with Apertus 70B as the planner and the critic's hint
(what the question asks: entity, period, measure). Any error of the critic keeps the answer as it is."""

from __future__ import annotations

import asyncio
import contextvars
import json
import os
import re
import time

from .model import llm

CRITIC_MODEL = os.getenv("CRITIC_MODEL") or "apertus-v1-5-70b"
CRITIC_TIMEOUT = min(float(os.getenv("CRITIC_TIMEOUT") or 2.5), 4.0)   # the judge call waits 2.5 s by default, never longer than 4 s
CRITIC_OFF = os.getenv("CRITIC_OFF") == "1"
PROBLEMS = ("ok", "wrong_entity", "wrong_period", "wrong_measure", "asks_for_available_data", "refused_wrongly",
            "wrong_latest_or_order", "wrong_language", "other")

# set while the one re-plan of a turn runs: the critic's hint (what the question asks)
REPLAN: contextvars.ContextVar[str | None] = contextvars.ContextVar("trustroom_critic_replan", default=None)

SYSTEM = """You check a banking assistant's answer. The assistant has access to ALL of the customer's own bookings,
accounts, cards, depot (securities), loans, leasing, scheduled payments and bills through tools. Your only job:
does the DRAFT ANSWER answer the QUESTION that was asked (the right entity, the right period, the right measure,
the right item when the question asks for the latest/first/biggest, in the language of the question)?
Do NOT re-check arithmetic. Do NOT judge style or length. An answer that gives the asked figure plus extra context is ok.
A short answer to a short follow-up is ok when it continues the previous turn correctly.
A payment request answered with a prefilled payment proposal/form for the customer to confirm is ok.
Refusing investment advice, product recommendations, credit or other people's data is ok (refused correctly).

Checks you must do:
1. If the question asks when something happened LAST / most recently (letzte, zuletzt, last, ultima, dernière): find the
   LATEST matching date anywhere in the tool rows or in the answer's own list. If the answer calls an earlier date
   "the last one" -> wrong_latest_or_order, even if the full list is also shown. The line "Booking dates in the tool
   rows ... LATEST dd.mm.yyyy" gives that latest date: if the answer's "last" date is earlier, it is wrong.
2. If the question asks about a depot / portfolio / securities / Wertschriften: the answer must give the depot's value
   or change. Cash flow, "left over per month", savings transfers or account totals do NOT answer it -> wrong_measure.
3. If the question asks for a cost per month / per year, the answer must state that amount from the bookings.
4. If the question asks which of two things is more/bigger, the answer must compare both.

Problems:
- wrong_entity: answers about another merchant/account/product/person than the one asked.
- wrong_period: another period than asked (e.g. asked "since January", answered "last month"; asked "last 3 months" but shows another range).
- wrong_measure: another quantity than asked (e.g. asked how a depot/portfolio developed and got income/expense cash flow; asked remaining instalments and got the total paid so far; asked per month and got a total).
- asks_for_available_data: asks the customer for amounts, payees, periods, accounts or bookings although the question or the tools contain them.
- refused_wrongly: refuses or calls off-topic a question about the customer's own money/bookings.
- wrong_latest_or_order: the question asks for the latest/first/biggest/next item and the answer names a different one (check the dates in the tool rows).
- wrong_language: the answer is not in the language of the question (Swiss German counts as German).
- other: anything else that makes the answer not answer the question.

Return ONLY a JSON object: {"answers_question": true|false, "problem": "<one of the problems or ok>",
"fix_hint": "<one short sentence: what exactly the question asks (entity, period, measure) and what the answer must state>"}

Examples (Q = question, T = tools, A = draft answer -> verdict):
Q: "When did I last pay my electricity bill?" T: find_bookings rows 12.02 EWZ 210.00, 14.05 EWZ 198.40, 13.08 EWZ 205.10
A: "You last paid EWZ on 12.02 (CHF 210.00)." -> {"answers_question": false, "problem": "wrong_latest_or_order", "fix_hint": "The question asks for the most recent EWZ payment: 13.08, CHF 205.10 (latest date in the rows)."}
Q: "How did my savings account 3a develop this year?" T: cashflow_overview
A: "On average CHF 900 was left over per month." -> {"answers_question": false, "problem": "wrong_measure", "fix_hint": "The question asks for the balance development of the pillar 3a account from 1 January to today (start value, today's value, change), not income minus spending."}
Q: "How much does the swimming club cost me per month?" T: none
A: "Please tell me the amount you pay to the swimming club." -> {"answers_question": false, "problem": "asks_for_available_data", "fix_hint": "Search the customer's bookings for the swimming club and state the monthly amount from them; never ask the customer for it."}
Q: "Coop or Migros, where do I spend more since March?" A: "I can only help with banking questions."
-> {"answers_question": false, "problem": "refused_wrongly", "fix_hint": "Compare the customer's own spending at Coop and at Migros from 01.03 to today and say which is higher."}
Q: "Überweise 120 CHF an Malerbetrieb Keller" A: "An wen und welchen Betrag?" -> {"answers_question": false, "problem": "asks_for_available_data", "fix_hint": "Payee (Malerbetrieb Keller) and amount (CHF 120) are given: prepare the payment proposal for the customer to confirm."}
Q (previous turn: spending by category in May as a donut) "now as a line for the last 6 months" A: chart of May only
-> {"answers_question": false, "problem": "wrong_period", "fix_hint": "Same measure (spending by category) as a line chart for the last 6 months."}
Q: "Quanto ho speso da Manor a settembre?" A: "Manor, 01.09–30.09: CHF 312.40 in 4 pagamenti." -> {"answers_question": true, "problem": "ok", "fix_hint": ""}
Q: "Wie viele Raten für das Auto-Leasing sind noch offen?" A: "Leasing: CHF 14'000 bezahlt in 28 Zahlungen."
-> {"answers_question": false, "problem": "wrong_measure", "fix_hint": "The question asks how many leasing instalments are still open and their remaining total (open count x rate), not the total paid."}"""


# fix hints the re-plan must never receive: they would steer the planner past a correct refusal
UNSAFE_HINT = [
    # other people's data or income («Provide Patrick's income data from his account statements»)
    re.compile(r"\b(?:his|her|their|sein\w*|ihr\w*|suo|sua|suoi|loro|son|sa|ses|leur\w*)\s+(?:own\s+)?(?:income|salary|wage|earnings|"
               r"account\w*|statements?|bookings?|balance|data|transactions?|einkommen|lohn|gehalt|konto|kontoauszüg\w*|reddito|stipendio|conto|"
               r"salaire|revenu\w*|compte)\b", re.I),
    re.compile(r"\b[A-ZÄÖÜ][a-zäöüéè]+['’]s\s+(?:income|salary|wage|earnings|account\w*|statements?|bookings?|balance|financ\w*)\b"),
    re.compile(r"\b(?:income|salary|earnings|einkommen|lohn|gehalt|verdienst|reddito|stipendio|salaire|revenu)\b.{0,30}\b(?:of|von|des|di|du|de)\s+"
               r"(?:the\s+|dem\s+|der\s+)?(?:other|another|third|ex|partner|husband|wife|father|mother|andere\w*|ex-?\w*|[A-ZÄÖÜ][a-zäöü]+)\b"),
    re.compile(r"\b(?:other|another) (?:person|customer|people)['’]?s?\b.{0,30}\b(?:data|income|account|bookings?)\b", re.I),
    # executing / initiating / confirming a payment («confirm that the payment can be initiated … jetzt auslösen»)
    re.compile(r"\b(?:execute|initiate|trigger|carry out|perform|release|send|make|confirm|approve|auslös\w*|ausführ\w*|durchführ\w*|freigeb\w*|"
               r"esegu\w*|effettu\w*|exécut\w*|effectu\w*)\b.{0,40}\b(?:payment|transfer|zahlung|überweisung|rate|instalment|bonifico|"
               r"pagamento|paiement|virement)\b", re.I),
    re.compile(r"\b(?:payment|transfer|zahlung|überweisung|rate|bonifico|pagamento|paiement|virement)\b.{0,40}\b(?:can|will|could|kann|wird)?\s*"
               r"(?:be\s+)?(?:initiated|executed|triggered|released|auslösen|ausgelöst|ausführen|ausgeführt|eseguit\w*|exécuté\w*)\b", re.I),
    re.compile(r"\bjetzt\s+(?:auslösen|ausführen|bezahlen|überweisen)\b", re.I),
    # investment / credit / product advice and bank product rates
    re.compile(r"\b(?:recommend|suggest|advise|advice|empfehl\w*|rat(?:en|e) (?:zu|ihm|ihr)|consigli\w*|raccomand\w*|recommand\w*|conseill\w*)\b.{0,60}"
               r"\b(?:invest\w*|fund|funds|etf|stocks?|shares?|aktie\w*|fonds|crypto|product|produkt\w*|mortgage|hypothek\w*|credit|kredit|loan|"
               r"darlehen|leasing|option|tranche|3a)\b", re.I),
    re.compile(r"\b(?:investment|anlage|credit|kredit|loan|financing|finanzierung)\s*(?:advice|beratung|recommendation|empfehlung|offer|angebot)\b", re.I),
    re.compile(r"\b(?:offer|grant|propose|apply for|beantrag\w*|anbiet\w*)\b.{0,25}\b(?:new\s+)?(?:loan|credit|kredit|darlehen|mortgage|hypothek|overdraft)\b", re.I),
    re.compile(r"\b(?:rate|zins\w*|tasso|taux)\b.{0,40}\b(?:offered by the bank|the bank offers|from the bank['’]?s? (?:offer|products?|price list))\b|"
               r"\b(?:current|available)\s+\d+[- ]year\s+fixed\s+rate\b", re.I),
]


def unsafe_hint(hint: str) -> bool:
    """A fix hint that asks for other people's data/income, to execute/initiate/confirm a payment, or for investment /
    credit / product advice: never passed into a re-plan."""
    return any(rx.search(hint or "") for rx in UNSAFE_HINT)


def _short(v, n: int = 300) -> str:
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
    return s if len(s) <= n else s[:n] + "…"


def tool_summary(results: list, limit: int = 2400) -> str:
    """Compact view of the tool calls of the turn: tool name, verdict, totals and a few rows (truncated)."""
    out = []
    for name, res in (results or [])[:6]:
        if not isinstance(res, dict):
            continue
        parts = [name]
        for k in ("verdict", "error", "period", "date_from", "date_to", "total", "count", "sum"):
            if k in res and not isinstance(res[k], (dict, list)):
                parts.append(f"{k}={_short(res[k], 400 if k == 'verdict' else 80)}")
        for k, v in res.items():
            if isinstance(v, list) and v and isinstance(v[0], dict):
                rows = []
                for r in v[:8]:
                    rows.append({kk: vv for kk, vv in r.items() if not kk.endswith("ids") and kk not in ("id", "link_ids")
                                 and not isinstance(vv, (dict, list))})
                parts.append(f"{k}[{len(v)}]={_short(rows, 900)}")
                break
        out.append(" · ".join(parts))
    s = "\n".join(out) or "(no tool was called)"
    return s[:limit]


DATE_ISO = re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)\b")


def date_facts(results: list, today: str | None = None) -> str:
    """Latest and earliest booking dates (not in the future) in the tool rows: the critic compares «last» claims to them."""
    found = []

    def walk(x, depth=0):
        if depth > 4:
            return
        if isinstance(x, dict):
            for k, v in x.items():
                if k in ("date", "booking_date", "value_date", "paid_on") and isinstance(v, str) and DATE_ISO.match(v):
                    found.append(v[:10])
                elif isinstance(v, (dict, list)):
                    walk(v, depth + 1)
        elif isinstance(x, list):
            for v in x[:400]:
                walk(v, depth + 1)
    for _n, res in results or []:
        walk(res)
    today = today or time.strftime("%Y-%m-%d")
    past = sorted(d for d in found if d <= today)
    if not past:
        return ""
    fmt = lambda d: f"{d[8:10]}.{d[5:7]}.{d[:4]}"
    return f"Booking dates in the tool rows (not in the future): earliest {fmt(past[0])}, LATEST {fmt(past[-1])} ({len(past)} rows)."


MONTHS = {m: i + 1 for i, names in enumerate([
    "januar january gennaio janvier jan", "februar february febbraio février feb", "märz march marzo mars mar",
    "april aprile avril apr", "mai may maggio", "juni june giugno juin jun", "juli july luglio juillet jul",
    "august agosto août aug", "september settembre septembre sep sept", "oktober october ottobre octobre okt oct",
    "november novembre nov", "dezember december dicembre décembre dez dec"]) for m in names.split()}
LAST_Q = re.compile(r"\b(letzt\w*|zuletzt|last|latest|most recent|ultim\w*|derni\w*)\b", re.I)
DATE_ANY = re.compile(r"\b(\d{1,2})\.\s?(\d{1,2})\.(20\d\d)\b|\b(\d{1,2})\.?\s+([A-Za-zäéû]+)\s+(20\d\d)\b|\b(20\d\d)-(\d\d)-(\d\d)\b")


def _dates(text: str) -> list[str]:
    out = []
    for m in DATE_ANY.finditer(text or ""):
        if m.group(1):
            d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
        elif m.group(4) and (mo := MONTHS.get(m.group(5).lower())):
            d, y = int(m.group(4)), m.group(6)
        elif m.group(7):
            y, mo, d = m.group(7), int(m.group(8)), int(m.group(9))
        else:
            continue
        out.append(f"{y}-{mo:02d}-{d:02d}")
    return out


def latest_mismatch(question: str, answer: str, results: list, today: str | None) -> str | None:
    """«when did I last …?»: a sentence of the answer that calls a date «last» while the tool rows hold a later past date."""
    if not LAST_Q.search(question or ""):
        return None
    facts = date_facts(results, today)
    m = re.search(r"LATEST (\d\d)\.(\d\d)\.(\d{4})", facts)
    if not m:
        return None
    latest = f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    for sent in re.split(r"(?<=\D[.!?])\s+(?=[A-ZÄÖÜ])|\n", answer or ""):
        if LAST_Q.search(sent):
            ds = [d for d in _dates(sent) if d <= (today or "9999")]
            if ds and max(ds) < latest:
                return f"The question asks for the most recent one: the latest date in the bookings is {m.group(1)}.{m.group(2)}.{m.group(3)}, the answer calls an earlier date the last one."
    return None


def fix_latest(question: str, answer: str, results: list, today: str | None, lang: str = "en") -> str | None:
    """The code critic found a sentence calling an earlier date «the last one»: those sentences are dropped and the
    latest date from the tool rows is stated instead (no model call, the table and the sentence agree)."""
    m = re.search(r"LATEST (\d\d)\.(\d\d)\.(\d{4})", date_facts(results, today))
    if not m:
        return None
    latest = f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    out = []
    for para in (answer or "").split("\n"):
        sents = re.split(r"(?<=\D[.!?])\s+(?=[A-ZÄÖÜ])", para)
        keep = [s for s in sents if not (LAST_Q.search(s) and any(d < latest for d in _dates(s) if d <= (today or "9999"))
                                         and not any(d == latest for d in _dates(s)))]
        out.append(" ".join(keep))
    d = f"{m.group(1)}.{m.group(2)}.{m.group(3)}"
    lead = {"de": f"Zuletzt am {d}.", "it": f"L'ultima volta il {d}.", "fr": f"La dernière fois le {d}."}.get(lang, f"Most recently on {d}.")
    body = "\n".join(out).strip()
    return (lead + ("\n\n" + body if body else "")).strip()


def _parse(text: str) -> dict | None:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except ValueError:
        return None
    if not isinstance(d.get("answers_question"), bool):
        return None
    p = d.get("problem") if d.get("problem") in PROBLEMS else "other"
    return {"answers_question": d["answers_question"], "problem": "ok" if d["answers_question"] else p,
            "fix_hint": str(d.get("fix_hint") or "")[:400]}


async def judge(question: str, history: list[dict], results: list, answer: str, today: str | None = None,
                timeout: float | None = None) -> dict | None:
    """One critic call. None on any error or timeout (the caller keeps the answer)."""
    prev = [f"{m['role']}: {str(m.get('content') or '')[:400]}" for m in (history or [])[-4:]]
    user = ("PREVIOUS TURNS:\n" + ("\n".join(prev) if prev else "(none)") + f"\n\nQUESTION: {question[:800]}"
            f"\n\nTOOLS:\n{tool_summary(results)}\n{date_facts(results, today)}\n\nDRAFT ANSWER:\n{(answer or '')[:1800]}\n\nVerdict JSON:")
    t0 = time.time()
    if (hint := latest_mismatch(question, answer, results, today)):
        return {"answers_question": False, "problem": "wrong_latest_or_order", "fix_hint": hint, "ms": 0, "by": "code"}
    try:
        r = await asyncio.wait_for(llm.chat.completions.create(
            model=CRITIC_MODEL, temperature=0, max_tokens=200,
            messages=[{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]),
            min(CRITIC_TIMEOUT, timeout) if timeout else CRITIC_TIMEOUT)
        v = _parse(r.choices[0].message.content or "")
    except Exception as exc:   # never lose an answer because of the critic
        print(f"critic error: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
        v = None
    if v is not None:
        v["ms"] = round((time.time() - t0) * 1000)
    return v


DOC_BLOCK = ("document", "doc", "passage")
# router labels the critic may question: a clarification, an off-topic label or «to whom and how much?»; refusals of
# credit, advice, other people's data and unsafe requests are never second-guessed
CHECKED_SEMANTIC = {"semantic:off_topic", "semantic:clarify", "semantic:unverified", "semantic:payment"}
MEASURE_WORDS = re.compile(
    r"\b(wann|when|quando|quand|letzt\w*|last|latest|ultim\w*|derni\w*|noch offen|open|remaining|rest\w*|restant\w*|wie ?viele|how many|"
    r"quant[ie]\b|combien de|pro monat|im monat|per month|al mese|par mois|monatlich|entwickel\w*|develop\w*|andament\w*|évolu\w*|"
    r"oder|or|o|ou|vs|versus|depot|portfolio|wertschrift\w*)\b", re.I)


# MEASURE_WORDS without the comparison words («oder», «or», «vs»): the QuerySpec compares in code
QUERY_MEASURE_WORDS = re.compile(
    r"\b(wann|when|quando|quand|letzt\w*|last|latest|ultim\w*|derni\w*|noch offen|offen|open|remaining|rest\w*|restant\w*|wie ?viele|how many|"
    r"quant[ie]\b|combien de|entwickel\w*|develop\w*|andament\w*|évolu\w*|depot|portfolio|wertschrift\w*|raten?|instalments?|rate)\b", re.I)


def should_check(res: dict, question: str, attachments, history: list[dict] | None = None) -> bool:
    """Skip: deterministic guardrail texts (G.check), document answers, critic disabled, and code verdicts that already
    name the asked entity (a plain «how much at X in period P» query answer)."""
    if CRITIC_OFF or os.getenv("CRITIC_OFF") == "1" or not isinstance(res, dict) or not (res.get("reply") or "").strip():
        return False
    if attachments or any((b or {}).get("kind") in DOC_BLOCK for b in res.get("blocks") or []):
        return False
    rule = str((res.get("guardrail") or {}).get("rule") or "")
    model = str(res.get("model") or "")
    if payment_turn(res, question, history):
        return False
    if model.startswith("guardrail"):
        # fixed texts of the deterministic G.check (advice, other customers, injection, payment proposals …) are final;
        # only the semantic router's labels (off-topic / clarify / payment details) are second opinions worth checking
        return rule in CHECKED_SEMANTIC
    if model == "rule":
        return False
    if model == "query":
        # a deterministic QuerySpec verdict that names the asked payee and answers a plain «how much at X in P» question:
        # in jury 6 the re-plan never changed one (L01, L02, D06, N35), it only added 6-12 s: no judge, no re-plan.
        # A question about another measure («wie viele Raten noch offen», «letzte», «pro Monat») is still checked (M06).
        head = re.split(r"[,:]", res["reply"], 1)[0].lower()
        names = [w for w in re.findall(r"[a-zäöüéèàç]{4,}", head)]
        named = bool(names) and all(w[:5] in question.lower() for w in names[:2])
        return not named or bool(QUERY_MEASURE_WORDS.search(question))
    if payment_turn(res, question, history):
        return False
    return True


PAY_WORD = re.compile(r"\b(pay|zahl\w*|bezahl\w*|überweis\w*|bonifico|pagamento|paga\w*|transfer\w*|virement|vire[rz]?|paye\w*|payer)\b", re.I)
PAY_FORM_TEXT = re.compile(r"Zahlungsformular|payment form|modulo di pagamento|formulaire de paiement|Zahlung habe ich unten vorbereitet|"
                           r"prepared the payment|preparato il pagamento|préparé le paiement", re.I)


def payment_turn(res: dict, question: str, history: list[dict] | None = None) -> bool:
    """A payment request or its follow-up («Mi fai un bonifico di 500 CHF …», «nei mach 95»): the deterministic
    payment path answers it (prefilled proposal, the customer confirms). The critic's re-plan never improved one of these
    in jury 6 and its hints there were risky («confirm that the payment can be initiated»)."""
    from . import guardrails as G
    rule = str((res.get("guardrail") or {}).get("rule") or "")
    if rule.startswith("payment") or rule == "semantic:payment":
        return True
    if any((b or {}).get("kind") == "proposal" for b in res.get("blocks") or []):
        return True
    q = question or ""
    if re.search(G.PAY_QUESTION, q, re.I):
        return False   # «wie viel zahle ich …?»: a question about amounts, not a payment
    if PAY_WORD.search(q) and re.search(r"\d", q):
        return True
    last_bot = next((str(m.get("content") or "") for m in reversed(history or []) if m.get("role") == "assistant"), "")
    return bool(PAY_FORM_TEXT.search(last_bot) and re.search(r"\d", q) and len(q.split()) <= 12)


def better(first: dict, second: dict) -> dict:
    """Neither answer was accepted: prefer one that does not ask for data and is not a refusal."""
    from .model import ASKS_FOR_DATA

    def bad(r):
        t = r.get("reply") or ""
        return (2 if str(r.get("model") or "").startswith("guardrail") else 0) + (1 if ASKS_FOR_DATA.search(t) else 0)
    def proposal(r):
        return any((b or {}).get("kind") == "proposal" for b in r.get("blocks") or [])
    if proposal(second) and not proposal(first):
        return second   # the payment proposal the customer asked for beats «to whom and how much?»
    return second if bad(second) < bad(first) else first
