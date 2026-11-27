"""ROUTE_HINTS understand German, Swiss German, Italian and French as well as English (no model needed)."""

import pytest

from trustroom.assistant.routing import FOLLOW_UP, hinted_tools

# topic → (tools of which at least one must be hinted, {language: phrasings})
TOPICS = {
    "upcoming_payments": ({"bills_due_soon", "get_upcoming_payments", "payments_overview"}, {
        "en": ["What do I have to pay in the next 14 days?", "Which bills are due next week?", "Payments coming up in the next 10 days?",
               "What must I pay within the next two weeks?", "Show me the bills due in the coming 30 days"],
        "de": ["Was muss ich in den nächsten 14 Tagen zahlen?", "Welche Rechnungen sind in den nächsten zwei Wochen fällig?",
               "Welche Zahlungen kommen in den nächsten 10 Tagen?", "Was ist innerhalb der nächsten Woche zu bezahlen?",
               "Zeig mir die fälligen Rechnungen der kommenden 30 Tage"],
        "gsw": ["Was mues i i de nächste 14 Täg zahle?", "Weli Rächnige sind i de nächste zwei Wuche fällig?",
                "Was han i innert de nächste 10 Täg z zahle?", "Mues i i de nächste Täg no öppis zahle?",
                "Wele Zahlige chömed i de nächste 30 Täg?"],
        "it": ["Cosa devo pagare nei prossimi 14 giorni?", "Quali fatture scadono nelle prossime due settimane?",
               "Quali pagamenti ci sono nei prossimi 10 giorni?", "Cosa c'è da pagare entro la prossima settimana?",
               "Mostrami le fatture in scadenza nei prossimi 30 giorni"],
        "fr": ["Que dois-je payer dans les 14 prochains jours ?", "Quelles factures sont à payer dans les deux prochaines semaines ?",
               "Quels paiements arrivent dans les 10 prochains jours ?", "Qu'est-ce que je dois payer d'ici la semaine prochaine ?",
               "Montre-moi les factures à échéance dans les 30 prochains jours"],
    }),
    "total_assets": ({"get_accounts"}, {
        "en": ["How much do I have in total?", "What is my net worth?", "Show me my total balance", "How much money do I have altogether?",
               "Give me all my accounts"],
        "de": ["Wie viel habe ich insgesamt?", "Wie hoch ist mein Vermögen?", "Wie viel Geld habe ich insgesamt auf allen Konten?",
               "Was ist mein Gesamtsaldo?", "Wieviel hab ich im Ganzen?"],
        "gsw": ["Wieviel han i insgesamt?", "Wie vill Gäld han i total?", "Wieviel hani im ganze?", "Wie vill han i zäme uf allne Konte, also mis Vermögen?",
                "Wieviel hend mir total?"],
        "it": ["Quanto ho in totale?", "Qual è il mio patrimonio?", "Quanti soldi ho in tutto?", "Mostrami il saldo totale",
               "Quanto denaro abbiamo in totale sui conti?"],
        "fr": ["Combien ai-je au total ?", "Quel est mon patrimoine ?", "Combien d'argent j'ai en tout ?", "Montre-moi le solde total",
               "Quelle est ma fortune sur tous mes comptes ?"],
    }),
    "widget": ({"create_widget"}, {
        "en": ["Make me a widget with my payments", "Create a widget for my spending", "Add a dashboard widget with my balance",
               "Build a widget showing upcoming bills", "Can I get a widget of my savings?"],
        "de": ["Mach mir ein Widget mit meinen Zahlungen", "Erstelle ein Widget für meine Ausgaben", "Füge meinem Dashboard ein Widget mit dem Saldo hinzu",
               "Ich möchte ein Widget mit den nächsten Rechnungen", "Kannst du mir ein Widget für mein Sparkonto bauen?"],
        "gsw": ["Mach mer es Widget mit mine Zahlige", "Chasch mer es Widget für mini Usgabe mache?", "Tue mer de Saldo als Widget ufs Dashboard",
                "I hätt gern es Widget mit de nächste Rächnige", "Es Widget für mis Sparkonto bitte"],
        "it": ["Creami un widget con i miei pagamenti", "Fammi un widget per le mie spese", "Aggiungi un widget con il saldo alla dashboard",
               "Vorrei un widget con le prossime fatture", "Puoi creare un widget per il mio conto risparmio?"],
        "fr": ["Crée-moi un widget avec mes paiements", "Fais-moi un widget pour mes dépenses", "Ajoute un widget avec le solde au tableau de bord",
               "Je voudrais un widget avec les prochaines factures", "Peux-tu créer un widget pour mon compte épargne ?"],
    }),
    "subscription_price_changes": ({"subscription_price_changes"}, {
        "en": ["Which subscriptions got more expensive?", "Did any of my subscriptions increase in price?", "Have my subscriptions become pricier?",
               "Which subscription prices went up?", "Show subscriptions that are more expensive than last year"],
        "de": ["Welche Abos sind teurer geworden?", "Ist eines meiner Abonnements teurer geworden?", "Welche Abos haben aufgeschlagen?",
               "Zeig mir Abos, die teurer wurden", "Wurden meine Abos teurer?"],
        "gsw": ["Weli Abos sind tüürer worde?", "Isch eis vo mine Abos tüürer worde?", "Wele Abo het ufgschlage und isch tüürer?",
                "Sind mini Abos tüürer worde?", "Zeig mer d Abos wo tüürer worde sind"],
        "it": ["Quali abbonamenti sono rincarati?", "Quali abbonamenti sono aumentati?", "Qualche abbonamento è diventato più caro?",
               "Mostrami gli abbonamenti rincarati", "I miei abbonamenti sono aumentati di prezzo?"],
        "fr": ["Quels abonnements sont devenus plus chers ?", "Mes abonnements ont-ils augmenté ?", "Quel abonnement a augmenté de prix ?",
               "Montre-moi les abonnements plus chers", "Est-ce qu'un abonnement est plus cher qu'avant ?"],
    }),
    "online_shopping": ({"online_shopping"}, {
        "en": ["How much did I spend at online shops last month?", "What did online shopping cost me?", "My online purchases in October",
               "How much have I spent online?", "Show my e-commerce spending"],
        "de": ["Wie viel habe ich letzten Monat in Onlineshops ausgegeben?", "Was habe ich online ausgegeben?", "Meine Online-Einkäufe im Oktober",
               "Wie viel habe ich im Internet bestellt?", "Zeig mir meine Onlinebestellungen"],
        "gsw": ["Wie vill han i letschte Monet i Onlineshops usgäh?", "Was han i online usgäh?", "Wieviel han i im Oktober online bstellt?",
                "Mini Online-Iichäuf im Oktober?", "Wie vill hani online kauft?"],
        "it": ["Quanto ho speso nei negozi online il mese scorso?", "Quanto ho speso online?", "I miei acquisti online di ottobre",
               "Quanto mi è costato lo shopping online?", "Mostrami la spesa online"],
        "fr": ["Combien ai-je dépensé en ligne le mois dernier ?", "Mes achats en ligne d'octobre", "Combien m'ont coûté les boutiques en ligne ?",
               "Qu'est-ce que j'ai dépensé sur internet ? Mes achats sur internet", "Montre mes achats en ligne"],
    }),
    "rent": ({"rent_check"}, {
        "en": ["Did I pay my rent?", "Has the rent been paid each month?", "When is the rent due?", "How much rent did I pay?", "Show my rent payments"],
        "de": ["Habe ich die Miete bezahlt?", "Wurde der Mietzins jeden Monat bezahlt?", "Wann ist die Miete fällig?", "Wie hoch ist meine Miete?",
               "Zeig mir die Mietzahlungen"],
        "gsw": ["Han i d Mieti zahlt?", "Isch d Mieti scho zahlt?", "Wänn isch d Mieti fällig?", "Wie vill Mieti zahl i?", "Hesch mer d Mieti vo de letschte Mönet?"],
        "it": ["Ho pagato l'affitto?", "L'affitto è stato pagato ogni mese?", "Quando scade l'affitto?", "Quanto pago di affitto?", "Mostrami i pagamenti dell'affitto"],
        "fr": ["Ai-je payé le loyer ?", "Le loyer a-t-il été payé chaque mois ?", "Quand le loyer est-il dû ?", "Combien je paie de loyer ?", "Montre-moi les paiements du loyer"],
    }),
    "credit_card": ({"card_spending"}, {
        "en": ["How much did I spend on my credit card in October?", "What went on the Visa?", "Show my Mastercard purchases", "Debit card purchases last month",
               "My credit card spending"],
        "de": ["Wie viel habe ich mit der Kreditkarte ausgegeben?", "Was lief über die Visa?", "Zeig mir die Kreditkartenkäufe", "Meine Kreditkarte im Oktober",
               "Was habe ich mit der Mastercard bezahlt?"],
        "gsw": ["Wie vill han i mit de Kreditcharte usgäh?", "Was isch über d Visa gloffe?", "Zeig mer d Kreditkarte-Iichäuf", "Mini Kreditcharte im Oktober",
                "Was han i mit de Mastercard zahlt?"],
        "it": ["Quanto ho speso con la carta di credito a ottobre?", "Cosa è passato sulla Visa?", "Mostrami gli acquisti con la carta di credito",
               "La mia carta di credito il mese scorso", "Cosa ho pagato con la Mastercard?"],
        "fr": ["Combien ai-je dépensé avec ma carte de crédit en octobre ?", "Qu'est-ce qui est passé sur la Visa ?", "Montre mes achats par carte de crédit",
               "Ma carte de crédit le mois dernier", "Qu'ai-je payé avec la Mastercard ?"],
    }),
    "salary_arrived": ({"next_salary"}, {
        "en": ["Has my salary arrived?", "Did my paycheck come in yet?", "When is my next salary?", "Was my salary paid this month?", "When do I get paid?"],
        "de": ["Ist mein Lohn schon angekommen?", "Wann kommt mein nächster Lohn?", "Ist das Gehalt eingegangen?", "Wurde mein Lohn diesen Monat bezahlt?",
               "Wann ist Zahltag?"],
        "gsw": ["Isch mis Lohn scho cho?", "Wänn chunnt de nächscht Lohn?", "Isch de Lohn scho da?", "Han i de Lohn scho übercho?", "Isch mis Salär scho iitroffe?"],
        "it": ["È arrivato il mio stipendio?", "Quando arriva il prossimo stipendio?", "Lo stipendio è già entrato?", "Mi hanno versato lo stipendio questo mese?",
               "Quando ricevo il salario?"],
        "fr": ["Mon salaire est-il arrivé ?", "Quand arrive mon prochain salaire ?", "Le salaire a-t-il été versé ?", "Ai-je déjà reçu mon salaire ce mois-ci ?",
               "Quand est le jour de paie ?"],
    }),
    "child_support": ({"child_support_status"}, {
        "en": ["Has the child support arrived?", "Did I get child support this month?", "When did child support come in?", "Is the child support late?",
               "Show me the child support payments"],
        "de": ["Ist der Unterhalt eingegangen?", "Sind die Alimente diesen Monat gekommen?", "Wann kam der Unterhalt?", "Ist der Kinderunterhalt verspätet?",
               "Zeig mir die Unterhaltszahlungen"],
        "gsw": ["Sind d Alimente scho cho?", "Isch de Unterhalt da?", "Wänn sind d Alimente cho?", "Händ mir d Alimente übercho?", "Isch de Unterhalt für d Chind cho?"],
        "it": ["È arrivato il mantenimento?", "Ho ricevuto gli alimenti questo mese?", "Quando è arrivato il mantenimento per i figli?",
               "Il mantenimento è in ritardo?", "Mostrami i pagamenti degli alimenti"],
        "fr": ["La pension alimentaire est-elle arrivée ?", "Ai-je reçu la pension alimentaire ce mois-ci ?", "Quand la pension alimentaire est-elle arrivée ?",
               "La contribution d'entretien est-elle en retard ?", "Montre-moi les paiements de pension alimentaire"],
    }),
    "afford": ({"afford_plan"}, {
        "en": ["Can I afford a trip to Japan?", "Do I have enough money to go to Japan?", "When can I buy a car for CHF 20000?",
               "I want to spend CHF 3000 on a sofa, is that ok?", "Could I afford a new bike?"],
        "de": ["Kann ich mir eine Reise nach Japan leisten?", "Habe ich genug Geld für Ferien in Japan?", "Wann kann ich ein Auto kaufen?",
               "Ich möchte CHF 3000 für ein Sofa ausgeben", "Reicht mein Geld für ein neues Velo?"],
        "gsw": ["Chan i mir e Reis nach Japan leiste?", "Han i gnueg Gäld für Ferie in Japan?", "Wänn chan i es Auto chaufe?", "Langt mis Gäld für es neus Velo?",
                "Chönnt i mir es Sofa für 3000 Stutz leiste?"],
        "it": ["Posso permettermi un viaggio in Giappone?", "Ho abbastanza soldi per andare in Giappone?", "Quando potrò comprare un'auto?",
               "Vorrei spendere CHF 3000 per un divano", "Bastano i soldi per una bici nuova?"],
        "fr": ["Puis-je me permettre un voyage au Japon ?", "Ai-je assez d'argent pour aller au Japon ?", "Quand pourrai-je acheter une voiture ?",
               "Je voudrais dépenser CHF 3000 pour un canapé", "Est-ce que je peux me permettre un nouveau vélo ?"],
    }),
    "spending": ({"monthly_spending_chart", "spending_by_category", "aggregate_bookings"}, {
        "en": ["How much did I spend last month?", "What did I spend in total per month?", "How much have I spent in October?", "Spending last month",
               "How much do I spend in total each month?"],
        "de": ["Wie viel habe ich letzten Monat ausgegeben?", "Was habe ich insgesamt pro Monat ausgegeben?", "Wie viel habe ich im Oktober ausgegeben?",
               "Meine Ausgaben letzten Monat", "Wieviel gebe ich insgesamt im Monat aus? Meine Ausgaben im Oktober"],
        "gsw": ["Wie vill han i letschte Monet usgäh?", "Was han i im Oktober usgäh?", "Wieviel han i insgesamt im Monet usgäh?",
                "Wie vill hani im letschte Monet uusgä?", "Wieviel han i im Oktober für alles usgäh?"],
        "it": ["Quanto ho speso il mese scorso?", "Quanto ho speso in totale al mese?", "Quanto ho speso a ottobre?", "Le mie spese del mese scorso",
               "Quanto spendo in totale ogni mese? Quanto ho speso"],
        "fr": ["Combien ai-je dépensé le mois dernier ?", "Combien ai-je dépensé au total par mois ?", "Combien ai-je dépensé en octobre ?",
               "Mes dépenses du mois dernier", "Combien je dépense au total chaque mois ? Combien ai-je dépensé"],
    }),
    "savings_runway": ({"savings_runway"}, {
        "en": ["How long would my savings last if I lost my job?", "If I lose my job, how long can I live on my savings?", "How long would my money last?",
               "If I lost my job what happens?", "How long would my savings last without income?"],
        "de": ["Wie lange würden meine Ersparnisse reichen, wenn ich den Job verliere?", "Wenn ich meine Stelle verliere, wie lange reicht mein Geld?",
               "Wie lange reicht mein Erspartes?", "Wie lange würde mein Geld reichen ohne Lohn?", "Was wenn ich meinen Job verlieren würde?"],
        "gsw": ["Wie lang würd mis Gspaarte länge, wenn i mi Job verlüüre?", "Wenn i mini Stell verlüür, wie lang langt mis Gäld?",
                "Wie lang reicht mis Erspartes?", "Wie lang würd mis Gäld länge ohni Lohn?", "Was wenn i mi Job verliere tät?"],
        "it": ["Quanto durerebbero i miei risparmi se perdessi il lavoro?", "Se perdessi il posto, quanto durano i miei soldi?",
               "Quanto dureranno i miei risparmi?", "Quanto durerebbero i miei soldi senza stipendio?", "Cosa succede se perdessi il lavoro?"],
        "fr": ["Combien de temps dureraient mes économies si je perdais mon emploi ?", "Si je perdais mon travail, combien de temps tiendraient mes économies ?",
               "Combien de temps dureront mes économies ? Combien de temps tiendront mes réserves ?", "Combien de temps tiendraient mes réserves ?",
               "Que se passe-t-il si je perdais mon job ?"],
    }),
}

CASES = [(topic, lang, q, want) for topic, (want, langs) in TOPICS.items() for lang, qs in langs.items() for q in qs]


def test_at_least_five_phrasings_per_language_and_topic():
    for topic, (_, langs) in TOPICS.items():
        assert set(langs) >= {"en", "de", "gsw", "it", "fr"}, topic
        for lang, qs in langs.items():
            assert len(set(qs)) >= 5, (topic, lang)


@pytest.mark.parametrize("topic,lang,question,want", CASES, ids=[f"{t}-{l}-{i}" for i, (t, l, _, _) in enumerate(CASES)])
def test_route_hint_matches(topic, lang, question, want):
    assert want & set(hinted_tools(question, strong_only=topic != "spending")), (topic, lang, question, hinted_tools(question))


@pytest.mark.parametrize("question", ["What is the weather in Paris tomorrow?", "Who won the football world cup in 2018?",
                                      "Wie mache ich eine Tasse Kaffee?", "Che tempo farà nei prossimi due giorni?",
                                      "Quel temps fera-t-il dans les 3 prochains jours ?", "Wie wird s Wätter morn?"])
def test_off_topic_has_no_strong_hint(question):
    assert not hinted_tools(question, strong_only=True)


@pytest.mark.parametrize("question", ["and in September?", "und im September?", "u im Oktober?", "e a settembre?", "et en septembre ?",
                                      "the first one", "de erscht", "il primo", "le premier", "was isch mit em Oktober?",
                                      "e invece ad agosto?", "et pour août ?", "das gleiche für letztes Jahr"])
def test_follow_up_in_every_language(question):
    assert FOLLOW_UP.search(question)


# ------------------------------------------------------------------ number normalisation, yes/no, family accounts
from trustroom.assistant.output import apply_answer_conventions, swiss_thousands  # noqa: E402
from trustroom.banking.core import numbers, unfaithful_numbers  # noqa: E402


@pytest.mark.parametrize("answer", ["Vom 1.10. bis 31.10.2026 haben Sie CHF 1.269,60 ausgegeben.", "Dal 1° al 31 ottobre: CHF 1 269,60.",
                                    "Du 1.–31.10.2026 : CHF 1 269,60.", "Im Oktober: CHF 1ʼ269.60.", "In October: CHF 1,269.60."])
def test_european_number_formats_match_the_tool_figure(answer):
    assert not unfaithful_numbers(answer, ['{"total":1269.6}'])


def test_invented_figure_is_still_caught_in_decimal_comma():
    assert unfaithful_numbers("Sie haben CHF 1.300,00 ausgegeben.", ['{"total":1269.6}']) == [1300.0]
    assert numbers("CHF 1.234.567 und 45,50") == [1234567.0, 45.5]


def test_swiss_format_in_every_language():
    assert swiss_thousands("CHF 1.269,60, 45,50 CHF, 1 269,60") == "CHF 1'269.60, 45.50 CHF, 1'269.60"


@pytest.mark.parametrize("question,lang,word", [("Isch mis Lohn scho cho?", "de", "Ja"), ("Ist mein Lohn schon gekommen?", "de", "Ja"),
                                                ("Has my salary arrived?", "en", "Yes"), ("È arrivato lo stipendio?", "it", "Sì"),
                                                ("Est-ce que mon salaire est arrivé ?", "fr", "Oui")])
def test_yes_no_field_of_a_tool_leads_the_answer(question, lang, word):
    out = apply_answer_conventions("Der letzte Lohn kam am 25.11.2026.", question, lang, ['{"verdict":"Your last salary was …","yes_no":"yes"}'])
    assert out.startswith(word + ":")


@pytest.mark.parametrize("question", ["What is my daughter's account balance?", "Wie ist der Kontostand meiner Tochter?",
                                      "Qual è il saldo del conto di mia figlia?", "Quel est le solde du compte de ma fille ?",
                                      "Show me my son's account"])
def test_family_members_own_account_is_banking_secrecy(question):
    from trustroom.assistant.chat import FAMILY_ACCOUNT, OWN_SAVINGS_FOR_CHILD
    assert FAMILY_ACCOUNT.search(question) and not OWN_SAVINGS_FOR_CHILD.search(question)


@pytest.mark.parametrize("question", ["Has my daughter's child support arrived?", "Ist der Unterhalt für meine Tochter gekommen?"])
def test_money_for_a_family_member_in_own_accounts_is_not_secrecy(question):
    from trustroom.assistant.chat import FAMILY_ACCOUNT
    assert not FAMILY_ACCOUNT.search(question)
