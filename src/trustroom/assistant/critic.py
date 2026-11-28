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
CRITIC_TIMEOUT = float(os.getenv("CRITIC_TIMEOUT") or 8)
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
   "the last one" -> wrong_latest_or_order, even if the full list is also shown.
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


async def judge(question: str, history: list[dict], results: list, answer: str) -> dict | None:
    """One critic call. None on any error or timeout (the caller keeps the answer)."""
    prev = [f"{m['role']}: {str(m.get('content') or '')[:400]}" for m in (history or [])[-4:]]
    user = ("PREVIOUS TURNS:\n" + ("\n".join(prev) if prev else "(none)") + f"\n\nQUESTION: {question[:800]}"
            f"\n\nTOOLS:\n{tool_summary(results)}\n\nDRAFT ANSWER:\n{(answer or '')[:1800]}\n\nVerdict JSON:")
    t0 = time.time()
    try:
        r = await asyncio.wait_for(llm.chat.completions.create(
            model=CRITIC_MODEL, temperature=0, max_tokens=200,
            messages=[{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]), CRITIC_TIMEOUT)
        v = _parse(r.choices[0].message.content or "")
    except Exception as exc:   # never lose an answer because of the critic
        print(f"critic error: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
        v = None
    if v is not None:
        v["ms"] = round((time.time() - t0) * 1000)
    return v


DOC_BLOCK = ("document", "doc", "passage")
MEASURE_WORDS = re.compile(
    r"\b(wann|when|quando|quand|letzt\w*|last|latest|ultim\w*|derni\w*|noch offen|open|remaining|rest\w*|restant\w*|wie ?viele|how many|"
    r"quant[ie]\b|combien de|pro monat|im monat|per month|al mese|par mois|monatlich|entwickel\w*|develop\w*|andament\w*|évolu\w*|"
    r"oder|or|o|ou|vs|versus|depot|portfolio|wertschrift\w*)\b", re.I)


def should_check(res: dict, question: str, attachments) -> bool:
    """Skip: deterministic guardrail texts (G.check), document answers, critic disabled, and code verdicts that already
    name the asked entity (a plain «how much at X in period P» query answer)."""
    if CRITIC_OFF or os.getenv("CRITIC_OFF") == "1" or not isinstance(res, dict) or not (res.get("reply") or "").strip():
        return False
    if attachments or any((b or {}).get("kind") in DOC_BLOCK for b in res.get("blocks") or []):
        return False
    rule = str((res.get("guardrail") or {}).get("rule") or "")
    model = str(res.get("model") or "")
    if model.startswith("guardrail"):
        # fixed texts of the deterministic G.check (advice, other customers, injection, payment proposals …) are final;
        # only the semantic router's labels (off-topic / clarify / payment details) are second opinions worth checking
        return rule.startswith("semantic:")
    if model == "rule":
        return False
    if model == "query":
        head = re.split(r"[,:]", res["reply"], 1)[0].lower()
        names = [w for w in re.findall(r"[a-zäöüéèàç]{4,}", head)]
        named = bool(names) and all(w[:5] in question.lower() for w in names[:2])
        return not named or bool(MEASURE_WORDS.search(question))
    return True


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
