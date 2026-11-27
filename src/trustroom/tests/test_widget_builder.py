"""Widget builder: aggregation on a small fake ledger, booking IDs carried, invalid arguments rejected."""

import datetime as dt

from trustroom.assistant import guardrails, routing
from trustroom.banking.ledger import Entry, Ledger
from trustroom.tools import widget_builder as W
from trustroom.tools.execution import run_tool


def e(i, date, amount, cp, cat="Lebensmittel", acc="ACC-PRIV", typ="debit_card", own=False, text=None):
    return Entry(i, [i], date, amount, text or f"Kartenzahlung {cp}", cp, acc, typ, cat, own)


def ledger():
    entries = [
        e("BK-1", "2026-09-03", -50.00, "Migros"),
        e("BK-2", "2026-09-20", -30.10, "Coop"),
        e("BK-3", "2026-10-05", -20.00, "Migros"),
        e("BK-4", "2026-10-06", -12.50, "Starbucks Zürich", cat="Restaurant & Ausgang"),
        e("BK-5", "2026-10-07", 5.00, "Migros", text="Rückerstattung Migros", typ="credit"),   # refund: reduces spending
        e("BK-6", "2026-10-25", 5000.00, "Arbeitgeber AG", cat="Einkommen", typ="salary"),
        e("BK-7", "2026-10-26", -600.00, "Säule 3a", cat="Sparen & Übertrag", typ="standing_order", own=True),  # never spending
        e("CTX-8", "2026-10-28", -99.90, "Galaxus", cat="Sonstiges", acc="CARD-1", typ="credit_card"),
        e("BK-9", "2026-11-10", -40.00, "Coop"),   # current month: outside «last N full months»
    ]
    entries[7].link_ids = ["BK-SETTLE"]
    return Ledger(dt.date(2026, 11, 27), {"customer_id": "CUST-TEST"},
                  [{"account_id": "ACC-PRIV", "name": "Privatkonto", "type": "current"}], entries, [], [], [])


def test_spending_per_month_net_of_refunds_with_ids():
    res, blocks = run_tool(ledger(), "widget_builder", {"merchant": "Migros", "months": 3, "group_by": "month"})
    spec = blocks[0]["spec"]
    assert spec["type"] == "bar"
    data = {d["label"]: d for d in spec["data"]}
    assert list(data) == ["2026-08", "2026-09", "2026-10"]          # complete axis: August is a real 0
    assert data["2026-08"]["value"] == 0 and "booking_ids" not in data["2026-08"]
    assert data["2026-09"]["value"] == 50.0 and data["2026-09"]["booking_ids"] == ["BK-1"]
    assert data["2026-10"]["value"] == 15.0 and set(data["2026-10"]["booking_ids"]) == {"BK-3", "BK-5"}
    assert res["total"] == 65.0 and blocks[0]["pinnable"] and set(blocks[0]["booking_ids"]) == {"BK-1", "BK-3", "BK-5"}


def test_two_merchants_as_series_and_own_transfers_excluded():
    _, blocks = run_tool(ledger(), "widget_builder", {"merchant": "Migros vs Coop", "months": 3})
    pts = {(d["label"], d["series"]): d["value"] for d in blocks[0]["spec"]["data"]}
    assert pts[("2026-09", "Migros")] == 50.0 and pts[("2026-09", "Coop")] == 30.1 and pts[("2026-10", "Coop")] == 0
    _, blocks = run_tool(ledger(), "widget_builder", {"group_by": "category", "chart": "table", "months": 3})
    rows = {r["label"]: r for r in blocks[0]["spec"]["rows"]}
    assert "Savings & transfers" not in rows and "Income" not in rows     # 3a transfer and salary are not spending
    assert rows["Groceries"]["value"] == 95.1 and rows["Other"]["_booking_ids"] == ["BK-SETTLE"]   # card purchase → its settlement
    assert blocks[0]["spec"]["footer"]["value"] == 95.1 + 12.5 + 99.9


def test_topic_count_income_and_kpi():
    _, blocks = run_tool(ledger(), "widget_builder", {"merchant": "coffee", "months": 3, "chart": "kpi"})
    assert blocks[0]["spec"] == {**blocks[0]["spec"], "type": "kpi", "value": 12.5}
    _, blocks = run_tool(ledger(), "widget_builder", {"measure": "count", "group_by": "none", "months": 3})
    assert blocks[0]["spec"]["value"] == 5 and "currency" not in blocks[0]["spec"]
    res, blocks = run_tool(ledger(), "widget_builder", {"measure": "income", "group_by": "none", "months": 3})
    assert res["total"] == 5000.0
    _, blocks = run_tool(ledger(), "widget_builder", {"min_amount": 40, "group_by": "none", "months": 3})
    assert blocks[0]["spec"]["value"] == 149.9


def test_empty_result_says_so_without_a_block():
    res, blocks = run_tool(ledger(), "widget_builder", {"merchant": "Nonexistent Shop", "months": 3})
    assert blocks == [] and res["matched"] == 0 and "no matching transactions" in res["verdict"]


def test_invalid_arguments_rejected(monkeypatch, tmp_path):
    monkeypatch.setattr(guardrails, "LOG_PATH", tmp_path / "guardrail_log.jsonl")
    led = ledger()
    bad = [{"measure": "profit"}, {"group_by": "year"}, {"chart": "html"}, {"months": 0}, {"months": 99},
           {"date_from": "2026-13-01"}, {"date_from": "2026-10-20", "date_to": "2026-10-01"}, {"min_amount": -5},
           {"min_amount": 50, "max_amount": 10}, {"category": "Spaceships", "merchant": "Migros"}, {"account_id": "ACC-OTHER"},
           {"card_id": "CARD-OTHER"}, {"html": "<script>"}, {"code": "sum()"}, {"measure": "balance", "merchant": "Migros"}]
    for args in bad:
        res, blocks = run_tool(led, "widget_builder", args)
        assert "error" in res and blocks == [], args


def test_routing_offers_but_never_forces_the_builder():
    for q in ["make me a widget of my coffee spending per month", "zeig mir als Grafik meine Ausgaben für Restaurants pro Woche",
              "crea un widget con le spese Migros vs Coop", "un tableau de mes abonnements"]:
        assert "widget_builder" in routing.hinted_tools(q), q
    assert routing.forced_hint("show me a chart of my coffee spending") != "widget_builder"
    assert routing.forced_hint("my bills as a calendar widget") == "bills_calendar"


def test_create_widget_with_builder_fields_and_topic_category():
    # the model called create_widget with the builder's fields and a «category» that is a topic
    args = {"data_tool": "spending_by_category", "type": "bar_chart", "title": "Coffee",
            "data_args": {"category": "Coffee", "measure": "spending", "months": 3}}
    res, blocks = run_tool(ledger(), "create_widget", args)
    assert blocks[0]["spec"]["type"] == "bar" and res["total"] == 12.5


def test_guessed_category_is_dropped_for_a_merchant_and_said_so():
    res, blocks = run_tool(ledger(), "widget_builder", {"merchant": "Starbucks", "category": "Lebensmittel", "months": 3})
    assert res["total"] == 12.5 and res["filters_not_applied"] == ["category"]
    assert "not applied" in blocks[0]["spec"]["footnote"]
