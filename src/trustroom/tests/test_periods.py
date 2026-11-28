"""Periods named in the customer's words are resolved in code (assistant/periods.py), in every language."""

import datetime as dt

import pytest

from trustroom.assistant import periods as P

T = dt.date(2026, 11, 27)


@pytest.mark.parametrize("q,exp", [
    # quarters
    ("restaurants in Q3", ("2026-07-01", "2026-09-30")),
    ("Ausgaben im dritten Quartal", ("2026-07-01", "2026-09-30")),
    ("im 3. Quartal 2025", ("2025-07-01", "2025-09-30")),
    ("spese nel terzo trimestre", ("2026-07-01", "2026-09-30")),
    ("dépenses du troisième trimestre", ("2026-07-01", "2026-09-30")),
    ("Q4", ("2026-10-01", "2026-11-27")),
    ("Q1 last year", ("2025-01-01", "2025-03-31")),
    # last / past N months, weeks, days
    ("phone and internet the last 12 month", ("2025-11-28", "2026-11-27")),
    ("in den letzten 12 Monaten", ("2025-11-28", "2026-11-27")),
    ("i de letschte 3 Mönet", ("2026-08-28", "2026-11-27")),
    ("negli ultimi 3 mesi", ("2026-08-28", "2026-11-27")),
    ("les 6 derniers mois", ("2026-05-28", "2026-11-27")),
    ("au cours des derniers 2 semaines", ("2026-11-14", "2026-11-27")),
    ("the past 2 weeks", ("2026-11-14", "2026-11-27")),
    ("die letzten 2 Wochen", ("2026-11-14", "2026-11-27")),
    ("past 30 days", ("2026-10-29", "2026-11-27")),
    ("ultimi 10 giorni", ("2026-11-18", "2026-11-27")),
    # explicit ranges
    ("biggest 5 expenses between 15 Dec 2025 and 15 Jan 2026", ("2025-12-15", "2026-01-15")),
    ("from Dec 15, 2025 to Jan 15, 2026", ("2025-12-15", "2026-01-15")),
    ("vom 1.3. bis 15.4.", ("2026-03-01", "2026-04-15")),
    ("vom 15.12.2025 bis 15.01.2026", ("2025-12-15", "2026-01-15")),
    ("dal 1 marzo al 15 aprile", ("2026-03-01", "2026-04-15")),
    ("du 1er mars au 15 avril", ("2026-03-01", "2026-04-15")),
    ("von März bis Mai", ("2026-03-01", "2026-05-31")),
    ("15 Dec – 15 Jan", ("2025-12-15", "2026-01-15")),
    # months
    ("in October", ("2026-10-01", "2026-10-31")),
    ("im Dezember", ("2025-12-01", "2025-12-31")),
    ("a marzo 2025", ("2025-03-01", "2025-03-31")),
    ("en février", ("2026-02-01", "2026-02-28")),
    # seasons: the latest complete season
    ("im Summer für Ferie", ("2026-06-01", "2026-08-31")),
    ("im Sommer", ("2026-06-01", "2026-08-31")),
    ("in estate", ("2026-06-01", "2026-08-31")),
    ("cet été", ("2026-06-01", "2026-08-31")),
    ("summer 2025", ("2025-06-01", "2025-08-31")),
    ("last winter", ("2025-12-01", "2026-02-28")),
    ("im Winter", ("2025-12-01", "2026-02-28")),
    ("in autunno", ("2025-09-01", "2025-11-30")),
    ("au printemps", ("2026-03-01", "2026-05-31")),
    # years
    ("this year", ("2026-01-01", "2026-11-27")),
    ("dieses Jahr", ("2026-01-01", "2026-11-27")),
    ("l'anno scorso", ("2025-01-01", "2025-12-31")),
    ("l'année dernière", ("2025-01-01", "2025-12-31")),
    ("in 2025", ("2025-01-01", "2025-12-31")),
    ("last month", ("2026-10-01", "2026-10-31")),
])
def test_resolve(q, exp):
    assert P.resolve(q, T) == exp


@pytest.mark.parametrize("q", ["send me the mail", "real estate costs", "in 3 months", "how much is my rent"])
def test_no_period(q):
    assert P.resolve(q, T) is None


@pytest.mark.parametrize("q,exp", [
    ("restaurants in Q3 vs Q3 last yaer", (("2026-07-01", "2026-09-30"), ("2025-07-01", "2025-09-30"))),
    ("Restaurants im 3. Quartal im Vergleich zum Vorjahr", (("2026-07-01", "2026-09-30"), ("2025-07-01", "2025-09-30"))),
    ("ristoranti nel terzo trimestre rispetto al terzo trimestre dell'anno scorso", (("2026-07-01", "2026-09-30"), ("2025-07-01", "2025-09-30"))),
    ("restaurants au troisième trimestre par rapport à l'année dernière", (("2026-07-01", "2026-09-30"), ("2025-07-01", "2025-09-30"))),
    ("October vs September", (("2026-10-01", "2026-10-31"), ("2026-09-01", "2026-09-30"))),
    ("Sommer 2025 im Vergleich zum Sommer 2024", (("2025-06-01", "2025-08-31"), ("2024-06-01", "2024-08-31"))),
])
def test_compare(q, exp):
    assert P.compare(q, T) == exp
    assert P.resolve(q, T) == exp[0]


def test_compare_needs_a_period():
    assert P.compare("going out compared to last year", T) is None


def test_fill_overrides_model_dates():
    params = {"properties": {"date_from": {}, "date_to": {}}}
    out = P.fill(params, {"date_from": "2026-01-01", "date_to": "2026-11-27"}, "restaurants in Q3", T)
    assert (out["date_from"], out["date_to"]) == ("2026-07-01", "2026-09-30")
    params = {"properties": {"date_from": {}, "date_to": {}, "compare_from": {}, "compare_to": {}}}
    out = P.fill(params, {}, "Q3 vs Q3 last year", T)
    assert (out["compare_from"], out["compare_to"]) == ("2025-07-01", "2025-09-30")


def test_period_post_check():
    ran = [("2026-07-01", "2026-09-30")]
    assert P.period_mismatch("From 1 January to 27.11.2026 you spent CHF 5", ran, "") == "27.11.2026"
    assert P.period_mismatch("In July 2026 to September 2026 you spent", ran, "") is None
    assert P.period_mismatch("Highest: October 2026", ran, '{"months": ["2026-10"]}') is None   # the tool itself named it
    assert P.period_mismatch("between 15 Dec 2025 and 15 Jan 2026", [("2025-12-15", "2026-01-15")], "") is None


def test_param_followups():
    from trustroom.assistant.chat import param_followup
    prev = {"tool": "afford_plan", "args": {"amount": 12000, "what": "Japan trip"}}
    assert param_followup("and if I also want to keep 10'000 as emergency buffer?", prev)[1]["buffer"] == 10000
    assert param_followup("und wenn ich 5'000 als Notgroschen behalten will?", prev)[1]["buffer"] == 5000
    assert param_followup("und wenn ich es in 12 Raten zahle?", prev)[1]["instalments"] == 12
    assert param_followup("e se lo pago in 10 rate?", prev)[1]["instalments"] == 10
    assert param_followup("et en 6 mensualités?", prev)[1]["instalments"] == 6
    assert param_followup("and if Sara pays half?", prev)[1]["amount"] == 6000
    assert param_followup("and in October?", prev) is None


@pytest.mark.parametrize("q,exp", [
    # explicit day + month ranges, every language
    ("Combien entre le 15 juin et le 15 septembre 2026 ?", ("2026-06-15", "2026-09-15")),
    ("Wie viel vom 15. Juni bis 15. September?", ("2026-06-15", "2026-09-15")),
    ("Quanto dal 15 giugno al 15 settembre?", ("2026-06-15", "2026-09-15")),
    ("How much from 15 June to 15 September?", ("2026-06-15", "2026-09-15")),
    ("between the 15th of June and the 15th of September", ("2026-06-15", "2026-09-15")),
    # since a season / month: from its first day until today
    ("seit Frühling", ("2026-03-01", "2026-11-27")),
    ("since spring", ("2026-03-01", "2026-11-27")),
    ("dalla primavera", ("2026-03-01", "2026-11-27")),
    ("depuis le printemps", ("2026-03-01", "2026-11-27")),
    ("seit Schulbeginn im August", ("2026-08-01", "2026-11-27")),
    ("since March", ("2026-03-01", "2026-11-27")),
    # Swiss German / weeks
    ("letschi 6 mönet", ("2026-05-28", "2026-11-27")),
    ("the last 8 weeks", ("2026-10-03", "2026-11-27")),
    ("seit 3 Monaten", ("2026-08-28", "2026-11-27")),
])
def test_ranges_and_since(q, exp):
    assert P.resolve(q, T) == exp


@pytest.mark.parametrize("q,exp", [
    ("Wie viel bei Lidl, Aug bis Okt 2026?", ("2026-08-01", "2026-10-31")),
    ("von August bis Oktober", ("2026-08-01", "2026-10-31")),
    ("quanto da agosto a ottobre?", ("2026-08-01", "2026-10-31")),
    ("combien d'août à octobre?", ("2026-08-01", "2026-10-31")),
    ("wie vill sit de summerferie bi Hiltl?", ("2026-07-11", "2026-11-27")),
    ("seit den Sommerferien", ("2026-07-11", "2026-11-27")),
    ("since the summer holidays", ("2026-07-11", "2026-11-27")),
    ("dalle vacanze estive", ("2026-07-11", "2026-11-27")),
    ("depuis les vacances d'été", ("2026-07-11", "2026-11-27")),
    ("seit Schulbeginn", ("2026-08-17", "2026-11-27")),
    ("gleiche Periode letztes Jahr", ("2025-01-01", "2025-11-27")),
    ("same period last year", ("2025-01-01", "2025-11-27")),
    ("stesso periodo dell'anno scorso", ("2025-01-01", "2025-11-27")),
    ("et l'année passée, même période?", ("2025-01-01", "2025-11-27")),
    ("Was hab ich im letzten Kita-Jahr bezahlt?", ("2025-08-01", "2026-07-31")),
    ("last school year", ("2025-08-01", "2026-07-31")),
    ("anno scolastico scorso", ("2025-08-01", "2026-07-31")),
    ("l'année scolaire passée", ("2025-08-01", "2026-07-31")),
    ("Wie viel hat mir Mama dieses Jahr geschickt?", ("2026-01-01", "2026-11-27")),
])
def test_final_round_periods(q, exp):
    assert P.resolve(q, T) == exp


# a named period is never dropped: Swiss German, typos, «since X» / «from X», half-years, sport holidays (5 languages)
@pytest.mark.parametrize("q,exp", [
    ("wievil hani sit Augschte bim Denner glah?", ("2026-08-01", "2026-11-27")),
    ("Wie viel seit Agust bei Denner?", ("2026-08-01", "2026-11-27")),
    ("Seit August bei Denner", ("2026-08-01", "2026-11-27")),
    ("how much at Denner since Agust?", ("2026-08-01", "2026-11-27")),
    ("how much at Migros from August", ("2026-08-01", "2026-11-27")),
    ("from August to October at Migros", ("2026-08-01", "2026-10-31")),
    ("Quanto ho speso dal setembre alla Coop?", ("2026-09-01", "2026-11-27")),
    ("quanto da Denner dal agosto", ("2026-08-01", "2026-11-27")),
    ("Combien chez Denner depuis septembre ?", ("2026-09-01", "2026-11-27")),
    ("Combien chez Denner depuis sepembre ?", ("2026-09-01", "2026-11-27")),
    ("dès octobre chez Coop", ("2026-10-01", "2026-11-27")),
    ("nooch vs hiltl this yr, where do i eat more often?", ("2026-01-01", "2026-11-27")),
    ("Wie viel hab ich im ersten Halbjahr fürs Activ Fitness bezahlt?", ("2026-01-01", "2026-06-30")),
    ("im erschte Halbjohr bim Coop", ("2026-01-01", "2026-06-30")),
    ("zweites Halbjahr 2025 Migros", ("2025-07-01", "2025-12-31")),
    ("first half of the year at Coop", ("2026-01-01", "2026-06-30")),
    ("H2 2025 restaurants", ("2025-07-01", "2025-12-31")),
    ("spese del primo semestre", ("2026-01-01", "2026-06-30")),
    ("dépenses du premier semestre 2025", ("2025-01-01", "2025-06-30")),
    ("Was hat uns die Sportferienwoche in Lenzerheide gekostet?", ("2025-12-01", "2026-02-28")),
    ("Quanto è costata la settimana bianca?", ("2025-12-01", "2026-02-28")),
])
def test_named_period_is_resolved(q, exp):
    assert P.resolve(q, T) == exp


@pytest.mark.parametrize("q", ["la maggior parte delle spese", "Marco paid", "aprire un conto", "What did I spend on Netflix?"])
def test_no_false_month(q):
    assert P.resolve(q, T) is None


def test_unresolved_period_is_flagged_not_dropped():
    assert P.unresolved_period("wievil sit Augstä bim Denner?", T) == "augstä"
    assert P.unresolved_period("since Sebtembr at Coop", T) == "sebtembr"
    assert P.unresolved_period("sit Augschte bim Denner", T) is None   # resolved
    assert P.unresolved_period("since I started my job", T) is None
    assert P.unresolved_period("How much at Denner?", T) is None
