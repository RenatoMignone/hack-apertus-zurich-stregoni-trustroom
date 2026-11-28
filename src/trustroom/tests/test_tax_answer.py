from trustroom.tax import answer as A

BRIEF = {"year": 2026, "canton": "ZH", "items": [
    {"item_key": "child_support_received", "total": 10500.0, "total_to_confirm": 0, "count": 6, "status": "found", "where": "Form 300 · Ziffer 5.2"},
    {"item_key": "medical_costs", "total": 142.1, "total_to_confirm": 148.61, "count": 4, "status": "to_confirm", "where": "Form 370 · Ziffer 22.1"},
    {"item_key": "commute_public_transport", "total": 0, "total_to_confirm": 56.17, "count": 2, "status": "to_confirm", "where": "Form 360 · Ziffer 1.1"},
    {"item_key": "donations", "total": 0, "total_to_confirm": 0, "count": 0, "status": "none", "where": ""}]}


def test_chf_two_decimals_swiss_apostrophe():
    assert A.chf(10500) == "CHF 10'500.00" and A.chf(142.1) == "CHF 142.10" and A.chf(-1234567.5) == "CHF 1'234'567.50"


def test_answer_lists_table_items_and_checks():
    t = A.answer_text(BRIEF, "en")
    assert t.startswith("I cannot file your tax return")
    assert "CHF 10'500.00 (Form 300 · Ziffer 5.2)" in t and "CHF 142.10, plus CHF 148.61 to check" in t
    assert "Public transport to work: CHF 56.17 to check" in t and "Donations" not in t
    assert "Please check:" in t and t.endswith("the bank does not provide tax advice.")
    assert "already flagged" not in t and "line " not in t


def test_every_language_and_empty():
    for lang in ("de", "it", "fr"):
        t = A.answer_text(BRIEF, lang)
        assert "CHF 10'500.00" in t and "Ziffer 22.1" in t and "I cannot" not in t
    assert "no items" in A.answer_text({"year": 2026, "canton": "unknown", "items": []}, "en")


def test_lede():
    assert A.lede([i for i in BRIEF["items"] if i["count"]]) == "3 items from your bookings · 2 to check"
