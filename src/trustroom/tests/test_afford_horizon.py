"""«Can I afford CHF 30'000 for Japan in 2 months?»: the date asked, the forecast to it, earmarked accounts named as not
counted, time to afford, options from the flexible spending, the goal widget and the warm tight-budget answer.
Synthetic ledger, no network, no model."""

import datetime as dt
import re

from trustroom.banking.ledger import Entry, Ledger
from trustroom.tools import afford_horizon as H

TODAY = dt.date(2026, 11, 27)


def _months_back(n):
    out, y, m = [], TODAY.year, TODAY.month
    for _ in range(n):
        m -= 1
        if m == 0:
            y, m = y - 1, 12
        out.append((y, m))
    return out


def ledger(salary=9000.0, rent=2000.0, resto=600.0, shop=400.0, main=15000.0):
    accounts = [{"account_id": "ACC-PRIV", "name": "Privatkonto", "type": "current", "current_balance_chf": main},
                {"account_id": "ACC-HOUSE", "name": "Sparkonto Haus", "type": "savings", "current_balance_chf": 19000.0,
                 "purpose": "Rücklage für Unterhalt des Hauses"},
                {"account_id": "ACC-FAM", "name": "Sparkonto Familie", "type": "savings", "current_balance_chf": 20000.0,
                 "purpose": "Ferien, Reserve"},
                {"account_id": "ACC-TAX", "name": "Sparkonto Steuern", "type": "savings", "current_balance_chf": 5000.0,
                 "purpose": "Rücklage für Steuerrechnungen"},
                {"account_id": "ACC-KID", "name": "Jugendsparkonto Lina", "type": "savings", "current_balance_chf": 3000.0},
                {"account_id": "ACC-3A", "name": "Vorsorgekonto Säule 3a", "type": "pillar3a", "current_balance_chf": 50000.0}]
    es, i = [], 0
    for y, m in _months_back(7):
        for day, amt, text, cp, typ, cat in ((25, salary, "Lohn", "Arbeitgeber AG", "salary", "Lohn"),
                                             (1, -rent, "Miete", "Vermieter AG", "standing_order", "Wohnen & Nebenkosten"),
                                             (10, -resto, "Restaurant", "Ristorante", "debit_card", "Restaurant & Ausgang"),
                                             (12, -shop, "Kleider", "Shop AG", "debit_card", "Shopping"),
                                             (15, -300.0, "Krankenkasse", "KK AG", "ebill", "Versicherungen")):
            i += 1
            es.append(Entry(f"B{i}", [f"B{i}"], f"{y}-{m:02d}-{day:02d}", amt, text, cp, "ACC-PRIV", typ, cat, False))
    es.sort(key=lambda e: e.date)
    upcoming = [{"due_date": d, "payee_name": "Vermieter AG", "amount": rent, "amount_chf": rent, "type": "standing_order",
                 "debit_account_id": "ACC-PRIV", "description": "Miete"} for d in ("2026-12-01", "2027-01-01")]
    return Ledger(TODAY, {"customer_id": "CUST-T", "first_name": "Marco", "last_name": "Muster"}, accounts, es, upcoming, [], [], set())


def test_horizon_in_every_language():
    t = TODAY
    assert H.horizon("30'000 francs and by the next 2 months", t) == dt.date(2027, 1, 27)
    assert H.horizon("in 3 months", t) == dt.date(2027, 2, 27)
    assert H.horizon("within two weeks", t) == t + dt.timedelta(weeks=2)
    assert H.horizon("in 6 Monaten", t) == dt.date(2027, 5, 27)
    assert H.horizon("bis Ende Februar", t) == dt.date(2027, 2, 28)
    assert H.horizon("entro marzo", t) == dt.date(2027, 3, 31)
    assert H.horizon("tra 4 mesi", t) == dt.date(2027, 3, 27)
    assert H.horizon("d'ici 2 mois", t) == dt.date(2027, 1, 27)
    assert H.horizon("d'ici fin mars 2027", t) == dt.date(2027, 3, 31)
    assert H.horizon("by 31.01.2027", t) == dt.date(2027, 1, 31)
    assert H.horizon("30'000 francs", t) is None


def test_earmarked_accounts_are_never_counted():
    acc = H.accounts(ledger())
    why = {r["name"]: r["why"] for r in acc["earmarked"]}
    assert why == {"Sparkonto Haus": "house", "Sparkonto Steuern": "tax", "Jugendsparkonto Lina": "child", "Vorsorgekonto Säule 3a": "pension"}
    assert [r["name"] for r in acc["reserve"]] == ["Sparkonto Familie"]


def test_flexible_spending_never_names_fixed_costs():
    tips = H.flexible_spending(ledger())
    assert [t["category"] for t in tips] == ["Restaurant & Ausgang", "Shopping"]
    assert tips[0]["per_month"] == 600.0 and tips[0]["cut"] == 120.0


def test_answer_with_horizon_names_house_reserve_and_offers_the_goal_widget():
    out = H.answer(ledger(), 30000.0, "30'000 francs and by the next 2 months", "en", "can I afford to go to japan? 30'000 francs and by the next 2 months")
    r = out["reply"]
    lines = r.split("\n")
    assert lines[0].startswith("Yes, with part of your savings: by 27.01.2027") and "the trip to Japan" in lines[0]
    assert "Sparkonto Familie" in lines[0]
    assert "Not counted: Sparkonto Haus (set aside for the house)" in r and "Sparkonto Steuern (set aside for taxes)" in r
    assert "Jugendsparkonto Lina" in r and "Vorsorgekonto Säule 3a" in r
    assert "Restaurants and going out CHF 600.00" in r and "20 % less" in r
    assert lines[-1].startswith("Save goal widget: Japan · CHF 30'000 by 27.01.2027")
    assert out["block"]["pinnable"] and out["block"]["kind"] == "kpi" and out["goal_args"]["savings_account"] == "Sparkonto Familie"
    assert len(lines) <= 6


def test_answer_in_other_languages_has_the_right_wording():
    for lang, q, want in (("de", "30'000 Franken bis Ende Januar", "die Reise nach Japan"),
                          ("it", "30'000 franchi entro gennaio", "il viaggio in Giappone"),
                          ("fr", "30'000 francs d'ici 2 mois", "le voyage au Japon")):
        goal = {"de": "Kann ich nach Japan reisen?", "it": "Posso andare in Giappone?", "fr": "Puis-je partir au Japon ?"}[lang]
        out = H.answer(ledger(), 30000.0, q, lang, f"{goal} {q}")
        assert want in out["reply"], (lang, out["reply"])


def test_tips_never_suggest_credit_investing_products_or_pension_cuts():
    banned = re.compile(r"loan|credit|kredit|leasing|instal|raten|overdraft|überzug|invest|fund|fonds|etf|aktie|shares|yield|rendite|"
                        r"3a.{0,20}(pause|stop|withdraw|bezug|aussetz)|tax advice|steuerberatung|prestito|crédit|prêt|placement|rendement", re.I)
    for lang in ("en", "de", "it", "fr"):
        for led in (ledger(), ledger(salary=3000.0, main=1500.0)):
            out = H.answer(led, 30000.0, "in 2 months", lang, "japan trip in 2 months")
            text = out["reply"].replace("Vorsorgekonto Säule 3a", "")
            assert not banned.search(text), (lang, text)


def test_tight_budget_answer_is_warm_short_and_never_shows_negative_chf():
    out = H.answer(ledger(salary=3000.0, main=500.0), 20000.0, "20'000 francs in 4 months", "en", "can I afford to go to japan? 20'000 francs in 4 months")
    r = out["reply"]
    assert out["tight"] and out["block"] is None
    assert r.startswith("Japan is a lovely goal. Honestly, CHF 20'000.00 by 27.03.2027 is not within reach right now, and that is nothing to blame yourself for.")
    assert "budgetberatung.ch (not a service of the bank)" in r
    assert not re.search(r"CHF\s*-|-\s*CHF|−\s*CHF|CHF\s*−", r)
    assert "spend too much" not in r and len(re.findall(r"[.!?](?:\s|$)", r)) <= 7
    for lang, ack in (("de", "ist ein schönes Ziel"), ("it", "è un bell'obiettivo"), ("fr", "c'est un bel objectif")):
        rr = H.answer(ledger(salary=3000.0, main=500.0), 20000.0, "in 4 months", lang, "japan in 4 months")["reply"]
        assert ack in rr and "budgetberatung.ch" in rr and not re.search(r"CHF\s*[-−]", rr)


def test_goal_widget_shows_progress_months_left_and_monthly_amount():
    led = ledger()
    b = H.goal_block(led, {"name": "Japan", "target": 30000.0, "target_date": "2027-05-31", "savings_account": "Sparkonto Familie", "lang": "en"})
    s = b["spec"]
    assert b["pinnable"] and s["value"] == 20000.0 and s["months_left"] == 6 and s["per_month_needed"] == 1666.67 and s["progress_pct"] == 66
    assert "6 months left" in s["footnote"] and b["title"] == "Japan · CHF 30'000 by 31.05.2027"
    res, bl = H.run(led, "goal_progress", {"name": "Japan", "target": 30000.0, "target_date": "2027-05-31", "savings_account": "ACC-FAM"})
    assert res["value"] == 20000.0 and bl[0]["kind"] == "kpi"


def test_ask_form_contract():
    f = H.ask_form("de")
    assert f["type"] == "ask_form" and len(f["id"]) == 32 and f["submit"] == "Prüfen"
    assert [x["name"] for x in f["fields"]] == ["amount", "date"] and f["fields"][0]["kind"] == "money" and f["fields"][1]["kind"] == "month"
    assert "{amount}" in f["template"] and "{date}" in f["template"]


def test_goal_name_keeps_multi_word_destinations_and_objects():
    cases = [("can I afford to go to Rio de Janeiro?", "en", "Rio de Janeiro"), ("Kann ich mir eine Reise nach Rio de Janeiro leisten?", "de", "Rio de Janeiro"),
             ("Posso permettermi di andare a Rio de Janeiro?", "it", "Rio de Janeiro"), ("Puis-je aller à Rio de Janeiro ?", "fr", "Rio de Janeiro"),
             ("Can I afford a trip to New York?", "en", "New York"), ("Kann ich nach New York fliegen?", "de", "New York"),
             ("Posso andare a New York?", "it", "New York"), ("Puis-je me permettre un voyage à New York ?", "fr", "New York"),
             ("Kann ich mir ein neues E-Bike leisten?", "de", "Neues E-Bike"), ("Can I afford a new E-Bike?", "en", "New E-Bike"),
             ("Kann ich mir Ferien in Sardinien leisten?", "de", "Ferien in Sardinien"), ("Posso permettermi una vacanza in Sardegna?", "it", "Vacanza in Sardegna"),
             ("can I afford to go to japan?", "en", "Japan"), ("Kann ich mir die Reise nach Japan leisten?", "de", "Japan"),
             ("Posso permettermi il viaggio in Giappone?", "it", "Giappone"), ("Puis-je partir au Japon ?", "fr", "Japon")]
    for q, lang, want in cases:
        assert H.goal_label(q, lang)[1] == want, (q, H.goal_label(q, lang))
    assert H.goal_label("Puis-je aller à Rio de Janeiro ?", "fr")[0] == "le voyage à Rio de Janeiro"
    assert H.goal_label("Posso andare a Rio de Janeiro?", "it")[0] == "il viaggio a Rio de Janeiro"
    assert H.goal_label("Kann ich mir Ferien in Sardinien leisten?", "de")[0] == "Ihr Ziel «Ferien in Sardinien»"


def test_goal_widget_is_a_donut_with_an_honest_status_line():
    led = ledger()
    want = {"en": "Goal reached: you can go to Rio de Janeiro", "de": "Ziel erreicht: Sie können nach Rio de Janeiro reisen",
            "it": "Obiettivo raggiunto: può andare a Rio de Janeiro", "fr": "Objectif atteint : vous pouvez partir pour Rio de Janeiro"}
    for lang, status in want.items():
        b = H.goal_block(led, {"name": "Rio de Janeiro", "target": 8467.0, "target_date": "2027-03-31", "savings_account": "Sparkonto Familie",
                               "lang": lang, "trip": True})
        ps = b["pin_spec"]
        assert ps["type"] == "donut" and ps["subtitle"] == status and b["spec"]["subtitle"] == status, (lang, ps)
        assert [d["value"] for d in ps["data"]] == [8467.0] and ps["data"][0]["booking_ids"] == b["booking_ids"]
        # Sparkonto Familie is a general account: «covered by», never «saved towards the goal»
        assert not b["spec"]["earmarked"] and "Sparkonto Familie" in b["spec"]["label"] and "Sparkonto Familie" in ps["footnote"]
        assert ps["footnote"].startswith({"en": "Covered by", "de": "Gedeckt durch", "it": "Coperto da", "fr": "Couvert par"}[lang])
    b = H.goal_block(led, {"name": "Neues E-Bike", "target": 30000.0, "target_date": "2027-05-27", "savings_account": "Sparkonto Familie", "lang": "en"})
    ps = b["pin_spec"]
    assert [d["label"] for d in ps["data"]] == ["Covered", "Still needed"] and ps["data"][1]["value"] == 10000.0
    assert ps["subtitle"] == "66 % covered · CHF 1'666.67 per month for 6 months", ps["subtitle"]
    b = H.goal_block(led, {"name": "Neues E-Bike", "target": 30000.0, "target_date": "2027-05-27", "savings_account": "Sparkonto Familie", "lang": "de",
                           "earmarked": True})
    assert b["pin_spec"]["subtitle"].startswith("66 % gespart · CHF 1'666.67 pro Monat während 6 Monaten") and b["pin_spec"]["data"][0]["label"] == "Gespart"
    from trustroom.web.widgets import widget_custom
    c = widget_custom({**b, "id": "x"})   # the dashboard tile: a progress ring with the status line, linked to the account's bookings
    assert c["format"] == "html" and "66%" in c["html"] and "66 % gespart" in c["html"] and c["source"]["booking_ids"] == b["booking_ids"]


def test_dashboard_tables_keep_amounts_on_one_line():
    from trustroom.web.widgets import widget_custom
    b = {"kind": "table", "title": "Bills due", "pinnable": True, "booking_ids": ["B1"],
         "spec": {"type": "table", "currency": "CHF", "columns": [{"key": "due_date", "label": "Due", "format": "date"}, {"key": "payee", "label": "To"},
                                                                  {"key": "amount", "label": "Amount", "format": "currency"}],
                  "rows": [{"due_date": "2026-12-01", "payee": "Vermieter AG", "amount": 900.0, "_booking_ids": ["B1"]},
                           {"due_date": "2026-12-02", "payee": "KK AG", "amount": 12345.5}], "footer": {"payee": "Total", "amount": 13245.5}}}
    spec = widget_custom(b)["spec"]
    col = spec["columns"][2]
    assert col["format"] == "text" and col["align"] == "right"
    assert [r["amount"] for r in spec["rows"]] == ["CHF 900.00", "CHF 12'345.50"] and spec["footer"]["amount"] == "CHF 13'245.50"
    assert spec["rows"][0]["_booking_ids"] == ["B1"] and spec["columns"][0]["format"] == "date"
    assert b["spec"]["columns"][2]["format"] == "currency"   # the chat's own table is unchanged
