"""A figure the customer asserts or questions («I think the first mortgage is 320'000, are you sure?») is a claim to
check against the bank data, never a source. Written in code, after the answer is composed: the reply leads with the
figure from the data and says plainly whether the customer's figure matches; if no figure is found, it says so. The
customer is never asked to confirm a figure, and a wrong customer figure is never repeated as a fact."""

from __future__ import annotations

import json
import math
import re

CHALLENGE = re.compile(r"\b(are you sure|really\?|i think|i believe|isn'?t it|wasn'?t it|shouldn'?t it be|is it not|is that (right|correct)|right\?|correct\?|"
                       r"ich glaube|ich denke|bist du sicher|sind sie sicher|stimmt das|stimmt es|nicht eher|ist es nicht|ist das richtig|richtig\?|oder\?|"
                       r"sei sicur[oa]|è sicur[oa]|sicur[oa]\?|penso che|credo che|non è|è corretto|è giusto|giusto\?|vero\?|"
                       r"tu es sûr|êtes-vous sûr|vous êtes sûr|je pense|je crois|n'est-ce pas|ce n'est pas|c'est (bien )?(ça|exact|correct)|exact\?)", re.I)
_DATE = re.compile(r"\b\d{1,2}\.\d{1,2}\.(\d{2,4})?\b|\b\d{4}-\d{2}-\d{2}\b")
_NUM = re.compile(r"(?<![\w.])\d{1,3}(?:['’ ]\d{3})+(?:[.,]\d{1,2})?(?!\d)|(?<![\w.])\d+(?:[.,]\d{1,2})?(?![\d.])")
_CHF = re.compile(r"CHF\s*(-?\d[\d'’]*(?:\.\d{1,2})?)")
_ASK_CONFIRM = re.compile(r"[^.!?\n]*\b(bitte bestätigen|bestätigen sie|please confirm|can you confirm|could you confirm|confermi|può confermare|"
                          r"veuillez confirmer|pouvez-vous confirmer|confirmez)\b[^.!?\n]*[.!?]?", re.I)

T = {
    "differ": {"de": "Laut Ihren Bankdaten beträgt {label}CHF {x}, nicht CHF {y}.",
               "en": "According to your bank data, {label}is CHF {x}, not CHF {y}.",
               "it": "Secondo i suoi dati bancari, {label}è di CHF {x}, non CHF {y}.",
               "fr": "Selon vos données bancaires, {label}est de CHF {x}, et non de CHF {y}."},
    "match": {"de": "Ja, das stimmt: Laut Ihren Bankdaten beträgt {label}CHF {x}.",
              "en": "Yes, that is correct: according to your bank data, {label}is CHF {x}.",
              "it": "Sì, è corretto: secondo i suoi dati bancari, {label}è di CHF {x}.",
              "fr": "Oui, c'est exact : selon vos données bancaires, {label}est de CHF {x}."},
    "label": {"de": "der Betrag", "en": "the amount", "it": "l'importo", "fr": "le montant"},
    "none": {"de": "Ich finde in Ihren Bankdaten keinen Betrag, mit dem ich CHF {y} prüfen kann, und kann ihn deshalb nicht bestätigen. "
                   "Fragen Sie mich gern direkt nach dem Betrag, z. B. «Wie hoch ist meine Hypothek?».",
             "en": "I cannot find a figure in your bank data to check CHF {y} against, so I cannot confirm it. "
                   "You can ask me for the figure directly, e.g. «What is my mortgage?».",
             "it": "Non trovo nei suoi dati bancari un importo con cui verificare CHF {y}, quindi non posso confermarlo. "
                   "Può chiedermi direttamente l'importo, ad es. «A quanto ammonta la mia ipoteca?».",
             "fr": "Je ne trouve pas dans vos données bancaires de montant permettant de vérifier CHF {y}, je ne peux donc pas le confirmer. "
                   "Vous pouvez me demander directement le montant, p. ex. «Quel est le montant de mon hypothèque ?»."},
}


def chf(x: float) -> str:
    return f"{x:,.2f}".replace(",", "'")


def _val(s: str) -> float | None:
    s = s.replace("'", "").replace("’", "").replace(" ", "")
    if s.count(",") == 1 and "." not in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def claimed_figures(question: str) -> list[float]:
    """The amounts the customer writes (dates, years, ordinals and tiny numbers left out)."""
    q = _DATE.sub(" ", question or "")
    out = []
    for m in _NUM.finditer(q):
        v = _val(m.group(0))
        if v is None or v < 10 or (1990 <= v <= 2100 and float(v).is_integer() and "'" not in m.group(0)):
            continue
        out.append(v)
    return out


def is_claim(question: str) -> bool:
    """«I think it is 320'000, are you sure?» is a claim; «if I earned 4000 a month …» is a hypothetical (labelled assumption)."""
    from trustroom.tools.scenario import is_scenario
    if is_scenario(question):
        return False
    return bool(CHALLENGE.search(question or "")) and bool(claimed_figures(question))


def _result_numbers(results) -> set[float]:
    nums: set[float] = set()

    def walk(o):
        if isinstance(o, bool):
            return
        if isinstance(o, (int, float)):
            nums.add(round(abs(float(o)), 2))
        elif isinstance(o, dict):
            for v in o.values():
                walk(v)
        elif isinstance(o, (list, tuple)):
            for v in o:
                walk(v)
    for _, r in results or []:
        walk(r)
    return nums


def _label(reply: str, start: int) -> str:
    """The words written just before the figure («Festhypothek 8 Jahre 0880-4471.02»), as the figure's name."""
    before = reply[max(0, start - 90):start]
    cut = max(before.rfind(":"), before.rfind(";"), before.rfind("\n"), before.rfind(", "), before.rfind(". "))
    lab = before[cut + 1:].strip(" ,.;:") if cut >= 0 else before.strip(" ,.;:")
    lab = re.sub(r"^(and|und|e|et|with|mit|con|avec)\s+", "", lab, flags=re.I)
    lab = re.sub(r"[*_`]+", "", lab).strip(" ,.;:")
    if re.search(r"\b(show|shows|records|zeigt|zeigen|Daten|data|dati|données|montrent|mostrano)\b", lab, re.I):
        return ""
    return lab if 3 <= len(lab) <= 70 and "CHF" not in lab and not re.search(r"\b(is|ist|è|est|beträgt|are|sind|of|von|di|de)$", lab, re.I) else ""


def check_claim(question: str, reply: str, lang: str, results=None, prev: str = "") -> str | None:
    """The reply with the claim check in front, or None when the question asserts no figure."""
    if not is_claim(question):
        return None
    lang = lang if lang in T["differ"] else "en"
    claims = claimed_figures(question)
    src = reply or ""
    figs = [(_val(m.group(1)), m) for m in _CHF.finditer(src)]
    figs = [(abs(v), m) for v, m in figs if v is not None]
    if not figs and prev:
        # «are you sure it is 320'000?» right after an answer: the figure meant is in the previous answer
        src = prev
        figs = [(abs(v), m) for v, m in ((_val(m.group(1)), m) for m in _CHF.finditer(src)) if v is not None]
    known = {round(v, 2) for v, _ in figs} | _result_numbers(results)
    y = claims[0]
    # the answer had no figure: its text is a non-answer, the check against the previous answer replaces it
    body = "" if (prev and src is prev) else _ASK_CONFIRM.sub("", reply or "").strip()
    if not figs:
        return T["none"][lang].format(y=chf(y))
    # the figure meant: one equal to the claim, else the closest one written in the answer's first sentence with figures
    exact = next(((v, m) for v, m in figs if abs(v - y) < 0.01), None)
    if exact is None and any(abs(k - y) < 0.01 for k in known):
        return T["match"][lang].format(label=T["label"][lang] + " ", x=chf(y)) + ("\n\n" + body if body else "")
    if exact is not None:
        v, m = exact
        lab = _label(src, m.start())
        lead = T["match"][lang].format(label=(f"«{lab}» " if lab else T["label"][lang] + " "), x=chf(v))
        return lead + ("\n\n" + body if body else "")
    first_end = next((i for i in (re.search(r"(?<!\d)\.(\s|$)|\n", src[m.end():]) for _, m in figs[:1]) if i), None)
    limit = figs[0][1].end() + (first_end.start() if first_end else len(src))
    cands = [(v, m) for v, m in figs if m.start() <= limit and v > 0] or [f for f in figs if f[0] > 0] or figs
    v, m = min(cands, key=lambda f: abs(math.log((f[0] or 0.01) / y)))
    lab = _label(src, m.start())
    lead = T["differ"][lang].format(label=(f"«{lab}» " if lab else T["label"][lang] + " "), x=chf(v), y=chf(y))
    # the customer's figure is never written back as a fact: sentences that repeat it are dropped from the rest
    ys = {chf(c) for c in claims} | {f"{c:,.0f}".replace(",", "'") for c in claims}
    sent = re.split(r"(?<=[.!?])\s+(?=[A-ZÄÖÜÀ-Ý«])|\n+", body)
    body = " ".join(s for s in sent if not any(x in s for x in ys)).strip()
    return lead + ("\n\n" + body if body else "")
