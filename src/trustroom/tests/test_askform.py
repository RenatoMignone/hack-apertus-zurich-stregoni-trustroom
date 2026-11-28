"""Clarification forms («ask_form» blocks): the helper, and the places that already ask for missing details emit one
(afford without a cost, payment without payee/amount, a period the code cannot read). No network, no model."""

import asyncio
import re
from types import SimpleNamespace

from trustroom.assistant import askform as AFORM
from trustroom.assistant import chat as C
from trustroom.assistant import guardrails as G
from trustroom.assistant.output import checked_blocks
from trustroom.tools import affordability as AF

from trustroom.tests.test_afford_goal import ledger

IDENT = SimpleNamespace(customer={"customer_id": "CUST-T"}, own_ibans=set(), accounts=[], loans=[], entries=[])


def _forms(blocks):
    return [b for b in blocks if b.get("type") == "ask_form"]


def _fill(template: str, vals: dict) -> str:
    """The page's template filling (index.html afFill), for the tests: {a|b} first non-empty, [..] dropped when empty."""
    one = lambda n: next((vals.get(x.strip()) for x in n.split("|") if vals.get(x.strip())), "")
    t = re.sub(r"\[([^\[\]]*)\]", lambda m: re.sub(r"\{([^}]+)\}", lambda k: one(k.group(1)), m.group(1))
               if all(one(n) for n in re.findall(r"\{([^}]+)\}", m.group(1))) else "", template)
    return re.sub(r"\{([^}]+)\}", lambda k: one(k.group(1)), t)


def test_helper_contract_and_cleaning():
    b = AFORM.ask_form("de", "Wie viel?", [
        AFORM.field("amount", "money", "de", required=True),
        {"name": "date", "kind": "month"},
        {"name": "bad name", "kind": "text"},           # unsafe name: dropped
        {"name": "x", "kind": "slider"},                 # unknown kind: dropped
        {"name": "unused", "kind": "text"},              # not in the template: dropped
        {"name": "choice", "kind": "choice", "options": []},   # a choice without options: dropped
    ], "Prüfen", "Es kostet CHF {amount}[ bis {date}].")
    assert b["type"] == "ask_form" and re.fullmatch(r"[0-9a-f]{10}", b["id"]) and b["lang"] == "de"
    assert [f["name"] for f in b["fields"]] == ["amount", "date"]
    amt = b["fields"][0]
    assert amt == {"name": "amount", "label": "Betrag", "kind": "money", "required": True, "currency": "CHF", "placeholder": "z. B. 9'000"}
    assert b["fields"][1]["label"] == "Datum" and b["fields"][1]["required"] is False   # common label in the language
    assert b["submit"] == "Prüfen" and b["template"] == "Es kostet CHF {amount}[ bis {date}]."
    assert AFORM.is_ask_form(b)
    # labels in every language, unknown language → English
    for lg, lbl in (("en", "Payee"), ("de", "Empfänger"), ("it", "Beneficiario"), ("fr", "Bénéficiaire"), ("xx", "Payee")):
        assert AFORM.field_label("payee", lg) == lbl


def test_checked_blocks_keeps_ask_form():
    b = AFORM.afford_form("en")
    assert checked_blocks([b, {"type": "ask_form"}]) == [b]   # a malformed one is dropped


def test_afford_form_and_follow_up_text():
    for lg in ("en", "de", "it", "fr"):
        b = AFORM.afford_form(lg)
        assert [(f["name"], f["kind"], f["required"]) for f in b["fields"]] == [("amount", "money", True), ("date", "month", False)]
        msg = _fill(b["template"], {"amount": "600", "date": "January 2027"})
        assert "600" in msg and "2027" in msg and AF.cost_in(msg) == 600 and AF.AFFORD_Q.search(msg), msg
        assert "{" not in _fill(b["template"], {"amount": "600"}) and "2027" not in _fill(b["template"], {"amount": "600"})


def test_afford_without_cost_emits_the_form(monkeypatch):
    async def led(token, ctx):
        return ledger()
    monkeypatch.setattr(C, "authorized_ledger", led)
    monkeypatch.setattr(AF, "find_goal_document", lambda led, cid, q: None)
    monkeypatch.setattr(C.store, "add_message", lambda *a, **k: 1)
    monkeypatch.setattr(C.trace, "record", lambda *a, **k: None)
    d = {"action": "allow", "rule": "allow", "reason": "", "lang": "en"}
    out = asyncio.run(C.afford_rule_answer("t", {}, "CUST-T", 1, "Can I afford a weekend in Paris?", "en", "", d, 0.0))
    assert out["reply"].startswith("How much would it cost")          # the text question stays (voice, screen readers)
    (form,) = _forms(out["blocks"])
    assert [f["name"] for f in form["fields"]] == ["amount", "date"]
    # a cut-off fragment is asked to be completed in words: no form
    frag = asyncio.run(C.afford_rule_answer("t", {}, "CUST-T", 1, "and I need", "en", "", d, 0.0))
    assert frag and not _forms(frag["blocks"])


def test_payment_missing_details_emits_the_form():
    for q, lg in (("Pay Lina", "en"), ("Zahle Lina", "de")):
        d = G.check(q, IDENT, semantic_scope=True)
        assert d["rule"] == "payment:missing-details" and d["reply_text"] == G.T["payment_details"][d["lang"]]
        (form,) = _forms(d["blocks"])
        assert [(f["name"], f["kind"], f["required"]) for f in form["fields"]] == [("payee", "text", True), ("amount", "money", True), ("date", "date", False)]
    r = C.scope_reply("payment", "it")   # the router's «payment» without details
    assert r["reply_text"].startswith("A chi e per quale importo") and _forms(r["blocks"])
    assert C.scope_reply("clarify", "en")["blocks"] == []


def test_payment_form_message_becomes_the_payment():
    for lg in ("en", "de", "it", "fr"):
        b = AFORM.payment_form(lg)
        msg = _fill(b["template"], {"payee": "Lina Meier", "amount": "1'200", "date": "15.12.2026"})
        asked = G.T["payment_details"][lg]
        pending = C.payment_followup(msg, [{"role": "user", "content": "Pay"}, {"role": "assistant", "content": asked}])
        assert pending and "1200.00" in pending and pending.rstrip().endswith("Lina Meier"), (lg, msg, pending)
        d = G.check(pending, IDENT, semantic_scope=True)
        assert d["action"] == "redirect" and d["rule"].startswith("payment:") and d["lang"] == lg, (lg, pending, d)
    # payee known, amount missing: only the amount
    b = AFORM.payment_form("de", "Lina Meier")
    assert [f["name"] for f in b["fields"]] == ["amount"] and "Lina Meier" in b["title"]


def test_period_form_rewrites_the_question():
    b = AFORM.period_form("de", "Wie viel habe ich sit Augstä für Lebensmittel ausgegeben?", "augstä")
    assert b["template"] == "Wie viel habe ich {period|month} für Lebensmittel ausgegeben?"
    assert b["fields"][0]["options"] == AFORM.PERIODS["de"] and b["fields"][1] == {
        "name": "month", "label": "Oder ein bestimmter Monat", "kind": "month", "required": False, "past": True}
    assert _fill(b["template"], {"period": "letzten Monat"}) == "Wie viel habe ich letzten Monat für Lebensmittel ausgegeben?"
    assert _fill(b["template"], {"month": "August 2026"}) == "Wie viel habe ich August 2026 für Lebensmittel ausgegeben?"
    b = AFORM.period_form("en", "How much did I spend on groceries?", None)
    assert b["template"] == "How much did I spend on groceries – {period|month}?"
    # braces in the customer's question never become placeholders
    assert "{x}" not in AFORM.period_form("en", "spent {x} since Setmber", "setmber")["template"]
