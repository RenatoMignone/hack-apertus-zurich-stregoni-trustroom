"""Engine tests: our calculation tools vs. the ground truth computed from the seed CSVs. No language model involved.

Each test runs one TrustRoom tool in code (exactly what the app runs after the model picked it) on the live
banking API and compares the figure with src/eval/ground_truth.json. If this fails, the bug is in our maths or
our data definitions, not in the model.

Needs: the banking API on http://localhost:8000 (bash src/start-demo.sh). Run from the repo root:
    src/trustroom/.venv/Scripts/python -m pytest src/eval/test_engine.py -q        (Windows)
    src/trustroom/.venv/bin/python -m pytest src/eval/test_engine.py -q            (macOS/Linux)
After changing a definition in ground_truth.py, regenerate the JSON first:
    python src/eval/ground_truth.py --json src/eval/ground_truth.json
"""

import asyncio
import json
import os
import sys
import urllib.request
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SRC))
BANK = os.getenv("BANKING_API_URL", "http://localhost:8000/api")
os.environ.setdefault("BANKING_API_URL", BANK)
TODAY = "2026-11-27"
GT = json.loads((Path(__file__).parent / "ground_truth.json").read_text(encoding="utf-8"))
PERSONAS = ["lukas", "jana", "daniela", "marco"]
OCT = {"date_from": "2026-10-01", "date_to": "2026-10-31"}
CENT = 0.01            # exact figures: we compute in centimes, so there is no rounding excuse
DEFINITION_TOL = 300   # monthly spending: the spending definition still differs a little (see README)


def _api_up() -> bool:
    try:
        urllib.request.urlopen(BANK.rsplit("/api", 1)[0] + "/api/system/info", timeout=3)
        return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _api_up(), reason=f"banking API not reachable at {BANK} (start it with src/start-demo.sh)")

if _api_up():
    from trustroom.banking.ledger import ledger_for
    from trustroom.tools.execution import run_tool

_LEDGERS: dict = {}


def ledger(persona: str):
    if persona not in _LEDGERS:
        req = urllib.request.Request(f"{BANK}/auth/login", json.dumps({"username": persona, "password": f"{persona}2026"}).encode(),
                                     {"Content-Type": "application/json"})
        token = json.load(urllib.request.urlopen(req))["token"]
        _LEDGERS[persona] = asyncio.run(ledger_for(token, TODAY))
    return _LEDGERS[persona]


def run(persona: str, tool: str, **args) -> tuple[dict, list[dict]]:
    return run_tool(ledger(persona), tool, args)


def chf(text: str) -> str:
    return text.replace("'", "").replace(",", "")


# ------------------------------------------------------------------------------- A. core questions, every persona

@pytest.mark.parametrize("persona", PERSONAS)
def test_online_shops_last_month(persona):
    r, _ = run(persona, "online_shopping", **OCT)
    expected = GT[persona]["A1_online_shops_oct_2026"]["value"]
    net = round(r["total"] - r["refunds"], 2)
    assert net == pytest.approx(expected, abs=CENT), f"engine {r['total']} − refunds {r['refunds']} = {net}, ground truth {expected}; shops: {r['shops']}"


@pytest.mark.parametrize("persona", PERSONAS)
def test_rent_last_3_months(persona):
    r, _ = run(persona, "rent_check")
    gt = GT[persona]["A2_rent_last_3_months"]
    if gt["value"] is None:   # owns the home: the answer must say there is no rent
        assert r.get("rent_payments_found") == 0, r["verdict"]
        return
    for m in gt["months"].values():
        d = m["date"]
        assert f"{d[8:10]}.{d[5:7]}.{d[:4]}" in r["verdict"], f"rent paid on {d} missing: {r['verdict']}"
        assert f"{m['amount']:.2f}" in chf(r["verdict"]), f"rent amount {m['amount']} missing: {r['verdict']}"


@pytest.mark.parametrize("persona", PERSONAS)
def test_monthly_spending_last_6_months(persona):
    r, _ = run(persona, "monthly_spending_chart", months=6)
    got = {m["month"]: m["spending"] for m in r["months"]}
    want = {k: v["value"] for k, v in GT[persona]["A3_monthly_spending_may_oct_2026"]["series"].items()}
    assert sorted(got) == sorted(want), f"months shown {sorted(got)}, expected {sorted(want)}"
    off = {m: round(got[m] - want[m], 2) for m in want if abs(got[m] - want[m]) > DEFINITION_TOL}
    assert not off, f"months more than CHF {DEFINITION_TOL} off (engine − truth): {off}"


@pytest.mark.parametrize("persona", PERSONAS)
def test_upcoming_payments_30_days(persona):
    r, _ = run(persona, "get_upcoming_payments", date_from=TODAY, date_to="2026-12-26")
    gt = GT[persona]["A4_upcoming_30_days"]
    assert r["count"] == gt["count"]
    assert r["total"] == pytest.approx(gt["total"], abs=CENT)


# ------------------------------------------------------------------------------- card purchases and merchants

@pytest.mark.parametrize("persona", PERSONAS)
def test_credit_card_last_month(persona):
    r, _ = run(persona, "card_spending", card="credit", **OCT)
    gt = GT[persona]["card_purchases_oct_2026"]
    if gt["count"] == 0:
        assert not r.get("count"), r["verdict"]
        return
    assert r["count"] == gt["purchases"], r["verdict"]
    assert round(r["total"] - gt["refunds"], 2) == pytest.approx(gt["value"], abs=CENT), r["verdict"]


def test_merchant_last_month_lukas_zalando():
    r, _ = run("lukas", "purchases_at", merchant="Zalando", **OCT)
    gt = GT["lukas"]["extra"]["zalando_oct_2026"]
    assert r["count"] == gt["count"]
    assert round(r["total"] - r["refunds"], 2) == pytest.approx(gt["value"], abs=CENT)


def _behind(block: dict) -> list[str]:
    """Every ID a result block offers behind «Show transactions»: account bookings and card purchases."""
    return [*block.get("booking_ids", []), *block.get("card_transaction_ids", [])]


def test_online_shops_link_opens_each_purchase_lukas():
    """«Show transactions» reaches each purchase itself: account bookings as booking_ids, card purchases as
    card_transaction_ids (never the monthly card bill), and every card statement gets its own e-banking link."""
    led = ledger("lukas")
    _, blocks = run("lukas", "online_shopping", **OCT)
    b = blocks[0]
    expected = set(GT["lukas"]["A1_online_shops_oct_2026"]["ids"])
    missing = expected - set(_behind(b))
    assert not missing, f"{len(missing)} purchases not reachable from the link: {sorted(missing)}"
    entries = {e.id: e for e in led.entries}
    assert all(not entries[i].card_id for i in b["booking_ids"] if i in entries), "a card purchase ended up in booking_ids"
    assert all(entries[i].card_id for i in b["card_transaction_ids"]), "an account booking ended up in card_transaction_ids"
    assert not {e.settlement_id for e in led.entries if e.card_id} & set(_behind(b)), "the card bill is linked instead of the purchases"
    statements = {(entries[i].card_id, entries[i].statement_id) for i in b["card_transaction_ids"]}
    card_links = [l for l in b["ebanking_links"] if l["source"] == "card"]
    assert {(l["card_id"], l["statement_id"]) for l in card_links} == statements, "one e-banking link per card statement"
    assert all(l["path"] == f"/cards?card={l['card_id']}&statement={l['statement_id']}" for l in card_links)
    assert all(l["path"].startswith("/movements?ids=") for l in b["ebanking_links"] if l["source"] == "account")


@pytest.mark.parametrize("label, tool, args, truth", [
    ("online shops", "online_shopping", OCT, ("lukas", "A1_online_shops_oct_2026")),
    ("Zalando", "purchases_at", {"merchant": "Zalando", **OCT}, ("lukas", "extra", "zalando_oct_2026")),
    ("credit card", "card_spending", {"card": "credit", **OCT}, ("lukas", "card_purchases_oct_2026")),
])
def test_listed_items_add_up_to_the_figure_lukas(label, tool, args, truth):
    """The list behind «Show transactions» (POST /api/trace) adds up to exactly the figure the answer states."""
    from trustroom.banking import trace
    led = ledger("lukas")
    _, blocks = run("lukas", tool, **args)
    t = trace.items(led, _behind(blocks[0]))
    gt = GT
    for k in truth:
        gt = gt[k]
    assert t["unknown_ids"] == 0
    assert set(i["id"] for i in t["items"]) == set(gt["ids"]), f"{label}: listed items differ from the ground truth"
    assert -t["total"] == pytest.approx(gt["value"], abs=CENT), f"{label}: listed items add up to {-t['total']}, figure {gt['value']}"


# ------------------------------------------------------------------------------- B. persona questions

def test_lukas_subscriptions_more_expensive():
    r, _ = run("lukas", "subscription_price_changes")
    for name, p in GT["lukas"]["extra"]["subscriptions_more_expensive"].items():
        assert name in r["verdict"] and f"{p['from']:.2f}" in r["verdict"] and f"{p['to']:.2f}" in r["verdict"], f"{name} {p}: {r['verdict']}"


def test_jana_paid_back_to_parents():
    r, _ = run("jana", "family_loan_payoff")
    assert r["paid_back_so_far"] == pytest.approx(GT["jana"]["extra"]["parents_repayments_found"]["total"], abs=CENT)


def test_daniela_child_support_not_arrived():
    r, _ = run("daniela", "child_support_status")
    assert r["arrived_this_month"] is GT["daniela"]["extra"]["child_support_arrived_nov_2026"]["value"]


def test_daniela_emergency_fund_usage():
    r, _ = run("daniela", "emergency_fund_usage")
    gt = GT["daniela"]["extra"]["emergency_fund_withdrawals_2026"]
    assert (r["times_used"], r["total_taken"]) == (gt["count"], pytest.approx(gt["total"], abs=CENT))


def test_daniela_instalments_left():
    r, _ = run("daniela", "instalments_owed")
    assert r["total_still_owed"] == pytest.approx(GT["daniela"]["extra"]["instalment_remaining"], abs=CENT)


def test_marco_mortgage_interest_2025():
    r, _ = run("marco", "mortgage_interest_paid", year=2025)
    assert r["total_interest_chf"] == pytest.approx(GT["marco"]["extra"]["mortgage_interest_2025"]["value"], abs=CENT)


def test_marco_next_tranche():
    r, _ = run("marco", "mortgage_maturities")
    gt = GT["marco"]["extra"]["next_tranche_maturity"]
    assert r["next_tranche"]["maturity_date"] == gt["date"]
    assert r["next_tranche"]["balance"] == pytest.approx(gt["amount"], abs=CENT)


def test_marco_mortgage_total():
    r, _ = run("marco", "total_debt")
    assert r["mortgage_chf"] == pytest.approx(GT["marco"]["extra"]["mortgage_total_balance"], abs=CENT)
