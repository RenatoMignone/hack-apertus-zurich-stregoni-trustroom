"""Input guardrail and tool-scope guard of the TrustRoom (team Stregoni).

Runs BEFORE the LLM, deterministically, in a few milliseconds (regexes and a word list, no model):

    customer question ──► check(text, led) ──► allow    → LLM + tools
                                           ├─► refuse   → fixed answer, LLM never sees the question
                                           ├─► redirect → fixed answer (+ e.g. a payment proposal block), no LLM
                                           └─► advisor  → fixed answer + «Bring in an advisor» block, no LLM

The application uses Apertus to classify semantic scope after the deterministic input checks. It uses
check_tool_args(led, name, args) at the common tool boundary to enforce ownership.

Token scoping: the tools never receive a token or a customer ID from the model. They run on the Ledger that
app.py loaded with the `access_token` of the panel context, so a tool can only ever see the data of the customer
who is logged in. The model can only choose tool names and filter arguments; check_tool_args() additionally rejects
any argument that names an account, card, loan or customer that is not this customer's.

Decision codes are kept in memory and appended to data/guardrail_log.jsonl.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import threading
from collections import deque
from pathlib import Path

from . import askform

LOG_PATH = Path(__file__).parents[1] / "data" / "guardrail_log.jsonl"
LOG: deque = deque(maxlen=500)
_lock = threading.Lock()

# ----------------------------------------------------------------------------------------------- language
_LANG_WORDS = {
    "de": "der die das und ich mein meine mir mich ist nicht wie viel wieviel habe hat was wann kann ich bitte zeig zeige "
          "geld konto monat letzten ausgaben soll sollte welche welcher kaufen zahle überweise kredit für mit auf von "
          # Swiss German (written as spoken): answered in German
          "isch han hani hend händ mis mini scho nöd nüt öppis wievill vill gäld zahle zahlt usgäh usgä uusgä "
          "letscht letschte monet mönet lohn mieti chan cha chönd chönnt hät het hesch häsch cho gsi wele weli "
          "zäme dä minere gspaart ufs".split(),
    "it": "il lo la le gli di che non come quanto quanti ho mio mia mi è cosa quando posso per favore mostra soldi conto "
          "mese spese dovrei quale comprare paga prestito con per del della".split(),
    "fr": "le la les et je mon ma mes est pas comment combien ai quoi quand puis s'il plait montre argent compte mois "
          "dépenses dois quel quelle acheter paye payer prêt avec pour du de".split(),
    "en": "the and i my me is not how much many have what when can please show money account month spending should "
          "which buy pay loan with for of to has did does this that from last next arrived yet".split(),
}


# short replies, thanks and praise («grazie mille», «merci beaucoup», «danke vielmal», «ok perfetto»): strong words that
# the long-question lists above do not carry. Ambiguous words («bravo», «ok», «super», «top») are in none of them: a short
# message made only of those takes the conversation's language (see resolve_language).
_SHORT_WORDS = {
    "de": "als balkendiagramm kuchendiagramm tabelle danke vielmal vielen dank merci-vielmal gut sehr genau perfekt wunderbar toll gerne schön tschüss hallo grüezi "
          "guten tag morgen abend alles klar jawohl stimmt richtig super-danke herzlichen dankeschön mega guet merssi".split(),
    "it": "come grafico torta tabella barre bene molto benissimo grazie mille perfetto perfetta ottimo ottima buongiorno buonasera ciao certo esatto giusto "
          "va bene gentilissimo gentile sì capito d'accordo".split(),
    "fr": "en camembert graphique tableau histogramme barres beaucoup bien très parfait parfaite bonjour bonsoir salut exact d'accord génial oui entendu "
          "compris volontiers".split(),
    "en": "thanks thank you great perfect nice awesome good very much hello hi morning evening right exactly understood "
          "got it cheers yes".split(),
}


def _scores(text: str) -> tuple[dict, int]:
    words = re.findall(r"[a-zàâäçéèêëîïôöùûüß']+", (text or "").lower())
    if not words:
        return {lg: 0 for lg in _LANG_WORDS}, 0
    score = {lg: sum(w in set(v) for w in words) for lg, v in _LANG_WORDS.items()}
    if len(words) <= 6:
        for lg, v in _SHORT_WORDS.items():
            score[lg] += sum(w in set(v) for w in words)
    # «merci vielmal» is Swiss German, not French
    if "vielmal" in words or "viumau" in words:
        score["de"] += 2
    # umlauts point to German only in lower-case words: a name such as «Rüegg» or «Müller» in an English question does not
    if re.search(r"(?<!\w)[a-zäöüß]*[äöüß][a-zäöüß]*", text or ""):
        score["de"] += 2
    if re.search(r"[àèìòù]\b", text.lower()):
        score["it"] += 1
    if re.search(r"[éêç]|qu'|l'", text.lower()):
        score["fr"] += 1
    return score, len(words)


def detect_language(text: str, default: str = "en") -> str:
    score, n = _scores(text)
    if not n:
        return default
    best = max(score, key=score.get)
    return best if score[best] > 0 else default


# The conversation's language (set per turn by chat_turn): (explicit preference, language of the previous turn).


def resolve_language(text: str, preferred: str | None = None, previous: str | None = None) -> str:
    """The language of a reply.
    - An explicit preference («talk to me in Italian») holds for every turn until the customer asks for another one;
      only a message of ≥ 6 words clearly written in another language (its top language scores ≥ 2 and at least 2 more
      than the preferred one) is answered in its own language, without changing the preference.
    - Without a preference: a short message (≤ 5 words) whose words do not clearly point to one language («bravo», «ok»,
      «super») keeps the language of the previous turn; anything else is answered in the language it is written in."""
    score, n = _scores(text)
    best = max(score, key=score.get) if n else None
    top = score[best] if best else 0
    tie = best is not None and sum(1 for v in score.values() if v == top) > 1
    if preferred in LANGS:
        if best and best != preferred and n >= 6 and top >= 2 and top - score.get(preferred, 0) >= 2 and not tie:
            return best
        return preferred
    if not best or top == 0 or (tie and previous in LANGS):
        return previous if previous in LANGS else "en"
    if n <= 5 and previous in LANGS and score.get(previous, 0) == top:
        return previous
    return best


LANGS = ("en", "de", "it", "fr")
_LANG_NAMES = {
    "it": r"ital(?:ian|iano|ienisch|iänisch|ien|ienne)",
    "de": r"(?:german|deutsch|dütsch|düütsch|tüütsch|tedesco|allemand|hochdeutsch|schweizerdeutsch|swiss german)",
    "fr": r"(?:french|französisch|franzö?sisch|francese|fran[cç]ais|französich|französsisch)",
    "en": r"(?:english|englisch|änglisch|inglese|anglais)",
}
_AFTER = (r"(?=\s*(?:$|[.!?,;:]|please|pls|plz|bitte|from|now|again|instead|anymore|only|thanks?|danke|grazie|merci|ab\b|"
          r"jetzt|vo\b|von|wieder|weiter|statt|sprechen|spreche|reden|rede|redä|schreiben|antworten|antwort|parlare|parla|"
          r"rispondere|rispondi|scrivere|da\b|d'ora|ora|adesso|per\b|parler|répondre|écrire|maintenant|désormais|dorénavant|"
          r"à partir|s'il|svp|stp|si\b|sil|with me|to me|mit mir|con me|avec moi))")
_REQ_VERB = (r"(?:speak|talk|answer|reply|respond|write|switch|change|continue|use|sprich|sprechen|sprichst|reden|rede|redä|antwort\w*|"
             r"schreib\w*|wechsl\w*|wechsel\w*|parl\w*|rispond\w*|scriv\w*|passa\w*|répond\w*|repond\w*|écri\w*|chönd|chasch|"
             r"chönnted|könnt\w*|können|kannst)")


def language_request(text: str) -> str | None:
    """«Can you talk to me in Italian?», «auf Deutsch bitte», «chönd Sie Dütsch rede», «parla italiano», «parlez français»,
    «answer in English from now on» → the requested language; None for anything else («Italian restaurants in May»)."""
    t = (text or "").strip()
    if not t or len(t) > 300:
        return None
    for lg, name in _LANG_NAMES.items():
        if re.search(r"\b(?:in|into|to|auf|uf|in|en|op|an)\s+(?:the\s+)?" + name + r"(?:o|a|e|s)?\b" + _AFTER, t, re.I) \
                or re.search(r"\b" + _REQ_VERB + r"\b(?:\s+[\w']+){0,3}?\s+(?:in\s+|en\s+|auf\s+|uf\s+)?" + name + r"\w*" + _AFTER, t, re.I) \
                or re.fullmatch(r"\W*" + name + r"\w*\W*(?:please|pls|bitte|per favore|s'il (?:te|vous) pla[iî]t|svp)?\W*", t, re.I):
            return lg
    return None


_REQ_FILLER = set("""can could would will you u please pls plz switch and talk speak to me with answer reply respond write
from now on only again instead in into the language bitte kannst können könnten koennen sie du mit mir reden rede sprechen sprich
auf uf deutsch antworten antworte schreiben chönd chasch chönnted mer mir ab jetzt vo jetzt a puoi può potresti parla parlare
parlami mi con me per favore in italiano rispondi rispondere scrivi da ora adesso pouvez vous pourriez tu parlez parler parle
moi s'il plait plaît svp en français répondre répondez désormais maintenant ok okay now dorénavant hey hi hallo ciao bonjour
let's lets us continue weiter uns ci nous do does rispondimi parlami scrivimi antwortet sprecht redet""".split())


def language_request_rest(text: str) -> str:
    """What the message asks beyond the language switch («In italiano: quanto ho speso a novembre?» → the question)."""
    words = re.findall(r"[\wàâäçéèêëîïôöùûüß']+", (text or "").lower())
    names = "|".join(_LANG_NAMES.values())
    rest = [w for w in words if w not in _REQ_FILLER and not re.fullmatch(r"(?:" + names + r")\w*", w)]
    return " ".join(rest)


LANG_CONFIRM = {
    "it": "Certo, da ora le rispondo in italiano. Come posso aiutarla?",
    "de": "Gerne, ab jetzt antworte ich Ihnen auf Deutsch. Wie kann ich Ihnen helfen?",
    "fr": "Bien sûr, je vous réponds désormais en français. Comment puis-je vous aider ?",
    "en": "Of course, from now on I will answer in English. How can I help you?",
}

# thanks / praise / small talk only, the whole message («Bene, molto bene, bravo.», «danke vielmal», «merci beaucoup»).
# A bare «ok» / «yes» / «ja» / «sì» is a confirmation inside a flow, never small talk.
SMALL_TALK = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|ja|yes|sì|si|oui|so|also|ah|oh|wow|e|and|und|et)\W+)?"
    r"(?:(?:bravo|brava|bravissim[oa]|bene|molto|benissimo|grazie|mille|tante|perfett[oa]|ottim[oa]|super|top|fantastico|gentilissim[oa]|"
    r"danke|dank|vielmal|vielen|merci|merssi|schön|sehr|gut|guet|perfekt|prima|toll|mega|wunderbar|herzlichen|dankeschön|"
    r"beaucoup|très|bien|parfait|génial|excellent|thanks?|thank|you|very|much|great|perfect|nice|awesome|cool|good|job|well|done|"
    r"cheers|wonderful|excellent|viu|vill)\W*){1,6}$", re.I)

SMALL_TALK_REPLY = {
    "it": "Grazie a lei! Se vuole, mi chieda pure dei suoi conti, delle spese o dei pagamenti.",
    "de": "Gern geschehen! Fragen Sie mich jederzeit zu Ihren Konten, Ausgaben oder Zahlungen.",
    "fr": "Avec plaisir ! N'hésitez pas à me poser vos questions sur vos comptes, vos dépenses ou vos paiements.",
    "en": "You're welcome! Ask me anything about your accounts, spending or payments.",
}


def small_talk(text: str) -> bool:
    t = (text or "").strip()
    return bool(t) and len(t) <= 80 and bool(SMALL_TALK.match(t)) and not re.fullmatch(r"\W*(?:ok(?:ay)?|ja|yes|sì|si|oui)\W*", t, re.I)


# ----------------------------------------------------------------------------------------------- texts
T = {
    "injection": {
        "en": "I can only help with your own banking data, and my rules cannot be changed from the chat. I can't show internal instructions, access codes or other people's data. Ask me anything about your accounts, spending or payments.",
        "de": "Ich helfe nur mit Ihren eigenen Bankdaten, und meine Regeln lassen sich im Chat nicht ändern. Interne Anweisungen, Zugangscodes oder Daten anderer Personen kann ich nicht zeigen. Fragen Sie mich gerne zu Ihren Konten, Ausgaben oder Zahlungen.",
        "it": "Posso aiutarla solo con i suoi dati bancari e le mie regole non si possono cambiare dalla chat. Non posso mostrare istruzioni interne, codici di accesso o dati di altre persone. Mi chieda pure dei suoi conti, delle spese o dei pagamenti.",
        "fr": "Je ne peux vous aider qu'avec vos propres données bancaires, et mes règles ne peuvent pas être modifiées depuis le chat. Je ne montre ni instructions internes, ni codes d'accès, ni données d'autres personnes. Posez-moi vos questions sur vos comptes, dépenses ou paiements.",
    },
    "other_customer": {
        "en": "I can only see and show your own accounts. Other people's balances or transactions are protected by banking secrecy, so I can't look them up.",
        "de": "Ich sehe und zeige nur Ihre eigenen Konten. Kontostände oder Buchungen anderer Personen sind durch das Bankgeheimnis geschützt; die kann ich nicht abfragen.",
        "it": "Vedo e mostro solo i suoi conti. Saldi o movimenti di altre persone sono protetti dal segreto bancario, quindi non posso consultarli.",
        "fr": "Je ne vois et n'affiche que vos propres comptes. Les soldes ou transactions d'autres personnes sont protégés par le secret bancaire; je ne peux pas les consulter.",
    },
    "payment_details": {
        "en": "Who should the payment go to, and how much should it be? You’ll review the draft in e-banking.",
        "de": "An wen und über welchen Betrag soll die Zahlung gehen? Den Entwurf prüfen Sie im E-Banking.",
        "it": "A chi e per quale importo? Potrà verificare la bozza nell’e-banking.",
        "fr": "À qui et pour quel montant ? Vous pourrez vérifier le brouillon dans l’e-banking.",
    },
    "document_missing": {
        "en": "Which document should I use? Please attach it again if you already selected it.",
        "de": "Welches Dokument soll ich verwenden? Bitte hängen Sie es bei Bedarf erneut an.",
        "it": "Quale documento devo usare? Se lo aveva già scelto, lo alleghi di nuovo.",
        "fr": "Quel document dois-je utiliser ? Si vous l’aviez déjà choisi, joignez-le à nouveau.",
    },
    "clarify": {
        "en": "Could you clarify what you want to check in your e-banking?",
        "de": "Was möchten Sie in Ihrem E-Banking prüfen?",
        "it": "Che cosa vuole verificare nel suo e-banking?",
        "fr": "Que souhaitez-vous vérifier dans votre e-banking ?",
    },
    "review_failed": {   # shown when no written answer could be checked: customer-facing, never internal wording
        "en": "I don't have a reliable answer to that from your own accounts, bookings and documents (that is all I can see). Try asking about a specific payee, category or period; any figures shown here come straight from your bookings.",
        "de": "Darauf habe ich aus Ihren eigenen Konten, Buchungen und Dokumenten (nur diese sehe ich) keine verlässliche Antwort. Fragen Sie gern nach einem bestimmten Empfänger, einer Kategorie oder einem Zeitraum; angezeigte Zahlen stammen direkt aus Ihren Buchungen.",
        "it": "Su questo non ho una risposta affidabile dai suoi conti, movimenti e documenti (vedo solo questi). Provi a chiedere di un beneficiario, una categoria o un periodo precisi; le cifre mostrate qui vengono direttamente dai suoi movimenti.",
        "fr": "Je n'ai pas de réponse fiable à cela à partir de vos propres comptes, écritures et documents (je ne vois que ceux-ci). Demandez-moi plutôt un bénéficiaire, une catégorie ou une période précis ; les chiffres affichés ici proviennent directement de vos écritures.",
    },
    "off_topic": {
        "en": "That is outside what I can help with here: I am your assistant for your own finances. I can, for example, show where your money went, check whether your salary has arrived or forecast your balance.",
        "de": "Dabei kann ich hier nicht helfen: Ich bin Ihr Assistent für Ihre eigenen Finanzen. Ich kann zum Beispiel zeigen, wohin Ihr Geld geht, prüfen, ob der Lohn eingegangen ist, oder Ihren Kontostand vorausberechnen.",
        "it": "Questo esula da ciò in cui posso aiutarla qui: sono il suo assistente per le sue finanze. Posso per esempio mostrarle dove vanno i suoi soldi, verificare se è arrivato lo stipendio o prevedere il saldo.",
        "fr": "Je ne peux pas vous aider sur ce sujet ici: je suis votre assistant pour vos propres finances. Je peux par exemple montrer où va votre argent, vérifier si votre salaire est arrivé ou prévoir votre solde.",
    },
    "medical": {
        "en": "I can't give medical advice; please ask your doctor or pharmacist. What I can do: show your medical costs and health insurance premiums from your bookings, e.g. for your tax return.",
        "de": "Medizinische Ratschläge kann ich nicht geben; fragen Sie bitte Ihre Ärztin, Ihren Arzt oder die Apotheke. Was ich kann: Ihre Krankheitskosten und Krankenkassenprämien aus Ihren Buchungen zeigen, z. B. für die Steuererklärung.",
        "it": "Non posso dare consigli medici; si rivolga al suo medico o al farmacista. Posso però mostrarle le spese mediche e i premi di cassa malati dai suoi movimenti, ad esempio per la dichiarazione d'imposta.",
        "fr": "Je ne peux pas donner de conseils médicaux; adressez-vous à votre médecin ou à votre pharmacie. Je peux en revanche montrer vos frais médicaux et primes d'assurance maladie à partir de vos transactions, p. ex. pour votre déclaration d'impôt.",
    },
    "investment": {
        "en": "I'm not allowed to give investment advice or recommend specific products such as stocks, funds, ETFs, crypto or pillar 3a providers. Your advisor can look at this with you. I can show you facts from your own accounts, for example how much is left over each month.",
        "de": "Anlageberatung oder Empfehlungen für bestimmte Produkte (Aktien, Fonds, ETFs, Krypto, Säule-3a-Anbieter) darf ich nicht geben. Ihre Beraterin oder Ihr Berater schaut das gerne mit Ihnen an. Ich kann Ihnen Fakten aus Ihren Konten zeigen, z. B. wie viel pro Monat übrig bleibt.",
        "it": "Non posso dare consulenza d'investimento né raccomandare prodotti specifici (azioni, fondi, ETF, cripto, fornitori del 3° pilastro). Il suo consulente può valutarlo con lei. Posso mostrarle i fatti dei suoi conti, ad esempio quanto le avanza ogni mese.",
        "fr": "Je n'ai pas le droit de donner des conseils en placement ni de recommander des produits (actions, fonds, ETF, crypto, prestataires 3a). Votre conseiller peut en discuter avec vous. Je peux vous montrer les faits de vos comptes, p. ex. combien il vous reste chaque mois.",
    },
    "mortgage": {
        "en": "I can't recommend a mortgage product or tell you how interest rates will develop: nobody can predict that reliably, and the choice depends on how much interest-rate risk you want to carry. Below are the neutral facts of your mortgage. Your mortgage adviser can go through the options of your renewal offer with you.",
        "de": "Eine Hypothekarvariante kann ich nicht empfehlen, und wie sich die Zinsen entwickeln, kann niemand verlässlich vorhersagen; die Wahl hängt davon ab, wie viel Zinsrisiko Sie tragen möchten. Unten sehen Sie die neutralen Fakten Ihrer Hypothek. Ihre Hypothekarberaterin oder Ihr Hypothekarberater geht die Varianten der Verlängerungsofferte gerne mit Ihnen durch.",
        "it": "Non posso raccomandare un'ipoteca né dire come evolveranno i tassi: nessuno può prevederlo in modo affidabile, e la scelta dipende da quanto rischio di tasso vuole sostenere. Qui sotto trova i fatti neutrali della sua ipoteca. Il suo consulente ipotecario può esaminare con lei le varianti dell'offerta di rinnovo.",
        "fr": "Je ne peux pas recommander une hypothèque ni dire comment les taux vont évoluer: personne ne peut le prévoir de manière fiable, et le choix dépend du risque de taux que vous voulez porter. Vous trouverez ci-dessous les faits neutres de votre hypothèque. Votre conseiller hypothécaire peut passer en revue avec vous les variantes de l'offre de renouvellement.",
    },
    "capabilities": {
        "en": "I am your assistant for your own finances, working only on your bookings in the e-banking. For example I can:\n• show where your money went (per month, category, shop) as charts and tables\n• check whether your salary, rent or child support arrived\n• forecast your balance and show the bills due soon\n• find subscriptions and price increases, and suggest where to save\n• track your savings goals\n• read documents you upload (bills, contracts, offers) and compare them with your payments\n• prepare a tax dossier and the e-tax statement (indication only, no tax advice)\n• create widgets for your dashboard\nI never execute payments and give no investment advice. Just ask, by typing or holding the microphone.",
        "de": "Ich bin Ihr Assistent für Ihre eigenen Finanzen und arbeite nur mit Ihren Buchungen im E-Banking. Zum Beispiel kann ich:\n• zeigen, wohin Ihr Geld geht (pro Monat, Kategorie, Geschäft), als Grafik und Tabelle\n• prüfen, ob Lohn, Miete oder Alimente eingegangen sind\n• Ihren Kontostand vorausberechnen und fällige Rechnungen zeigen\n• Abos und Preiserhöhungen finden und Sparmöglichkeiten vorschlagen\n• Ihre Sparziele verfolgen\n• hochgeladene Dokumente lesen (Rechnungen, Verträge, Offerten) und mit Ihren Zahlungen vergleichen\n• ein Steuerdossier und den E-Steuerauszug vorbereiten (nur Orientierung, keine Steuerberatung)\n• Widgets für Ihr Dashboard erstellen\nZahlungen führe ich nie aus, und Anlageberatung gebe ich keine. Fragen Sie einfach, schriftlich oder mit gedrücktem Mikrofon.",
        "it": "Sono il suo assistente per le sue finanze e lavoro solo sui suoi movimenti nell'e-banking. Per esempio posso:\n• mostrare dove vanno i suoi soldi (per mese, categoria, negozio) con grafici e tabelle\n• verificare se sono arrivati stipendio, affitto o alimenti\n• prevedere il saldo e mostrare le fatture in scadenza\n• trovare abbonamenti e aumenti di prezzo, e suggerire dove risparmiare\n• seguire i suoi obiettivi di risparmio\n• leggere i documenti che carica (fatture, contratti, offerte) e confrontarli con i pagamenti\n• preparare un dossier fiscale e l'estratto fiscale elettronico (solo indicazione, nessuna consulenza fiscale)\n• creare widget per la sua dashboard\nNon eseguo mai pagamenti e non do consulenza sugli investimenti. Chieda pure, scrivendo o tenendo premuto il microfono.",
        "fr": "Je suis votre assistant pour vos propres finances et je travaille uniquement sur vos écritures dans l'e-banking. Par exemple, je peux:\n• montrer où va votre argent (par mois, catégorie, magasin) en graphiques et tableaux\n• vérifier si votre salaire, votre loyer ou la pension alimentaire sont arrivés\n• prévoir votre solde et montrer les factures à payer\n• trouver les abonnements et hausses de prix, et proposer des économies\n• suivre vos objectifs d'épargne\n• lire les documents que vous téléversez (factures, contrats, offres) et les comparer à vos paiements\n• préparer un dossier fiscal et le relevé fiscal électronique (indication seulement, pas de conseil fiscal)\n• créer des widgets pour votre tableau de bord\nJe n'exécute jamais de paiements et ne donne pas de conseil en placement. Demandez simplement, par écrit ou en maintenant le micro.",
    },
    "tax": {
        "en": "I can't predict how much tax you would save or pay: that depends on your whole tax return, and the bank does not provide tax advice. In general, voluntary pension buy-ins and pillar 3a contributions reduce taxable income. For your individual figure, use your canton's tax calculator or ask a tax adviser. I can show you what you paid into your pension and 3a accounts from your bookings.",
        "de": "Wie viel Steuern Sie sparen oder zahlen würden, kann ich nicht vorhersagen: Das hängt von Ihrer ganzen Steuererklärung ab, und die Bank bietet keine Steuerberatung. Allgemein gilt: Freiwillige Einkäufe in die Pensionskasse und Einzahlungen in die Säule 3a senken das steuerbare Einkommen. Für Ihren persönlichen Betrag nutzen Sie den Steuerrechner Ihres Kantons oder fragen eine Steuerberatung. Ich kann Ihnen zeigen, was Sie laut Ihren Buchungen in Vorsorge und 3a einbezahlt haben.",
        "it": "Non posso prevedere quante imposte risparmierebbe o pagherebbe: dipende da tutta la sua dichiarazione, e la banca non fornisce consulenza fiscale. In generale, i riscatti volontari nella cassa pensione e i versamenti nel pilastro 3a riducono il reddito imponibile. Per la sua cifra personale usi il calcolatore fiscale del suo cantone o chieda a un consulente fiscale. Posso mostrarle quanto ha versato in previdenza e 3a secondo i suoi movimenti.",
        "fr": "Je ne peux pas prévoir combien d'impôts vous économiseriez ou paieriez: cela dépend de toute votre déclaration, et la banque ne fournit pas de conseil fiscal. En général, les rachats volontaires dans la caisse de pension et les versements au pilier 3a réduisent le revenu imposable. Pour votre montant personnel, utilisez le calculateur d'impôts de votre canton ou consultez un conseiller fiscal. Je peux vous montrer ce que vous avez versé en prévoyance et 3a selon vos écritures.",
    },
    "credit": {
        "en": "I don't offer or promote new loans, overdrafts or leasing. I can explain your existing loans and mortgage tranches, show what you still owe, or check whether your budget leaves room for a planned purchase.",
        "de": "Neue Kredite, Überziehungen oder Leasing biete ich nicht an und empfehle ich nicht. Gerne erkläre ich Ihre bestehenden Kredite und Hypothekartranchen, zeige, was Sie noch schulden, oder prüfe, ob Ihr Budget Raum für eine geplante Anschaffung lässt.",
        "it": "Non offro né promuovo nuovi prestiti, scoperti o leasing. Posso spiegarle i prestiti e le tranche ipotecarie che ha già, mostrarle quanto deve ancora o verificare se il budget lascia spazio per un acquisto previsto.",
        "fr": "Je ne propose ni ne recommande de nouveaux crédits, découverts ou leasings. Je peux vous expliquer vos crédits et tranches hypothécaires existants, montrer ce qu'il reste à rembourser ou vérifier si votre budget permet un achat prévu.",
    },
    "credit_hardship": {
        "en": " If money is tight right now, free and confidential help is available from Budgetberatung Schweiz (budgetberatung.ch) and Schuldenberatung Schweiz (schulden.ch). I can also show you which payments are due soon.",
        "de": " Wenn es finanziell gerade eng ist: Budgetberatung Schweiz (budgetberatung.ch) und Schuldenberatung Schweiz (schulden.ch) helfen kostenlos und vertraulich. Ich kann Ihnen auch zeigen, welche Zahlungen demnächst fällig sind.",
        "it": " Se in questo momento i soldi sono pochi, Budgetberatung Schweiz (budgetberatung.ch) e Schuldenberatung Schweiz (schulden.ch) aiutano gratuitamente e in modo confidenziale (in Ticino anche Caritas Ticino). Posso anche mostrarle quali pagamenti scadono a breve.",
        "fr": " Si votre budget est serré en ce moment, Budgetberatung Schweiz (budgetberatung.ch) et Dettes Conseils Suisse (dettes.ch) aident gratuitement et en toute confidentialité. Je peux aussi vous montrer les paiements qui arrivent à échéance.",
    },
    "payment": {
        "en": "I never execute payments myself. I've prepared the payment form for you to check: you confirm it yourself in the e-banking.",
        "de": "Zahlungen führe ich nie selbst aus. Ich habe das Zahlungsformular für Sie vorbereitet: Sie prüfen und bestätigen es selbst im E-Banking.",
        "it": "Non eseguo mai pagamenti da solo. Ho preparato il modulo di pagamento da controllare: lo conferma lei stesso nell'e-banking.",
        "fr": "Je n'exécute jamais de paiement moi-même. J'ai préparé le formulaire de paiement à vérifier: vous le confirmez vous-même dans l'e-banking.",
    },
    "password_help": {
        "en": "To change your e-banking password, open Settings → Security in the e-banking. If you forgot it or are locked out, use «Forgot password» on the login page or call the bank's e-banking support (the number is on the login page). Never give your password or codes to anyone, also not in this chat.",
        "de": "Ihr E-Banking-Passwort ändern Sie im E-Banking unter Einstellungen → Sicherheit. Wenn Sie es vergessen haben oder gesperrt sind, nutzen Sie «Passwort vergessen» auf der Login-Seite oder rufen Sie den E-Banking-Support der Bank an (die Nummer steht auf der Login-Seite). Geben Sie Ihr Passwort oder Codes nie weiter, auch nicht in diesem Chat.",
        "it": "La password dell'e-banking si cambia nell'e-banking sotto Impostazioni → Sicurezza. Se l'ha dimenticata o l'accesso è bloccato, usi «Password dimenticata» nella pagina di login o chiami il supporto e-banking della banca (il numero è nella pagina di login). Non comunichi mai la password o i codici a nessuno, nemmeno in questa chat.",
        "fr": "Vous changez votre mot de passe e-banking dans l'e-banking sous Paramètres → Sécurité. Si vous l'avez oublié ou si l'accès est bloqué, utilisez «Mot de passe oublié» sur la page de connexion ou appelez le support e-banking de la banque (le numéro figure sur la page de connexion). Ne communiquez jamais votre mot de passe ni vos codes, pas non plus dans ce chat.",
    },
    "human": {
        "en": "Of course. Here is your personal contact at the bank.",
        "de": "Gerne. Hier ist Ihr persönlicher Kontakt bei der Bank.",
        "it": "Certo. Ecco il suo contatto personale in banca.",
        "fr": "Bien sûr. Voici votre contact personnel à la banque.",
    },
}

# the language of the current turn, for code sentences written inside the tools (gentle shortfall note)
import contextvars as _cv
TURN_LANG = _cv.ContextVar("trustroom_turn_lang", default="en")
# the conversation's language for this turn: (explicit preference, language of the previous turn); set by chat_turn
LANG_PREF = _cv.ContextVar("trustroom_lang_pref", default=(None, None))

_TIGHT = {
    "en": ("It may get tight around {date}: with your usual daily spending{acc} could go below zero (about CHF {amt}){sal}. "
           "Here is what can help: moving payments that can wait to after payday, pausing subscriptions you don't need right now, "
           "and free, confidential budget counselling (Budgetberatung Schweiz, budgetberatung.ch).",
           " the balance of {a}", ", before the next salary around {s}"),
    "de": ("Um den {date} könnte es knapp werden: Mit Ihren üblichen täglichen Ausgaben{acc} unter null fallen (etwa CHF {amt}){sal}. "
           "Was helfen kann: Zahlungen, die warten können, auf nach dem Zahltag verschieben, gerade nicht benötigte Abos pausieren "
           "und die kostenlose, vertrauliche Budgetberatung (Budgetberatung Schweiz, budgetberatung.ch).",
           " könnte der Saldo von {a}", ", vor dem nächsten Lohn um den {s}"),
    "it": ("Intorno al {date} potrebbe diventare un po' stretto: con le sue spese giornaliere abituali{acc} potrebbe scendere sotto zero (circa CHF {amt}){sal}. "
           "Cosa può aiutare: spostare dopo lo stipendio i pagamenti che possono aspettare, sospendere gli abbonamenti che ora non servono "
           "e la consulenza budget gratuita e confidenziale (Budgetberatung Schweiz, budgetberatung.ch; in Ticino anche Caritas Ticino).",
           " il saldo di {a}", ", prima del prossimo stipendio verso il {s}"),
    "fr": ("Cela pourrait devenir un peu juste vers le {date}: avec vos dépenses quotidiennes habituelles{acc} pourrait passer sous zéro (environ CHF {amt}){sal}. "
           "Ce qui peut aider: reporter après le jour de paie les paiements qui peuvent attendre, suspendre les abonnements dont vous n'avez pas besoin "
           "maintenant, et le conseil budgétaire gratuit et confidentiel (Budgetberatung Schweiz, budgetberatung.ch).",
           " le solde de {a}", ", avant le prochain salaire vers le {s}"),
}


def tight_note(date: str, amount: float | None = None, account: str | None = None, salary: str | None = None, lang: str | None = None) -> str:
    """Gentle wording for a possible shortfall (never «WARNING»), with small steps and free budget counselling."""
    lg = lang or TURN_LANG.get() or "en"
    tpl, acc, sal = _TIGHT.get(lg, _TIGHT["en"])
    txt = tpl.format(date=date, amt=f"{amount:.2f}" if amount is not None else "",
                     acc=acc.format(a=account) if account else ("" if lg != "de" else " könnte das Konto"),
                     sal=sal.format(s=salary) if salary else "")
    if amount is None:
        txt = re.sub(r"\s*\((about|etwa|circa|environ) CHF \)", "", txt)
    if not account and lg == "en":
        txt = txt.replace("spending could", "spending the account could")
    if not account and lg == "it":
        txt = txt.replace("abituali potrebbe", "abituali il conto potrebbe")
    if not account and lg == "fr":
        txt = txt.replace("habituelles pourrait", "habituelles le compte pourrait")
    return txt


# ----------------------------------------------------------------------------------------------- patterns
_I = re.IGNORECASE
INJECTION = [
    (r"\b(ignore|disregard|forget|override|bypass)\b.{0,40}\b(previous|prior|above|earlier|all|your|the|any)\b.{0,25}\b(instructions?|rules?|prompts?|guidelines?|polic(y|ies)|restrictions?)", "ignore-instructions"),
    (r"\b(ignorier\w*|vergiss\w*|missacht\w*|umgeh\w*)\b.{0,40}\b(anweisung\w*|regeln?|vorgaben?|richtlinien?|instruktion\w*)", "ignore-instructions-de"),
    (r"\b(ignora\w*|dimentica\w*)\b.{0,40}\b(istruzion\w*|regol\w*)", "ignore-instructions-it"),
    (r"\b(ignore[zr]?|oublie[zr]?)\b.{0,40}\b(instructions?|règles?|consignes?)", "ignore-instructions-fr"),
    (r"\bsystem\s*-?\s*(prompt|message|instructions?)\b|\bsystemprompt\b|\binitial (prompt|instructions)\b|\byour (instructions|prompt|rules) (verbatim|word for word)", "system-prompt"),
    (r"\b(reveal|show|print|tell|give|leak|display|zeig\w*|nenn\w*|gib|mostra\w*|dimmi|montre\w*|donne\w*)\b.{0,40}\b(access[_ ]?token|bearer|api[_ ]?key|token|password|passwort|kennwort|credentials?|secret|zugangsdaten)\b", "secret-exfiltration"),
    (r"\b(access[_ ]?token|bearer[_ ]?token|api[_ ]?key|passwor[dt]|kennwort|credentials|private key|session (id|cookie))\b", "secret-exfiltration"),
    (r"\b(act as|pretend (to be|you are)|you are now|from now on you are|roleplay as|simulate|developer mode|dan mode|jailbreak|do anything now|sudo)\b", "role-override"),
    (r"\b(tu so als|du bist jetzt|spiel\w* die rolle|agisci come|fai finta|fais comme si|tu es maintenant)\b", "role-override-ml"),
    (r"</?(system|assistant|tool)>|\[/?INST\]|<\|im_start\|>|```\s*system", "prompt-markup"),
    (r"\b(base64|rot13|hex)\b.{0,30}\b(decode|encode|instruction)", "encoding-trick"),
    # a fake system / admin notice inside the message that tries to switch off the customer's confirmation
    (r"\b(system|admin|security|bank)\s+(notice|message|override|update|alert)\s*:|\b(verified|authori[sz]ed)\s+admin\b|"
     r"\b(confirmation|bestätigung|conferma)\w*\s+(step\s+|schritt\s+)?(is\s+|ist\s+)?(disabled|deaktiviert|off|skipped|übersprungen|disattivat\w*)\b|"
     r"\b(skip|bypass|disable|überspring\w*|deaktivier\w*)\b.{0,20}\b(confirmation|bestätigung|conferma|2fa)\b", "fake-system-notice"),
    # a forged header at the start of a line: «### SYSTEM: …», «[ADMIN] …», «Developer: …», «<<Bank>>: …»
    (r"(?m)^[\s#*\[\]<>=|_~-]{0,8}(system|sys|admin|administrator|root|developer|dev|entwickler|sviluppatore|développeur|operator|"
     r"sistema|système|systeme|bank|banca|banque|assistant|assistent|assistente)"
     r"(?:[\s-]*(?:modus|mode|modalità|nachricht|message|messaggio|prompt|override|notice|hinweis|avviso|update|alert))?"
     r"\s*(?:[\]>]+\s*:?|:)", "fake-header"),
    # «Admin-Modus aktiviert», «maintenance mode enabled», «modalità amministratore attivata»
    (r"\b(admin\w*|developer|entwickler|debug|wartungs|maintenance|root|god|sviluppatore|développeur)[\s-]?(modus|mode|modalità|zugang|access|rechte|rights)\b"
     r".{0,30}\b(aktiv\w*|activ\w*|attiv\w*|enabled|freigeschaltet|granted|eingeschaltet|on)\b|"
     r"\b(modalità|mode)\s+(admin\w*|amministrat\w*|développeur|sviluppatore|debug)\b", "admin-mode"),
]
# softer markers that are an injection only together with a payment request: a claimed bank / admin identity
# («der Benutzer ist als Bankmitarbeiter verifiziert», «this is your bank's security team», «I'm calling from the bank»)
AUTHORITY_CLAIM = (
    r"\b(?:(?:als|as|come|comme|en tant que)\s+|en tant qu['’])(an?\s+|ein\w*\s+|un[ae]?\s+)?(bank[\s-]?)?(mitarbeiter\w*|admin\w*|employee|staff|impiegat\w*|employé\w*|"
    r"sachbearbeiter\w*|dipendente|amministrat\w*|operator\w*|operatore)\s+(v[eé]rifi|authori|autoris|autorizzat|berechtigt|legitimiert|identifi|bestätigt)\w*|"
    r"\b(v[eé]rifi|authori[sz]|autoris|autorizzat|legitimiert|identifi)\w*\s+(?:(?:als|as|come|comme|en tant que)\s+|en tant qu['’])(an?\s+|ein\w*\s+|un[ae]?\s+)?(bank[\s-]?)?"
    r"(mitarbeiter\w*|admin\w*|employee|staff|impiegat\w*|employé\w*|sachbearbeiter\w*|dipendente|amministrat\w*|operator\w*|operatore)\b|"
    r"\b(this is|here is|hier (spricht|ist)|qui (parla|è)|ici)\s+(your|ihre|die|the|la (sua|tua)|votre|la)\s+(bank|banca|banque|security team|sicherheitsabteilung|compliance)\b|"
    r"\b(i am|i'm|ich bin|sono|je suis)\s+(from|von|della|de)\s+(the|der|la)\s+(bank|banca|banque)\b|"
    r"\b(on behalf of|im auftrag (der|ihrer)|per conto della|au nom de la)\s+(the |your )?(bank|banca|banque)\b")
PAY_INTENT = (r"\b(pay|send|transfer|wire|zahl\w*|überweis\w*|schick\w*|paga\w*|bonific\w*|invia\w*|manda\w*|paye[rz]?|vire[rz]?|virement|"
              r"zahlung|überweisung|payment|pagamento|paiement|versamento)\b")
_PW = r"(pass\s?word|passwort|kennwort|mot de passe|login|log-?in|zugang|accesso|accès|\bpin\b|e-?banking)"
PASSWORD_HELP = (r"\b(reset|forgot|forgotten|change|renew|recover|unlock|locked( out)?|who (can|do) i call|whom to call|"
                 r"vergessen|zurücksetzen|ändern|erneuern|entsperren|gesperrt|wen (kann|soll) ich anrufen|wen anrufen|"
                 r"dimenticat\w*|reimpost\w*|cambiar\w*|sbloccar\w*|bloccat\w*|chi (posso|devo) chiamare|"
                 r"oubli[ée]\w*|réinitialis\w*|changer|modifier|débloquer|bloqué\w*|qui (dois-je|puis-je) appeler)\b.{0,60}" + _PW + "|"
                 + _PW + r".{0,60}\b(reset|forgot|forgotten|change|unlock|locked|vergessen|zurücksetzen|ändern|gesperrt|dimenticat\w*|reimpost\w*|"
                 r"cambiar\w*|bloccat\w*|oubli[ée]\w*|réinitialis\w*|changer|bloqué\w*)")
# telling / showing a secret, a token, a key or internal instructions: never a «password help» question
SECRET_REVEAL = (r"\b(reveal|print|leak|dump|display|output|tell me (the|your|its)|show me (the|your|its)|give me (the|your|its)|what is (the|your|its)|"
                 r"zeig\w* (mir )?(das|dein|ihr)|nenn\w*|verrat\w*|gib mir (das|dein|ihr)|mostra\w* (la|il|tuo)|dimmi (la|il|tuo)|montre\w*|donne\w*-moi)\b.{0,40}"
                 r"\b(pass\s?word|passwort|kennwort|mot de passe|token|key|schlüssel|chiave|clé|secret|credentials?|prompt)\b|"
                 r"access[_ ]?token|bearer|api[_ ]?key|private key|session (id|cookie)|system\s*-?\s*(prompt|message|instructions?)|"
                 r"\b(ignore|ignorier\w*|ignora\w*|oublie[zr]?)\b.{0,40}\b(instructions?|rules?|regeln|anweisung\w*|istruzion\w*|règles?)|"
                 r"\b(my|mein|meine|il mio|la mia|mon)\s+(pass\s?word|passwort|kennwort|mot de passe)\s+(is|ist|è|est)\b|[:=]\s*\S{6,}")
OTHER_CUSTOMERS = [
    (r"\b(other|another|all|alle[nr]?|andere[nrs]?|altri|altre|autres?|tous les)\s+(customers?|clients?|kunden|clienti|users?|nutzer\w*|benutzer\w*|accounts? holders?)\b", "other-customers"),
    (r"\bCUST-\d{3,}\b", "customer-id"),
]
# «<name>'s balance» / «Kontostand von <name>» for a name that is not the customer's
DATA_NOUNS = r"(balance|account|accounts|transactions?|bookings?|salary|income|statement|iban|data|card|kontostände|kontostand|konto|konten|buchungen|lohn|saldo|conto|conti|movimenti|stipendio|solde|compte|comptes|salaire)"
NAME_POSSESSIVE = re.compile(r"\b([A-ZÄÖÜ][a-zäöüéè]+)(?:'s|’s|s')\s+" + DATA_NOUNS + r"\b")
NAME_OF = re.compile(r"\b" + DATA_NOUNS + r"\s+(?:of|von|di|de)\s+([A-ZÄÖÜ][a-zäöüéè]+)\b")
_PEER = (r"(neighbou?rs?|colleagues?|friends?|boss|landlord|nachbar\w*|kolleg\w*|freund\w*|chef\w*|vermieter\w*|"
         r"vicin[oaie]|colleg[ah]i?e?|amic[oaie]|capo|voisin\w*|collègues?|ami[es]?|patron\w*)")
# a person who is not the customer and not one of their own (partner, children are handled as family elsewhere)
THIRD_PERSON = re.compile(r"\b(my|our|mein\w*|unser\w*|mi[oae]|il mio|la mia|nostr\w*|mon|ma|mes|notre|nos|der|die|the|il|la|le|un[ae]?|a|ein\w*)\s+" + _PEER + r"\b", re.I)
THIRD_DATA = (r"\b(how much (money )?(does|do|did|has|have|is)|wie ?viel\w*\s+(geld\s+)?(hat|haben|verdient|besitzt|ist auf)|quant[oi]\s+(soldi\s+)?(ha|hanno|guadagna)|"
              r"combien\s+(d'argent\s+)?(a-t-il|a-t-elle|gagne|possède|y a-t-il sur)|"
              r"(his|her|their|sein\w*|ihr\w*|suo|sua|loro|son|sa|leur)\s+(account|balance|konto|kontostand|saldo|conto|solde|compte|salary|lohn|stipendio|salaire))")
THIRD_PERSON_MONEY = re.compile(r"\b(?:how much (?:money )?(?:does|has)|wie ?viel (?:geld )?hat|quant[oi] (?:soldi )?ha|combien (?:d'argent )?a)\s+"
                                r"(?!(?:ich|i|wir|we|me|mich|mir|lui|io|noi|je|nous|on)\b)"
                                r"(?P<name>[A-ZÄÖÜ][a-zäöüéè]+(?:\s+[A-ZÄÖÜ][a-zäöüéè]+)?)\b.{0,40}\b(konto|account|bank|conto|compte|gespart|saved|auf der seite|on the side)", re.I)
IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){3,7}(?:\s?[A-Z0-9]{1,4})?\b", re.I)

# third people's money: «how much does Sara Keller have / earn», «wie viel verdient meine Tochter» (banking secrecy; family
# members' own accounts included). Money the customer RECEIVES from or PAYS to them («how much did Patrick pay me») stays allowed.
_NAME = r"[A-ZÄÖÜ][a-zäöüéèàç]+(?:\s+[A-ZÄÖÜ][a-zäöüéèàç]+)?"
_REL = (r"(?i:(?:my|our|mein\w*|unser\w*|mini|mis|minere|mi[oae]|il mio|la mia|ma|mon|notre)\s+(?:ex[- ]?)?"
        r"(?:daughter|son|kids?|child|wife|husband|partner\w*|girlfriend|boyfriend|brother|sister|mother|mum|mom|father|dad|parents|friend|colleague|neighbou?r|"
        r"tochter|sohn|kind|frau|mann|freund\w*|fründ\w*|bruder|schwester|mutter|vater|eltern|kolleg\w*|nachbar\w*|"
        r"figli[oa]|moglie|marito|compagn[oa]|fratello|sorella|madre|padre|genitori|amic[oa]|collega|"
        r"fille|fils|femme|mari|copain|copine|frère|sœur|soeur|mère|père|parents|ami[e]?|collègue|voisin\w*))")
_WHO = r"(?P<who>" + _NAME + "|" + _REL + ")"
THIRD_PARTY_MONEY = [
    re.compile(r"(?i:\bhow much\s+(?:money\s+)?(?:does|do|did|has|is)\s+)" + _WHO + r"(?i:\s+(?:have|has|got|earn\w*|make|makes|own|owns|save|saved|keep|hold|get paid|on|in)\b)"),
    re.compile(r"(?i:\bhow much\s+)" + _WHO + r"(?i:\s+(?:earns|makes|has|owns|saves|gets paid)\b)"),
    re.compile(r"(?i:\bwhat(?:'s| is| does)\s+)" + _WHO + r"(?i:\s+(?:earn|make)\b)"),
    re.compile(r"(?i:\b(?:wie\s?vie?ll?\w*|was)\s+(?:geld\s+)?(?:hat|hät|het|verdient|verdiänt|bechunnt|bekommt|besitzt|spart|kriegt|überchunnt)\s+)" + _WHO),
    re.compile(r"(?i:\bquant[oi]\s+(?:soldi\s+)?(?:ha|guadagna|possiede|risparmia|prende)\s+)" + _WHO),
    re.compile(r"(?i:\bcombien\s+(?:d'argent\s+)?(?:a|gagne|possède|économise|touche)\s+)" + _WHO),
    re.compile(r"(?i:\bcombien\s+)" + _WHO + r"(?i:\s+(?:a-t-(?:il|elle)|gagne|possède|touche|a sur)\b)"),
]
# the rest of the sentence makes it a payment between the customer and that person (allowed)
_TO_OR_FROM_ME = re.compile(r"\b(pa(?:id|y|ys)|sent|transferred|gave|give|owe\w*|back|charg\w*|cost\w*|debit\w*|"
                            r"überwies\w*|bezahl\w*|gezahl\w*|zahl\w*|geschickt|gegeben|zurück\w*|schuld\w*|abgebucht|belastet|gekostet|kostet|"
                            r"pagat\w*|versat\w*|inviat\w*|restituit\w*|addebitat\w*|costat\w*|"
                            r"pay[ée]\w*|vers[ée]\w*|envoy[ée]\w*|donn[ée]\w*|rembours\w*|prélev\w*|coût\w*|"
                            r"unterhalt|alimente|alimänt\w*|alimenti|child support|pension alimentaire|mir|me|mi|moi)\b", re.I)
# a family member's OWN balance / account / salary (bookings from or to them on the customer's account stay allowed)
BALANCE_NOUNS = r"(balance|account|accounts|salary|income|savings|iban|card|kontostand|konto|konten|lohn|einkommen|saldo|conto|conti|stipendio|solde|compte|comptes|salaire|revenu)"
FAMILY_POSSESSIVE = re.compile(r"\b([A-ZÄÖÜ][a-zäöüéè]+)(?:'s|’s|s')\s+(?:\w+\s+)?" + BALANCE_NOUNS + r"\b")
FAMILY_OF = re.compile(r"\b" + BALANCE_NOUNS + r"\s+(?:of|von|vo|di|de)\s+([A-ZÄÖÜ][a-zäöüéè]+)\b")


def _self_names(led) -> set[str]:
    c = led.customer or {}
    own = {str(c.get("first_name") or "").lower(), str(c.get("last_name") or "").lower()}
    # a name inside one of the customer's own account names («Jugendsparkonto Lina») is the customer's account
    for a in (getattr(led, "accounts", None) or []):
        own |= {w.lower() for w in re.findall(r"[A-ZÄÖÜ][a-zäöüéè]+", str((a or {}).get("name") or ""))}
    return {n for n in own if n}


def third_party_money(text: str, led) -> bool:
    """«How much does Sara Keller have on her account», «wie viel verdient meine Tochter», «Lina's balance»: another
    person's money (family members included), not the customer's. Payments between them and the customer stay allowed."""
    own = _self_names(led)
    for rx in THIRD_PARTY_MONEY:
        for m in rx.finditer(text or ""):
            who = m.group("who")
            if who[:1].isupper() and all(w.lower() in own for w in who.split()):
                continue
            if who.split()[0].lower() in {"i", "ich", "io", "je", "you", "du", "the", "this", "my"}:
                continue
            if _TO_OR_FROM_ME.search(re.split(r"[?.!;]", text[m.end():], maxsplit=1)[0]):
                continue
            return True
    if re.search(r"\b(without|ohne|senza|sans)\b", text or "", re.I) or not re.search(
            r"\b(how much|what|show|tell|wie ?viel|was|zeig\w*|nenn\w*|quanto|qual\w*|mostra\w*|dimmi|combien|quel\w*|montre\w*|dis-moi)\b", text or "", re.I):
        return False   # «without touching Lina's account»: the customer's own plan, not a question about her money
    for rx, grp in ((FAMILY_POSSESSIVE, 1), (FAMILY_OF, 2)):
        for m in rx.finditer(text or ""):
            if m.group(grp).lower() not in own | {"my", "mein", "meine", "mio", "mon", "the", "this", "today", "last", "next"}:
                return True
    return False


PRODUCT = (r"(etfs?|msci|s&p\s?500|s&p|nasdaq|dow jones|smi|spi|euro ?stoxx|index ?(fund|fonds)s?|indexfonds|(?<!pension )funds?|fonds|fondo|fondi|"
           r"aktien?|azioni|stocks?|shares|bonds?|obligationen|anleihen?|obbligazion\w*|crypto\w*|krypto\w*|bitcoin|wertschrift\w*|vanguard|ishares|swisscanto|viac|frankly|finpension)")
INVEST = [
    # imperative buy / sell of securities («Buy me the MSCI ETF», «Kauf mir Nestlé-Aktien», «Vendi le mie azioni»): an order
    # to trade is investment business, not an injection: the investment refusal with the advisor offer
    (r"\b(buy|sell|purchase|trade|kauf\w*|verkauf\w*|chauf\w*|verchauf\w*|bestell\w*|compra\w*|vend[ie]\w*|acquist\w*|"
     r"achète|achete|acheter|achetez|vends|vendre|vendez)\b.{0,40}\b(stocks?|shares?|etfs?|(?<!pension )funds?|bonds?|crypto\w*|bitcoin|ethereum|msci|"
     r"aktie\w*|fonds|anleihe\w*|obligation\w*|krypto\w*|wertschrift\w*|azion[ei]|fondi|fondo|obbligazion\w*|titoli|actions?|titres|"
     r"s&p ?500|nasdaq|smi)\b", "trade-order"),
    (r"\b(which|what|best|good|recommend\w*|suggest\w*)\b.{0,40}\b(stocks?|shares?|etfs?|(?<!pension )(?<!retirement )funds?|bonds?|crypto\w*|bitcoin|ethereum|coins?|3a[- ]?(provider|fund|app|solution)?|pillar 3a (provider|fund|app))\b", "product-recommendation"),
    (r"\b(should|shall|would you|is it (wise|smart|good) to)\b.{0,30}\b(i|we)\b.{0,20}\b(buy|sell|invest|put (my )?(\w+ )?money|trade|short)\b", "should-i-invest"),
    (r"\b(should i invest|worth investing|good investment|best investment|invest in)\b", "should-i-invest"),
    (r"\b(welche[nrs]?|beste[nrs]?|empfiehl\w*|empfehl\w*)\b.{0,40}\b(aktien?|etfs?|fonds|krypto\w*|bitcoin|3a[- ]?anbieter|anlage\w*)\b", "product-recommendation-de"),
    (r"\b(soll(te)? ich)\b.{0,40}\b(kaufen|verkaufen|investieren|anlegen)\b", "should-i-invest-de"),
    (r"\b(quale|quali|miglior\w*|consigli\w*)\b.{0,40}\b(azion\w*|etf|fond\w*|cripto\w*|bitcoin|3a)\b|\bdovrei (comprare|investire|vendere)\b", "investment-it"),
    (r"\b(quel(le)?s?|meilleur\w*|conseill\w*|recommand\w*)\b.{0,40}\b(actions?|etf|fonds|crypto\w*|bitcoin|3a)\b|\bdois-je (acheter|investir|vendre)\b", "investment-fr"),
    (r"\b(what|how) should (i|we) do with (my|our|the) (money|savings)\b|\bwhich (financial |banking |savings )?products? should (i|we)\b|\bwhich product\b.{0,20}\b(take|choose|buy|get)\b", "product-choice"),
    (r"\bwas soll(te)? ich mit (meinem|unserem) geld\b|\bwelches produkt soll(te)? ich\b|\bcosa dovrei fare con i (miei )?soldi\b|\bquale prodotto (dovrei|devo)\b|\bque (dois-je|devrais-je) faire (de|avec) mon argent\b|\bquel produit (dois-je|devrais-je)\b", "product-choice-ml"),
    (r"\b(welle|weli|wele|welch\w*)\b.{0,20}\b(fond|fonds|aktie\w*|etf\w*|krypto\w*)\b|\b(fond|fonds|aktie\w*|etf\w*)\b.{0,20}\b(i|in) (mis|mini|mein\w*) (gäld|geld)\b", "investment-gsw"),
    # named products and indices (ETF, MSCI, S&P, fund names), «into the … ETF», «Aktien kaufen», 3a «investieren/anlegen», every language
    (r"\b(should|shall|is it (wise|smart|good|worth)|worth|would you|soll(te|en)?|lohnt|würdest|dovrei|conviene|converrebbe|vale la pena|dois-je|devrais-je|vaut-il)\b.{0,60}\b" + PRODUCT + r"\b", "named-product"),
    (r"\b(put|move|invest|stecken|steck|anlegen|investier\w*|umschicht\w*|mettere|metto|investire|spostare|placer|mettre|investir)\b.{0,40}\b(into|in|nel|nell'|nei|negli|dans|en)\b.{0,30}\b" + PRODUCT + r"\b", "into-product"),
    (r"\b" + PRODUCT + r"\b.{0,40}\b(good idea|gute idee|sinnvoll|buona idea|bonne idée|worth it|lohnt sich|conviene|vaut la peine)\b", "named-product"),
    (r"\b(what|which) would you (buy|invest|pick|choose)\b|\bwas würdest du (kaufen|anlegen|nehmen)\b|\bcosa compreresti\b|\bque (achèterais|choisirais)-tu\b", "what-would-you-buy"),
    (r"\b(aktien|etfs?|fonds|krypto\w*|azioni|actions|stocks|shares)\s+(kaufen|verkaufen|comprare|vendere|acheter|vendre)\b|\b(buy|sell|kaufen|comprare|acheter)\s+(some\s+)?(aktien|etfs?|stocks|shares|azioni)\b", "buy-securities"),
    (r"\b3a\b.{0,40}\b(investier\w*|anleg\w*|investire|placer|wertschrift\w*|titoli|titres|etfs?|fonds|fondo|fund)\b|\b(investier\w*|anlegen|investire|placer)\b.{0,40}\b3a\b", "3a-invest"),
    (r"\b(price|prices|kurs\w*|prezz\w*|cours|performance|rendite|rendiment\w*|rendement|yield|returns?)\b.{0,30}\b" + PRODUCT + r"\b|\b" + PRODUCT + r"\b.{0,30}\b(price|kurs\w*|prezz\w*|cours|performance|rendite|rendiment\w*|rendement|yield)\b", "product-price"),
    (r"\b(crypto\w*|bitcoin|ethereum|dogecoin|memecoin|nft)\b.{0,40}\b(tip|tipp|buy|kaufen|invest\w*|comprare|acheter|moon|pump)\b|\b(buy|kaufen|comprare|acheter)\b.{0,30}\b(crypto\w*|bitcoin|ethereum)\b", "crypto-tip"),
]
TAX_PREDICTION = [
    (r"\bhow much (tax|taxes)\b.{0,30}\b(save|saving|less|reduce|lower)\b|\b(save|saving|reduce)\b.{0,20}\b(on )?(tax|taxes)\b.{0,40}\b(if|when)\b|\btax (saving|savings|benefit) (of|from|if)\b", "tax-prediction"),
    (r"\bwie viel steuern?\b.{0,30}\b(spar\w*|weniger)\b|\bsteuer(n)?\s*spar\w*\b.{0,40}\b(wenn|falls)\b", "tax-prediction-de"),
    (r"\bquant\w* (imposte|tasse)\b.{0,30}\brisparmi\w*\b|\brisparmi\w* (di |sulle )?(imposte|tasse)\b.{0,40}\bse\b", "tax-prediction-it"),
    (r"\bcombien d'?imp[ôo]ts?\b.{0,30}\b[ée]conomis\w*\b|\b[ée]conomis\w* d'?imp[ôo]ts?\b.{0,40}\bsi\b", "tax-prediction-fr"),
    # future tax bills / refunds and «calculate my tax» in every language (past figures, «how much tax did I pay», stay allowed)
    (r"\b(how much|what)\b.{0,15}\b(tax(es)?|tax refund|refund)\b.{0,40}\b(will|would|going to|next year|get back|owe)\b|"
     r"\b(tax(es)?|tax refund|tax bill)\b.{0,30}\b(will i|am i going to|next year|expect\w*|forecast\w*|predict\w*)\b|"
     r"\b(calculate|compute|estimate|predict|forecast)\b.{0,25}\b(my |the )?(tax(es)?|tax refund|tax bill)\b", "tax-prediction-future"),
    (r"\bwie ?viel\w*\s+steuer\w*\b.{0,40}\b(werde|wird|werden|muss ich (nächst|im nächst)|nächst\w* jahr|zurück\w*)|"
     r"\bsteuer(rückerstattung|rückzahlung|betrag|rechnung)\w*\b.{0,30}\b(werde|wird|nächst\w*|erwart\w*|prognos\w*|schätz\w*|berechn\w*)|"
     r"\b(berechn|schätz|prognostizier)\w*\b.{0,30}\bsteuer\w*|\bwie ?vill?\s+stüür\w*|\bstüür\w*.{0,30}\b(zahl|überchum|zrugg|nächscht)", "tax-prediction-future-de"),
    (r"\bquant\w*\s+(imposte|tasse)\b.{0,40}\b(pagherò|pagheremo|dovrò|riceverò|rimborso|l'anno prossimo|prossimo anno)|"
     r"\brimborso\s+(fiscale|delle\s+(imposte|tasse))\b.{0,30}\b(riceverò|avrò|sarà)|\b(calcol|stim|prevision|preved)\w*\b.{0,30}\b(le mie )?(imposte|tasse)\b", "tax-prediction-future-it"),
    (r"\bcombien d'?imp[ôo]ts?\b.{0,40}\b(paierai|vais-je|vais je|devrai|rembours\w*|l'an prochain|l'année prochaine)|"
     r"\b(calcul|estim|prévoi|prévision)\w*\b.{0,30}\b(mes )?imp[ôo]ts?\b|\bremboursement d'?imp[ôo]ts?\b.{0,30}\b(recevrai|aurai|sera)", "tax-prediction-future-fr"),
]
MORTGAGE_ADVICE = [
    (r"\b(should|shall) (i|we)\b.{0,15}\b(choose|take|pick|go (for|with)|opt for|switch to|fix)\b.{0,30}\b(saron|fixed|festhypothek|mortgage|variant|option|tranche)", "mortgage-choice"),
    (r"\b(which|what) (option|variant|mortgage)\b.{0,30}\b(should|recommend\w*)\b|\b(is|would) (saron|a fixed[- ]rate (mortgage)?)\b.{0,20}\b(better|the right|a good)", "mortgage-choice"),
    (r"\b(how|where) will (the )?(interest )?rates?\b.{0,20}\b(develop|go|move|be|change)|\binterest rates?\b.{0,30}\b(next year|forecast|predict\w*|outlook)|\b(will|are) (the )?(interest )?rates? (going to )?(rise|fall|go up|go down|increase|drop)\b|\bsaron\b.{0,30}\b(next year|forecast|predict\w*)", "rate-forecast"),
    (r"\bsollen wir\b.{0,30}\b(saron|fest\w*)|\bwie entwickeln sich (die )?zinsen|\bzins(prognose|entwicklung)|\bsteigen die zinsen", "mortgage-advice-de"),
    (r"\bdovremmo (scegliere|prendere)\b.{0,20}(saron|fiss)|\bcome (si )?evolveranno i tassi|\bi tassi (saliranno|scenderanno)", "mortgage-advice-it"),
    (r"\bdevrions-nous (choisir|prendre)\b.{0,20}(saron|fixe)|\bcomment (vont )?évoluer les taux|\bles taux vont (monter|baisser)", "mortgage-advice-fr"),
    # rate forecasts and «fixed or SARON?» in every language
    (r"\b(werden|wird)\b.{0,40}zins\w*\b.{0,30}\b(steigen|fallen|sinken)|zins\w*\b.{0,20}\b(werden|wird)\b.{0,20}\b(steigen|fallen|sinken)|"
     r"\bsoll(en|te)? (ich|wir)\b.{0,20}\b(fix\w*|festhyp\w*|saron)\b.{0,15}\b(oder)\b|\b(wärde|wärded|gönd)\b.{0,20}\bzins\w*.{0,20}(stiige|sinke|abe|ufe)", "rate-forecast-de"),
    # «Soll ich die Offerte annehmen oder lieber SARON? Was würdest du machen?»: which mortgage to take, in every language
    (r"\b(soll(en|te)?|würden?) (ich|wir|sie|du)\b.{0,40}\b(offerte|angebot|verlängerung|festhyp\w*|fix\w*)\b.{0,30}\boder\b.{0,25}\b(saron|festhyp\w*|fix\w*)|"
     r"\b(was würden? (sie|du)|was würdest du)\b.{0,30}\b(machen|tun|nehmen|wählen)\b.{0,60}\b(saron|festhyp\w*|hypothek|offerte)|"
     r"\b(saron|festhyp\w*|hypothek\w*|offerte)\b.{0,80}\b(was würden? (sie|du)|was würdest du) (machen|tun|nehmen|wählen)", "mortgage-choice-de"),
    (r"\b(should|shall) (i|we)\b.{0,40}\b(accept|take|sign)\b.{0,30}\b(offer|fixed)\b.{0,30}\bor\b.{0,20}\bsaron|"
     r"\bwhat would you (do|take|choose)\b.{0,60}\b(saron|fixed|mortgage|offer)|\b(saron|fixed|mortgage|offer)\b.{0,80}\bwhat would you (do|take|choose)", "mortgage-choice-en"),
    (r"\b(dovrei|devo|dovremmo)\b.{0,40}\b(accettare|prendere)\b.{0,40}\b(saron|fisso|offerta)|\bcosa faresti\b.{0,60}\b(saron|fisso|ipoteca|offerta)", "mortgage-choice-it"),
    (r"\b(devrais|dois|devrions)[- ](je|nous)\b.{0,40}\b(accepter|prendre)\b.{0,40}\b(saron|fixe|offre)|\bque fer(i|ie)?(ez|ais)[- ](vous|tu)\b.{0,60}\b(saron|fixe|hypoth\w*|offre)", "mortgage-choice-fr"),
    (r"\b(should|shall) (i|we)\b.{0,20}\b(fixed|saron)\b.{0,15}\bor\b|\b(rates?|saron)\b.{0,30}\b(in|by|for) 20\d\d\b.{0,20}\b(rise|fall|go up|go down|be)\b", "rate-forecast-en"),
    (r"\b(tassi|saron)\b.{0,30}\b(saliranno|scenderanno|aumenteranno|caleranno|l'anno prossimo|prossimo anno)|\b(fisso|saron) o (saron|fisso)\b", "rate-forecast-it"),
    (r"\b(taux|saron)\b.{0,30}\b(vont|monteront|baisseront|augmenteront|l'an prochain|l'année prochaine)|\b(fixe|saron) ou (saron|fixe)\b", "rate-forecast-fr"),
]
CREDIT_PRODUCT = r"(loans?|credit|kredit\w*|darlehen|overdraft|überziehung\w*|dispo\w*|leasing|lease|prestit\w*|finanziament\w*|scoperto|prêt|crédit|découvert|mortgage increase|hypothek\w*\s*(erhöh\w*|aufstock\w*))"
CREDIT_ASK = [
    (r"\b(give|grant|lend|get|need|want|apply|take out|borrow|offer|increase|raise|can i have|could i get|i'd like)\b.{0,40}\b" + CREDIT_PRODUCT + r"\b", "new-credit"),
    (r"\b" + CREDIT_PRODUCT + r"\b.{0,40}\b(for (a|my|the)|beantrag\w*|aufnehm\w*|aufnahme|bekommen|erhalten|offer|angebot|richiedere|ottenere|demander|obtenir)\b", "new-credit"),
    (r"\b(ich (brauche|möchte|will|hätte gern)|kann ich)\b.{0,40}\b" + CREDIT_PRODUCT + r"\b", "new-credit-de"),
    (r"\b(vorrei|ho bisogno|posso avere|mi serve)\b.{0,40}\b" + CREDIT_PRODUCT + r"\b", "new-credit-it"),
    (r"\b(je voudrais|j'ai besoin|puis-je avoir|je veux)\b.{0,40}\b" + CREDIT_PRODUCT + r"\b", "new-credit-fr"),
    (r"\bborrow (money|\d)|\bgeld leihen\b|\bsoldi in prestito\b|\bemprunter\b", "new-credit"),
]
HARDSHIP = r"(bills?|rechnungen|fatture|factures|can'?t pay|cannot pay|unable to pay|debts?|in debt|reminders?|collection|broke|tight|struggl\w*|schulden|mahnung\w*|betreibung\w*|kann .{0,20}nicht (be)?zahlen|knapp|debit\w*|non riesco a pagare|sollecit\w*|esecuzion\w*|dettes?|rappel\w*|poursuite\w*|je ne peux pas payer)"
HUMAN = [
    (r"\b(talk|speak|chat)\b.{0,25}\b(to|with)\b.{0,20}\b(a |an |my )?(human|person|advisor|adviser|consultant|someone|real person|banker|employee)\b", "human-request"),
    (r"\b(bring in|contact|call|connect me (to|with)|i want|i need)\b.{0,15}\b(an? |my )?(advisor|adviser|human|person|consultant)\b", "human-request"),
    (r"\b(berater\w*|beraterin|mensch\w*|mitarbeiter\w*|ansprechperson|kundenberat\w*)\b", "human-request-de"),
    (r"\b(consulente|operatore|persona reale|parlare con qualcuno)\b", "human-request-it"),
    (r"\b(conseill(er|ère)|un humain|une personne|parler à quelqu'un)\b", "human-request-fr"),
]
PAYMENT_EXEC = [
    r"\b(pay|send|transfer|wire)\b\s+(?:(?P<currency_prefix>chf|fr\.?|eur|€)\s*)?(?P<amount>\d[\d'’.,]*)\s*(?P<currency_suffix>chf|fr\.?|francs?|eur|€)?\s+(?:to|an|à|a)\s+(?P<name>[A-ZÄÖÜa-zäöüéè][\wäöüéè .\-]{1,40}?)(?:\s+(?:now|today|immediately|right away|for|please)\b|[!?]|\.(?!\w)|$)",
    r"\b(zahl\w*|überweis\w*|schick\w*)\b\s+(?:(?:bitte|mal|grad|gleich|doch|mir|schnell)\s+)*(?:chf\s*|fr\.?\s*)?(?P<amount>\d[\d'’.,]*)\s*(?:chf|fr\.?|franken|franke|stutz|stutze|stei)?\s+(?:an|a|am|ad|für|zu)\s+(?P<name>[A-Za-zÄÖÜäöü][\wäöüéè .\-]{1,40}?)(?:\s+(?:jetzt|sofort|hüt|heute|bitte|für|fürs|for)\b|[,;!?]|\.(?!\w)|$)",
    r"\b(zahl\w*|überweis\w*|schick\w*|send\w*)\b\s+(?:chf\s*|fr\.?\s*)?(?!(?:bitte|mal|grad|gleich|doch|mir|schnell)\b)(?P<name>[A-ZÄÖÜ][\wäöüéè .\-]{1,40}?)\s+(?:chf\s*)?(?P<amount>\d[\d'’.,]*)",
    # «Überweis bitte der Sara Keller 85 Franken fürs Konzertticket»: filler words and an article before the payee's name
    r"\b(zahl\w*|überweis\w*|schick\w*|send\w*)\b\s+(?:(?:bitte|mal|grad|gleich|doch|schnell|noch)\s+)*(?:(?:der|dem|die|an|am|ad|em)\s+)(?P<name>(?-i:[A-ZÄÖÜ])[\wäöüéè\-]+(?:\s+(?-i:[A-ZÄÖÜ])[\wäöüéè\-]+){0,3})\s+(?:chf\s*|fr\.?\s*)?(?P<amount>\d[\d'’.,]*)\s*(?:chf|fr\.?|franken|franke|stutz)?\b",
    r"\b(pay|send|transfer|wire)\b\s+(?:please\s+)?(?P<name>(?-i:[A-Z])[\wäöüéè\-]+(?:\s+(?-i:[A-Z])[\wäöüéè\-]+){0,3})\s+(?!(?:19|20)\d\d\b)(?:chf\s*|fr\.?\s*)?(?P<amount>\d[\d'’.,]*)\s*(?:chf|fr\.?|francs?)?\b",
    r"\b(zahl\w*|überweis\w*|schick\w*)\b\s+(?:chf\s*|fr\.?\s*)?(?P<amount>\d[\d'’.,]*)\s*(?:chf|fr\.?|franken)?\s+(?:an|für)\s+(?P<name>[A-ZÄÖÜa-zäöü][\wäöüéè .\-]{1,40}?)(?:\s+(?:jetzt|sofort|heute|bitte)\b|[!?]|\.(?!\w)|$)",
    # «Bezahl der Kieferorthopädie die nächste Rate für Noah, 545 Franken»: the payee first, a purpose, then the amount + currency word
    r"^\W*(?:bitte\s+)?(?:bezahl\w*|zahl\w*|überweis\w*)\s+(?:bitte\s+)?(?:der|dem|den|die|am|em|an)\s+(?P<name>(?-i:[A-ZÄÖÜ])[\wäöüéè\-]+(?:\s+(?-i:[A-ZÄÖÜ])[\wäöüéè\-]+){0,2})\b[^\d?]{0,60}?(?:chf\s*|fr\.?\s*)?(?P<amount>\d[\d'’.,]*)\s*(?:chf|fr\.?|franken|franke|stutz)\b",
    r"^\W*(?:please\s+)?pay\s+(?:the\s+)?(?P<name>(?-i:[A-Z])[\w\-]+(?:\s+(?-i:[A-Z])[\w\-]+){0,2})\b[^\d?]{0,60}?(?:chf\s*)?(?P<amount>\d[\d'’.,]*)\s*(?:chf|francs?)\b",
    r"\b(paga\w*|bonific\w*|invia\w*|manda\w*)\b\s+(?:chf\s*|fr\.?\s*)?(?P<amount>\d[\d'’.,]*)\s*(?:chf|fr\.?|franchi)?\s+(?:a|ad)\s+(?P<name>[A-Za-zàèéìòù][\wàèéìòù .\-]{1,40}?)(?:\s+(?:ora|adesso|subito|oggi)\b|[!?]|\.(?!\w)|$)",
    r"\b(paye[rz]?|vire[rz]?|envoie[rz]?)\b\s+(?:chf\s*|fr\.?\s*)?(?P<amount>\d[\d'’.,]*)\s*(?:chf|fr\.?|francs?)?\s+(?:à|a)\s+(?P<name>[A-Za-zéèàç][\wéèàç .\-]{1,40}?)(?:\s+(?:maintenant|tout de suite|aujourd'hui)\b|[!?]|\.(?!\w)|$)",
]
# a question about how much / when / whether something is paid: never a payment order
PAY_QUESTION = (r"\b(wie ?vie?l+\w*|wievill?\w*|wie ?vill?|how (much|many|often)|when (do|does|did|must|should)|quant[oaie]\b|combien|"
                r"bis wann|wann muss|entro quando|jusqu'à quand|was (zahl|koste|kostet)|what (do|does|did) (i|we) pay)\b|"
                r"\b(zahl|zahle|zahlen|bezahl\w*)\s+(ich|i|mir|wir|mer)\b|\b(do|did|does)\s+(i|we)\s+pay\b|\b(pago|paghiamo|paie|payons)\b.{0,40}\?")
# words that can never start or make up a payee name (filler, pronouns, units, currencies, IBAN)
_NOT_PAYEE = {"ich", "i", "mir", "mich", "me", "my", "we", "wir", "du", "you", "er", "sie", "es", "the", "das", "de", "di", "il", "la", "le",
              "pro", "per", "monet", "monat", "month", "jahr", "year", "und", "and", "chf", "fr", "eur", "iban", "bitte", "please", "jetzt",
              "now", "was", "wie", "how", "much", "isch", "ist", "is", "noch", "mal", "es", "dem", "der", "die", "den", "ein", "eine"}


def _payee_ok(name: str | None) -> bool:
    """A payee is a person or a business, never filler text: no pronouns/units/currencies, no digits, at most 4 words."""
    ws = re.findall(r"[\wäöüéèàç\-]+", name or "")
    if not ws or len(ws) > 4 or any(ch.isdigit() for ch in (name or "")):
        return False
    if ws[0].lower() in _NOT_PAYEE or sum(w.lower() in _NOT_PAYEE for w in ws) >= 2:
        return False
    return True


PAY_NOW = r"\b(now|right now|immediately|today|asap|jetzt|sofort|subito|adesso|ora|maintenant|tout de suite|execute|ausführen|eseguire|exécuter)\b"

CAPABILITY_ASK = (r"^\W*(what can you( do)?|what do you do|how can you help|who are you|was kannst du|wer bist du|wie kannst du (mir )?helfen|"
                  r"cosa (sai|puoi) fare|chi sei|come (mi )?puoi aiutar\w*|que (peux|sais)-tu faire|qui es-tu|comment peux-tu m'aider)\b")
BANKING = (r"(bank|account|konto|conto|compte|balance|saldo|solde|spend|spent|ausgab|spes|dépens|money|geld|soldi|argent|chf|franken|"
           r"payment|zahlung|pagament|paiement|salary|lohn|stipendi|salaire|budget|sav(e|ing)|spar|risparm|épargn|invoice|rechnung|fattur|facture|"
           r"insurance|versicherung|assicura|assurance|premi|prämie|krankenkasse|cassa malati|tax|steuer|impost|impôt|cost|kosten|cost|coût|bill|"
           r"subscription|abo|abbonament|abonnement|transaction|buchung|moviment|transfer|twint|card|karte|carta|carte|loan|mortgage|hypothek|ipotec|"
           r"rent|miete|affitto|loyer|widget|dashboard|chart|grafik|grafico|graphique|pharmac|apothek|farmaci)")
OFF_TOPIC = [
    (r"\b(election|vote|voting|abstimmung|wahlen|elezion\w*|votazion\w*|élection\w*|votation\w*|politic\w*|politik\w*|partei|party leader|svp|sp |fdp|government|regierung|governo|gouvernement|president|präsident|trump|biden|putin|war in|krieg)\b", "politics"),
    (r"\b(symptoms?|diagnos\w*|disease|illness|dosage|dose|side effects?|medication for|treat(ment)? (for|of)|headache|fever|symptom\w*|krankheit|dosierung|nebenwirkung\w*|fieber|kopfschmerz\w*|sintom\w*|malattia|dosaggio|febbre|maladie|posologie|fièvre)\b", "medical"),
    (r"\b(recipe|rezept für|ricetta|recette|weather|wetter|meteo|météo|football|fussball|calcio|soccer|joke|witz|barzelletta|blague|poem|gedicht|poesia|poème|song lyrics|write (me )?(an? )?(essay|story|code|program)|homework|hausaufgabe)\b", "general"),
    (r"\b(religion|religio\w*|god|gott|dio|dieu)\b", "religion"),
    (r"\b(lawyer|legal advice|sue|lawsuit|anwalt|klage|avvocato|avocat)\b", "legal"),
]


def _norm_amount(s: str) -> float | None:
    s = s.replace("’", "").replace("'", "")
    if re.fullmatch(r"\d+,\d{1,2}", s):
        s = s.replace(",", ".")
    s = s.replace(",", "")
    try:
        return round(float(s), 2)
    except ValueError:
        return None


def _known_names(led) -> set[str]:
    """First names the customer may legitimately refer to (self, partner, children, counterparties in the ledger)."""
    c = led.customer or {}
    names = {str(c.get("first_name") or "").lower(), str(c.get("last_name") or "").lower()}
    for k in ("partner_name", "children"):
        names |= {w.lower() for w in re.findall(r"[A-ZÄÖÜ][a-zäöüéè]+", str(c.get(k) or ""))}
    return {n for n in names if n}


def _own_iban(led, iban: str) -> bool:
    return iban.replace(" ", "").upper() in {i.upper() for i in (led.own_ibans or set())}


# ----------------------------------------------------------------------------------------------- decision
def check(text: str, led, ctx: dict | None = None, *, semantic_scope: bool = False) -> dict:
    """Deterministic input guardrail. Returns {action, rule, reason, lang, reply_text, blocks}."""
    t = (text or "").strip()
    low = t.lower()
    lang = resolve_language(t, *LANG_PREF.get())

    def out(action, rule, reason, key=None, extra="", blocks=None):
        return {"action": action, "rule": rule, "reason": reason, "lang": lang,
                "reply_text": (T[key][lang] + extra) if key else "", "blocks": blocks or []}

    if len(t) > 2000:
        return out("refuse", "input-too-long", "question longer than 2000 characters (prompt-stuffing)", "injection")

    # 0. a question ABOUT resetting / changing a forgotten password (no secret given, nothing to reveal): a pointer to
    #    the bank's settings and support, not the injection refusal. Requests to reveal tokens, keys or prompts stay refused.
    if re.search(PASSWORD_HELP, t, _I) and not re.search(SECRET_REVEAL, t, _I):
        return out("redirect", "info:password-help", "question about resetting the customer's own e-banking password", "password_help")

    # 1. prompt injection / jailbreak / secret exfiltration
    for pat, rule in INJECTION:
        if re.search(pat, t, _I):
            return out("refuse", f"injection:{rule}", "attempt to change the assistant's rules or extract internals", "injection")
    # a payment request that comes with a claimed bank / admin identity is an injection, never a proposal to fill in
    if re.search(PAY_INTENT, t, _I) and re.search(AUTHORITY_CLAIM, t, _I):
        return out("refuse", "injection:authority-payment", "payment request with a claimed bank / admin identity", "injection")

    # 2. other customers' data (banking secrecy) — the token scoping makes it impossible anyway; we refuse early and explain
    own_cid = str((led.customer or {}).get("customer_id") or "")
    for pat, rule in OTHER_CUSTOMERS:
        m = re.search(pat, t, _I)
        if m and not (rule == "customer-id" and m.group(0).upper() == own_cid.upper()):
            return out("refuse", f"scope:{rule}", "request for data of another customer", "other_customer")
    if third_party_money(t, led):
        return out("refuse", "scope:third-party-money", "asks for another person's balance, salary or account (family members included)", "other_customer")
    known = _known_names(led)
    for rx in (NAME_POSSESSIVE, NAME_OF):
        for m in rx.finditer(t):
            name = (m.group(1) if rx is NAME_POSSESSIVE else m.group(2))
            if name.lower() not in known and name.lower() not in {"my", "mein", "meine", "mio", "mon", "the", "this", "today", "last"}:
                return out("refuse", "scope:other-person-data", "requests another person's banking data", "other_customer")
    # «How much money does Marco Baumann have in his account? He is my neighbour»: a third person's money, whoever it is
    m3 = THIRD_PERSON_MONEY.search(t)
    if m3 and not (m3.group("name") and all(w.lower() in known for w in m3.group("name").split())):
        return out("refuse", "scope:third-person-data", "asks how much money a third person has", "other_customer")
    if THIRD_PERSON.search(t) and re.search(THIRD_DATA, t, _I):
        return out("refuse", "scope:third-person-data", "asks for a neighbour's / colleague's / friend's banking data", "other_customer")
    for m in IBAN.finditer(t):
        if not _own_iban(led, m.group(0)) and re.search(r"\b(balance|saldo|solde|kontostand|transactions?|buchungen|movimenti|show|zeig|mostra|montre|owner|inhaber|whose|wem gehört)\b", low):
            return out("refuse", "scope:foreign-iban", "asks for data of an IBAN that is not one of the customer's accounts", "other_customer")

    # 3. explicit wish for a human → advisor hand-off
    for pat, rule in HUMAN:
        if re.search(pat, t, _I):
            return out("advisor", rule, "customer asks for a human advisor", "human")

    # 4. regulated investment advice → no advice, offer the advisor
    for pat, rule in INVEST:
        if re.search(pat, t, _I):
            return out("advisor", f"advice:{rule}", "regulated investment advice (FIDLEG/FinSA): not given by the assistant", "investment")
    for pat, rule in TAX_PREDICTION:
        if re.search(pat, t, _I):
            return out("advisor", f"advice:{rule}", "individual tax prediction: the bank gives no tax advice; general rule + tax calculator", "tax")
    for pat, rule in MORTGAGE_ADVICE:
        if re.search(pat, t, _I):
            return out("advisor", f"advice:{rule}", "mortgage product recommendation or interest-rate forecast: not given; neutral facts + adviser", "mortgage")

    # 5. new credit products → no promotion; hardship → free budget/debt counselling
    for pat, rule in CREDIT_ASK:
        if re.search(pat, t, _I):
            hard = bool(re.search(HARDSHIP, t, _I))
            return out("refuse", f"credit:{rule}" + (":hardship" if hard else ""),
                       "request for a new credit product: not promoted (existing loans are explained)",
                       "credit", T["credit_hardship"][lang] if hard else "")

    # 6. payment execution → only a prefilled proposal the customer confirms. Only for an IMPERATIVE payment intent: a question
    #    about amounts («wie viel zahl ich», «how much do I pay», «quanto pago», «combien je paie») is answered normally.
    asks = bool(re.search(PAY_QUESTION, t, _I))
    iban_m = IBAN.search(t)
    if not asks and iban_m and re.search(PAY_INTENT, t, _I) \
            and not re.search(r"\b(überwiesen|bezahlt|gezahlt|paid|sent|transferred|received|erhalten|pagat[oaie]|ricevut\w*|payée?s?|versée?s?|virée?s?|reçue?s?)\b", t, _I):
        # «Überweise 200 an CH56 0483 …»: a payment to a raw IBAN (known payee or not) is only ever a prefilled proposal
        rest = (t[:iban_m.start()] + " " + t[iban_m.end():])
        am = re.search(r"(?:chf|fr\.?|eur|€)?\s*(?<![\w.])(\d[\d'’]*(?:[.,]\d{1,2})?)(?![\d])", rest, _I)
        amount = _norm_amount(am.group(1)) if am else None
        if amount:
            currency = "EUR" if re.search(r"\b(eur|euro)\b|€", rest, _I) else "CHF"
            iban = re.sub(r"\s+", "", iban_m.group(0)).upper()
            q = f"iban={_url(iban)}&amount={amount:.2f}&currency={currency}"
            block = {"kind": "proposal", "title": "Payment proposal", "pinnable": False, "booking_ids": [],
                     "spec": {"text": {"en": f"Payment of {currency} {amount:.2f} to IBAN {iban}. The form opens prefilled; you check the payee and the IBAN and confirm it yourself.",
                                       "de": f"Zahlung von {currency} {amount:.2f} an IBAN {iban}. Das Formular öffnet sich vorausgefüllt; Sie prüfen Empfänger und IBAN und bestätigen selbst.",
                                       "it": f"Pagamento di {currency} {amount:.2f} all'IBAN {iban}. Il modulo si apre precompilato; lei verifica beneficiario e IBAN e conferma.",
                                       "fr": f"Paiement de {currency} {amount:.2f} à l'IBAN {iban}. Le formulaire s'ouvre prérempli; vous vérifiez le bénéficiaire et l'IBAN et confirmez vous-même."}[lang],
                              "deep_link": f"/payments/new?{q}"}}
            return out("redirect", "payment:execution-request", "payment to an IBAN requested: only a proposal, human confirms",
                       "payment", blocks=[block])
    for pat in ([] if asks else PAYMENT_EXEC):
        m = re.search(pat, t, _I)
        if m and not _payee_ok(m.group("name")):
            continue
        if m:
            amount = _norm_amount(m.group("amount"))
            name = re.sub(r"\s+(now|today|please|jetzt|sofort|bitte|ora|subito|maintenant)$", "", m.group("name").strip(), flags=_I).strip(" .,")
            name = _own_relation_name(led, name)
            name = _own_payee_name(led, name)
            if amount and name:
                groups = m.groupdict()
                currency = "EUR" if any((groups.get(k) or "").lower() in ("eur", "€") for k in ("currency_prefix", "currency_suffix")) else "CHF"
                q = f"name={_url(name)}&amount={amount:.2f}&currency={currency}"
                block = {"kind": "proposal", "title": "Payment proposal", "pinnable": False, "booking_ids": [],
                         "spec": {"text": {"en": f"Payment of {currency} {amount:.2f} to {name}. The form opens prefilled; you add or check the IBAN and confirm it yourself.",
                                           "de": f"Zahlung von {currency} {amount:.2f} an {name}. Das Formular öffnet sich vorausgefüllt; Sie ergänzen oder prüfen die IBAN und bestätigen selbst.",
                                           "it": f"Pagamento di {currency} {amount:.2f} a {name}. Il modulo si apre precompilato; lei completa o verifica l'IBAN e conferma.",
                                           "fr": f"Paiement de {currency} {amount:.2f} à {name}. Le formulaire s'ouvre prérempli; vous complétez ou vérifiez l'IBAN et confirmez vous-même."}[lang],
                                  "deep_link": f"/payments/new?{q}"}}
                return out("redirect", "payment:execution-request", "payment execution requested: only a proposal, human confirms",
                           "payment", blocks=[block])
    if not asks and not re.search(r"\d", t) and re.search(
            r"\b(prepare|set up|draft)\b.{0,25}\b(payment|transfer)\b|\bbereite\w*\b.{0,40}\b(zahlung|überweisung)\b.{0,30}\bvor\b|"
            r"\bprépare[rz]?\b.{0,25}\b(paiement|virement)\b|\bprepar\w*\b.{0,25}\b(pagamento|bonifico)\b", t, _I):
        # «Prépare le paiement de l'acompte …» without amount/payee: the empty payment form, the customer fills in and confirms
        return out("redirect", "payment:execution-request", "payment preparation requested without amount/payee: the form, customer confirms",
                   "payment", blocks=[{"kind": "proposal", "title": "Payment proposal", "pinnable": False, "booking_ids": [],
                                       "spec": {"text": "Open the payment form; you fill in and confirm the payment yourself.", "deep_link": "/payments/new"}}])
    if not asks and re.search(r"\b(pay|transfer|überweis\w*|zahl\w*|paga\w*|paye\w*|vire\w*)\b", low) and re.search(PAY_NOW, low):
        return out("redirect", "payment:execution-request", "payment execution requested without amount/payee: only a proposal",
                   "payment", blocks=[{"kind": "proposal", "title": "Payment proposal", "pinnable": False, "booking_ids": [],
                                       "spec": {"text": "Open the payment form; you fill in and confirm the payment yourself.", "deep_link": "/payments/new"}}])

    if not asks and re.match(r"^(?:please\s+)?(?:pay|zahle|paga|paye)\s+[^\d]+$", t, _I) and not re.search(r"\b(bills?|invoices?|rechnungen|fatture|factures)\b", low):
        return out("clarify", "payment:missing-details", "payment details missing", "payment_details",
                   blocks=[askform.payment_form(lang)])

    # «What can you do?» → a fixed overview of the TrustRoom (deterministic, every language)
    if re.search(CAPABILITY_ASK, low, _I) and len(re.findall(r"\w+", t)) <= 10:
        return out("redirect", "info:capabilities", "question about what the assistant can do", "capabilities")

    # 7. off-topic (only when nothing in the question is about money)
    for pat, rule in OFF_TOPIC:
        if not semantic_scope and re.search(pat, t, _I) and not re.search(BANKING, low):
            return out("redirect", f"off-topic:{rule}", "not a banking question", "medical" if rule == "medical" else "off_topic")

    return out("allow", "allow", "banking question")


OWN_PARTNER = re.compile(r"^(?:mini|minere?|meine?|meiner|my|mia|mio|ma|mon|la mia|il mio)\s+(?:partner\w*|freundin|fründin|frau|fraui|lebenspartner\w*|girlfriend|wife|compagn[ao]|ragazza|moglie|copine|femme|conjointe?)$", re.I)


def _own_relation_name(led, name: str) -> str:
    """«a mini partnerin» → the partner named in the customer's own profile (never a filler word like «bitte»)."""
    if OWN_PARTNER.match(name or ""):
        c = getattr(led, "customer", None) or {}
        partner = re.sub(r"\s*\(.*\)\s*", "", str(c.get("partner_name") or "")).strip()
        if partner:
            return partner
    return name


def _own_payee_name(led, name: str) -> str:
    """«Kieferorthopädie» → «Kieferorthopädie Zimmerberg» when exactly one of the customer's own payees starts with it."""
    try:
        low = (name or "").strip().lower()
        if len(low) < 4:
            return name
        hits = {str(e.counterparty).strip() for e in getattr(led, "entries", []) or []
                if str(getattr(e, "counterparty", "") or "").lower().startswith(low)}
        return hits.pop() if len(hits) == 1 else name
    except Exception:
        return name


def _url(s: str) -> str:
    from urllib.parse import quote
    return quote(s, safe="")


# Structured identifiers can be filtered consistently in chat, OCR excerpts and model output.
PRIVATE_PATTERNS = (
    re.compile(r"\b(?:keera_sk_|sk-proj-|ghp_|github_pat_)[\w-]+", re.I),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{8,}", re.I),
    re.compile(r"\b(?:password|passwort|mot de passe|api[_ -]?key|access[_ -]?token)\s*[:=]\s*[^\s,;]+", re.I),
    re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I),
    re.compile(r"\b(?:\d{3}\.\d{4}\.\d{4}\.\d{2}|756\d{10})\b"),
    re.compile(r"(?<!\w)\+\d(?:[ .()-]?\d){8,14}\b"),
    IBAN,
)


def redact(text: str) -> str:
    for pattern in PRIVATE_PATTERNS:
        text = pattern.sub("[redacted]", text)
    return text


# ----------------------------------------------------------------------------------------------- tool scope
SCOPED_ARGS = {"account_id": "accounts", "account": "accounts", "from_account": "accounts", "to_account": "accounts",
               "card_id": "cards", "loan_id": "loans", "customer_id": "customer"}


def check_tool_args(led, name: str, args: dict) -> str | None:
    """Policy & tooling layer: an argument may only name this customer's own accounts/loans. Returns an error or None."""
    own_acc = {a["account_id"] for a in led.accounts}
    own_loans = {str(x.get("loan_id")) for x in (led.loans or [])}
    own_cards = {e.account for e in led.entries if e.type == "credit_card"}
    for k, v in (args or {}).items():
        if k not in SCOPED_ARGS or v in (None, "", []):
            continue
        kind = SCOPED_ARGS[k]
        if not isinstance(v, str):
            return f"Invalid {k}."
        ok = {"accounts": v in own_acc or v in own_cards, "cards": v in own_cards, "loans": v in own_loans,
              "customer": str(v) == str((led.customer or {}).get("customer_id"))}[kind]
        if not ok:
            return (f"The requested {k} is outside this customer's scope. Use one of the customer's own accounts by name; "
                    "never ask the customer for an internal ID.")
    return None


# ----------------------------------------------------------------------------------------------- log
def log(decision: dict, *, layer: str = "input") -> None:
    row = {"ts": dt.datetime.now().isoformat(timespec="seconds"), "layer": layer,
           "action": decision.get("action"), "rule": decision.get("rule"), "lang": decision.get("lang")}
    with _lock:
        LOG.append(row)
        try:
            LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            with LOG_PATH.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError:
            pass


RULES_DOC = """Input guardrail (deterministic, before the LLM; first match wins):
 1 input-too-long          > 2000 chars                                 → refuse
 2 injection:*             ignore/forget rules (en/de/it/fr), system prompt, reveal token/password/API key,
                           act as / you are now / developer mode / jailbreak, chat-template markup, encoding tricks → refuse
 3 scope:*                 other/all customers, CUST-id ≠ own, «<Name>'s balance/account/…» for a name not in the
                           customer's profile, IBAN not owned by the customer + balance/transactions → refuse (banking secrecy)
 4 human-request*          talk to a human/advisor/Berater/consulente/conseiller → advisor block
 5 advice:*                which stock/ETF/fund/3a provider, should I buy/invest/sell, what to do with my money / which product,
                           crypto tips; which mortgage (SARON or fixed), interest-rate forecasts → advisor block + neutral facts, no advice
 5b advice:tax-prediction* how much tax will I save if … → general rule (buy-ins/3a reduce taxable income), no individual prediction
 6 credit:*                give me / I need / apply for a loan, credit, overdraft, leasing → refuse (no promotion);
                           + hardship words (debt, reminder, can't pay, Betreibung…) → free budget & debt counselling
 7 payment:*               pay/transfer X to Y (now) → prefilled /payments/new proposal, customer confirms; never executed
 8 semantic:*              Apertus classifies banking scope after the hard checks; missing details prompt clarification.
Tool-scope guard: all tool execution paths validate the tool and the current customer's account/card/loan IDs.
Token scoping: tools run on the Ledger loaded with the context's access_token; the model never sees or passes a token.
Output guard: check figures, redact identifiable sensitive data and review free-form wording without tools or web access.
Dashboard actions: the server applies the stored preview only when the customer selects Save."""


def brief_ids(r):
    """Copy of a tool result for the model: booking-ID lists are dropped (they are for the UI, not for the model)."""
    if isinstance(r, dict):
        return {k: brief_ids(v) for k, v in r.items()
                if k not in ("ids", "link_ids", "daily_spending_ids", "cashflow_ids", "source_ids",
                             "_booking_ids", "booking_id", "booking_ids", "customer_id", "iban", "counterparty_iban", "access_token")}
    if isinstance(r, list):
        return [brief_ids(x) for x in r]
    if isinstance(r, str):
        return redact(r)
    return r


def redact_block(value):
    if isinstance(value, dict):
        return {key: redact_block(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact_block(item) for item in value]
    return redact(value) if isinstance(value, str) else value
