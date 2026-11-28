from trustroom.documents.ask import s1_terms


def test_s1_due_date_and_invoice_number():
    t = s1_terms("//S1/10/90049226/11/261116/20/Mail 13.11.2016/30/105272121/31/261116/32/2.6:217.0/40/0:30")
    assert t == {"invoice_no": "90049226", "invoice_date": "16.11.2026", "due": "16.12.2026"}


def test_s1_without_terms_has_no_due_date():
    assert "due" not in s1_terms("//S1/10/123/11/260101")
    assert s1_terms(None) == {} and s1_terms("free text") == {}


def test_s1_skonto_then_net():
    assert s1_terms("//S1/11/260101/40/2:10;0:30")["due"] == "31.01.2026"
