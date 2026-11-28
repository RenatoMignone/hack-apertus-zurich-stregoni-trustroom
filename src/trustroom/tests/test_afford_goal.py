"""«Can I go to Japan with my budget?» without a cost (cost from the customer's own offer, else asked for first), cut-off
voice fragments («and I need») and the cancellation follow-up. Synthetic ledger and offer, no network, no model."""

import datetime as dt

from trustroom.banking.ledger import Entry, Ledger
from trustroom.tools import affordability as AF

OFFER = """## Offerte FA-1: Japan zur Kirschblüte, 3. - 19. April 2027

Lieber Herr Muster

| Leistung | Beschreibung | Anz. | Preis | Total CHF |
|---|---|---|---|---|
| Flüge | Zürich - Tokyo | 2 | 1'365.00 | 2'730.00 |
| Total Arrangement für 2 Personen | Total Arrangement für 2 Personen | | | 9'055.00 |

| Nicht inbegriffen (Richtwerte) | CHF |
|---|---|
| Verpflegung, Eintritte, lokale Transporte für 2 Personen | 2'800.00 |

## Zahlungsbedingungen

Anzahlung 30 % (CHF 2'716.50) innert 10 Tagen nach Buchungsbestätigung. Restzahlung (CHF 6'338.50) bis spätestens 04.03.2027 (30 Tage vor Abreise).

- Annullationskosten pro Person: bis 60 Tage vor Abreise CHF 150; 59-30 Tage 30 %; 29-15 Tage 60 %; ab 14 Tage 100 % des Arrangementpreises.
"""
DOC = {"doc_id": "DOC-1", "filename": "Reiseofferte_Japan_2027.pdf", "doc_type": "travel_offer", "text": OFFER}


def ledger(goal="Japanreise 2027: CHF 12'000", lt=37566.29):
    accounts = [{"account_id": "ACC-PRIV", "name": "Privatkonto", "type": "current", "current_balance_chf": 2000.0},
                {"account_id": "ACC-TAX", "name": "Sparkonto Steuern", "type": "savings", "current_balance_chf": 4638.04,
                 "purpose": "Rücklage für Steuerrechnungen"},
                {"account_id": "ACC-RES", "name": "Sparkonto Rücklagen", "type": "savings", "current_balance_chf": 6779.02,
                 "purpose": "Jahreskosten (Versicherungen, Auto, Ferien, Zahnarzt)"},
                {"account_id": "ACC-LT", "name": "Sparkonto Langfristig", "type": "savings", "current_balance_chf": lt,
                 "purpose": "Langfristiger Vermögensaufbau", "savings_goal": goal},
                {"account_id": "ACC-3A", "name": "Vorsorgekonto Säule 3a", "type": "pillar3a", "current_balance_chf": 50000.0}]
    es = [Entry("B1", ["B1"], "2026-11-02", -50.0, "Migros", "Migros", "ACC-PRIV", "debit_card", "Lebensmittel", False),
          Entry("B2", ["B2"], "2026-11-03", 100.0, "Zins", "Bank", "ACC-LT", "interest", "Sonstiges", False)]
    return Ledger(dt.date(2026, 11, 27), {"customer_id": "CUST-T", "first_name": "Lukas", "last_name": "Muster"}, accounts, es,
                  [], [], [], set())


def _with_doc(monkeypatch, doc):
    monkeypatch.setattr(AF, "find_goal_document", lambda led, cid, q: doc)


def test_fragments_ask_to_complete_in_every_language():
    for q in ("and I need", "und ich brauche", "e mi serve", "et j'ai besoin", "and we", "Und ich brauche noch"):
        assert AF.is_fragment(q), q
    for q in ("and in September?", "Can I afford it?", "ja bitte", "Kann ich mir ein E-Bike für 3000 leisten?",
              "and I need 3000", "only restaurants", "as a bar chart"):
        assert not AF.is_fragment(q), q
    assert "abgeschnitten" in AF._t("fragment", "de", q="und ich brauche")
    assert AF._t("fragment", "it", q="e mi serve").startswith("Il suo messaggio")


def test_goal_with_offer_uses_its_figures_and_names_the_source(monkeypatch):
    _with_doc(monkeypatch, DOC)
    out = AF.goal_answer(ledger(), "CUST-T", "Can I go to Japan with the budget I have?", "en")
    r = out["reply"]
    assert "Reiseofferte_Japan_2027.pdf" in r and "9'055.00" in r and "2'716.50" in r and "6'338.50" in r and "04.03.2027" in r
    assert r.count(". ") <= 5   # short: at most five sentences
    assert "Yes" in r and "Japanreise 2027" in r and "37'566.29" in r
    assert "6'779.02" in r and "Sparkonto Rücklagen" in r          # reserve savings named separately
    assert "Sparkonto Steuern (set aside for taxes)" in r and "Säule 3a" in r   # transparently not counted
    ev = AF.doc_evidence(DOC, out["figures"])
    assert "9'055.00" in ev["excerpt"] and "11'855.00" in ev["excerpt"]


def test_goal_with_offer_in_german_and_italian(monkeypatch):
    _with_doc(monkeypatch, DOC)
    de = AF.goal_answer(ledger(), "CUST-T", "Kann ich mit meinem Budget nach Japan reisen?", "de")["reply"]
    it = AF.goal_answer(ledger(), "CUST-T", "Posso andare in Giappone con il budget che ho?", "it")["reply"]
    assert de.startswith("Ihre Reiseofferte") and "Ja" in de and "Nicht gezählt" in de
    assert it.startswith("La sua offerta di viaggio") and "Sì" in it and "Non conteggiati" in it


def test_goal_half_share(monkeypatch):
    _with_doc(monkeypatch, DOC)
    r = AF.goal_answer(ledger(), "CUST-T", "Can I afford the Japan trip with my current savings, if Sara pays half?", "en")["reply"]
    assert "4'527.50" in r and "5'927.50" in r


def test_goal_without_savings_goal_uses_free_money_then_long_term(monkeypatch):
    _with_doc(monkeypatch, DOC)
    r = AF.goal_answer(ledger(goal=""), "CUST-T", "Can I go to Japan with the budget I have?", "en")["reply"]
    assert "only with your long-term savings" in r and "Sparkonto Langfristig" in r
    r = AF.goal_answer(ledger(goal="", lt=100.0), "CUST-T", "Can I go to Japan with the budget I have?", "en")["reply"]
    assert "Not yet" in r


def test_goal_without_document_asks_for_the_cost_first(monkeypatch):
    _with_doc(monkeypatch, None)
    for q, lang, start in (("Can I afford a weekend in Paris?", "en", "How much would it cost"),
                           ("Kann ich mir Ferien in Spanien leisten?", "de", "Wie viel würde es kosten"),
                           ("Posso permettermi una bici nuova?", "it", "Quanto costerebbe")):
        out = AF.goal_answer(ledger(), "CUST-T", q, lang)
        assert out and out["reply"].startswith(start), q
        assert "Sparkonto Rücklagen" in out["reply"] and "Sparkonto Langfristig" in out["reply"]


def test_goal_not_taken_for_costs_bills_or_unrelated(monkeypatch):
    _with_doc(monkeypatch, DOC)
    for q in ("Kann ich mir ein E-Bike für 3000 leisten?", "Can I afford the rent and the dentist this month?",
              "Can we still afford the house according to the bank's rules?", "Show my budget", "Kann ich mir das leisten?",
              "How much did I spend on groceries in October?"):
        assert AF.goal_answer(ledger(), "CUST-T", q, "en") is None, q


def test_document_match_needs_the_goal_word():
    assert AF._matches(AF.goal_words("Can I go to Japan with the budget I have?"), "Offerte FA-1: Japan zur Kirschblüte")
    assert AF._matches(AF.goal_words("Posso andare in Giappone?"), "Offerte FA-1: Japan zur Kirschblüte")
    assert not AF._matches(AF.goal_words("Can I afford a weekend in Paris?"), "Offerte FA-1: Japan zur Kirschblüte")


def test_cancel_follow_up_from_the_offer(monkeypatch):
    from trustroom.persistence import store
    monkeypatch.setattr(store, "_q", lambda sql, args: [DOC])
    bot = "Your travel offer «Reiseofferte_Japan_2027.pdf» costs CHF 9'055.00."
    out = AF.cancel_answer(ledger(), "CUST-T", "and if we cancel 20 days before?", "en", bot)
    assert "60 %" in out["reply"] and "5'433.00" in out["reply"]
    de = AF.cancel_answer(ledger(), "CUST-T", "und wenn wir 20 Tage vorher annullieren?", "de", bot)["reply"]
    assert "5'433.00" in de and "annullieren" in de
    assert AF.cancel_answer(ledger(), "CUST-T", "and if we cancel 20 days before?", "en", "no document here") is None


def test_cost_path_does_not_count_the_tax_reserve():
    res, _ = AF.afford_cashflow(ledger(), 3000.0, "an e-bike", "Kann ich mir ein E-Bike für 3000 leisten?")
    assert "Sparkonto Steuern (set aside for taxes)" in res["verdict"]
    assert all(r["account"] != "Sparkonto Steuern" for r in res["reserves"] if r["usable"] and r["account"] in res["verdict"].split("Not counted")[0])


def test_cancel_follow_up_keeps_the_language_of_the_answer(monkeypatch):
    from trustroom.persistence import store
    monkeypatch.setattr(store, "_q", lambda sql, args: [DOC])
    bot = "La sua offerta di viaggio «Reiseofferte_Japan_2027.pdf» costa CHF 9'055.00."
    r = AF.cancel_answer(ledger(), "CUST-T", "e se annulliamo 20 giorni prima?", "en", bot)["reply"]
    assert r.startswith("Se annulla") and "5'433.00" in r


def test_goal_with_offer_ends_with_the_goal_widget_offer_in_every_language(monkeypatch):
    from trustroom.tools import afford_horizon as H
    _with_doc(monkeypatch, DOC)
    want = {"en": "Save goal widget: Japan · CHF 11'855 by 04.03.2027", "de": "Ziel-Widget speichern: Japan · CHF 11'855 bis 04.03.2027",
            "it": "Salva il widget obiettivo: Giappone · CHF 11'855 entro il 04.03.2027",
            "fr": "Enregistrer le widget objectif : Japon · CHF 11'855 d'ici le 04.03.2027"}
    qs = {"en": "can I afford to go to japan?", "de": "Kann ich mir die Reise nach Japan leisten?",
          "it": "Posso permettermi il viaggio in Giappone?", "fr": "Puis-je me permettre le voyage au Japon ?"}
    for lang, q in qs.items():
        out = AF.goal_answer(ledger(), "CUST-T", q, lang)
        last = out["reply"].split(". ")[-1]
        assert last.startswith(want[lang]) and last.count(";") <= 1, (lang, out["reply"])   # one sentence
        assert "9'055.00" in out["reply"] and "04.03.2027" in out["reply"]
        spec = out["block"]["spec"]
        assert out["block"]["pinnable"] and out["block"]["goal"] and out["goal_args"]["savings_account"] == "Sparkonto Langfristig"
        assert out["goal_args"]["target_date"] == "2027-03-04" and spec["target"] == 11855.0
        assert spec["value"] == 11855.0 and spec["months_left"] == 4 and spec["per_month_needed"] == 0.0
        assert any(r.get("target") == 11855.0 for r in out["evidence"]["accounts"])   # the widget's CHF figure is linked
        # «yes, save it» after this answer is recognised as the reply to the widget offer (same prefix as the horizon path)
        assert H.L["offer"][lang].split(":")[0] in out["reply"]


def test_goal_not_yet_adds_time_to_afford_and_flexible_options(monkeypatch):
    import re
    from trustroom.tests.test_afford_horizon import ledger as hledger
    _with_doc(monkeypatch, DOC)
    led = hledger(main=500.0)
    for a in led.accounts:
        if a["account_id"] in ("ACC-FAM", "ACC-HOUSE"):
            a["current_balance_chf"] = 300.0
    banned = re.compile(r"loan|credit|kredit|leasing|instal|raten|overdraft|überzug|invest|fund|fonds|etf|aktie|shares|yield|rendite|"
                        r"3a.{0,20}(pause|stop|withdraw|bezug|aussetz)|tax advice|steuerberatung|prestito|crédit|prêt|placement|rendement", re.I)
    for lang, start, months in (("en", "Not yet", "From income alone"), ("de", "Noch nicht", "Nur aus dem Einkommen"),
                                ("it", "Non ancora", "Solo con le entrate"), ("fr", "Pas encore", "Avec vos seuls revenus")):
        out = AF.goal_answer(led, "CUST-T", "can I afford to go to japan?", lang)
        r = out["reply"]
        assert out["affordable"] is False and start in r and months in r, (lang, r)
        assert "20 %" in r and r.index(months) < r.index("20 %") < r.index(H_offer(lang)), (lang, r)
        assert out["block"]["spec"]["per_month_needed"] > 0
        assert not banned.search(r.replace("Vorsorgekonto Säule 3a", "")), (lang, r)


def H_offer(lang):
    from trustroom.tools import afford_horizon as H
    return H.L["offer"][lang].split(":")[0]
