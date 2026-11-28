"""Question → QuerySpec → code, for free questions about spending / income / counts / lists.

A QuerySpec names every filter the answer depends on: measure, merchants, categories, counterparty / booking-text
terms, direction, period (+ an optional comparison period), grouping, top N and chart. It is filled in two ways:

(a) deterministically from the question (periods via assistant/periods.py plus quarter / Swiss German phrases here;
    merchants matched against the customer's OWN counterparty names, case- and umlaut-insensitive, lightly fuzzy;
    categories via a multilingual keyword map; direction from the verbs), and
(b) by the 8B filling the same JSON schema (one call).

Code wins on every field it detected; the model only fills the rest, and a merchant / category it names is kept only
if it exists in the customer's own data (or literally in the question, so a «no payments to X» answer stays honest).

The spec is executed in code over the ledger (same spending definition as the monthly chart, tools/widget_builder),
and the verdict sentence names the filters and the period actually applied. Slot check: a merchant / category /
counterparty / period the question names is always part of the executed spec; if nothing matches, the answer says
exactly what was not found, never a total of everything. The last spec of a conversation is stored (tool_calls,
tool «query»), so a follow-up («and last year?», «as a chart», «only Coop») changes only the slots it names.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import os
import time
import difflib
import json
import re
import unicodedata
from collections import defaultdict

from trustroom.banking import analytics as A
from trustroom.banking.ledger import Ledger
from trustroom.tools.household_budget import LEFT_BEFORE_SALARY_Q

from . import periods

MEASURES = ("spend", "income", "count", "list", "balance")
GROUPS = ("none", "month", "week", "category", "merchant")
CHARTS = ("none", "bar", "line", "donut", "table")


# ------------------------------------------------------------------------------------------------ normalisation
def norm(s: str) -> str:
    s = (s or "").lower().replace("ä", "a").replace("ö", "o").replace("ü", "u").replace("ß", "ss")
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c))


def _words(s: str) -> list[str]:
    return re.findall(r"[a-z0-9&]+", norm(s))


# ------------------------------------------------------------------------------------------------ categories
# (customer words in en / de / Swiss German / it / fr, slot)
# slot: {"categories": [ledger categories]} or {"terms": [booking-text words]} (+ optional direction / measure)
HEALTH_INSURERS = ["krankenkasse", "krankenversicherung", "assura", "helsana", "kpt", "css", "sanitas", "swica", "visana",
                   "concordia", "groupe mutuel", "atupri", "sympany", "egk", "okk", "mythen", "agrisano", "aquilana"]
CATEGORY_MAP: list[tuple[str, str, dict]] = [
    # payees described in the customer's own words: the concept → the merchants that typically sell it
    ("ev_charging", r"charg\w* (the |my |our )?(e-?|electric )?car|car charg\w*|ev charg\w*|\bladen\b.{0,20}\bauto\b|auto\w* (auf)?lad\w*|"
                    r"e-?auto\w* lad\w*|ladestation\w*|stromtank\w*|supercharg\w*|ricaric\w*.{0,20}auto|recharg\w*.{0,20}voiture|borne\w* de recharge",
     {"terms": ["supercharger", "ionity", "swisscharge", "evpass", "move mobility", "gofast", "ladestation", "e-mobility", "plugsurfing", "charging"], "concept": True}),
    ("kids_courses", r"\bschw[uü]mm\w*|\bschwimm(en|kurs\w*|unterricht|stunde\w*)\b|\bturne\b|\bturnen\b|kinderturn\w*|swimming (lessons?|class\w*)|"
                     r"corso di nuoto|corsi di nuoto|cours de natation|\bginnastica\b|\bgym class\w*",
     {"terms": ["schwimmschul", "schwimmkurs", "kinderturn", "turnverein", "jugendturn", "nuoto", "natation", "swim"], "concept": True}),
    ("appliance_instalment", r"w[aä]sch\w*masch\w*|w[oö]sch\w*masch\w*|washing machine|lavatrice|lave-linge|machine [aà] laver|"
                             r"geschirrsp[uü]l\w*|dishwasher|lavastoviglie|lave-vaisselle|k[uü]hlschrank|fridge|frigo\w*",
     {"terms": ["ratenwerk", "ratenvertrag", "teilzahlung", "ratenzahlung", "cembra", "cashgate", "bob finance", "konsumkredit"], "concept": True}),
    ("child_support", r"unterhalt|alimente|alimant\w*|alimenti\b|child support|mantenimento|pension alimentaire|contribution d'entretien|"
                      r"\b(ihre?|ihrem|sein\w*|his|her)\s+(vater|vatter|father|papa|dad)\b|\w+'s (father|dad)\b|\b(padre|papa) di \w+|\bpere de \w+",
     {"terms": ["unterhalt", "alimente", "alimenti", "pension alimentaire"], "direction": "in", "measure": "income"}),
    ("health_insurance", r"krankenkass\w*|krankechass\w*|chrankechass\w*|krankenversicherung|cassa malati|cassa malattia|caisse maladie|caisse-maladie|"
                         r"assurance maladie|assurance-maladie|health insurance|grundversicherung|praemie\w* der kk",
     {"terms": HEALTH_INSURERS}),
    ("restaurants", r"restaurant\w*|ristorant\w*|eating out|dining|dine out|usswarts \w*ss\w*|uswarts \w*ss\w*|auswarts \w*ss\w*|essen gehen|ga ess\w*|"
                    r"\bausgang\b|\busgang\b|\bsortir\b|sorties?\b|\brestos?\b|\bbars?\b|mangiare fuori|cena fuori|pizzeria|takeaway|take-away|imbiss",
     {"categories": ["Restaurant & Ausgang"]}),
    ("groceries", r"grocer\w*|food shopping|supermarket\w*|lebensmittel\w*|wocheneinkauf|poschte|poschtet|\bspesa\b|alimentari|supermercat\w*|"
                  r"\bcourses\b|epicerie|supermarche\w*|\bcommissioni\b|einkaufe? im supermarkt",
     {"categories": ["Lebensmittel"]}),
    ("subscriptions", r"\babos?\b|abonnement\w*|abbonament\w*|subscription\w*|streaming",
     {"categories": ["Abos & Telekom"]}),
    ("electricity", r"electricity|\bstrom\w*|elektrizitat|elettricita|\bcorrente\b|electricite|\benerg\w*",
     {"terms": ["strom", "elektrizit", "ekz", "ewz", "energie", "stadtwerk", "bkw", "ckw", "axpo", "groupe e", "romande energie", "aet", "werke"]}),
    ("transport", r"\bmobilit\w*|\btransport\w*|\btrasport\w*|offentliche? verkehr|\boev\b|\bov\b|\bsbb\b",
     {"categories": ["Mobilität"]}),
    ("holidays", r"\bferien\b|\bferie\b|holiday\w*|vacation\w*|vacanz\w*|vacances|\burlaub\b|freizeit|leisure|tempo libero|loisirs",
     {"categories": ["Freizeit & Ferien"]}),
    ("shopping", r"\bshopping\b|kleider|clothes|clothing|vestiti|abbigliamento|vetements|\bhabits\b",
     {"categories": ["Shopping"]}),
    ("health", r"\bhealth\b|gesundheit|\bsalute\b|\bsante\b|apothek\w*|pharmac\w*|farmaci\w*|arzt\b|arztin|doctor\w*|medecin|medico",
     {"categories": ["Gesundheit"]}),
    ("children", r"\bkinder\b|\bchind\w*|children|\bkids\b|\bfigli\b|\benfants\b|kita\b|krippe|childcare|daycare|garderie|creche|asilo nido",
     {"categories": ["Kinder & Familie"]}),
    ("cash", r"\bbargeld\b|\bcash\b|argent liquide|bancomat|geldautomat|contanti|especes|\batm\b",
     {"categories": ["Bargeld"]}),
    ("insurance", r"versicherung\w*|insurance\w*|assicurazion\w*|assurance\w*",
     {"categories": ["Versicherungen"]}),
    ("telecom", r"\bhandy\b|natel|\bphone\b|mobile abo|internet|telefon\w*|telecom\w*",
     {"categories": ["Abos & Telekom"]}),
    ("rent", r"\brent\b|\bmiete\w*|\bmieti\b|mietzins|affitt\w*|pigione|\bloyers?\b",
     {"terms": ["miete", "mietzins", "loyer", "affitto", "pigione"]}),
    ("salary", r"\bsalary\b|\bsalaries\b|paycheck|\bwages?\b|\blohn\w*|\bsalar\w*|gehalt|stipendi\w*|salaire\w*",
     {"terms": ["lohn", "salar", "gehalt", "salaire", "stipendio"], "types": ["salary"], "direction": "in", "measure": "income"}),
    ("orthodontist", r"orthodont\w*|kieferorthop\w*|ortodon\w*|zahnspange|braces", {"terms": ["kieferortho", "orthodont", "ortodon"]}),
    ("fitness", r"\bgym\b|fitness|palestra|salle de sport", {"terms": ["fitness", "gym"]}),
    ("dentist", r"dentist\w*|zahnarzt\w*|zahnarzt\w*|dentiste", {"terms": ["zahnarzt", "zahnmedizin", "dental", "dentist"]}),
    ("leasing", r"\bleasing\w*|leasingrate\w*|\blocation-vente\b",
     {"terms": ["leasingvertrag", "leasingrate", "leasing-rate", "leasing rate", "leasing ag", "leasing sa", "leasing gmbh", "auto-leasing",
                "autoleasing", "leasing "]}),
]
CAT_LABEL = {   # label of a slot in the verdict, per language
    "child_support": {"en": "child support received", "de": "Unterhalt (Eingänge)", "it": "alimenti ricevuti", "fr": "pension alimentaire reçue"},
    "health_insurance": {"en": "health insurance", "de": "Krankenkasse", "it": "cassa malati", "fr": "caisse maladie"},
    "restaurants": {"en": "restaurants & going out", "de": "Restaurant & Ausgang", "it": "ristoranti e uscite", "fr": "restaurants et sorties"},
    "groceries": {"en": "groceries", "de": "Lebensmittel", "it": "spesa alimentare", "fr": "courses alimentaires"},
    "subscriptions": {"en": "subscriptions & telecom", "de": "Abos & Telekom", "it": "abbonamenti e telecom", "fr": "abonnements et télécom"},
    "electricity": {"en": "electricity & energy", "de": "Strom & Energie", "it": "elettricità ed energia", "fr": "électricité et énergie"},
    "transport": {"en": "mobility", "de": "Mobilität", "it": "mobilità", "fr": "mobilité"},
    "holidays": {"en": "leisure & holidays", "de": "Freizeit & Ferien", "it": "tempo libero e vacanze", "fr": "loisirs et vacances"},
    "shopping": {"en": "shopping", "de": "Shopping", "it": "shopping", "fr": "shopping"},
    "health": {"en": "health", "de": "Gesundheit", "it": "salute", "fr": "santé"},
    "children": {"en": "children & family", "de": "Kinder & Familie", "it": "figli e famiglia", "fr": "enfants et famille"},
    "cash": {"en": "cash withdrawals", "de": "Bargeld", "it": "prelievi di contanti", "fr": "retraits d'espèces"},
    "insurance": {"en": "insurance", "de": "Versicherungen", "it": "assicurazioni", "fr": "assurances"},
    "telecom": {"en": "phone & internet", "de": "Telefon & Internet", "it": "telefono e internet", "fr": "téléphone et internet"},
    "rent": {"en": "rent", "de": "Miete", "it": "affitto", "fr": "loyer"},
    "salary": {"en": "salary", "de": "Lohn", "it": "stipendio", "fr": "salaire"},
    "kids_courses": {"en": "courses", "de": "Kurse", "it": "corsi", "fr": "cours"},
    "ev_charging": {"en": "car charging", "de": "Auto laden", "it": "ricarica auto", "fr": "recharge de la voiture"},
    "appliance_instalment": {"en": "appliance instalments", "de": "Ratenzahlung Haushaltgerät", "it": "rate elettrodomestico", "fr": "mensualités appareil"},
    "orthodontist": {"en": "orthodontist", "de": "Kieferorthopädie", "it": "ortodontista", "fr": "orthodontiste"},
    "fitness": {"en": "fitness", "de": "Fitness", "it": "palestra", "fr": "fitness"},
    "dentist": {"en": "dentist", "de": "Zahnarzt", "it": "dentista", "fr": "dentiste"},
    "leasing": {"en": "leasing", "de": "Leasing", "it": "leasing", "fr": "leasing"},
}
SLOT_BY_NAME = {name: slot for name, _rx, slot in CATEGORY_MAP}
LEDGER_CATEGORIES = sorted({c for _n, _r, s in CATEGORY_MAP for c in s.get("categories", [])})

# ------------------------------------------------------------------------------------------------ intents
HOW_MUCH = re.compile(r"\b(how much|how many|wie ?viel\w*|wie ?vill?\w*|wiviel\w*|wievil\w*|wiefil\w*|quant[oaie]\b|quante volte|combien|total\w*|insgesamt|"
                      r"im ganzen|in totale|en tout|sum)\b", re.I)
SPEND_VERB = re.compile(r"\b(spen[dt]\w*|paid|pay|cost\w*|usg\w*|usgeh\w*|ausgegeben|ausgaben|ausgeben|bezahlt|zahlt|gezahlt|zalt|kostet|"
                        r"gekostet|koschtet|kostet|choschtet|gchoschtet|zahle|zahlen|zahl|speso|spese|spendo|pagat\w*|pago|costat\w*|depens\w*|paye\w*|paie|coute\w*|went|gone|ane)\b", re.I)
INCOME_VERB = re.compile(r"\b(receiv\w*|earn\w*|came in|income|eingegangen|eingang\w*|erhalten|bekommen|ubercho\w*|uberchoo\w*|verdien\w*|"
                         r"incassat\w*|ricevut\w*|entrat\w*|guadagn\w*|recu\w*|touche\w*|gagne\w*|"
                         r"verkauft|verchauft|sold|selling|venduto|vendut[aie]|vendu[es]?)\b", re.I)
# «wie viel hat mir Mama geschickt und wie viel ich ihr?», «what did she send me and what did I send her?»: both directions
TO_ME = re.compile(r"\b(hat|het|hät|have|has|did|ha|a)\s+(mir|me|mi|m)\b.{0,40}\b(geschickt|gschickt|überwiesen|gezahlt|bezahlt|gegeben|sent|paid|given|"
                   r"mandat\w*|inviat\w*|dat\w*|envoy\w*|donn\w*|vers\w*)|\b(sent|paid|gave) me\b|\b(mi ha|m'a) \w+", re.I)
FROM_ME = re.compile(r"\b(ich (ihr|ihm|ihnen|em|ere)|i (her|him|them)|i sent|i paid|io a (lei|lui)|io (le|gli) ho|moi à (elle|lui)|je (lui|leur) ai)\b", re.I)
COUNT_WORD = re.compile(r"\b(how many (times|payments|purchases|transactions)|wie ?oft|wie ?viele (mal|zahlungen|einkaufe|buchungen)|"
                        r"quante volte|quanti (pagamenti|acquisti)|combien de fois|combien de (paiements|achats))\b", re.I)
LIST_WORD = re.compile(r"\b(list|show me (all|the|my)|zeig\w* (mir )?(alle|die|meine)|which (payments|purchases)|welche (zahlungen|einkaufe)|"
                       r"elenca|mostra\w*|quali (pagamenti|acquisti)|liste|montre\w*|quels (paiements|achats)|wann|when|quando|quand)\b", re.I)
PUNCTUAL = re.compile(r"\b(punktlich|rechtzeitig|on time|in time|puntual\w*|in tempo|a l'heure|a temps|arrived|angekommen|eingetroffen|gekommen|cho|"
                      r"arrivat\w*|arrive\w*)\b", re.I)

# specific intents with their own computed tools: never answered by this path
EXCLUDE = re.compile(
    r"leisten|afford|permett\w*|reicht|enough|abbastanza|assez|"                         # afford / will it last
    r"hypo\w*|mortgage|ipotec\w*|hypoth\w*|saron|tranche|"                                 # mortgage
    r"\bentro\b|devo pagare|bis ende|by the end|until the end|d'ici (la )?fin|muss ich .{0,20}zahlen|dois.{0,12}payer|have to pay|"
    r"rechnung\w*|\bbills?\b|fattur\w*|factur\w*|mahnung\w*|reminder|richiam\w*|rappel|due\b|fallig|scaden\w*|echeanc\w*|"  # bills due
    r"schuld\w*|\bowe\b|debit[oi]\b|dette\w*|"                                              # debts
    r"steuer\w*|\btax\w*|impost\w*|\btasse\b|impot\w*|"                                     # taxes
    r"fixkost\w*|fixed costs|costi fissi|frais fixes|budget|"                               # budget
    r"\bresta\b|ubrig|left over|left after|reste\b|"                                        # left after rent
    r"saldo|balance|kontostand|\bsolde\b|vermogen|"                                         # balances
    r"widget|dashboard|"                                                                    # widgets: their own builder
    r"rente\b|pension\w*|vorsorge|pensionskasse|\bpk\b|\b3a\b|saule|"                       # pension
    r"kundig\w*|vertrag|contract|contratto|contrat|"
    r"\bshould\b|\bsoll\w*|dovrei|devrais|instal+ments?|\braten\b|\brate\b|mensualit\w*|all at once|auf einmal|in una volta|en une fois",                                        # documents / contracts
    re.I)
YES_NO = re.compile(r"^\W*(did|have|has|do|does|is|are|hab|habe|han|hani|hast|hat|isch|ist|sind|ho|hai|ha|abbiamo|ai-je|as-tu|a-t-il|est-ce)\b", re.I)
RECURRING = re.compile(r"recurring|wiederkehrend|regelmassig|ricorrent\w*|regolar\w*|recurrent\w*|regulier\w*|more expensive|teurer|piu car\w*|plus cher|"
                       r"standing order|dauerauftr\w*|ordine permanente|ordre permanent|on track|im plan", re.I)
RENT_CHECK = re.compile(r"(miete|rent|affitto|loyer).{0,60}(stimmt|ubereinstimm|match|corrispond|correspond)", re.I)
SALARY_ARRIVED = re.compile(r"(lohn|salary|stipendio|salaire).{0,40}(arrived|gekommen|eingegangen|angekommen|\bda\b|arrivat|arrive)|"
                            r"(arrived|gekommen|eingegangen|angekommen|arrivat|arrive).{0,40}(lohn|salary|stipendio|salaire)", re.I)

# ------------------------------------------------------------------------------------------------ periods
LAST_QUARTER = re.compile(r"\b(last|previous|past)\s+quarter\b|\b(letzt\w*|letscht\w*|vergangen\w*|vorig\w*)\s+quartal\b|"
                          r"\bvorquartal\b|ultimo trimestre|trimestre (scorso|precedente|passato)|dernier trimestre|trimestre (dernier|passe|precedent)", re.I)
THIS_QUARTER = re.compile(r"\b(this|current)\s+quarter\b|\b(dieses|diesem|aktuell\w*|dis|dises|diss)\s+quartal\b|questo trimestre|ce trimestre", re.I)
THIS_YEAR_GSW = re.compile(r"\b(dis|dises|diss|disem|dem)\s+(jahr|jar|johr)\b|\bheuer\b|\bhuur\b|\bhur\b", re.I)
SAME_LAST_YEAR = re.compile(r"(glich\w*|gleich\w*|same|stess\w*|meme)\s+\w*\s*(quartal|quarter|trimestre|monat|monet|month|mese|mois|zit|zeit|period\w*|zeitraum)?.{0,25}"
                            r"(letscht\w* (jahr|jar|johr)|letzt\w* jahr\w*|last year|previous year|anno (scorso|precedente)|l'an(nee)? derni\w*|vorjahr\w*)|"
                            r"^\W*(und|and|e|et)?\W*(im )?(vorjahr|letscht (jahr|jar|johr)|letztes jahr|last year|l'anno scorso|anno scorso|l'an dernier|l'annee derniere)\W*$|"
                            r"(a year earlier|a year ago|ein jahr (vorher|fruher)|vor einem jahr|vor eim jahr|vor (eme|em) johr|un anno prima|un anno fa|un an plus tot|il y a un an)|"
                            r"(letscht\w* (jahr|jar|johr)|letzt\w* jahr\w*|last year|previous year|anno (scorso|precedente|passato)|l'an(nee)? (derni|pass)\w*|vorjahr\w*)"
                            r".{0,25}(glich\w*|gleich\w*|same|stess\w*|meme)\s+(quartal|quarter|trimestre|monat\w*|monet|month\w*|mese|mesi|mois|zit\w*|zeit\w*|period\w*|zeitraum)", re.I)
SAME_WORD = re.compile(r"\b(glich\w*|gleich\w*|same|stess\w*|meme|selbe\w*)\b", re.I)
SINCE_START = re.compile(r"\b(since|seit|seitdem|da quando|depuis)\b", re.I)


def _q_bounds(y: int, q: int) -> tuple[str, str]:
    end = dt.date(y + (q == 4), 1 if q == 4 else 3 * q + 1, 1) - dt.timedelta(days=1)
    return f"{y}-{3 * q - 2:02d}-01", end.isoformat()


def period_of(text: str, today: dt.date) -> tuple[str, str] | None:
    t = norm(text)
    if LAST_QUARTER.search(t):
        q = (today.month - 1) // 3 + 1
        y, q = (today.year - 1, 4) if q == 1 else (today.year, q - 1)
        return _q_bounds(y, q)
    if THIS_QUARTER.search(t):
        q = (today.month - 1) // 3 + 1
        return _q_bounds(today.year, q)[0], today.isoformat()
    if (qr := periods.quarter(text, today)):
        return qr
    if THIS_YEAR_GSW.search(t):
        return f"{today.year}-01-01", today.isoformat()
    return periods.resolve(text, today)


def shift_year(p: tuple[str, str], today: dt.date, exact: bool = False) -> tuple[str, str]:
    """The period one year earlier. «same period / gleiche Periode» (exact): the same dates; a plain «last year» after
    «this year» to date: the whole previous year."""
    a, b = dt.date.fromisoformat(p[0]), dt.date.fromisoformat(p[1])
    if a.month == 1 and a.day == 1 and b == today and not exact:   # this year to date → the whole previous year
        return f"{a.year - 1}-01-01", f"{a.year - 1}-12-31"
    def back(d):
        try:
            return d.replace(year=d.year - 1)
        except ValueError:
            return d.replace(year=d.year - 1, day=28)
    a2, b2 = back(a), back(b)
    if b.month != (b + dt.timedelta(days=1)).month:   # a month end stays a month end
        b2 = (b2.replace(day=1) + dt.timedelta(days=32)).replace(day=1) - dt.timedelta(days=1)
    return a2.isoformat(), b2.isoformat()


# ------------------------------------------------------------------------------------------------ merchants
GENERIC = set("""the and und with for von bei bar park ag sa gmbh ltd inc bank demo zurich zuerich bern basel winterthur stadt
privatkonto sparkonto konto account depot hotel cafe restaurant market markt shop store pay twint post online service services
kinder kind spar coop- die der das den dem des ein eine einen einem einer le la les il lo gli un une uno una del della des du and und oder per pour con avec mit meine mein ihre ihr sein seine mio mia mon ma mes tout alle all wie was wer who what""".split()) - {"coop"}
try:   # the shared stopwords of the booking search: never a merchant
    from trustroom.banking.core import STOP as _STOP
    from trustroom.tools.search import EXTRA_STOP as _EXTRA
    GENERIC |= {norm(w) for w in _STOP | _EXTRA}
except Exception:
    pass


def vocabulary(led: Ledger) -> dict[str, str]:
    """normalised key token → display name, from the customer's own counterparties (first significant word, and the
    full name for persons/companies with two words)."""
    voc: dict[str, str] = {}
    counts: dict[str, int] = defaultdict(int)
    for e in led.entries:
        cp = (e.counterparty or "").strip()
        if not cp or e.own_transfer:
            continue
        ws = _words(cp)
        if not ws:
            continue
        first = ws[0]
        if len(first) >= 3 and first not in GENERIC and not first.isdigit():
            counts[first] += 1
            voc.setdefault(first, cp.split()[0].strip(",.()"))
        if len(ws) >= 2 and re.match(r"^[A-ZÄÖÜ][a-zäöüéè]+ [A-ZÄÖÜ][a-zäöüéè]+$", cp):   # «Patrick Rüegg»: the surname as well
            last = ws[1]
            if len(last) >= 4 and last not in GENERIC:
                voc.setdefault(last, cp)
        # the payee's full name and its leading word groups («Too Good To Go», «Pizzeria da Angelo», «Bar Rossi»,
        # «Tesla Supercharger»): a question that names the payee matches exactly that payee, not every «Pizzeria …»
        orig = re.findall(r"[\w&]+", cp)
        if len(ws) >= 2 and len(orig) == len(ws):
            for k in range(len(ws), 1, -1):
                key = " ".join(ws[:k])
                if all(w in GENERIC or w.isdigit() and len(w) < 3 for w in ws[:k]):
                    continue
                voc.setdefault(key, " ".join(orig[:k]))
            # a brand word inside the payee name («Apple iCloud+» → «iCloud», «Google YouTube» → «YouTube»): the customer
            # names the product, not the company; mixed case marks it as a brand, not a place or a generic word
            for k in range(1, len(ws)):
                if len(orig[k]) >= 4 and re.match(r"^[a-zA-Z][a-z]*[A-Z]\w*$", orig[k]) and ws[k] not in GENERIC:
                    voc.setdefault(ws[k], " ".join(orig[:k + 1]))
    return voc


def merchants_in(text: str, voc: dict[str, str]) -> list[str]:
    out = []
    ws = _words(text)
    raw = re.findall(r"[\w&]+", (text or "").lower())
    raw = raw if len(raw) == len(ws) else [None] * len(ws)
    multi = sorted({len(k.split()) for k in voc if " " in k}, reverse=True)
    covered: set[int] = set()
    found: list[tuple[int, str]] = []
    for n in multi:   # payee names of several words, longest first
        for i in range(len(ws) - n + 1):
            if covered & set(range(i, i + n)):
                continue
            key = " ".join(ws[i:i + n])
            if key in voc:
                covered |= set(range(i, i + n))
                if voc[key] not in [x for _p, x in found]:
                    found.append((i, voc[key]))
    for i, w in enumerate(ws):
        if i in covered or len(w) < 3 or w in GENERIC:
            continue
        if raw[i] and re.search(r"[äöü]", raw[i]) and w in voc and not re.search(r"[äöüÄÖÜ]", voc[w]):
            continue   # «über» is not «Uber»
        key = w if w in voc else None
        if not key and len(w) >= 5:
            close = difflib.get_close_matches(w, [k for k in voc if len(k) >= 5 and " " not in k], n=1, cutoff=0.86)
            if not close and len(w) >= 9:   # dialect spelling of a long name («Musigschuel» → «Musikschule»): same start, same length
                close = [k for k in difflib.get_close_matches(w, [k for k in voc if " " not in k and abs(len(k) - len(w)) <= 1 and k[:3] == w[:3]],
                                                              n=1, cutoff=0.8)]
            key = close[0] if close else None
        if key and voc[key] not in [x for _p, x in found]:
            found.append((i, voc[key]))
    return [x for _p, x in sorted(found, key=lambda p: p[0])]   # in the order the question names them


NAMED_RX = re.compile(r"\b(?:bei|at|to|an|chez|da|presso|from|von|aus)\s+([A-ZÄÖÜ][\w&'.-]{2,}(?:\s+[A-ZÄÖÜ][\w&'.-]+)?)")


def named_unknown(text: str, voc: dict[str, str], today: dt.date) -> list[str]:
    """Capitalised names after «bei / at / to / chez / da …» that are no counterparty of this customer: a named slot
    that cannot be found (answered as «no payments to X», never as a total of everything)."""
    out = []
    for m in NAMED_RX.finditer(text or ""):
        name = m.group(1)
        if merchants_in(name, voc) or any(re.search(rx, norm(name)) for _n, rx, _s in CATEGORY_MAP) or period_of(name, today):
            continue
        if norm(name) in {"mir", "me", "mich", "uns", "us", "moi", "me", "march", "marz", "may", "mai", "june", "juni", "july", "juli"}:
            continue
        out.append(name)
    return out


# ------------------------------------------------------------------------------------------------ extraction
def empty_spec() -> dict:
    return {"measure": "spend", "merchants": [], "categories": [], "types": [], "slots": [], "counterparty_text": [], "direction": "out",
            "period": None, "compare_period": None, "group_by": "none", "top_n": None, "chart": "none", "unknown": [], "avg": False,
            "compare_merchants": False, "text_terms": [], "weekpart": None, "aliases": [], "resolved_words": []}


EXAMPLES_RX = re.compile(r"\.\.\.|…|\betc\b|\bz\.\s?b\.|\bzb\b|\be\.g\.|\bsuch as\b|\bad esempio\b|\bper esempio\b|\bpar exemple\b|\bzum beispiel\b|\bu\.a\.", re.I)
AVG_RX = re.compile(r"\b(im schnitt|im durchschnitt|durchschnitt\w*|schnitt|average|avg|in media|media mensile|mediamente|en moyenne|moyenne|im mittel)\b", re.I)
COMPARE_RX = re.compile(r"\b(vs\.?|versus|compar\w*|vergl\w*|vergliich\w*|gegenuber|rispetto|confront\w*|par rapport|contre|against|"
                        r"(mehr|weniger|more|less|piu|meno|plus|moins)\b.{0,30}\b(als|than|di|que|o|oder|or|ou)\b|"
                        r"\b(oder|or|o|ou)\b.{0,40}\b(mehr|more|piu|plus|weniger|less|meno|moins))", re.I)
ADD_RX = re.compile(r"\b(dazu\w*|zusammen|zäme|zame|inklusive|inkl|plus|also|including|include|add|anche|aggiung\w*|compres[oa]|incluso|aussi|ajout\w*|y compris|en plus|"
                    r"together|combined|altogether|both|beide\w*|insieme|entrambi|ensemble|les deux)\b", re.I)
# «e da Interdiscount? dove ho speso di più?», «and Coop? where did I spend more?»: a new payee AND which of the two is more
WHICH_MORE = re.compile(r"\b(wo|where|dove|ou|welche\w*|which|quale|quali|lequel|laquelle|bei wem|chez qui)\b.{0,30}\b(mehr|more|piu|plus|meisten|most|weniger|less|meno|moins)\b|"
                        r"\b(di piu|am meisten|le plus|the most|mehr ausgegeben|spent more|speso di piu|depense plus)\b", re.I)
REMOVE_RX = re.compile(r"\b(ohne|without|exclud\w*|except|ausser|senza|tranne|escludi\w*|sans|sauf|hors)\b", re.I)
BOTH_RX = re.compile(r"\b(beide\w*|both|entrambi|tutti e due|les deux|ambedue)\b", re.I)
JOB_START = re.compile(r"(since|seit|seitdem|da quando|depuis)\b.{0,40}\b(job|stelle|arbeit|lavoro|impiego|travail|emploi|poste|stellenantritt|angefangen|"
                       r"started (my|the) (job|work)|ho iniziato|commence)", re.I)


CHART_WORDS = [
    ("donut", r"\b(pie|donut|doughnut|torte\w*|kuchen\w*|torta|camembert|ring\w*)\b"),
    ("line", r"\b(line|linie\w*|linea|courbe|ligne|verlauf)\b"),
    ("table", r"\b(table|tabelle|tabella|tableau|liste als tabelle)\b"),
    ("bar", r"\b(bar|balken\w*|barre\w*|colonn\w*|chart|graph\w*|grafik|\w*diagramm\w*|grafico|graphique|plot|visual\w*|saulen\w*|column\w*|histogram\w*)\b"),
]
GROUP_WORDS = [
    ("month", r"\b(per|pro|by|each|nach|je|al|par|per ogni)\s+(month|monat|monet|mese|mois)\b|\bmonthly\b|monatlich|mensil\w*|mensuel\w*|monet fur monet|monat fur monat"),
    ("week", r"\b(per|pro|by|each|nach|je|alla|par)\s+(week|woche|wuche|settimana|semaine)\b|\bweekly\b|wochentlich"),
    ("category", r"\b(per|pro|by|nach|je|par)\s+(category|kategorie\w*|categoria|categorie)\b"),
    ("merchant", r"\b(per|pro|by|nach|je|par)\s+(merchant|shop|geschaft|laden|händler|handler|negozio|commercant|magasin)\b"),
]
BIGGEST_RX = re.compile(r"\b(biggest|largest|highest|most expensive|grosst\w*|grosste\w*|hochst\w*|teuerst\w*|piu grand\w*|piu car\w*|"
                        r"piu costos\w*|maggior\w*|plus gros\w*|plus grand\w*|plus cher\w*)\b.{0,30}\b(single|einzel\w*|purchase|payment|"
                        r"kauf\w*|einkauf\w*|zahlung\w*|betrag|acquist\w*|pagament\w*|spesa|achat\w*|paiement\w*|depense\w*|one|item|posten)\b"
                        r"|\b(einzel\w*|single|acquist\w*|pagament\w*|spesa|achat\w*|paiement\w*|depense\w*)\b.{0,20}\b(grosst\w*|biggest|largest|hochst\w*|piu grand\w*|piu alt\w*|plus gros\w*|plus grand\w*|plus cher\w*)\b")
REMAINING_RX = re.compile(r"\b(noch offen\w*|offen\w* (raten|zahlungen)|verbleibend\w*|ausstehend\w*|restlich\w*|noch zu (zahlen|bezahlen)|"
                          r"remaining|left to pay|still (open|due|to pay)|outstanding|how many .{0,30}\bleft\b|rimanent\w*|restant\w*|"
                          r"ancora da (pagare|versare)|mancan\w*|reste(nt)? a payer|encore a payer|encore ouvert\w*)\b")
INSTALMENT_RX = re.compile(r"\b(?:rate|rata|tranche|instal{1,2}ment|échéance|echeance)\s*(\d{1,3})\s*/\s*(\d{1,3})\b", re.I)
TOP_RX = re.compile(r"\btop\s*(\d{1,2})\b|\b(\d{1,2})\s+(biggest|largest|grossten|grosste|piu grandi|plus grand\w*)\b")


def extract(text: str, led: Ledger, voc: dict[str, str] | None = None) -> dict:
    """The deterministic part of the spec, plus `detected`: the fields the code read from the question itself."""
    voc = voc if voc is not None else vocabulary(led)
    t = norm(text)
    spec = empty_spec()
    det = set()
    t_cat = re.sub(r"\bbar\s*(chart|graph|diagram\w*|plot)s?\b", " chart ", t)   # «a bar chart» is no bar (going out)
    for name, rx, slot in CATEGORY_MAP:
        if re.search(rx, t_cat):
            if name == "insurance" and "health_insurance" in spec["slots"]:
                continue
            if name == "health" and "health_insurance" in spec["slots"]:
                continue
            spec["slots"].append(name)
            spec["categories"] += [c for c in slot.get("categories", []) if c not in spec["categories"]]
            spec["counterparty_text"] += [w for w in slot.get("terms", []) if w not in spec["counterparty_text"]]
            spec["types"] += [w for w in slot.get("types", []) if w not in spec["types"]]
            if slot.get("direction"):
                spec["direction"] = slot["direction"]
                det.add("direction")
            if slot.get("measure"):
                spec["measure"] = slot["measure"]
                det.add("measure")
            if slot.get("concept"):
                # a payee described in own words («charging the car»): the customer's own payees that sell it become named payees
                own = sorted({e.counterparty for e in led.entries if e.amount < 0 and (e.counterparty or "").strip()
                              and any(w in norm(f"{e.counterparty} {e.text}") for w in slot.get("terms", []))})
                if 0 < len(own) <= 6:
                    spec["merchants"] = list(dict.fromkeys((spec.get("merchants") or []) + own))
                    det.add("merchants")
    specific = {"orthodontist", "dentist", "health_insurance", "child_support"}
    if set(spec["slots"]) & specific and set(spec["slots"]) & {"children", "health"}:
        # «the kids' orthodontist»: the specific payee type decides; the broad category word is not a second filter
        keep = [x for x in spec["slots"] if x not in ("children", "health")]
        spec["slots"], spec["categories"] = keep, [c for x in keep for c in SLOT_BY_NAME[x].get("categories", [])]
    if "orthodontist" in spec["slots"] and "dentist" in spec["slots"]:
        spec["slots"].remove("dentist")
        spec["counterparty_text"] = [w for w in spec["counterparty_text"] if w not in SLOT_BY_NAME["dentist"]["terms"]]
    if spec["slots"]:
        det.add("categories")
    ms = merchants_in(text, voc)
    # a merchant that is only the word of a detected category («Strom» → «Stadtwerk»?) stays; a person named in a
    # child-support question is the payer, already covered by the booking-text terms
    if "child_support" in spec["slots"]:
        ms = []
    ms = [m for m in ms if not any(o != m and norm(o).startswith(norm(m) + " ") for o in ms)]   # «Kita» inside «Kita Sunneschii»
    if ms:
        spec["merchants"] = list(dict.fromkeys((spec.get("merchants") or []) + ms))
        det.add("merchants")
        # «Mama (Ruth Bachmann)»: the person's full name in brackets is the same payee (a credit «Gutschrift Ruth Bachmann»)
        al = set()
        for e in led.entries:
            mm = re.match(r"^\s*([^()]+?)\s*\(([^()]{4,60})\)\s*$", e.counterparty or "")
            if mm and any(norm(mm.group(1)) == norm(m) or norm(e.counterparty).startswith(norm(m)) for m in ms):
                al.add(mm.group(2).strip())
        spec["aliases"] = sorted(al)
        if spec["slots"] and not EXAMPLES_RX.search(text or "") and "child_support" not in spec["slots"]:
            # named payees beat category words («Ausgang-Ausgaben (Kaufleuten, Bar Rossi)», «Restaurant Engel»):
            # exactly those payees, no category added (unless the names are only examples: «…», «etc.», «z.B.»);
            # a category whose own word is the payee's name («Bargeld am Bancomat») stays
            rest = t
            for m in ms:
                rest = re.sub(r"(?<![a-z0-9])" + re.escape(norm(m)) + r"(?![a-z0-9])", " ", rest)
            keep = [x for x in spec["slots"] if any(re.fullmatch(rf"(?:{rx})", norm(m)) and re.search(rx, rest)
                                                    for n_, rx, _s in CATEGORY_MAP if n_ == x for m in ms)]
            spec["slots"] = keep
            spec["categories"] = [c for x in keep for c in SLOT_BY_NAME[x].get("categories", [])]
            spec["counterparty_text"] = [w for x in keep for w in SLOT_BY_NAME[x].get("terms", [])]
            spec["types"] = [w for x in keep for w in SLOT_BY_NAME[x].get("types", [])]
    # «(Betreuung Schule, Schwimmschule, Kinderarzt)»: listed items that are no payee but a phrase of the customer's own
    # booking texts are matched as that phrase (whole words), next to the named payees
    terms = []
    for grp in re.findall(r"\(([^)]{3,160})\)", text or ""):
        for item in re.split(r",|;|\bund\b|\band\b|\be\b|\bet\b|/", grp):
            it = norm(item).strip(" .")
            if len(it) < 4 or it in GENERIC or merchants_in(item, voc) or EXAMPLES_RX.search(item):
                continue
            rx = re.compile(r"(?<![a-z0-9])" + re.escape(it) + r"(?![a-z0-9])")
            if any(rx.search(norm(e.text)) or rx.search(norm(e.counterparty or "")) for e in led.entries if e.amount < 0):
                terms.append(item.strip(" ."))
    if terms and (ms or not EXAMPLES_RX.search(text or "")):
        spec["text_terms"] = terms
        det.add("merchants")
        if not ms and spec["slots"]:
            spec["slots"], spec["categories"], spec["counterparty_text"], spec["types"] = [], [], [], []
    spec["unknown"] = named_unknown(text, voc, led.today) if not ms else []
    if spec["unknown"]:
        det.add("merchants")
    per = period_of(text, led.today)
    if JOB_START.search(t):   # «since I started my job»: from the first salary
        sal = sorted(e.date for e in led.entries if e.amount > 0 and (e.type == "salary" or re.search(r"\b(lohn|salar|gehalt|salaire|stipendio)", norm(e.text))))
        if sal:
            per = (sal[0], led.today.isoformat())
    if per and ms and periods.SCHOOL_YEAR.search(text or ""):
        # «im letzten Kita-Jahr»: the last school year in which the named payee was paid (stepping back while it is empty)
        f0, t0 = per
        for _ in range(4):
            if any(f0 <= e.date <= t0 and e.amount < 0 and any(_rx_word([m]).search(norm(e.counterparty or e.text)) for m in ms) for e in led.entries):
                break
            f0, t0 = f"{int(f0[:4]) - 1}{f0[4:]}", f"{int(t0[:4]) - 1}{t0[4:]}"
        else:
            f0, t0 = per
        per = (f0, t0)
    if per:
        spec["period"] = list(per)
        det.add("period")
    cmp_ = periods.compare(text, led.today)
    if cmp_:
        spec["period"], spec["compare_period"] = list(cmp_[0]), list(cmp_[1])
        det |= {"period", "compare_period"}
    if "measure" not in det:
        if COUNT_WORD.search(t):
            spec["measure"] = "count"
            det.add("measure")
        elif INCOME_VERB.search(t) and not SPEND_VERB.search(t):
            spec["measure"], spec["direction"] = "income", "in"
            det |= {"measure", "direction"}
        elif LIST_WORD.search(t) and not HOW_MUCH.search(t):
            spec["measure"] = "list"
            det.add("measure")
        elif HOW_MUCH.search(t) or SPEND_VERB.search(t):
            det.add("measure")
    if "child_support" in spec["slots"] and PUNCTUAL.search(t) and not HOW_MUCH.search(t):
        spec["measure"] = "list"
    if TO_ME.search(text or "") and FROM_ME.search(text or "") and spec["merchants"]:
        spec["direction"], spec["measure"] = "both", "spend"
        det |= {"direction", "measure"}
    t_shape = t
    for m in spec["merchants"]:   # «Bar Rossi», «Bar 3000» are payees, not a bar chart
        t_shape = re.sub(r"(?<![a-z0-9])" + re.escape(norm(m)) + r"(?![a-z0-9])", " ", t_shape)
    for name, rx in CHART_WORDS:
        if re.search(rx, t_shape):
            spec["chart"] = name
            det.add("chart")
            break
    if AVG_RX.search(t):
        spec["avg"] = True
        det.add("avg")
    we, wd = bool(WEEKEND_RX.search(t)), bool(WEEKDAY_RX.search(t))
    if we or wd:   # «am Wochenende vs unter der Woche»: one value each; only one of them: a filter
        spec["weekpart"] = "split" if we and wd else "weekend" if we else "weekdays"
        det.add("weekpart")
        if we and wd:
            spec["group_by"] = "weekpart"
            det.add("group_by")
    for name, rx in ([] if spec["group_by"] == "weekpart" else GROUP_WORDS):
        if name == "month" and spec["avg"] and spec["chart"] == "none":
            continue   # «im Schnitt pro Monat»: an average, not a monthly breakdown
        if re.search(rx, t_shape):
            spec["group_by"] = name
            det.add("group_by")
            break
    if len(spec["merchants"]) >= 2 and COMPARE_RX.search(t):
        spec["compare_merchants"] = True
        det.add("compare_merchants")
    if len(spec["merchants"]) + len(spec["text_terms"]) >= 2 and spec["group_by"] == "none":
        spec["group_by"] = "merchant"   # several named payees: one value per payee
    if (m := TOP_RX.search(t)):
        spec["top_n"] = int(m.group(1) or m.group(2))
        det.add("top_n")
    spec["trip"] = bool(TRIP_RX.search(t))
    spec["detected"] = sorted(det)
    return spec


# ------------------------------------------------------------------------------------------------ resolver (70B)
# words that never name a payee: question / measure / period / shape words (the rest of a question is its «thing»)
FILLER = set("""wie viel vill viele vil wieviel wiviel wievil wiefil much many how what was wer wann when where wo which welche welcher
welches insgesamt total totale totals sum summe im in am an um fur für for of de di da du des del della per pro par au aux mir mich mi me my
mein meine meinen meiner ich i io je hab habe han hani hat hast have has had did do does dis dises diss ha ho hai abbiamo ai
ausgegeben ausgaben bezahlt gezahlt zahlt zalt kostet kosten koste cost costs costa coute paid pay spent spend spending usgah usgeh
usgeh usgaeh usgaebe ausgeben geld money soldi argent chf franken franchi francs fr jahr jahre jar johr year years anno anni annee ans
monat monet monate month months mese mesi mois woche weeks week settimana semaine heute today oggi aujourd hui jetzt bis now ora
letzte letzten letzter letztes letscht last scorso scorsa dernier derniere passe dieses diesem dieser this questo questa ce cette
seit since da depuis gesamt alles all tutto tout bisher far so etwa ungefahr circa im schnitt durchschnitt average media moyenne
gerechnet aufs aufs auf rechnet calcolato compte zusammen und and e et oder or o ou mal times volte fois zahlung zahlungen payments
buchungen transactions zeig zeige show mostra montre list liste gib give dammi donne kriege krieg bekommen erhalten received
eingegangen income einnahmen entrate revenu revenus bitte please grazie merci danke noch still ancora encore schon already gia deja
nur only solo seulement mehr more piu plus weniger less meno moins jedes jeden ogni chaque each every hast hatten gemacht
monthly yearly weekly daily spending spendings expenses expense chart charts graph pie histogram bars table amounts amount category
categories over show make draw last past next previous compared changed change started working since total overall sum""".split())


def _thing_words(text: str, spec: dict) -> list[str]:
    """Content words of the question that no period / measure / shape / category word covers: what it is about."""
    t = norm(text)
    for rx in (HOW_MUCH, SPEND_VERB, INCOME_VERB, COUNT_WORD, LIST_WORD, AVG_RX, COMPARE_RX, TOP_RX, WEEKEND_RX, WEEKDAY_RX):
        t = rx.sub(" ", t)
    for _n, rx in CHART_WORDS + GROUP_WORDS:
        t = re.sub(rx, " ", t)
    for n_, rx, _s in CATEGORY_MAP:
        if n_ in spec.get("slots", []):
            t = re.sub(rx, " ", t)
    months = set("januar februar marz maerz april mai juni juli august september oktober november dezember january february march may june "
                 "july october december gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre dicembre janvier fevrier "
                 "mars avril juin juillet aout septembre octobre novembre decembre jan feb mar apr jun jul aug sep sept oct okt nov dec dez".split())
    return [w for w in re.findall(r"[a-z0-9]+", t) if len(w) >= 3 and not w.isdigit() and w not in GENERIC and w not in FILLER and w not in months]


GENERIC_SLOTS = {"children", "health", "insurance", "holidays", "shopping", "transport", "telecom", "subscriptions"}
SPECIFIC_WORD = re.compile(r"\b(kita|krippe|hort|mittagstisch|creche|garderie|daycare|asilo nido|physio\w*|garage|werkstatt|steuer\w*|"
                           r"depot|tierarzt|vet|optiker|coiffeur|friseur|musikschul\w*|musigschuel)\b")


def needs_resolver(text: str, spec: dict) -> bool:
    """No payee found by the code, but the question asks about money spent / received for a specific thing."""
    if spec["merchants"] or spec.get("text_terms") or spec.get("unknown"):
        return False
    t = norm(text)
    if not (HOW_MUCH.search(t) or SPEND_VERB.search(t) or COUNT_WORD.search(t) or INCOME_VERB.search(t)):
        return False
    if EXCLUDE.search(t) or RENT_CHECK.search(t) or SALARY_ARRIVED.search(t) or RECURRING.search(t):
        return False
    if spec["slots"]:   # a category word was found: only a generic one with a more specific word in the question
        return set(spec["slots"]) <= GENERIC_SLOTS and bool(SPECIFIC_WORD.search(t) or _thing_words(text, spec))
    return bool(_thing_words(text, spec))


_RESOLVED: dict = {}


async def resolve_extract(text: str, led: Ledger, voc: dict[str, str] | None = None, resolve=None) -> dict:
    """extract(), plus the 70B payee resolver when the code found no payee for a question about a specific thing: the
    resolved payees (exact names of this customer's counterparties) become the spec's merchants."""
    voc = voc if voc is not None else vocabulary(led)
    spec = extract(text, led, voc)
    try:
        if not needs_resolver(text, spec):
            return spec
        from . import resolver as RS
        key = (text, id(led))
        hit = _RESOLVED.get(key)
        if hit and time.time() - hit[0] < 60:   # the same question in the same turn (early + main path): one resolver call
            r = hit[1]
        else:
            try:
                r = await asyncio.wait_for((resolve or RS.resolve)(text, led), QUERY_RESOLVER_CAP_S)
            except asyncio.TimeoutError:
                r = {}
            if resolve is None:
                _RESOLVED[key] = (time.time(), r)
                if len(_RESOLVED) > 200:
                    _RESOLVED.pop(next(iter(_RESOLVED)))
        if not r:
            print("resolver skipped: no answer within the cap", flush=True)
            return spec
    except Exception as exc:
        print(f"resolver skipped: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
        return spec
    spread = lambda w: len({e.counterparty for e in led.entries if w[:5] in norm(f"{e.counterparty} {e.text}")})   # noqa: E731
    words = "/".join(list(dict.fromkeys(w.capitalize() for w in _thing_words(text, spec) if spread(w) <= 2))[:3])
    det = set(spec["detected"])
    if r.get("payees") and r.get("confidence", 0) >= 0.6 and len(r["payees"]) <= 3:
        spec["merchants"] = list(r["payees"])
        spec["slots"], spec["categories"], spec["counterparty_text"], spec["types"] = [], [], [], []
        spec["resolved_words"] = words
        if "period" not in det and re.search(r"\b(im monat|pro monat|per month|a month|monthly|monatlich\w*|im monet|pro monet|al mese|"
                                             r"mensil\w*|par mois|mensuel\w*)\b", norm(text)):
            # «was kostet mich der Hort im Monat?»: this year so far, with the average per month and the amount per payment
            spec["period"], spec["avg"] = [f"{led.today.year}-01-01", led.today.isoformat()], True
            det |= {"period", "avg"}
        if len(spec["merchants"]) >= 2 and spec["group_by"] == "none" and not spec["avg"]:
            spec["group_by"] = "merchant"
        det.add("merchants")
    # categories alone are not used: a category-wide sum for a specific thing would answer something else
    spec["detected"] = sorted(det)
    return spec


def has_filter(spec: dict) -> bool:
    return bool(spec["merchants"] or spec["slots"] or spec["unknown"] or spec.get("text_terms") or spec.get("categories"))


def is_query_question(text: str, spec: dict) -> bool:
    """A spending / income / count / list question with at least one filter, and none of the specific intents."""
    t = norm(text)
    if spec.get("merchants"):   # «Erstell mir ein Widget: Bäckerei Steiner pro Monat»: a named payee's figures are a query
        t = re.sub(r"\b(widgets?|dashboards?)\b", " ", t)
    t_ex = re.sub(r"\bbudget\w*\b", " ", t) if spec.get("merchants") and (HOW_MUCH.search(t) or SPEND_VERB.search(t)) else t
    if spec.get("merchants") and HOW_MUCH.search(t) and re.search(r"\b(gezahlt|bezahlt|zahlt|zalt|paid|spent|pagat\w*|paye\w*)\b", t) \
            and not re.search(r"\b(should|soll\w*|dovrei|devrais|auf einmal|all at once)\b", t):
        t_ex = re.sub(r"\b(rate|raten)\b", " ", t_ex)   # «d'Rate für d'Wöschmaschine, wieviel hani scho zahlt?»: paid so far, not a choice
    if EXCLUDE.search(t_ex) or RENT_CHECK.search(t) or SALARY_ARRIVED.search(t) or LEFT_BEFORE_SALARY_Q.search(text):
        return False
    if "child_support" in spec["slots"] and PUNCTUAL.search(t) and not HOW_MUCH.search(t):
        return False   # «has the child support arrived / been on time»: child_support_status
    if not has_filter(spec):
        return False
    how_much = bool(HOW_MUCH.search(t) or COUNT_WORD.search(t))
    if YES_NO.search(t) and not how_much:
        return False   # «did I pay my rent in each of the last 3 months?»: a check with its own tool, not a sum
    if not how_much and not spec["merchants"] and set(spec["slots"]) & {"subscriptions", "rent", "salary", "telecom", "insurance"}:
        return False   # «which subscriptions got more expensive», «show all recurring payments»: their own tools
    if spec["measure"] == "list" and not spec["merchants"]:
        return False
    if RECURRING.search(t):
        return False
    return bool(HOW_MUCH.search(t) or SPEND_VERB.search(t) or INCOME_VERB.search(t) or COUNT_WORD.search(t)
                or (LIST_WORD.search(t) and spec["measure"] == "list")
                # «Restaurant Engel, Seebeiz und The Bird: 2026 bis jetzt vs gleiche Periode 2025?»: named payees and a period
                or (len(spec.get("merchants") or []) >= 2 and "period" in (spec.get("detected") or [])))


# ------------------------------------------------------------------------------------------------ follow-ups
FOLLOW_MARK = re.compile(r"^\W*(und|and|e|ed|et|aber|but|ma|mais|nur|only|solo|seulement|just|jetzt|now|bitte|please|mach\w*|zeig\w*|show|"
                         r"as|als|come|en|comme|what about|wie isch|wie ist|was ist mit|e per|et pour|und im|und in|und fur)\b", re.I)
ANNUAL_RX = re.compile(r"\b(aufs (ganze )?jahr|ubers (ganze )?jahr|pro jahr|im jahr|jahrlich|aufs johr|per year|a year|yearly|annual\w*|"
                       r"all'anno|annu\w*|par an|sur l'annee)\b")
ONLY_RX = re.compile(r"\b(nur|only|solo|soltanto|seulement|uniquement|just)\b", re.I)


def followup(text: str, prev: dict, led: Ledger, voc: dict[str, str] | None = None, older: list[dict] | None = None) -> dict | None:
    """The previous spec with only the slots this message changes (a PATCH: period, payees, add / remove an item, view,
    average, comparison); None when the message is not a follow-up of it. `older`: earlier specs of the conversation
    («for both periods»)."""
    t = norm(text)
    if EXCLUDE.search(t) and not re.search(r"\b(chart|\w*diagramm\w*|grafic\w*|graphique|tabelle|table|widget)\b", t):
        return None
    if len(t.split()) > 16:
        return None
    cur = extract(text, led, voc)
    det = set(cur["detected"])
    new = {**empty_spec(), **{k: v for k, v in prev.items() if k in empty_spec()}}
    changed = []
    comparing = bool(COMPARE_RX.search(t))
    if ANNUAL_RX.search(t) and "period" not in det and new.get("merchants") and new.get("avg"):
        # «und aufs Jahr gerechnet?» after a monthly figure of a payee: this year so far, the total
        new["period"], new["avg"] = [f"{led.today.year}-01-01", led.today.isoformat()], False
        changed.append("period")
    elif SAME_LAST_YEAR.search(t) and new.get("period"):
        shifted = list(shift_year(tuple(new["period"]), led.today, exact=bool(SAME_WORD.search(t))))
        if comparing:   # «and compared to the same 8 weeks last year?»: both periods
            new["compare_period"] = shifted
        else:
            new["period"], new["compare_period"] = shifted, None
        changed.append("period")
    elif "period" in det:
        if comparing and new.get("period") and cur["period"] and list(cur["period"]) != list(new["period"]) and not cur.get("compare_period"):
            new["compare_period"] = cur["period"]   # «vergleich mit 2025», «mehr oder weniger als 2025?»
        else:
            new["period"], new["compare_period"] = cur["period"], cur["compare_period"]
        changed.append("period")
    elif BOTH_RX.search(t) and older:
        other = next((o.get("period") for o in older if o.get("period") and list(o["period"]) != list(new.get("period") or [])), None)
        if other:   # «für beide Zeiträume»: the period asked before as well
            new["compare_period"] = list(other)
            changed.append("period")
    if cur["merchants"] and new.get("merchants") and WHICH_MORE.search(t) and not REMOVE_RX.search(t):
        # the payee asked before stays, the new one is added, and the two are compared
        new["merchants"] = list(new["merchants"]) + [x for x in cur["merchants"] if x not in new["merchants"]]
        comparing = True
        changed.append("filters")
    elif ("merchants" in det or "categories" in det) and (ADD_RX.search(t) or REMOVE_RX.search(t)):
        drop = bool(REMOVE_RX.search(t))
        for key in ("merchants", "slots", "categories", "counterparty_text", "types", "unknown"):
            if drop:
                new[key] = [x for x in new.get(key) or [] if x not in (cur.get(key) or [])]
            else:
                new[key] = list(new.get(key) or []) + [x for x in cur.get(key) or [] if x not in (new.get(key) or [])]
        changed.append("filters")
    elif "merchants" in det or "categories" in det:
        if ONLY_RX.search(t) or cur["merchants"] or cur["unknown"]:
            new["merchants"], new["unknown"] = cur["merchants"], cur["unknown"]
            if cur["slots"] or not (ONLY_RX.search(t) and cur["merchants"]):
                new["slots"], new["categories"], new["counterparty_text"], new["types"] = cur["slots"], cur["categories"], cur["counterparty_text"], cur["types"]
            elif ONLY_RX.search(t):   # «only Coop» after «groceries»: the merchant within the same question
                new["slots"], new["categories"], new["counterparty_text"], new["types"] = [], [], [], []
        else:
            new["slots"], new["categories"], new["counterparty_text"], new["types"] = cur["slots"], cur["categories"], cur["counterparty_text"], cur["types"]
            new["merchants"], new["unknown"] = [], []
        if "direction" in det:
            new["direction"] = cur["direction"]
        else:
            new["direction"] = "out"
        if "measure" in det and cur["measure"] in ("income",):
            new["measure"] = cur["measure"]
        elif new["measure"] == "income" and new["direction"] == "out":
            new["measure"] = "spend"
        changed.append("filters")
    if "chart" in det:
        new["chart"] = cur["chart"]
        if new["group_by"] == "none" and "group_by" not in det:
            new["group_by"] = "month" if cur["chart"] in ("bar", "line") else "merchant" if cur["chart"] == "donut" else "none"
        changed.append("chart")
    if "weekpart" in det:
        new["weekpart"] = cur["weekpart"]
        if cur["weekpart"] != "split" and new["group_by"] == "weekpart":
            new["group_by"] = "none"
        changed.append("weekpart")
    if "group_by" in det:
        new["group_by"] = cur["group_by"]
        if new["chart"] == "none" and cur["group_by"] != "weekpart":
            new["chart"] = "bar" if cur["group_by"] in ("month", "week") else "donut"
        changed.append("group_by")
    if "top_n" in det:
        new["top_n"] = cur["top_n"]
        changed.append("top_n")
    if "avg" in det:
        new["avg"] = True
        changed.append("avg")
    if comparing and len(new.get("merchants") or []) >= 2 and not new.get("compare_period"):
        new["compare_merchants"], new["group_by"] = True, "merchant" if new["group_by"] == "none" else new["group_by"]
        changed.append("compare")
    if "measure" in det and cur["measure"] == "count" and "count" != new["measure"]:
        new["measure"] = "count"
        changed.append("measure")
    elif HOW_MUCH.search(t) and new["measure"] == "list":
        new["measure"] = "income" if new["direction"] == "in" else "spend"
        changed.append("measure")
    if len(new.get("merchants") or []) >= 2 and new["group_by"] == "none":
        new["group_by"] = "merchant"
    if not changed:
        return None
    if not (FOLLOW_MARK.search(t) or len(t.split()) <= 8 or changed == ["period"] or "chart" in changed
            or (len(t.split()) <= 14 and set(changed) <= {"period", "avg", "compare", "group_by", "top_n"})):
        return None
    new["detected"] = sorted(det)
    new["followup_changed"] = changed
    return new


def spec_from_tool(prev: dict) -> dict | None:
    """A previous computed tool answer that a query follow-up can continue («und wie viel isch das übers ganze Jahr?»)."""
    if prev.get("tool") == "child_support_status":
        s = empty_spec()
        s.update(measure="list", slots=["child_support"], types=[], counterparty_text=list(SLOT_BY_NAME["child_support"]["terms"]), direction="in")
        return s
    if prev.get("tool") == "query":
        return prev.get("args") or None
    return None


# ------------------------------------------------------------------------------------------------ model fill (b)
SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "measure": {"type": "string", "enum": list(MEASURES)},
        "merchants": {"type": "array", "items": {"type": "string"}},
        "categories": {"type": "array", "items": {"type": "string", "enum": sorted(CAT_LABEL)}},
        "counterparty_text": {"type": "array", "items": {"type": "string"}},
        "direction": {"type": "string", "enum": ["out", "in", "any"]},
        "date_from": {"type": ["string", "null"]}, "date_to": {"type": ["string", "null"]},
        "group_by": {"type": "string", "enum": list(GROUPS)},
        "top_n": {"type": ["integer", "null"]},
        "chart": {"type": "string", "enum": list(CHARTS)},
    },
    "required": ["measure", "merchants", "categories", "direction", "group_by", "chart"],
}


QUERY_MODEL_CAP_S = float(os.environ.get("QUERY_MODEL_CAP_S", "4.5"))   # the 8B spec call: past this the code spec answers alone
QUERY_RESOLVER_CAP_S = float(os.environ.get("QUERY_RESOLVER_CAP_S", "4"))   # the 70B payee resolver: past this, no resolved payee


async def model_spec(text: str, today: dt.date) -> dict | None:
    """_model_spec with a hard cap: a stalled model never holds the query step (the code spec is used instead)."""
    try:
        return await asyncio.wait_for(_model_spec(text, today), QUERY_MODEL_CAP_S)
    except asyncio.TimeoutError:
        print(f"query model spec over {QUERY_MODEL_CAP_S}s: code spec only", flush=True)
        return None


async def _model_spec(text: str, today: dt.date) -> dict | None:
    from .model import LLM_NAME, llm
    prompt = ("Fill a JSON query for a banking question. Fields: measure (spend|income|count|list|balance), merchants (shop or payee "
              "names written in the question, else []), categories (from: " + ", ".join(sorted(CAT_LABEL)) + "; else []), "
              "counterparty_text (other words to find in booking texts, else []), direction (out|in|any), date_from, date_to "
              f"(YYYY-MM-DD or null; today is {today.isoformat()}), group_by (none|month|week|category|merchant), top_n (int or null), "
              "chart (none|bar|line|donut|table). Answer with the JSON object only.")
    try:
        resp = await llm.chat.completions.create(
            model=LLM_NAME, temperature=0, max_tokens=250, timeout=12,
            messages=[{"role": "system", "content": prompt}, {"role": "user", "content": text[:500]}],
            response_format={"type": "json_schema", "json_schema": {"name": "query_spec", "schema": SCHEMA}})
        raw = resp.choices[0].message.content or ""
    except Exception:
        try:
            resp = await llm.chat.completions.create(
                model=LLM_NAME, temperature=0, max_tokens=250, timeout=12,
                messages=[{"role": "system", "content": prompt}, {"role": "user", "content": text[:500]}])
            raw = resp.choices[0].message.content or ""
        except Exception:
            return None
    print("query model spec " + raw[:300].replace("\n", " "), flush=True)
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except ValueError:
        return None
    return d if isinstance(d, dict) else None


def merge(code: dict, model: dict | None, text: str, voc: dict[str, str]) -> dict:
    """Code wins on every field it detected; the model fills the rest, validated against the customer's own data."""
    spec = {k: v for k, v in code.items()}
    if not model:
        return spec
    det = set(code.get("detected", []))
    if "merchants" not in det and "categories" not in det:
        for mname in model.get("merchants") or []:
            if not isinstance(mname, str) or not mname.strip():
                continue
            hit = merchants_in(mname, voc)
            if hit:
                spec["merchants"] += [h for h in hit if h not in spec["merchants"]]
            elif norm(mname) in norm(text) and len(mname) >= 3:
                spec["unknown"] = spec.get("unknown", []) + [mname.strip()]
        for c in model.get("categories") or []:
            if c in SLOT_BY_NAME and c not in spec["slots"]:
                slot = SLOT_BY_NAME[c]
                spec["slots"].append(c)
                spec["categories"] += [x for x in slot.get("categories", []) if x not in spec["categories"]]
                spec["counterparty_text"] += [w for w in slot.get("terms", []) if w not in spec["counterparty_text"]]
                spec["types"] = spec.get("types", []) + [w for w in slot.get("types", []) if w not in spec.get("types", [])]
    asks_shape = bool(re.search(r"\b(per|pro|by|nach|je|par|each|jede\w*|ogni|chaque|chart|graph\w*|diagramm\w*|grafic\w*|tabel\w*|table\w*|breakdown|aufteil\w*|split)\b", norm(text)))
    if not asks_shape:
        model = {**model, "group_by": "none", "chart": "none"}
    if "group_by" not in det and model.get("group_by") in GROUPS:
        spec["group_by"] = model["group_by"]
    if "chart" not in det and model.get("chart") in CHARTS:
        spec["chart"] = model["chart"]
    if "top_n" not in det and isinstance(model.get("top_n"), int) and 1 <= model["top_n"] <= 20:
        spec["top_n"] = model["top_n"]
    if "measure" not in det and model.get("measure") in ("spend", "income", "count", "list"):
        spec["measure"] = model["measure"]
        if spec["measure"] == "income":
            spec["direction"] = "in"
    if spec["chart"] in ("bar", "line") and spec["group_by"] == "none":
        spec["group_by"] = "month"
    if spec["chart"] == "donut" and spec["group_by"] in ("none", "month", "week"):
        spec["group_by"] = "merchant"
    if len(spec.get("merchants") or []) >= 2 and spec["group_by"] == "none":
        spec["group_by"] = "merchant"   # several named payees: one value per payee
    return spec


# ------------------------------------------------------------------------------------------------ execution
def _fmt(x: float) -> str:
    return f"{x:,.2f}".replace(",", "'")


def _dmy(d: str) -> str:
    return f"{d[8:10]}.{d[5:7]}.{d[:4]}"


def _rx(words: list[str]):
    ws = [norm(w) for w in words if w]
    return re.compile("|".join(r"(?<![a-z0-9])" + re.escape(w) for w in ws)) if ws else None


def _rx_word(words: list[str]):
    ws = [norm(w) for w in words if w]
    return re.compile("|".join(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])" for w in ws)) if ws else None


def _short_of(named: str, cp: str) -> bool:
    """A booking whose counterparty is a shorter form of the named payee («Gelateria» for «Gelateria Bellavista»)."""
    c, n = norm(cp).strip(), norm(named)
    return len(c) >= 5 and c not in GENERIC and " " + c + " " in " " + " ".join(n.split()[:-1]) + " " and n.startswith(c)


def _matches(spec: dict):
    m_rx = _rx_word(list(spec.get("merchants") or []) + list(spec.get("aliases") or []))
    m_names = list(spec.get("merchants") or [])
    t_rx = _rx(spec.get("counterparty_text") or [])
    x_rx = _rx_word(spec.get("text_terms") or [])
    cats = set(spec.get("categories") or [])
    types = set(spec.get("types") or [])
    if not (m_rx or t_rx or cats or types or x_rx):
        return lambda e: not spec.get("unknown")

    def pred(e):
        hay = norm(f"{e.counterparty} | {e.text}")
        # a named payee: whole-name match on the counterparty (the booking text only when there is no counterparty)
        m_hay = norm(e.counterparty) if (e.counterparty or "").strip() else norm(e.text)
        if spec.get("weekpart") and spec.get("group_by") != "weekpart":
            wk = dt.date.fromisoformat(e.date).weekday() >= 5
            if wk != (spec["weekpart"] == "weekend"):
                return False
        return bool((m_rx and m_rx.search(m_hay)) or any(_short_of(m, e.counterparty or "") for m in m_names) or (x_rx and (x_rx.search(norm(e.text)) or x_rx.search(norm(e.counterparty or "")))) or (t_rx and t_rx.search(hay)) or (cats and e.category in cats) or (types and e.type in types))
    return pred


def _value(spec: dict, e) -> float | None:
    from trustroom.tools.widget_builder import _is_refund
    d = spec.get("direction") or "out"
    if spec["measure"] in ("income",) or (spec["measure"] in ("list", "count") and d == "in"):
        return e.amount if e.amount > 0 and not _is_refund(e) else None
    if spec["measure"] == "count" and d == "any" or spec["measure"] == "list" and d == "any":
        return e.amount
    if e.amount < 0:
        return -e.amount
    return -e.amount if _is_refund(e) else None


TRIP_RX = re.compile(r"\b(\w*ferien\w*|\w*ferie\b|urlaub\w*|reise\w*|trip|holidays?|vacation\w*|vacanz\w*|viaggio|vacances|voyage|sejour|"
                     r"week-?end|wochenend\w*|ausflug|gita)\b", re.I)
TRIP_SKIP_CATS = {"Abos & Telekom", "Versicherungen", "Steuern & Gebühren", "Wohnen", "Kredite & Leasing"}


def _run_period(led: Ledger, spec: dict, f: str, t: str) -> tuple[list, int]:
    pred = _matches(spec)
    sel, cents = [], 0
    for e in A.external(led):
        if not (f <= e.date <= t) or not pred(e):
            continue
        v = _value(spec, e)
        if v is None:
            continue
        sel.append((e, v))
        cents += A._c(v)
    if spec.get("trip") and spec.get("merchants") and (spec.get("direction") or "out") == "out":
        # a trip / holiday at a place: every card purchase made on the spot between the first and the last card purchase
        # at the place (the supermarket and the restaurant there carry no place name), not only the payees named after it
        card = [e for e, _v in sel if "card" in (e.type or "")]
        if card:
            lo, hi = min(e.date for e in card), max(e.date for e in card)
            if (dt.date.fromisoformat(hi) - dt.date.fromisoformat(lo)).days <= 21:
                seen = {e.id for e, _v in sel}
                for e in A.external(led):
                    if lo <= e.date <= hi and f <= e.date <= t and e.id not in seen and "card" in (e.type or "") \
                            and e.amount < 0 and e.category not in TRIP_SKIP_CATS:
                        sel.append((e, -e.amount))
                        cents += A._c(-e.amount)
                sel.sort(key=lambda x: x[0].date)
    return sel, cents


WEEKPART_LABEL = {"weekend": {"en": "Weekend (Sat–Sun)", "de": "Wochenende (Sa–So)", "it": "Fine settimana (sa–do)", "fr": "Week-end (sa–di)"},
                  "weekdays": {"en": "Weekdays (Mon–Fri)", "de": "Unter der Woche (Mo–Fr)", "it": "Giorni feriali (lu–ve)", "fr": "En semaine (lu–ve)"}}
WEEKEND_RX = re.compile(r"\b(weekends?|wochenend\w*|wuchenend\w*|wucheend\w*|fine settimana|weekend|week-end|samstag und sonntag)\b", re.I)
WEEKDAY_RX = re.compile(r"\b(weekdays?|unter der woche|under de wuche|unter de wuche|unterd wuche|wochentag\w*|werktag\w*|giorni feriali|feriali|"
                        r"durante la settimana|en semaine|jours de semaine|in der woche)\b", re.I)


def describe(spec: dict, lang: str) -> str:
    parts = [CAT_LABEL[s].get(lang, CAT_LABEL[s]["en"]) for s in spec.get("slots", [])]
    names = list(spec.get("merchants") or []) + list(spec.get("text_terms") or []) + list(spec.get("unknown") or [])
    if names and spec.get("resolved_words") and spec.get("merchants"):   # «Stadt Winterthur, Betreuung Schule (Hort/Mittagstisch)»
        i = len(spec["merchants"]) - 1
        names = names[:i] + [f"{names[i]} ({spec['resolved_words']})"] + names[i + 1:]
    if not parts and not names and spec.get("categories"):
        parts = list(spec["categories"])
    if names:
        joiner = {"de": " und ", "it": " e ", "fr": " et "}.get(lang, " and ")
        parts.insert(0, joiner.join([", ".join(names[:-1]), names[-1]]) if len(names) > 1 else names[0])
    return " · ".join(parts) or {"de": "alle Buchungen", "it": "tutte le registrazioni", "fr": "toutes les écritures"}.get(lang, "all bookings")


WORD = {
    "spent": {"en": "spent", "de": "ausgegeben", "it": "spesi", "fr": "dépensés"},
    "received": {"en": "received", "de": "erhalten", "it": "ricevuti", "fr": "reçus"},
    "payments": {"en": "payments", "de": "Zahlungen", "it": "pagamenti", "fr": "paiements"},
    "in": {"en": "in", "de": "in", "it": "in", "fr": "en"},
    "none_out": {"en": "I found no payments for {w} between {a} and {b}.",
                 "de": "Ich habe zwischen {a} und {b} keine Zahlungen für {w} gefunden.",
                 "it": "Non ho trovato pagamenti per {w} tra il {a} e il {b}.",
                 "fr": "Je n'ai trouvé aucun paiement pour {w} entre le {a} et le {b}."},
    "none_in": {"en": "I found no incoming payments for {w} between {a} and {b}.",
                "de": "Ich habe zwischen {a} und {b} keine Eingänge für {w} gefunden.",
                "it": "Non ho trovato entrate per {w} tra il {a} e il {b}.",
                "fr": "Je n'ai trouvé aucune entrée pour {w} entre le {a} et le {b}."},
    "compare": {"en": "Same filter {a}–{b}: CHF {x} in {n} {p}. Difference: CHF {d} {dir}.",
                "de": "Gleicher Filter {a}–{b}: CHF {x} in {n} {p}. Differenz: CHF {d} {dir}.",
                "it": "Stesso filtro {a}–{b}: CHF {x} in {n} {p}. Differenza: CHF {d} {dir}.",
                "fr": "Même filtre {a}–{b} : CHF {x} en {n} {p}. Différence : CHF {d} {dir}."},
    "more": {"en": "more", "de": "mehr", "it": "in più", "fr": "de plus"},
    "less": {"en": "less", "de": "weniger", "it": "in meno", "fr": "de moins"},
    "avg": {"en": "Average: CHF {x} per month ({m} months).", "de": "Durchschnitt: CHF {x} pro Monat ({m} Monate).",
            "it": "Media: CHF {x} al mese ({m} mesi).", "fr": "Moyenne : CHF {x} par mois ({m} mois)."},
    "avg2": {"en": "Average per month: CHF {x} vs CHF {y} ({a}–{b}), difference CHF {d} {dir}{pct}.",
             "de": "Durchschnitt pro Monat: CHF {x} gegenüber CHF {y} ({a}–{b}), Differenz CHF {d} {dir}{pct}.",
             "it": "Media al mese: CHF {x} rispetto a CHF {y} ({a}–{b}), differenza CHF {d} {dir}{pct}.",
             "fr": "Moyenne par mois : CHF {x} contre CHF {y} ({a}–{b}), différence CHF {d} {dir}{pct}."},
    "mdiff": {"en": "{x} is CHF {d} more than {y}{pct}.", "de": "{x}: CHF {d} mehr als {y}{pct}.",
              "it": "{x}: CHF {d} in più rispetto a {y}{pct}.", "fr": "{x} : CHF {d} de plus que {y}{pct}."},
    "count": {"en": "{w}, {a}–{b}: {n} {p}, total CHF {x}.", "de": "{w}, {a}–{b}: {n} {p}, total CHF {x}.",
              "it": "{w}, {a}–{b}: {n} {p}, totale CHF {x}.", "fr": "{w}, {a}–{b} : {n} {p}, total CHF {x}."},
}
MONTHS_SHORT = {"en": "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec", "de": "Jan Feb Mär Apr Mai Jun Jul Aug Sep Okt Nov Dez",
                "it": "gen feb mar apr mag giu lug ago set ott nov dic", "fr": "janv févr mars avr mai juin juil août sept oct nov déc"}


def _months(f: str, t: str) -> int:
    a, b = dt.date.fromisoformat(f), dt.date.fromisoformat(t)
    if a.day != 1:   # «the last 6 months» (28.05.–27.11.): 6 months, not the 7 calendar months it touches
        return max(1, round(((b - a).days + 1) / 30.44))
    return max(1, (b.year - a.year) * 12 + b.month - a.month + 1)


def _pct(d: float, base: float) -> str:
    return f" ({'+' if d >= 0 else '−'}{abs(d) / base * 100:.1f} %)" if base else ""


def _mlabel(key: str, lang: str) -> str:
    return MONTHS_SHORT.get(lang, MONTHS_SHORT["en"]).split()[int(key[5:7]) - 1] + " " + key[:4]


def execute(led: Ledger, spec: dict, lang: str = "en") -> tuple[dict, list[dict]]:
    if spec.get("direction") == "both":   # received from and sent to the same person: two computations
        r_in, b_in = execute(led, {**spec, "direction": "in", "measure": "income"}, lang)
        r_out, b_out = execute(led, {**spec, "direction": "out", "measure": "spend", "_both": True}, lang)
        res = {**r_in, "verdict": r_in["verdict"] + " " + r_out["verdict"], "received": r_in.get("total", 0.0), "sent": r_out.get("total", 0.0),
               "found": r_in.get("found") or r_out.get("found"), "booking_ids": (r_in.get("booking_ids") or []) + (r_out.get("booking_ids") or [])}
        return res, b_in + b_out
    today = led.today.isoformat()
    first = min((e.date for e in led.entries), default=today)
    f, t = (spec.get("period") or [first, today])
    t = min(t, today)
    sel, cents = _run_period(led, spec, f, t)
    w = describe(spec, lang)
    a, b = _dmy(f), _dmy(t)
    incoming = (spec.get("direction") == "in")
    filters = {"merchants": spec.get("merchants") or [], "categories": spec.get("slots") or [], "not_found": spec.get("unknown") or [],
               "period": [f, t], "direction": spec.get("direction"), "measure": spec["measure"]}
    if spec.get("unknown") and not (spec.get("merchants") or spec.get("slots") or spec.get("text_terms")) or \
            not sel and not (spec.get("compare_period") and _run_period(led, spec, spec["compare_period"][0], min(spec["compare_period"][1], today))[0]):
        verdict = WORD["none_in" if incoming else "none_out"].get(lang, WORD["none_out"]["en"]).format(w=w, a=a, b=b)
        if spec.get("compare_period") and not spec.get("unknown"):   # nothing in either period: both are named
            cf, ct = spec["compare_period"][0], min(spec["compare_period"][1], today)
            verdict += " " + WORD["none_in" if incoming else "none_out"].get(lang, WORD["none_out"]["en"]).format(w=w, a=_dmy(cf), b=_dmy(ct))
        return {"verdict": verdict, "count": 0, "total": 0.0, "filters": filters, "found": False}, []
    total = A._chf(cents)
    n = len(sel)
    pw = WORD["payments"].get(lang, "payments")
    if spec["measure"] == "count":
        verdict = WORD["count"].get(lang, WORD["count"]["en"]).format(w=w, a=a, b=b, n=n, p=pw, x=_fmt(abs(total)))
    else:
        verb = WORD["received" if incoming else "spent"].get(lang)
        verdict = f"{w}, {a}–{b}: CHF {_fmt(abs(total))} {verb} {WORD['in'].get(lang, 'in')} {n} {pw}."
        if not incoming and cents < 0:
            # only (or mostly) refunds in the period: money came back, nothing was spent net
            verdict = {"de": f"{w}, {a}–{b}: keine Ausgaben netto, sondern eine Rückerstattung (Gutschrift) von CHF {_fmt(abs(total))}.",
                       "it": f"{w}, {a}–{b}: nessuna spesa netta, ma un rimborso (accredito) di CHF {_fmt(abs(total))}.",
                       "fr": f"{w}, {a}–{b} : aucune dépense nette, mais un remboursement (crédit) de CHF {_fmt(abs(total))}."}.get(
                lang, f"{w}, {a}–{b}: no net spending; this was a refund (credit) of CHF {_fmt(abs(total))}.")
    res = {"verdict": "", "total": abs(total), "count": n, "period": f"{f} to {t}", "filters": filters, "found": True}
    if spec.get("remaining") and not incoming:
        # «wie viele Raten sind noch offen?»: from the instalment number in the latest booking («Rate 29/48»), not the all-time sum
        last = max(((e, v, mm) for e, v in sel if (mm := INSTALMENT_RX.search(f"{e.text} {e.counterparty}"))), key=lambda x: x[0].date, default=None)
        if last:
            e_l, v_l, mm = last
            k, of = int(mm.group(1)), int(mm.group(2))
            left = max(of - k, 0)
            rest = round(left * abs(v_l), 2)
            verdict = {"de": f"Noch offen: {left} von {of} Raten à CHF {_fmt(abs(v_l))} = CHF {_fmt(rest)} (zuletzt bezahlt: Rate {k}/{of} am {_dmy(e_l.date)}). "
                             f"Bisher bezahlt: CHF {_fmt(abs(total))} in {n} Zahlungen.",
                       "it": f"Ancora da pagare: {left} rate su {of} da CHF {_fmt(abs(v_l))} = CHF {_fmt(rest)} (ultima pagata: rata {k}/{of} il {_dmy(e_l.date)}). "
                             f"Pagato finora: CHF {_fmt(abs(total))} in {n} pagamenti.",
                       "fr": f"Restent à payer : {left} échéances sur {of} de CHF {_fmt(abs(v_l))} = CHF {_fmt(rest)} (dernière payée : {k}/{of} le {_dmy(e_l.date)}). "
                             f"Payé jusqu'ici : CHF {_fmt(abs(total))} en {n} paiements."}.get(
                lang, f"Still open: {left} of {of} instalments of CHF {_fmt(abs(v_l))} = CHF {_fmt(rest)} (last paid: {k}/{of} on {_dmy(e_l.date)}). "
                      f"Paid so far: CHF {_fmt(abs(total))} in {n} payments.")
            res["remaining"] = {"instalments": left, "of": of, "amount_each": abs(v_l), "total": rest}
    if n >= 2 and spec.get("biggest"):
        # «… and the biggest single purchase?»: the second part of the question, computed here, never dropped
        e_max, v_max = max(sel, key=lambda x: x[1])
        lab = {"de": "Grösste Einzelzahlung", "it": "Pagamento singolo più grande", "fr": "Plus gros paiement unique"}.get(
            lang, "Biggest single payment") if not incoming else {"de": "Grösste Einzelgutschrift", "it": "Accredito singolo più grande",
                                                                 "fr": "Plus gros crédit unique"}.get(lang, "Biggest single credit")
        verdict += f" {lab}: CHF {_fmt(abs(v_max))} am {_dmy(e_max.date)} ({e_max.counterparty or e_max.text[:40]})." if lang == "de" else \
            f" {lab}: CHF {_fmt(abs(v_max))}, {_dmy(e_max.date)} ({e_max.counterparty or e_max.text[:40]})."
        res["biggest"] = {"date": e_max.date, "amount": abs(v_max), "counterparty": e_max.counterparty}
    if not incoming and spec["measure"] == "spend" and (spec.get("merchants") or spec.get("counterparty_text")) and not spec.get("compare_period") \
            and not spec.get("_both"):
        # reimbursements from the same payee (e.g. health insurance benefit statements): shown separately, with the net
        back = [e for e in A.external(led) if f <= e.date <= t and e.amount > 0 and _matches(spec)(e) and e.type != "salary"
                and not any(e is x for x, _ in sel)]
        if back:
            bc = sum(A._c(e.amount) for e in back)
            net = A._chf(cents - bc)
            verdict += {"de": f" Davon zurückerhalten: CHF {_fmt(A._chf(bc))} in {len(back)} Gutschriften, netto CHF {_fmt(net)}.",
                        "it": f" Rimborsi ricevuti: CHF {_fmt(A._chf(bc))} in {len(back)} accrediti, netto CHF {_fmt(net)}.",
                        "fr": f" Remboursements reçus : CHF {_fmt(A._chf(bc))} en {len(back)} crédits, net CHF {_fmt(net)}."}.get(
                lang, f" Reimbursed: CHF {_fmt(A._chf(bc))} in {len(back)} credits, net CHF {_fmt(net)}.")
            res["reimbursed"], res["net"] = A._chf(bc), net
    sel2 = None
    if spec.get("compare_period"):
        cf, ct = spec["compare_period"]
        sel2, cents2 = _run_period(led, spec, cf, min(ct, today))
        x2 = A._chf(cents2)
        d = abs(total) - abs(x2)
        verdict += " " + WORD["compare"].get(lang, WORD["compare"]["en"]).format(
            a=_dmy(cf), b=_dmy(min(ct, today)), x=_fmt(abs(x2)), n=len(sel2), p=pw, d=_fmt(abs(round(d, 2))),
            dir=WORD["more" if d >= 0 else "less"].get(lang)).rstrip(".") + _pct(d, abs(x2)) + "."
        res["compare"] = {"period": f"{cf} to {ct}", "total": abs(x2), "count": len(sel2), "difference": round(d, 2),
                          "difference_pct": round(d / abs(x2) * 100, 1) if x2 else None}
        if spec.get("avg"):
            m1, m2 = _months(f, t), _months(cf, min(ct, today))
            v1, v2 = round(abs(total) / m1, 2), round(abs(x2) / m2, 2)
            dv = round(v1 - v2, 2)
            verdict += " " + WORD["avg2"].get(lang, WORD["avg2"]["en"]).format(
                x=_fmt(v1), y=_fmt(v2), a=_dmy(cf), b=_dmy(min(ct, today)), d=_fmt(abs(dv)), dir=WORD["more" if dv >= 0 else "less"].get(lang),
                pct=_pct(dv, v2))
            res["compare"].update(avg_per_month=v2, avg_difference=dv)
            res["avg_per_month"] = v1
    elif spec.get("avg"):
        m1 = _months(f, t)
        res["avg_per_month"] = round(abs(total) / m1, 2)
        verdict += " " + WORD["avg"].get(lang, WORD["avg"]["en"]).format(x=_fmt(res["avg_per_month"]), m=m1)
    ids = A._ids([e for e, _ in sel])
    groups = []
    g = spec.get("group_by") or "none"
    if g != "none":
        acc: dict[str, list] = defaultdict(lambda: [0, 0, []])
        if g in ("month", "week"):
            from trustroom.tools.widget_builder import _period_keys, _week_key
            for k in _period_keys(g, f, t):
                acc[k]
        named = [(m, _rx_word([m])) for m in spec.get("merchants") or []]
        named_t = [(m, _rx_word([m])) for m in spec.get("text_terms") or []]
        for e, v in sel:
            k = {"month": e.date[:7], "week": None, "category": e.category, "merchant": (e.counterparty or e.text)[:40],
                 "weekpart": WEEKPART_LABEL["weekend" if dt.date.fromisoformat(e.date).weekday() >= 5 else "weekdays"].get(lang, "weekdays")}[g]
            if g == "merchant" and (named or named_t):   # one row per payee / item the customer named
                hay = norm(e.counterparty) if (e.counterparty or "").strip() else norm(e.text)
                k = (next((m for m, r in named if r.search(hay)), None) or next((m for m, _r in named if _short_of(m, e.counterparty or "")), None)
                     or next((m for m, r in named_t if r.search(norm(e.text)) or r.search(norm(e.counterparty or ""))), k))
            if g == "week":
                from trustroom.tools.widget_builder import _week_key
                k = _week_key(e.date)
            acc[k][0] += A._c(v)
            acc[k][1] += 1
            acc[k][2].append(e)
        keys = sorted(acc) if g in ("month", "week") else sorted(acc, key=lambda k: -acc[k][0])
        for k in keys:
            label = _mlabel(k, lang) if g == "month" else (f"{k[8:10]}.{k[5:7]}." if g == "week" else k)
            groups.append({"label": label, "value": A._chf(acc[k][0]), "n": acc[k][1], "booking_ids": A._ids(acc[k][2])})
        if spec.get("top_n") and g not in ("month", "week"):
            groups = groups[:spec["top_n"]]
        if g == "merchant" and named:   # a named payee without bookings is shown with 0, not left out
            for m, _r in named:
                if not any(x["label"] == m for x in groups):
                    groups.append({"label": m, "value": 0.0, "n": 0, "booking_ids": []})
        if g in ("month", "week") and len(groups) <= 12:
            verdict += " " + "; ".join(f"{x['label']}: CHF {_fmt(x['value'])}" for x in groups) + "."
        elif groups:
            verdict += " " + "; ".join(f"{x['label']}: CHF {_fmt(x['value'])} ({x['n']})" for x in groups[:6]) + "."
        if g == "merchant" and len(groups) >= 2 and (spec.get("compare_merchants") or len(named) == 2 and not spec.get("slots") and not named_t):
            hi, lo = groups[0], groups[1]
            d = round(hi["value"] - lo["value"], 2)
            verdict += " " + WORD["mdiff"].get(lang, WORD["mdiff"]["en"]).format(x=hi["label"], y=lo["label"], d=_fmt(d), pct=_pct(d, lo["value"]))
            res["difference"] = {"higher": hi["label"], "lower": lo["label"], "chf": d, "pct": round(d / lo["value"] * 100, 1) if lo["value"] else None}
        res["groups"] = [{k: x[k] for k in ("label", "value", "n")} for x in groups]
    items = sorted(sel, key=lambda x: x[0].date)
    runs: list[list] = []
    for e, v in items:
        if runs and abs(runs[-1][0] - v) < 0.005:
            runs[-1][2] = e.date
            runs[-1][3] += 1
        else:
            runs.append([v, e.date, e.date, 1])
    if spec.get("merchants") and 2 <= len(runs) <= 6 and all(r[3] >= 2 for r in runs) and len(items) >= 6:
        # a recurring payment whose amount changed («99 → 109 → 119»): the amount per payment and since when
        frm = {"de": "ab", "it": "dal", "fr": "dès"}.get(lang, "from")
        lab = {"de": "Betrag pro Zahlung", "it": "Importo per pagamento", "fr": "Montant par paiement"}.get(lang, "Amount per payment")
        verdict += f" {lab}: " + " → ".join(f"CHF {_fmt(r[0])} ({frm} {r[1][5:7]}.{r[1][:4]}, {r[3]}×)" for r in runs) + "."
        res["amount_changes"] = [{"amount": r[0], "from": r[1], "to": r[2], "payments": r[3]} for r in runs]
    if items and (spec["measure"] == "list" or (n <= 3 and g == "none")):
        verdict += " " + "; ".join(f"{_dmy(e.date)} {e.counterparty or e.text[:40]} CHF {_fmt(abs(e.amount))}" for e, _ in items[-12:]) + "."
    res["verdict"] = verdict
    res["items"] = [{"date": e.date, "counterparty": e.counterparty, "amount": e.amount, "booking_id": e.id} for e, _ in items[-12:]]
    res["booking_ids"] = ids[:200]
    title = f"{w} · {a}–{b}"
    chart = spec.get("chart") or "none"
    if sel2 is not None and chart in ("bar", "line", "table") and g in ("month", "none"):
        # two periods in one chart: one series per period («vergleich mit 2025», «für beide Zeiträume»)
        cf, ct = spec["compare_period"][0], min(spec["compare_period"][1], today)
        def plabel(x, y):
            return x[:4] if x[:4] == y[:4] and x[5:] == "01-01" else f"{_dmy(x)}–{_dmy(y)}"
        s1, s2 = plabel(f, t), plabel(cf, ct)
        if s1 == s2:
            s1, s2 = f"{_dmy(f)}–{_dmy(t)}", f"{_dmy(cf)}–{_dmy(ct)}"
        data = []
        for sname, (pf, pt), rows in sorted([(s1, (f, t), sel), (s2, (cf, ct), sel2)], key=lambda x: x[1][0]):
            if g == "month":
                from trustroom.tools.widget_builder import _period_keys
                acc2: dict[str, list] = {k: [0, []] for k in _period_keys("month", pf, pt)}
                for e, v in rows:
                    acc2.setdefault(e.date[:7], [0, []])
                    acc2[e.date[:7]][0] += A._c(v)
                    acc2[e.date[:7]][1].append(e)
                for k in sorted(acc2):
                    data.append({"label": MONTHS_SHORT.get(lang, MONTHS_SHORT["en"]).split()[int(k[5:7]) - 1], "series": sname,
                                 "value": A._chf(acc2[k][0]), **({"booking_ids": A._ids(acc2[k][1])[:200]} if acc2[k][1] else {})})
            else:
                data.append({"label": sname, "series": sname, "value": A._chf(sum(A._c(v) for _e, v in rows)),
                             **({"booking_ids": A._ids([e for e, _ in rows])[:200]} if rows else {})})
        if g == "month":
            order = []
            for d_ in data:
                if d_["label"] not in order:
                    order.append(d_["label"])
            mi = MONTHS_SHORT.get(lang, MONTHS_SHORT["en"]).split()
            order.sort(key=mi.index)
            data.sort(key=lambda d_: (order.index(d_["label"]), d_["series"]))
        ids2 = A._ids([e for e, _ in sel2])
        title = f"{w} · {s1} / {s2}"
        if g == "month" and len(data) <= 26:   # the values of both periods are said in the text as well
            other = s2 if s1 != s2 else s1
            vals = [d_ for d_ in data if d_["series"] == other]
            if vals:
                res["verdict"] += f" {other}: " + "; ".join(f"{d_['label']}: CHF {_fmt(d_['value'])}" for d_ in vals) + "."
        if chart == "table":
            rows_t = [{"label": f"{d_['label']} {d_['series']}" if g == "month" else d_["label"], "value": d_["value"],
                       "_booking_ids": d_.get("booking_ids", [])} for d_ in data]
            block = {"kind": "table", "title": title, "pinnable": True, "booking_ids": (ids + ids2)[:400],
                     "spec": {"type": "table", "title": title, "currency": "CHF",
                              "columns": [{"key": "label", "label": "Period"}, {"key": "value", "label": "CHF", "format": "currency"}], "rows": rows_t}}
        else:
            block = {"kind": "chart", "title": title, "pinnable": True, "booking_ids": (ids + ids2)[:400],
                     "spec": {"type": chart, "title": title, "currency": "CHF", "data": data, "subtitle": f"{s1} · {s2}",
                              "x_label": "Month" if g == "month" else "",
                              "footnote": "Computed from your own bookings: money out net of refunds; transfers between your own accounts not counted."}}
        return res, [block]
    if groups and chart in ("bar", "line", "donut"):
        data = [{"label": x["label"], "value": x["value"], **({"booking_ids": x["booking_ids"][:200]} if x["booking_ids"] else {})} for x in groups]
        if chart == "donut":
            data = [d_ for d_ in data if d_["value"] > 0]
        spec_b = {"type": chart, "title": title, "currency": "CHF", "data": data, "subtitle": f"{a}–{b}",
                  "x_label": {"month": "Month", "week": "Week", "category": "Category", "merchant": "Merchant"}.get(g, ""),
                  "footnote": "Computed from your own bookings: money out net of refunds; transfers between your own accounts not counted."}
        block = {"kind": "chart", "title": title, "pinnable": True, "booking_ids": ids[:400], "spec": spec_b}
    elif groups:
        rows = [{"label": x["label"], "value": x["value"], "n": x["n"], "_booking_ids": x["booking_ids"][:200]} for x in groups]
        block = {"kind": "table", "title": title, "pinnable": True, "booking_ids": ids[:400],
                 "spec": {"type": "table", "title": title, "currency": "CHF",
                          "columns": [{"key": "label", "label": g.capitalize()}, {"key": "value", "label": "CHF", "format": "currency"},
                                      {"key": "n", "label": "Count"}],
                          "rows": rows, "footer": {"label": "Total", "value": abs(total)}}}
    else:
        rows = [{"date": e.date, "text": (e.counterparty or "") + " · " + e.text[:60], "amount": e.amount, "_booking_ids": e.link_ids}
                for e, _ in sorted(sel, key=lambda x: x[0].date, reverse=True)[:60]]
        block = {"kind": "table", "title": title, "pinnable": True, "booking_ids": ids[:400],
                 "spec": {"type": "table", "title": title, "currency": "CHF",
                          "columns": [{"key": "date", "label": "Date", "format": "date"}, {"key": "text", "label": ""},
                                      {"key": "amount", "label": "Amount", "format": "currency"}],
                          "rows": rows, "footnote": f"{n} bookings, {a}–{b}. Total CHF {_fmt(abs(total))}."}}
    return res, [block]


def slot_check(spec: dict, named: dict) -> list[str]:
    """Slots the question named (code detection) that are missing from the executed spec."""
    miss = []
    for m in named.get("merchants", []):
        if m not in spec.get("merchants", []):
            miss.append(m)
    for s in named.get("slots", []):
        if s not in spec.get("slots", []):
            miss.append(s)
    if named.get("period") and list(named["period"]) != list(spec.get("period") or []):
        miss.append("period")
    for u in named.get("unknown", []):
        if u not in spec.get("unknown", []):
            miss.append(u)
    return miss


def storable(spec: dict) -> dict:   # noqa: aliases travel with the spec (empty_spec key)
    return {k: spec.get(k) for k in empty_spec()}


def named_slots(spec: dict) -> dict:
    return {"merchants": list(spec.get("merchants") or []), "slots": list(spec.get("slots") or []),
            "period": spec.get("period") if "period" in spec.get("detected", []) else None, "unknown": list(spec.get("unknown") or [])}


# ------------------------------------------------------------------------------------------------ follow-up language
_LANG_WORDS = {
    "it": set("ed il lo gli dell della del di per con che quanto quanti quante rispetto alle alla allo anno scorso fammi grafico mese mesi "
              "settimane solo anche invece ho hai speso stesse stessi stesso ultimi ultime nel nella questo quest e poi tabella "
              "barre mostrami dammi ancora perche differenza cosi diverso".split()),
    "fr": set("et le les des du pour avec combien par rapport annee derniere dernier mois semaines seulement aussi j ai fais "
              "graphique au aux sur moi montre tableau ce cette meme pourquoi difference si autant".split()),
    "de": set("und der die das den dem mit fur wie viel nur noch bitte als im vom bis jahr monat monate mach zeig draus auch ich mir "
              "vergleich lieber statt isch gsi und dazu dazugerechnet schnitt pro was macht ist mehr oder weniger zeitraum gleichen "
              "diagramm tabelle letzten ganze warum wieso weshalb unterschied so anders hoch isch de".split()),
    "en": set("and the of for with how much only please as last year month show make chart compared what about same instead "
              "average per table it that why difference so different high is".split()),
}


def message_lang(text: str) -> str | None:
    """The language of a short follow-up by function words (None when unclear)."""
    ws = _words(text)
    score = {k: sum(w in v for w in ws) for k, v in _LANG_WORDS.items()}
    best = sorted(score.items(), key=lambda x: -x[1])
    if best[0][1] >= 2 and best[0][1] > best[1][1]:
        return best[0][0]
    return None
