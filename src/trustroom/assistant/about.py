"""«Who are you?», «tell me your story, Barry»: a short fixed answer in code (no model), in the customer's language.
Barry is the TrustRoom's St. Bernard, named after the real rescue dog of the Great St Bernard Hospice."""
from __future__ import annotations

import re

PHRASES = {
    "en": r"who are you|what are you|tell me (about yourself|your story|the story of you)|your story|who is barry|barry'?s story",
    "de": r"wer bist du|wer sind sie|was bist du|erzähl (mir )?(von dir|deine geschichte)|deine geschichte|wär bisch du|wer isch barry",
    "it": r"chi sei|chi è lei|raccontami (di te|la tua storia)|la tua storia|chi è barry",
    "fr": r"qui es-tu|qui êtes-vous|raconte(-moi|z-moi)? (ton|votre) histoire|ton histoire|votre histoire|qui est barry",
}
ABOUT_Q = {k: re.compile(r"\b(" + v + r")\b", re.I) for k, v in PHRASES.items()}
MONEY = re.compile(r"\b(chf|fr\.|franken|francs?|konto|account|conto|compte|zahl\w*|pay\w*|pag\w*|spen[dt]\w*|ausgegeben|"
                   r"spes\w*|dépens\w*|saldo|balance|budget|rechnung|bill|fattur\w*|factur\w*|how much|wie ?viel|quanto|combien)\b", re.I)

TEXT = {
    "en": ("I'm Barry, the TrustRoom's St. Bernard. My name comes from the real Barry, a rescue dog at the Great St Bernard "
           "Hospice who, around 1800–1814, helped bring more than 40 people to safety in the snow; you can still see him in "
           "the Natural History Museum in Bern. I do the same job for your money, just indoors: I help you find your way "
           "through your own accounts, bills and documents. I only see your own data, every figure I show comes from your "
           "bookings and is one click away, and I never move money: payments are only proposals you confirm yourself. "
           "What would you like to look at?"),
    "de": ("Ich bin Barry, der Bernhardiner des TrustRoom. Mein Name stammt vom echten Barry, einem Rettungshund des Hospizes "
           "auf dem Grossen St. Bernhard, der um 1800–1814 mehr als 40 Menschen aus dem Schnee geholfen hat; man kann ihn "
           "heute noch im Naturhistorischen Museum Bern sehen. Ich mache dasselbe für Ihr Geld, nur im Warmen: Ich helfe "
           "Ihnen, sich in Ihren eigenen Konten, Rechnungen und Dokumenten zurechtzufinden. Ich sehe nur Ihre eigenen Daten, "
           "jede Zahl stammt aus Ihren Buchungen und ist einen Klick entfernt, und ich bewege nie Geld: Zahlungen sind nur "
           "Vorschläge, die Sie selbst bestätigen. Was möchten Sie anschauen?"),
    "it": ("Sono Barry, il San Bernardo della TrustRoom. Il mio nome viene dal vero Barry, un cane da soccorso dell'Ospizio del "
           "Gran San Bernardo che, tra il 1800 e il 1814 circa, aiutò a salvare più di 40 persone dalla neve; lo si può ancora "
           "vedere al Museo di storia naturale di Berna. Io faccio lo stesso lavoro per i suoi soldi, ma al caldo: la aiuto "
           "a orientarsi tra i suoi conti, le sue fatture e i suoi documenti. Vedo solo i suoi dati, ogni cifra viene dai "
           "suoi movimenti ed è a un clic di distanza, e non sposto mai denaro: i pagamenti sono solo proposte che conferma "
           "lei. Che cosa vuole guardare?"),
    "fr": ("Je suis Barry, le saint-bernard de la TrustRoom. Mon nom vient du vrai Barry, un chien de sauvetage de l'Hospice du "
           "Grand-Saint-Bernard qui, vers 1800–1814, a aidé à sauver plus de 40 personnes dans la neige ; on peut encore le "
           "voir au Musée d'histoire naturelle de Berne. Je fais le même travail pour votre argent, mais au chaud : je vous "
           "aide à vous retrouver dans vos comptes, vos factures et vos documents. Je ne vois que vos propres données, chaque "
           "chiffre vient de vos écritures et se trouve à un clic, et je ne déplace jamais d'argent : les paiements ne sont "
           "que des propositions que vous confirmez vous-même. Que souhaitez-vous regarder ?"),
}


def about_reply(question: str, lang: str) -> str | None:
    q = question or ""
    if len(q) > 160 or MONEY.search(q):
        return None
    hit = [k for k, rx in ABOUT_Q.items() if rx.search(q)]
    if not hit:
        return None
    return TEXT[hit[0]]   # the language of the phrase asked (short questions are often mis-detected)
