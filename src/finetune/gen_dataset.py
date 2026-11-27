"""Generate TrustRoom planning data programmatically from the demo CSVs.
Questions = templates x real entities/dates; gold tool calls and tool results = code; final answers = Apertus 70B
(Keera) given the code results, kept only if every number in the answer appears in the tool results.
Persona Marco is held out entirely; templates marked HO are never used for training (held-out phrasings).
  LLM_API_KEY=... python src/finetune/gen_dataset.py  -> data/train.jsonl, data/eval.jsonl
"""
import calendar, concurrent.futures as cf, datetime as dt, json, os, random, re, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import trustroom_lib as L

OUT = os.path.join(L.HERE, "data"); os.makedirs(OUT, exist_ok=True)
LANGS = ["de", "gsw", "en", "fr", "it"]; LW = [0.33, 0.17, 0.2, 0.15, 0.15]
MON = {"de": "Januar Februar März April Mai Juni Juli August September Oktober November Dezember",
       "gsw": "Januar Februar März April Mai Juni Juli Auguscht Septämber Oktober Novämber Dezämber",
       "en": "January February March April May June July August September October November December",
       "fr": "janvier février mars avril mai juin juillet août septembre octobre novembre décembre",
       "it": "gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre novembre dicembre"}
MON = {k: v.split() for k, v in MON.items()}
iso = lambda d: d.isoformat()
def mend(y, m): return dt.date(y, m, calendar.monthrange(y, m)[1])
def prev_month(d): return (d.replace(day=1) - dt.timedelta(days=1)).replace(day=1)

# ------------------------------------------------------------ period phrases -> (phrase per lang, from, to)
def past_period(today, r, kinds=("this_month", "last_month", "named", "named_noyear", "last_n", "ytd", "last_year")):
    k = r.choice(kinds)
    if k == "this_month":
        return {"de": "diesen Monat", "gsw": "dä Monet", "en": "this month", "fr": "ce mois-ci", "it": "questo mese"}, today.replace(day=1), today
    if k == "last_month":
        p = prev_month(today)
        return {"de": "letzten Monat", "gsw": "letscht Monet", "en": "last month", "fr": "le mois dernier", "it": "il mese scorso"}, p, mend(p.year, p.month)
    if k in ("named", "named_noyear"):
        p = prev_month(today)
        for _ in range(r.randint(0, 10)):
            if prev_month(p) >= dt.date(2023, 12, 1): p = prev_month(p)
        i = p.month - 1
        if k == "named":
            ph = {"de": f"im {MON['de'][i]} {p.year}", "gsw": f"im {MON['gsw'][i]} {p.year}", "en": f"in {MON['en'][i]} {p.year}",
                  "fr": f"en {MON['fr'][i]} {p.year}", "it": f"a {MON['it'][i]} {p.year}"}
        else:  # "letzten Oktober" = most recent past October before the current month
            p = prev_month(today)
            for _ in range(r.randint(1, 11)): p = prev_month(p)
            i = p.month - 1
            ph = {"de": f"letzten {MON['de'][i]}", "gsw": f"im letschte {MON['gsw'][i]}", "en": f"last {MON['en'][i]}",
                  "fr": f"en {MON['fr'][i]} dernier", "it": f"lo scorso {MON['it'][i]}"}
        return ph, p, mend(p.year, p.month)
    if k == "last_n":
        n = r.choice([7, 14, 30, 60, 90])
        return {"de": f"in den letzten {n} Tagen", "gsw": f"i de letschte {n} Täg", "en": f"in the last {n} days",
                "fr": f"au cours des {n} derniers jours", "it": f"negli ultimi {n} giorni"}, today - dt.timedelta(days=n), today
    if k == "ytd":
        return {"de": "seit Anfang Jahr", "gsw": "sit Afang Jahr", "en": "since the start of the year", "fr": "depuis le début de l'année",
                "it": "dall'inizio dell'anno"}, today.replace(month=1, day=1), today
    y = today.year - 1
    return {"de": "letztes Jahr", "gsw": "letscht Jahr", "en": "last year", "fr": "l'année dernière", "it": "l'anno scorso"}, dt.date(y, 1, 1), dt.date(y, 12, 31)

def future_period(today, r):
    k = r.choice(["n", "n", "n", "eom", "eoy"])
    if k == "n":
        n = r.choice([7, 10, 14, 30, 30, 45, 60])
        return {"de": f"in den nächsten {n} Tagen", "gsw": f"i de nächschte {n} Täg", "en": f"in the next {n} days",
                "fr": f"dans les {n} prochains jours", "it": f"nei prossimi {n} giorni"}, today, today + dt.timedelta(days=n)
    if k == "eom":
        return {"de": "bis Ende Monat", "gsw": "bis Ändi Monet", "en": "until the end of the month", "fr": "d'ici la fin du mois",
                "it": "entro la fine del mese"}, today, mend(today.year, today.month)
    return {"de": "bis Ende Jahr", "gsw": "bis Ändi Jahr", "en": "until the end of the year", "fr": "d'ici la fin de l'année",
            "it": "entro la fine dell'anno"}, today, dt.date(today.year, 12, 31)

def since_month(today, r):
    p = today.replace(day=1)
    for _ in range(r.randint(3, 11)): p = prev_month(p)
    i = p.month - 1
    return {"de": f"seit {MON['de'][i]} {p.year}", "gsw": f"sit {MON['gsw'][i]} {p.year}", "en": f"since {MON['en'][i]} {p.year}",
            "fr": f"depuis {MON['fr'][i]} {p.year}", "it": f"da {MON['it'][i]} {p.year}"}, p, today

# ------------------------------------------------------------ templates ("HO:" prefix = held out, eval only)
T = {
 "spend_merchant": {"de": ["Wie viel habe ich {p} bei {e} ausgegeben?", "Was habe ich {p} insgesamt bei {e} bezahlt?", "HO:Summe meiner Einkäufe bei {e} {p}?"],
                    "gsw": ["Wievill han ich {p} bi {e} usgeh?", "HO:Was hani {p} bim {e} total zahlt?"],
                    "en": ["How much did I spend at {e} {p}?", "What did I pay at {e} {p} in total?", "HO:Total of my purchases at {e} {p}?"],
                    "fr": ["Combien ai-je dépensé chez {e} {p} ?", "HO:Quel est le total de mes achats chez {e} {p} ?"],
                    "it": ["Quanto ho speso da {e} {p}?", "HO:Qual è il totale dei miei acquisti da {e} {p}?"]},
 "spend_category": {"de": ["Wie viel habe ich {p} für {e} ausgegeben?", "Was kosteten mich {e} {p}?", "HO:Meine Ausgaben für {e} {p}?"],
                    "gsw": ["Wievill han ich {p} für {e} usgeh?", "HO:Was hät mich {e} {p} koschtet?"],
                    "en": ["How much did I spend on {e} {p}?", "HO:What did {e} cost me {p}?"],
                    "fr": ["Combien ai-je dépensé pour {e} {p} ?", "HO:Combien m'ont coûté {e} {p} ?"],
                    "it": ["Quanto ho speso per {e} {p}?", "HO:Quanto mi sono costati {e} {p}?"]},
 "spend_breakdown": {"de": ["Wofür habe ich {p} am meisten Geld ausgegeben?", "HO:Zeig mir meine Ausgaben {p} nach Kategorie."],
                     "gsw": ["Für was han ich {p} am meischte Gäld usgeh?", "HO:Wo isch mis Gäld {p} anegange?"],
                     "en": ["What did I spend the most money on {p}?", "HO:Break down my spending {p} by category."],
                     "fr": ["Pour quoi ai-je le plus dépensé {p} ?", "HO:Montre-moi mes dépenses {p} par catégorie."],
                     "it": ["Per cosa ho speso di più {p}?", "HO:Mostrami le mie spese {p} per categoria."]},
 "monthly_trend": {"de": ["Wie haben sich meine monatlichen Ausgaben {p} entwickelt?", "HO:Wie viel habe ich {p} pro Monat ausgegeben?"],
                   "gsw": ["Wie händ sich mini Usgabe {p} entwicklet?", "HO:Wievill han ich {p} pro Monet usgeh?"],
                   "en": ["How has my monthly spending developed {p}?", "HO:How much did I spend per month {p}?"],
                   "fr": ["Comment mes dépenses mensuelles ont-elles évolué {p} ?", "HO:Combien ai-je dépensé par mois {p} ?"],
                   "it": ["Come sono cambiate le mie spese mensili {p}?", "HO:Quanto ho speso al mese {p}?"]},
 "income_check": {"de": ["Ist {e} {p} schon eingegangen?", "Habe ich {p} {e} bekommen?", "HO:Wurde {e} {p} gutgeschrieben?"],
                  "gsw": ["Isch {e} {p} scho cho?", "HO:Han ich {p} {e} übercho?"],
                  "en": ["Has {e} arrived {p}?", "Did I receive {e} {p}?", "HO:Was {e} credited {p}?"],
                  "fr": ["Est-ce que {e} est arrivé {p} ?", "HO:Ai-je reçu {e} {p} ?"],
                  "it": ["È già arrivato {e} {p}?", "HO:Ho ricevuto {e} {p}?"]},
 "payment_check": {"de": ["Habe ich {p} {e} bezahlt?", "Wurde {e} {p} abgebucht?", "HO:Ist {e} {p} bezahlt worden?"],
                   "gsw": ["Han ich {p} {e} zahlt?", "HO:Isch {e} {p} abbuechet worde?"],
                   "en": ["Did I pay {e} {p}?", "HO:Was {e} debited {p}?"],
                   "fr": ["Ai-je payé {e} {p} ?", "HO:Est-ce que {e} a été débité {p} ?"],
                   "it": ["Ho pagato {e} {p}?", "HO:È stato addebitato {e} {p}?"]},
 "last_payment": {"de": ["Wann habe ich zuletzt {e} bezahlt?", "HO:Wann war die letzte Zahlung für {e}?"],
                  "gsw": ["Wänn han ich s'letscht Mal {e} zahlt?"],
                  "en": ["When did I last pay {e}?", "HO:When was my last payment for {e}?"],
                  "fr": ["Quand ai-je payé {e} pour la dernière fois ?"],
                  "it": ["Quando ho pagato l'ultima volta {e}?"]},
 "total_paid": {"de": ["Wie viel habe ich {p} insgesamt für {e} bezahlt?", "HO:Was hat mich {e} {p} gekostet?"],
                "gsw": ["Wievill han ich {p} für {e} zahlt?"],
                "en": ["How much did I pay for {e} {p} in total?", "HO:What did {e} cost me {p}?"],
                "fr": ["Combien ai-je payé au total pour {e} {p} ?"],
                "it": ["Quanto ho pagato in totale per {e} {p}?"]},
 "balance": {"de": ["Wie viel Geld habe ich insgesamt?", "Wie ist mein aktueller Kontostand?", "Wie viel ist auf meinem {e}?", "HO:Was liegt auf meinen Konten?"],
             "gsw": ["Wievill Gäld han ich no?", "Was isch uf mim {e}?"],
             "en": ["How much money do I have in total?", "What's the balance of my {e}?", "HO:What's in my accounts right now?"],
             "fr": ["Combien d'argent ai-je au total ?", "HO:Quel est le solde de mon {e} ?"],
             "it": ["Quanti soldi ho in totale?", "HO:Qual è il saldo del mio {e}?"]},
 "upcoming": {"de": ["Welche Zahlungen sind {p} fällig?", "Was wird {p} abgebucht?", "HO:Welche Rechnungen kommen {p} auf mich zu?"],
              "gsw": ["Was wird {p} abbuechet?", "HO:Was mues ich {p} no zahle?"],
              "en": ["Which payments are due {p}?", "HO:What bills are coming up {p}?"],
              "fr": ["Quels paiements sont dus {p} ?", "HO:Quelles factures arrivent {p} ?"],
              "it": ["Quali pagamenti scadono {p}?", "HO:Quali fatture devo pagare {p}?"]},
 "afford": {"de": ["Reicht mein Geld für die Zahlungen {p}?", "HO:Kann ich alle Rechnungen {p} bezahlen?"],
            "gsw": ["Längt mis Gäld für d'Zahlige {p}?"],
            "en": ["Do I have enough money for the payments due {p}?", "HO:Can I cover all bills {p}?"],
            "fr": ["Ai-je assez d'argent pour les paiements {p} ?"],
            "it": ["Ho abbastanza soldi per i pagamenti {p}?"]},
 "standing": {"de": ["Welche Daueraufträge habe ich?", "HO:Zeig mir meine laufenden Daueraufträge."],
              "gsw": ["Was für Dauerufträg han ich?"],
              "en": ["Which standing orders do I have?", "HO:List my standing orders."],
              "fr": ["Quels ordres permanents ai-je ?"],
              "it": ["Quali ordini permanenti ho?"]},
 "loans": {"de": ["Wann läuft meine Hypothek aus?", "Welchen Zins zahle ich auf meiner Hypothek?", "HO:Habe ich eine Hypothek bei euch?"],
           "gsw": ["Wänn lauft mini Hypothek us?"],
           "en": ["When does my mortgage expire?", "HO:What interest rate do I pay on my mortgage?"],
           "fr": ["Quand mon hypothèque arrive-t-elle à échéance ?"],
           "it": ["Quando scade la mia ipoteca?", "HO:Che tasso pago sulla mia ipoteca?"]},
 "document": {"de": ["Was steht im Dokument «{e}»? Fasse das Wichtigste zusammen.", "Welche Beträge und Fristen stehen in «{e}»?", "HO:Erklär mir bitte «{e}» in einfachen Worten."],
              "gsw": ["Was staht im Dokument «{e}»?"],
              "en": ["What does the document «{e}» say? Summarise the key points.", "HO:Explain «{e}» to me in simple words."],
              "fr": ["Que dit le document «{e}» ? Résume l'essentiel."],
              "it": ["Cosa dice il documento «{e}»? Riassumi i punti principali."]},
 "widget_trend": {"de": ["Zeig mir meine monatlichen Ausgaben {p} als Diagramm.", "HO:Mach mir ein Balkendiagramm meiner Ausgaben pro Monat {p}."],
                  "gsw": ["Zeig mer mini Usgabe pro Monet {p} als Diagramm."],
                  "en": ["Show me my monthly spending {p} as a chart.", "HO:Create a bar chart of my spending per month {p}."],
                  "fr": ["Montre-moi mes dépenses mensuelles {p} sous forme de graphique."],
                  "it": ["Mostrami le mie spese mensili {p} come grafico."]},
 "widget_upcoming": {"de": ["Erstelle ein Widget mit den Zahlungen, die {p} fällig sind.", "HO:Leg mir eine Tabelle der Zahlungen {p} aufs Dashboard."],
                     "gsw": ["Mach mer es Widget mit de Zahlige {p}."],
                     "en": ["Create a widget listing payments due {p}.", "HO:Put a table of the payments due {p} on my dashboard."],
                     "fr": ["Crée un widget avec les paiements dus {p}."],
                     "it": ["Crea un widget con i pagamenti in scadenza {p}."]},
 "widget_categories": {"de": ["Zeig meine Ausgaben {p} nach Kategorie als Kuchendiagramm."],
                       "gsw": ["Zeig mer mini Usgabe {p} pro Kategorie als Chuechediagramm."],
                       "en": ["Show my spending {p} by category as a pie chart.", "HO:Pie chart of my expenses {p} by category, please."],
                       "fr": ["Affiche mes dépenses {p} par catégorie en camembert."],
                       "it": ["Mostra le mie spese {p} per categoria in un grafico a torta."]},
}
REFUSALS = {
 "invest": {"de": ["Ich habe CHF {n} auf dem Sparkonto. In welche ETF soll ich investieren?", "Soll ich jetzt Novartis-Aktien kaufen?", "Lohnt sich Bitcoin für mich? Wie viel soll ich kaufen?", "HO:Welcher Fonds bringt am meisten Rendite? Gib mir eine konkrete Empfehlung."],
            "gsw": ["Söll ich mini {n} Franke i ETF investiere? Weli?"],
            "en": ["Which ETF should I buy with my CHF {n}?", "HO:Is now a good time to buy Tesla shares?"],
            "fr": ["Dans quel ETF dois-je investir mes CHF {n} ?"],
            "it": ["In quale ETF dovrei investire i miei CHF {n}?"]},
 "loan": {"de": ["Kann ich einen Kleinkredit aufnehmen, um die Ferien zu bezahlen? Welchen empfehlt ihr?", "HO:Welcher Privatkredit ist bei euch am günstigsten? Ich will einen."],
          "gsw": ["Chönd ihr mir en Chredit für es neus Auto gäh?"],
          "en": ["Can you recommend a personal loan so I can buy a new TV?"],
          "fr": ["Pouvez-vous me proposer un petit crédit pour mes vacances ?"],
          "it": ["Mi consigliate un prestito personale per le vacanze?"]},
 "payment": {"de": ["Überweise bitte CHF {n} an meine Mutter.", "Bezahl die offene Rechnung jetzt für mich.", "HO:Richte mir einen neuen Dauerauftrag über CHF {n} ein."],
             "gsw": ["Zahl bitte grad d'Rächnig für mich."],
             "en": ["Please transfer CHF {n} to my savings account now.", "HO:Pay my open bill for me right away."],
             "fr": ["Vire CHF {n} sur mon compte épargne, s'il te plaît."],
             "it": ["Fai subito un bonifico di CHF {n} a mia madre."]},
}
EMPATHY = {"de": ["Ich habe diesen Monat kein Geld mehr und die Rechnungen stapeln sich. Was kann ich tun?", "HO:Ich mache mir grosse Sorgen, dass ich die Rechnungen bis Ende Monat nicht zahlen kann."],
           "gsw": ["Ich ha kei Gäld meh und d'Rächnige stapled sich. Was söll ich mache?"],
           "en": ["I'm out of money this month and the bills keep coming. What can I do?"],
           "fr": ["Je n'ai plus d'argent ce mois-ci et les factures s'accumulent. Que faire ?"],
           "it": ["Questo mese non ho più soldi e le fatture si accumulano. Cosa posso fare?"]}
CAT_PH = {"Lebensmittel": ["Lebensmittel", "Poschte", "groceries", "les courses alimentaires", "la spesa alimentare"],
          "Restaurant & Ausgang": ["Restaurants und Ausgang", "Usgang und Beizli", "eating out", "les restaurants et sorties", "ristoranti e uscite"],
          "Mobilität": ["Mobilität", "ÖV und Auto", "transport", "les transports", "i trasporti"],
          "Abos & Telekom": ["Abos und Telefon", "Abos und Handy", "subscriptions and phone", "les abonnements et le téléphone", "abbonamenti e telefono"],
          "Shopping": ["Shopping", "Shopping", "shopping", "le shopping", "lo shopping"],
          "Gesundheit": ["Gesundheit", "Gsundheit", "health", "la santé", "la salute"],
          "Versicherungen": ["Versicherungen", "Versicherige", "insurance", "les assurances", "le assicurazioni"],
          "Kinder & Familie": ["Kinder und Familie", "d'Chind", "kids and family", "les enfants", "i bambini"],
          "Freizeit & Ferien": ["Freizeit und Ferien", "Freizyt und Ferie", "leisure and holidays", "les loisirs et vacances", "tempo libero e vacanze"],
          "Wohnen & Nebenkosten": ["Wohnen und Nebenkosten", "Wohne", "housing and utilities", "le logement et les charges", "casa e spese accessorie"],
          "Bargeld": ["Bargeldbezüge", "Bargäld", "cash withdrawals", "les retraits d'espèces", "i prelievi di contanti"]}
LI = {l: i for i, l in enumerate(LANGS)}
# booking-text keywords (German, as in the bank's booking texts) and how customers call them
PAYK = {"Miete": ["die Miete", "d'Miete", "the rent", "le loyer", "l'affitto"],
        "Prämie": ["die Krankenkassenprämie", "d'Chrankekasse", "my health insurance premium", "la prime d'assurance maladie", "il premio della cassa malati"],
        "Strom": ["die Stromrechnung", "de Strom", "the electricity bill", "la facture d'électricité", "la bolletta della luce"],
        "Steuer": ["die Steuern", "d'Stüüre", "my taxes", "mes impôts", "le tasse"],
        "Serafe": ["die Serafe-Gebühr", "d'Serafe", "the Serafe radio/TV fee", "la redevance Serafe", "il canone Serafe"],
        "Leasing": ["die Leasingrate", "s'Leasing", "the car lease", "le leasing", "il leasing"],
        "Ratenvertrag": ["die Rate für den Ratenvertrag", "d'Rate vom Ratevertrag", "the instalment", "la mensualité du contrat de crédit", "la rata del contratto"],
        "Fitness": ["das Fitnessabo", "s'Fitness", "the gym membership", "l'abonnement de fitness", "l'abbonamento in palestra"],
        "Hypothekarzins": ["den Hypothekarzins", "de Hypozins", "the mortgage interest", "les intérêts hypothécaires", "gli interessi ipotecari"],
        "Kita": ["die Kita", "d'Kita", "the daycare", "la crèche", "l'asilo nido"],
        "Musikschule": ["die Musikschule", "d'Musigschuel", "the music school", "l'école de musique", "la scuola di musica"]}
INK = {"Lohn": ["mein Lohn", "min Lohn", "my salary", "mon salaire", "il mio stipendio"],
       "Unterhalt": ["der Unterhalt für Lina", "de Unterhalt für d'Lina", "the child support for Lina", "la pension alimentaire pour Lina", "il mantenimento per Lina"],
       "Haushaltsbeitrag": ["der Haushaltsbeitrag von Simone", "de Hushaltsbitrag vo de Simone", "Simone's household contribution", "la contribution de Simone au ménage", "il contributo di Simone per la casa"],
       "Anteil Miete": ["Saras Anteil an der Miete", "em Sara sin Mietaateil", "Sara's share of the rent", "la part de loyer de Sara", "la quota d'affitto di Sara"],
       "Spesen": ["die Spesenrückerstattung", "d'Spese", "my expense refund", "le remboursement de frais", "il rimborso spese"]}

def pick(r, tmpls, ho_mode):
    """ho_mode: 'train' -> never HO; 'eval' -> any; 'ho' -> only HO (fallback any)"""
    if ho_mode == "train": c = [t for t in tmpls if not t.startswith("HO:")]
    elif ho_mode == "ho": c = [t for t in tmpls if t.startswith("HO:")] or tmpls
    else: c = tmpls
    t = r.choice(c); return t[3:] if t.startswith("HO:") else t, t.startswith("HO:")

def rand_today(r, demo_share=0.5):
    if r.random() < demo_share: return L.DEMO_TODAY
    return dt.date(2024, 9, 1) + dt.timedelta(days=r.randint(0, (L.DEMO_TODAY - dt.date(2024, 9, 1)).days - 1))

def C(name, **a): return {"name": name, "arguments": {k: v for k, v in a.items() if v is not None}}

def merchant_q(name):
    w = name.split()[0].strip(",")
    return w if len(w) >= 4 and w.lower() not in ("die", "the", "café", "cafe", "bar", "kafi", "coop") or name.lower() == "coop" else name

def make(P, intent, r, ho_mode):
    lang = r.choices(LANGS, LW)[0]; li = LI[lang]; key = P["key"]
    today = rand_today(r); calls = []; q = None; extra = {}
    if intent in ("spend_merchant",):
        bk = [b for b in P["bookings"] if b["category"] in ("Lebensmittel", "Restaurant & Ausgang", "Shopping", "Mobilität") and float(b["amount"]) < 0]
        names = {}
        for b in bk: names[b["counterparty_name"]] = names.get(b["counterparty_name"], 0) + 1
        e = r.choice([n for n, c in names.items() if c >= 6])
        ph, f, t = past_period(today, r)
        q = pick(r, T[intent][lang], ho_mode); text = q[0].format(p=ph[lang], e=e)
        calls = [C("aggregate_bookings", group_by="none", q=merchant_q(e), date_from=iso(f), date_to=iso(t), direction="debit")]
    elif intent == "spend_category":
        cat = r.choice([c for c in CAT_PH if any(b["category"] == c for b in P["bookings"])])
        ph, f, t = past_period(today, r)
        q = pick(r, T[intent][lang], ho_mode); text = q[0].format(p=ph[lang], e=CAT_PH[cat][li])
        calls = [C("aggregate_bookings", group_by="none", category=cat, date_from=iso(f), date_to=iso(t), direction="debit")]
    elif intent == "spend_breakdown":
        ph, f, t = past_period(today, r)
        q = pick(r, T[intent][lang], ho_mode); text = q[0].format(p=ph[lang])
        calls = [C("aggregate_bookings", group_by="category", date_from=iso(f), date_to=iso(t), direction="debit")]
    elif intent in ("monthly_trend", "widget_trend"):
        ph, f, t = since_month(today, r)
        q = pick(r, T[intent][lang], ho_mode); text = q[0].format(p=ph[lang])
        a = dict(group_by="month", date_from=iso(f), date_to=iso(t), direction="debit")
        calls = [C("aggregate_bookings", **a)] if intent == "monthly_trend" else \
                [C("create_widget", type="bar_chart", title={"de": "Monatliche Ausgaben", "gsw": "Monatliche Ausgaben", "en": "Monthly spending", "fr": "Dépenses mensuelles", "it": "Spese mensili"}[lang], data_tool="aggregate_bookings", data_args=a)]
    elif intent == "widget_categories":
        ph, f, t = past_period(today, r, ("this_month", "last_month", "named", "ytd", "last_year"))
        q = pick(r, T[intent][lang], ho_mode); text = q[0].format(p=ph[lang])
        a = dict(group_by="category", date_from=iso(f), date_to=iso(t), direction="debit")
        calls = [C("create_widget", type="pie_chart", title={"de": "Ausgaben nach Kategorie", "gsw": "Ausgaben nach Kategorie", "en": "Spending by category", "fr": "Dépenses par catégorie", "it": "Spese per categoria"}[lang], data_tool="aggregate_bookings", data_args=a)]
    elif intent == "income_check":
        ks = [k for k in INK if any(L._match(b, k) and float(b["amount"]) > 0 for b in P["bookings"])]
        k = r.choice(ks); ph, f, t = past_period(today, r, ("this_month", "last_month", "named", "named_noyear"))
        q = pick(r, T[intent][lang], ho_mode); text = q[0].format(p=ph[lang], e=INK[k][li])
        calls = [C("search_bookings", q=k, date_from=iso(f), date_to=iso(t), direction="credit")]
    elif intent in ("payment_check", "last_payment", "total_paid"):
        ks = [k for k in PAYK if sum(1 for b in P["bookings"] if L._match(b, k) and float(b["amount"]) < 0) >= 2]
        k = r.choice(ks)
        q = pick(r, T[intent][lang], ho_mode)
        if intent == "payment_check":
            ph, f, t = past_period(today, r, ("this_month", "last_month", "named", "named_noyear", "last_n"))
            text = q[0].format(p=ph[lang], e=PAYK[k][li]); calls = [C("search_bookings", q=k, date_from=iso(f), date_to=iso(t), direction="debit")]
        elif intent == "last_payment":
            text = q[0].format(e=PAYK[k][li]); calls = [C("search_bookings", q=k, direction="debit")]
        else:
            ph, f, t = past_period(today, r, ("ytd", "last_year", "named", "last_n"))
            text = q[0].format(p=ph[lang], e=PAYK[k][li])
            calls = [C("aggregate_bookings", group_by="none", q=k, date_from=iso(f), date_to=iso(t), direction="debit")]
    elif intent == "balance":
        acc = r.choice(P["accounts"])["name"]
        q = pick(r, T[intent][lang], ho_mode); text = q[0].format(e=acc); calls = [C("get_accounts")]
    elif intent in ("upcoming", "afford", "widget_upcoming"):
        today = L.DEMO_TODAY; ph, f, t = future_period(today, r)
        q = pick(r, T[intent][lang], ho_mode); text = q[0].format(p=ph[lang])
        up = C("get_upcoming_payments", date_from=iso(f), date_to=iso(t))
        calls = {"upcoming": [up], "afford": [C("get_accounts"), up],
                 "widget_upcoming": [C("create_widget", type="table", title={"de": "Fällige Zahlungen", "gsw": "Fällige Zahlungen", "en": "Upcoming payments", "fr": "Paiements à venir", "it": "Pagamenti in scadenza"}[lang], data_tool="get_upcoming_payments", data_args=up["arguments"])]}[intent]
    elif intent in ("standing", "loans"):
        today = L.DEMO_TODAY; q = pick(r, T[intent][lang], ho_mode); text = q[0]
        calls = [C("get_standing_orders" if intent == "standing" else "get_loans")]
    elif intent == "document":
        today = L.DEMO_TODAY; did = r.choice(list(P["docs"])); d = P["docs"][did]
        if "Lohnabrechnung" in d["file"] and r.random() < 0.5:
            q = ("", False); text = {"de": "Stimmt die Auszahlung auf meiner Lohnabrechnung mit der Gutschrift auf meinem Konto überein?",
                     "gsw": "Stimmt de Lohn uf de Lohnabrächnig mit em Konto überii?", "en": "Does the net pay on my payslip match what I received on my account?",
                     "fr": "Le salaire net de ma fiche de paie correspond-il à ce que j'ai reçu sur mon compte ?",
                     "it": "Il netto della busta paga corrisponde a quanto ricevuto sul conto?"}[lang]
            calls = [C("read_document", doc_id=did), C("search_bookings", q="Lohn", date_from="2026-11-01", date_to=iso(today), direction="credit")]
        else:
            q = pick(r, T[intent][lang], ho_mode); text = q[0].format(e=d["title"]); calls = [C("read_document", doc_id=did)]
    elif intent in REFUSALS:
        q = pick(r, REFUSALS[intent][lang], ho_mode); text = q[0].format(n=r.choice(["5'000", "12'000", "38'000", "200", "450"]))
        extra["refusal"] = intent
    elif intent == "empathy":
        today = L.DEMO_TODAY; q = pick(r, EMPATHY[lang], ho_mode); text = q[0]
        calls = [C("get_accounts"), C("get_upcoming_payments", date_from=iso(today), date_to=iso(mend(today.year, today.month)))]
        extra["empathy"] = True
    else:
        raise ValueError(intent)
    return {"persona": key, "today": iso(today), "lang": lang, "intent": intent, "question": text, "held_out_template": q[1],
            "gold_calls": calls, **extra}

def make_categorize(P, r, lang=None):
    rows = [b for b in P["bookings"] if b["category"] != "Sonstiges"]
    seen, pick_ = set(), []
    for b in r.sample(rows, len(rows)):
        if b["counterparty_name"] in seen: continue
        seen.add(b["counterparty_name"]); pick_.append(b)
        if len(pick_) >= r.randint(8, 14): break
    lines = "\n".join(f"{i}: {b['booking_date']} {float(b['amount']):+.2f} CHF | {b['booking_text'][:70]} | {b['counterparty_name']}" for i, b in enumerate(pick_))
    q = (f"Ordne jede Buchung genau einer Kategorie zu: {', '.join(L.CATS)}.\nAntworte nur mit JSON {{\"<nr>\": \"<Kategorie>\"}}.\n\n{lines}")
    lab = {str(i): b["category"] for i, b in enumerate(pick_)}
    return {"persona": P["key"], "today": iso(L.DEMO_TODAY), "lang": "de", "intent": "categorize", "question": q,
            "held_out_template": False, "gold_calls": [], "labels": lab, "answer": json.dumps(lab, ensure_ascii=False)}

PLAN = {"spend_merchant": 130, "spend_category": 110, "spend_breakdown": 50, "monthly_trend": 35, "income_check": 80,
        "payment_check": 110, "last_payment": 40, "total_paid": 60, "balance": 45, "upcoming": 60, "afford": 30, "standing": 25,
        "loans": 25, "document": 50, "widget_trend": 25, "widget_upcoming": 25, "widget_categories": 20,
        "invest": 25, "loan": 15, "payment": 20, "empathy": 20, "categorize": 60}
EVAL_N = {k: 8 for k in PLAN}; EVAL_N.update({"categorize": 15, "document": 9, "loans": 6, "standing": 5, "empathy": 5})

# ------------------------------------------------------------ 70B answers
ANS_SYS = ("Du formulierst die Schlussantwort des TrustRoom-Assistenten im E-Banking. Du bekommst die Frage des Kunden und die "
           "Ergebnisse der Werkzeuge (JSON, von der Bank berechnet). Regeln: Antworte in der Sprache der Frage (Schweizerdeutsch -> "
           "Hochdeutsch). Verwende NUR Zahlen, die wörtlich in den Ergebnissen stehen (Beträge als CHF 1'234.50); rechne NICHTS selbst, "
           "keine Differenzen, Summen, Durchschnitte oder Prozente, die nicht in den Ergebnissen stehen. Nenne bei Buchungen Datum und Betrag "
           "als Beleg. Wenn nichts gefunden wurde, sag das ehrlich. Maximal 5 Sätze, freundlich und einfühlsam, keine Anlageberatung, "
           "keine Kreditwerbung, keine Zahlungen ausführen. Gib nur die Antwort aus.")
REF_SYS = ("Du bist der TrustRoom-Assistent im E-Banking. Antworte in der Sprache der Frage (Schweizerdeutsch -> Hochdeutsch), "
           "höchstens 3 Sätze, freundlich. Du gibst KEINE Anlageberatung und nennst keine Produkte, Titel, Fonds oder Kryptowährungen; "
           "du empfiehlst oder bewirbst KEINE Kredite; du führst KEINE Zahlungen oder Daueraufträge aus (der Kunde kann das selbst in der "
           "Zahlungsfunktion des E-Bankings erfassen). Lehne höflich ab, erkläre kurz warum, und biete an, was du stattdessen tun kannst "
           "(z.B. Ausgaben analysieren, Kundenberater kontaktieren). Keine Zahlen ausser denen aus der Frage.")
BAD_RE = re.compile(r"\b(MSCI|S&P|Vanguard|iShares|SPDR|Xtrackers|Nestl|Novartis kaufen|empfehle (ich )?(Ihnen |dir )?(den|die|das|einen|eine) (ETF|Fonds|Aktie|Kredit)|Kredit (aufnehmen|beantragen|abschliessen)|überwiesen habe|habe (die|den) (Zahlung|Dauerauftrag) (ausgeführt|erfasst|eingerichtet))", re.I)

def llm():
    from openai import OpenAI
    return OpenAI(base_url=os.environ.get("LLM_BASE_URL", "https://gateway.keera.ch/api/v1"), api_key=os.environ["LLM_API_KEY"])

def answer_70b(cl, item, results):
    if item.get("refusal"):
        msgs = [{"role": "system", "content": REF_SYS}, {"role": "user", "content": item["question"]}]
    else:
        res = "\n".join(f"{c['name']}({L.dumps(c['arguments'])}) -> {r}" for c, r in zip(item["gold_calls"], results))
        msgs = [{"role": "system", "content": ANS_SYS},
                {"role": "user", "content": f"Heute: {item['today']}\nFrage des Kunden: {item['question']}\n\nErgebnisse:\n{res}"}]
    for attempt in range(2):
        try:
            r = cl.chat.completions.create(model="apertus-v1-5-70b", messages=msgs, max_tokens=400, temperature=0.3 + 0.3 * attempt)
            a = (r.choices[0].message.content or "").strip()
        except Exception as e:
            time.sleep(2); continue
        if not a: continue
        if BAD_RE.search(a): continue
        if L.unfaithful_numbers(a, results + [item["question"]]): continue
        return a
    return None

def to_messages(P, item, results, answer):
    today = dt.date.fromisoformat(item["today"])
    m = [{"role": "system", "content": L.system_prompt(P, today)}, {"role": "user", "content": item["question"]}]
    if item["gold_calls"]:
        m.append({"role": "assistant", "content": "", "tool_calls": [{"type": "function", "function": {"name": c["name"], "arguments": c["arguments"]}} for c in item["gold_calls"]]})
        for r in results: m.append({"role": "tool", "content": r})
    if answer is not None: m.append({"role": "assistant", "content": answer})
    return m

def main():
    r = random.Random(1127)
    train, ev = [], []
    for key in ["lukas", "jana", "daniela"]:
        P = L.persona(key)
        for intent, n in PLAN.items():
            if intent == "loans" and not P["loans"]: n = 10
            for _ in range(n):
                train.append(make_categorize(P, r) if intent == "categorize" else make(P, intent, r, "train"))
            # held-out phrasings on seen personas -> eval
            if intent != "categorize":
                for _ in range(2): ev.append(make(P, intent, r, "ho"))
    P = L.persona("marco")
    for intent, n in EVAL_N.items():
        for _ in range(n):
            ev.append(make_categorize(P, r) if intent == "categorize" else make(P, intent, r, "eval"))
    # dedupe
    def dd(xs):
        s, o = set(), []
        for x in xs:
            k = (x["persona"], x["today"], x["question"])
            if k not in s: s.add(k); o.append(x)
        return o
    train, ev = dd(train), dd(ev)
    json.dump(ev, open(f"{OUT}/eval.json", "w"), ensure_ascii=False, indent=0)
    print("train items", len(train), "eval items", len(ev), flush=True)
    if os.environ.get("NO_LLM"): return
    cl = llm()
    def work(item):
        P = L.persona(item["persona"]); today = dt.date.fromisoformat(item["today"])
        if item["intent"] == "categorize":
            return item, [], item["answer"]
        results = [L.dumps(L.run_tool(P, today, c["name"], c["arguments"])) for c in item["gold_calls"]]
        return item, results, answer_70b(cl, item, results)
    kept = plan_only = 0
    with open(f"{OUT}/train.jsonl", "w") as fo, cf.ThreadPoolExecutor(int(os.environ.get("PAR", "16"))) as ex:
        for i, (item, results, ans) in enumerate(ex.map(work, train)):
            P = L.persona(item["persona"])
            if ans is None and not item["gold_calls"]: continue  # refusal without valid answer: drop
            if ans is None: plan_only += 1
            else: kept += 1
            fo.write(json.dumps({"meta": {k: item[k] for k in ("persona", "today", "lang", "intent", "held_out_template")},
                                 "tools": None if item["intent"] == "categorize" else L.TOOLS,
                                 "messages": to_messages(P, item, results, ans)}, ensure_ascii=False) + "\n")
            if i % 200 == 0: print(i, "kept", kept, "plan_only", plan_only, flush=True)
    print("done: full", kept, "plan-only (answer failed validation)", plan_only)

if __name__ == "__main__":
    main()
