"""Periods named in the customer's words are resolved in code, not by the model:
«in October», «im Oktober», «a ottobre», «en octobre», «last month», «letzten Monat», «this year», «2025» …"""

from __future__ import annotations

import datetime as dt
import re

MONTHS = {
    1: "january|januar|jänner|janner|gennaio|janvier", 2: "february|februar|febbraio|février|fevrier|févr", 3: "march|märz|marz|marzo|mars|mrz|merz",
    4: "april|aprile|avril|avr|aprill", 5: "may|mai|maggio", 6: "june|juni|giugno|juin|giu", 7: "july|juli|luglio|juillet|juil|lug",
    8: "august|agosto|août|aout|auguscht|augscht|augschte|ougscht|ougschte|augusto", 9: "september|settembre|septembre|septämber|sept", 10: "october|oktober|ottobre|octobre|okt|ott|oktöber",
    11: "november|novembre|novämber", 12: "december|dezember|dicembre|décembre|decembre|dezämber|dez|dic|déc",
}
LAST_MONTH = r"last month|previous month|letzten monat|vormonat|vergangenen monat|mese scorso|scorso mese|mois dernier|mois passé"
THIS_MONTH = r"this month|diesen monat|in diesem monat|questo mese|ce mois"
THIS_YEAR = r"this year|dieses jahr|in diesem jahr|quest'?anno|cette année|cet année"
LAST_YEAR = r"last year|letztes jahr|vergangenen jahr|anno scorso|l'anno scorso|année dernière|l'an dernier"


def _month_end(y: int, m: int) -> dt.date:
    return (dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1))


# ---------------------------------------------------------------------------------------------- building blocks
_MON_RX = "|".join(f"(?P<m{m}>{n}|{n.split('|')[0][:3]})" for m, n in MONTHS.items())
_MON_ONE = re.compile(rf"\b(?:{_MON_RX})\.?\b", re.I)
_ORD = {1: r"1|first|erste[snm]?|1\.|primo|prima|premier|première|1er|1e|ersch?te[snm]?",
        2: r"2|second|zweite[snm]?|2\.|secondo|seconda|deuxième|2e|zwöite[snm]?|zwoite[snm]?",
        3: r"3|third|dritte[snm]?|3\.|terzo|terza|troisième|3e|dritt[ea]?",
        4: r"4|fourth|vierte[snm]?|4\.|quarto|quarta|quatrième|4e|viert[ea]?"}
QUARTER = re.compile(r"\bq\s?([1-4])\b|\b([1-4])\s?q\b|"
                     r"\b(" + "|".join(f"(?P<o{k}>{v})" for k, v in _ORD.items()) + r")\s*(?:quarter|quartal|trimestre|quartier)\b|"
                     r"\b(?:quarter|quartal|trimestre)\s+([1-4])\b", re.I)
SEASONS = [  # (pattern, first month, length in months); winter starts in December of the year before
    (r"summer|sommer\w*|sumer|(?<!real )estate|estiv\w*|été", 6),
    (r"autumn|fall\b|herbst\w*|herbscht|autunno|automne", 9),
    (r"winter\w*|inverno|hiver|sportferien\w*|sportferie\w*|skiferien\w*|ski holidays?|ski week|ski trip|settimana bianca|vacances de ski|vacances d'hiver", 12),
    (r"spring\b|frühling|frühjahr|früelig|primavera|printemps", 3),
]
_YEAR = r"(?:year|yaer|yeer|yr|jahr|johr|anno|année|an)"
LAST_YEAR_RX = (r"last " + _YEAR + r"|previous " + _YEAR + r"|letzte[sn]? jahr|letscht\w* johr|vergangenen jahr|vorjahr|anno scorso|l'anno scorso|"
                r"anno passato|année dernière|année passée|l'an dernier|l'an passé|a year (ago|before)|year before")
THIS_YEAR_RX = r"so far this year|this year so far|year so far|year to date|\bytd\b|seit jahresbeginn|seit anfang jahr|bisher dieses jahr|" \
               r"da inizio anno|dall'inizio dell'anno|depuis le début de l'année|depuis le debut de l'annee|this " + _YEAR + r"|dieses jahr|in diesem jahr|das jahr|quest'?anno|cette année|cet année|dies johr|das johr"
LAST_N = re.compile(r"(?:last|past|previous|recent|letzte[nm]?|vergangene[nm]?|letschte[nm]?|letschti|letschi|letzschte[nm]?|letschtä|seit|since|depuis|ultim[ie]|scors[ie]|passat[ie]|derni(?:er|ère)s?|"
                    r"passé(?:e)?s)\s+(\d{1,3})\s*(months?|monate?n?|mönet|monet|mesi|mois|weeks?|wochen?|wuche|settimane|semaines|days?|tage?n?|täg|giorni|jours|years?|jahre?n?|anni|ans)\b|"
                    r"\b(\d{1,3})\s*(?:derniers|dernières|letzte[nm]?|ultimi|ultime)\s*(mois|semaines|jours|ans|monate?n?|wochen|tage?n?|mesi|settimane|giorni|anni)\b|"
                    r"\b(?:in den|i de|nei|negli|dans les|over the|in the|during the)\s+(?:letzten|letschte|letschti|ultimi|ultime|derniers|dernières|last|past)?\s*(\d{1,3})\s*"
                    r"(months?|monate?n?|mönet|mesi|mois|weeks?|wochen|settimane|semaines|days|tagen?|giorni|jours)\s*(?:zurück|back)?\b", re.I)
_UNIT = {"m": "month", "w": "week", "d": "day", "y": "year"}


def _unit(word: str) -> str:
    w = word.lower()
    if w.startswith(("mon", "mön", "mes", "moi")):
        return "month"
    if w.startswith(("wee", "woc", "wuc", "set", "sem")):
        return "week"
    if w.startswith(("y", "jah", "ann", "an")):
        return "year"
    return "day"


def _add_months(d: dt.date, n: int) -> dt.date:
    y, m = divmod(d.month - 1 + n, 12)
    y += d.year
    return dt.date(y, m + 1, min(d.day, _month_end(y, m + 1).day))


def _clamp(a: dt.date, b: dt.date, today: dt.date) -> tuple[str, str]:
    if a > today:   # a future period («January 2027»): scheduled payments, not cut at today
        return a.isoformat(), b.isoformat()
    return a.isoformat(), min(b, today).isoformat()


def month_words(f: str, t: str) -> list[str]:
    """«januar 2027», «january 2027», «gennaio 2027», «janvier 2027» … for every month of a period (to match a payment's description)."""
    out, d = [], dt.date.fromisoformat(f).replace(day=1)
    end = dt.date.fromisoformat(t)
    while d <= end and len(out) < 200:
        out += [f"{n} {d.year}" for n in MONTHS[d.month].split("|")] + [f"{d.month:02d}.{d.year}", f"{d.month}/{d.year}"]
        d = _add_months(d, 1)
    return out


def _month_of(tok: re.Match) -> int:
    return next(int(k[1:]) for k, v in tok.groupdict().items() if v and k.startswith("m"))


# one date: «15 Dec 2025», «15. Dezember», «1er mars», «15.4.», «15.04.2026», «2026-04-15», «Dec 15, 2025»
DATE_TOKEN = re.compile(
    r"(?P<iso>(?P<iy>20\d\d)-(?P<im>\d{1,2})-(?P<id>\d{1,2}))|"
    r"(?P<num>\b(?P<nd>\d{1,2})\.(?P<nm>\d{1,2})\.(?:(?P<ny>(?:20)?\d\d)\b)?)|"
    r"(?P<txt>\b(?P<td>\d{1,2})(?:\.|st|nd|rd|th|er|e)?\s*(?:of\s+)?(?P<tm>" + "|".join(f"{n}|{n.split('|')[0][:3]}" for n in MONTHS.values()) + r")(?![a-zäöüéûè])\.?(?:\s+(?P<ty>20\d\d))?)|"
    r"(?P<us>\b(?P<um>" + "|".join(f"{n}|{n.split('|')[0][:3]}" for n in MONTHS.values()) + r")(?![a-zäöüéûè])\.?\s+(?P<ud>\d{1,2})(?:st|nd|rd|th)?,?(?:\s+(?P<uy>20\d\d))?)", re.I)
RANGE_SEP = (r"\s*(?:–|—|-|to|till|until|through|and|bis(?: zum| am| und mit)?|und|al|all'|alla|e|a|à|au|et|jusqu'au|jusqu’au|jusqu'à|jusqu’à)"
             r"(?:\s+(?:the|le|la|il|l'|zum|am|den|dem))?\s*")


def _mon_num(word: str) -> int | None:
    w = word.lower().rstrip(".")
    for m, names in MONTHS.items():
        alts = names.split("|")
        if w in alts or w == alts[0][:3]:
            return m
    return None


def _token_date(t: re.Match) -> tuple[int | None, int, int]:
    if t.group("iso"):
        return int(t.group("iy")), int(t.group("im")), int(t.group("id"))
    if t.group("num"):
        y = t.group("ny")
        return (int(y) + (2000 if len(y) == 2 else 0) if y else None), int(t.group("nm")), int(t.group("nd"))
    if t.group("txt"):
        return (int(t.group("ty")) if t.group("ty") else None), _mon_num(t.group("tm")), int(t.group("td"))
    return (int(t.group("uy")) if t.group("uy") else None), _mon_num(t.group("um")), int(t.group("ud"))


def explicit_range(text: str, today: dt.date) -> tuple[str, str] | None:
    """«between 15 Dec 2025 and 15 Jan 2026», «vom 1.3. bis 15.4.», «dal 1 marzo al 15 aprile», «du 1er mars au 15 avril»."""
    toks = list(DATE_TOKEN.finditer(text))
    for a, b in zip(toks, toks[1:]):
        between = text[a.end():b.start()]
        if not re.fullmatch(RANGE_SEP, between, re.I):
            continue
        (ya, ma, da), (yb, mb, db) = _token_date(a), _token_date(b)
        if not (ma and mb and 1 <= ma <= 12 and 1 <= mb <= 12):
            continue
        if yb is None:
            yb = ya if ya else today.year
            if ya is None and dt.date(yb, mb, min(db, 28)) > today:
                yb -= 1
        if ya is None:
            ya = yb if (ma, da) <= (mb, db) else yb - 1
        try:
            d1, d2 = dt.date(ya, ma, da), dt.date(yb, mb, db)
        except ValueError:
            continue
        if d1 <= d2:
            return _clamp(d1, d2, today)
    return None


def _year_ctx(t: str, today: dt.date) -> int | None:
    y = re.search(r"\b(20[12]\d)\b", t)
    if y:
        return int(y.group(1))
    if re.search(LAST_YEAR_RX, t):
        return today.year - 1
    if re.search(THIS_YEAR_RX, t):
        return today.year
    return None


SINCE_RX = re.compile(r"\b(?:since|seit|seitdem|sit|sitt|sid|dalla|dalle|dal|dall'|da|depuis|dès|à partir de|a partire da|ab|from|starting|starting from)\b((?:\s+[\w'’.]+){0,3}?)\s*(?:\s|d'|d’)(?:le |la |l'|l’|dem |der |den |the |il |lo |les )?"
                      r"(?P<w>" + "|".join([rx for rx, _ in SEASONS] + [n for n in MONTHS.values()]) + r")(?P<hol>ferien|ferie|färie)?(?![a-zäöüéèûç])", re.I)
HOLIDAYS = r"(ferien|ferie|färie|holidays?|vacations?|break|vacanze|vacances)"
SCHOOL_START = re.compile(r"\b(?:since|seit|sit|dall?'?|dalla|depuis)\b.{0,25}\b(schulbeginn|schulanfang|schuelbeginn|school start|start of school|"
                          r"inizio della scuola|inizio scuola|rentrée)", re.I)
SCHOOL_YEAR = re.compile(r"\b(letzte[snm]?|letscht\w*|vergangene[snm]?|vorige[snm]?|last|previous|past|scors[oa]|ultim[oa]|passée?|derni[eè]re?)\s+"
                         r"(?:[\w]+-)?(schuljahr|schueljahr|kita-?jahr|kindergartenjahr|school ?year|academic year|anno scolastico|année scolaire)|"
                         r"\b(schuljahr|kita-?jahr|school ?year|anno scolastico|année scolaire)\s+(passato|scorso|passée|dernière)", re.I)
SAME_PERIOD_LY = re.compile(r"(gleiche[nmrs]?|gliche[nmrs]?|selbe[nmrs]?|same|stess[oa]|même|meme)\s+(periode|period|zeitraum|zitruum|zeit|periodo|période)\b.{0,30}"
                            r"(letzte[sn]? jahr|letscht\w* (jahr|johr)|vorjahr\w*|last year|previous year|a year ago|anno scorso|anno passato|"
                            r"l'an passé|l'an dernier|année passée|année dernière)|"
                            r"(letzte[sn]? jahr|letscht\w* (jahr|johr)|vorjahr\w*|last year|previous year|anno scorso|l'anno scorso|l'an passé|l'an dernier|"
                            r"l'année passée|l'année dernière)\W{0,3}(,|im|in der|in the|nel|dans la|la)?\s*(gleiche[nmrs]?|gliche[nmrs]?|same|stess[oa]|même|meme)\s+"
                            r"(periode|period|zeitraum|zitruum|zeit|periodo|période)", re.I)


def _summer_holidays(y: int) -> tuple[dt.date, dt.date]:
    """Swiss (Zurich) summer school holidays: Saturday of ISO week 28 until the Sunday five weeks later."""
    a = dt.date.fromisocalendar(y, 28, 6)
    return a, a + dt.timedelta(days=36)


def school_year(t: str, today: dt.date) -> tuple[str, str] | None:
    """«letztes Schuljahr / Kita-Jahr», «last school year», «anno scolastico scorso», «l'année scolaire passée»: the last
    complete school year (1 August – 31 July)."""
    if not SCHOOL_YEAR.search(t):
        return None
    y = today.year if today >= dt.date(today.year, 8, 1) else today.year - 1   # the running school year starts on 1.8.y
    return dt.date(y - 1, 8, 1).isoformat(), dt.date(y, 7, 31).isoformat()


def since(t: str, today: dt.date) -> tuple[str, str] | None:
    """«seit Frühling», «since spring», «dalla primavera», «depuis le printemps»: from the first day of the latest such season
    (or month: «seit August», «since March», «dal marzo», «depuis mars», «seit Schulbeginn im August») until today."""
    for m in SINCE_RX.finditer(t):
        w = m.group("w").lower()
        rest = t[m.end():]
        if re.match(r"\s*(?:20\d\d\s*)?" + RANGE_SEP + r"(?:" + "|".join(MONTHS.values()) + r")\b", rest, re.I) and _mon_num(w):
            continue   # «da agosto a ottobre»: a month range, not «since August»
        if m.group("hol") or re.search(r"ferie|färie", w) or re.match(r"\s*" + HOLIDAYS, rest, re.I) or re.search(HOLIDAYS + r"\s*$", (m.group(1) or "") + " ", re.I) \
                or re.search(HOLIDAYS, m.group(1) or "", re.I):
            if re.match(r"(summer|sommer|sumer|estiv|été)", w, re.I):   # «seit den Sommerferien», «since the summer holidays»
                y = today.year if _summer_holidays(today.year)[0] <= today else today.year - 1
                return _summer_holidays(y)[0].isoformat(), today.isoformat()
        first = next((f for rx, f in SEASONS if re.fullmatch(rf"(?:{rx})", w, re.I)), None)
        if first is None:
            first = _mon_num(w)
            if first is None:
                continue
        if re.search(r"\d", m.group(1) or ""):
            continue   # «seit 3 Monaten»: LAST_N
        y = _year_ctx(t[m.end():m.end() + 12], today) or (today.year if dt.date(today.year, first, 1) <= today else today.year - 1)
        if first == 12 and (y == today.year and today.month < 12):
            y -= 1
        return dt.date(y, first, 1).isoformat(), today.isoformat()
    if (sm := SCHOOL_START.search(t)):
        y = today.year if dt.date.fromisocalendar(today.year, 34, 1) <= today else today.year - 1
        return dt.date.fromisocalendar(y, 34, 1).isoformat(), today.isoformat()
    return None


HALF_YEAR = re.compile(
    r"\b(?P<h1>erste[snm]?|ersch?te[snm]?|1\.|first|primo|prima|premier|première|1er)\s*(?:halbjahr\w*|halbjohr\w*|half[- ]?year|half of (?:the |this |last )?(?:year|yr|20\d\d)|semestre|semester|metà dell'anno|moitié de l'année)|"
    r"\b(?P<h2>zweite[snm]?|zwöite[snm]?|2\.|second|secondo|seconda|deuxième|second)\s*(?:halbjahr\w*|halbjohr\w*|half[- ]?year|half of (?:the |this |last )?(?:year|yr|20\d\d)|semestre|semester|metà dell'anno|moitié de l'année)|"
    r"\b(?P<hh1>h1)\b|\b(?P<hh2>h2)\b", re.I)


def half_year(t: str, today: dt.date) -> tuple[str, str] | None:
    """«im ersten Halbjahr», «first half of the year», «primo semestre», «premier semestre», «H2 2025»: January–June or
    July–December (of the named year, else the latest one that has started)."""
    m = HALF_YEAR.search(t)
    if not m:
        return None
    second = bool(m.group("h2") or m.group("hh2"))
    year = _year_ctx(t, today)
    if year is None:
        year = today.year if (not second or today >= dt.date(today.year, 7, 1)) else today.year - 1
    a = dt.date(year, 7 if second else 1, 1)
    return _clamp(a, dt.date(year, 12, 31) if second else dt.date(year, 6, 30), today)


_ALL_MONTH_WORDS = sorted({w for n in MONTHS.values() for w in n.split("|") if len(w) >= 6})
_NOT_MONTH = {"aprire", "aprite", "maggior", "marche", "marcher", "augusta", "jungle", "julien", "junior"}


def _lev1(a: str, b: str) -> bool:
    """True when a and b differ by at most one insertion, deletion or substitution."""
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) <= 1
    if len(a) > len(b):
        a, b = b, a
    i = 0
    while i < len(a) and a[i] == b[i]:
        i += 1
    return a[i:] == b[i + 1:]


def fix_months(t: str) -> str:
    """A month name with one typo («Agust», «Setember», «Oktobr», «Novmber», «decembre»): the month itself, so that the
    period is never dropped. Only words of 6+ letters, one edit away from a month name of 6+ letters."""
    def repl(m):
        w = m.group(0)
        lw = w.lower()
        if lw in _NOT_MONTH or lw in _ALL_MONTH_WORDS:
            return w
        hit = next((mw for mw in _ALL_MONTH_WORDS if _lev1(lw, mw)), None)
        return hit or w
    return re.sub(r"[a-zäöüéèàçû]{5,}", repl, t, flags=re.I)


def _lev(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


_SINCE_WORD = re.compile(r"\b(?:since|seit|sit|sitt|sid|dal|dalla|dall'|depuis|dès|from|ab|a partire da|à partir de)\s+(?:dem |der |den |the |il |le |la |l')?([a-zäöüéèàçû]{4,})", re.I)


def unresolved_period(text: str, today: dt.date) -> str | None:
    """A period the customer named that the code cannot resolve («sit Augstä», «since Setmber»): the word, so the caller asks
    instead of silently answering for all time. None when the period resolves or nothing period-like is named."""
    t = (text or "").lower()
    if resolve(t, today):
        return None
    for m in _SINCE_WORD.finditer(t):
        w = m.group(1)
        if any(_lev(w, mw) <= 2 for mw in {x for n in MONTHS.values() for x in n.split("|") if len(x) >= 5}):
            return w
    return None


def _single(t: str, today: dt.date) -> tuple[str, str] | None:
    t = fix_months(t)
    if r := explicit_range(t, today):
        return r
    if r := school_year(t, today):
        return r
    if SAME_PERIOD_LY.search(t):   # «gleiche Periode letztes Jahr» on its own: this year to date, one year earlier
        try:
            end = today.replace(year=today.year - 1)
        except ValueError:
            end = today.replace(year=today.year - 1, day=28)
        return f"{today.year - 1}-01-01", end.isoformat()
    if r := since(t, today):
        return r
    n = LAST_N.search(t)
    if n:
        num = int(n.group(1) or n.group(3) or n.group(5))
        unit = _unit(n.group(2) or n.group(4) or n.group(6))
        if unit == "month":
            start = _add_months(today, -num) + dt.timedelta(days=1)
        elif unit == "year":
            start = _add_months(today, -12 * num) + dt.timedelta(days=1)
        else:
            start = today - dt.timedelta(days=num * (7 if unit == "week" else 1) - 1)
        return start.isoformat(), today.isoformat()
    if re.search(LAST_MONTH, t):
        first = (today.replace(day=1) - dt.timedelta(days=1)).replace(day=1)
        return first.isoformat(), _month_end(first.year, first.month).isoformat()
    if re.search(THIS_MONTH, t):
        return today.replace(day=1).isoformat(), today.isoformat()
    if r := half_year(t, today):
        return r
    year = _year_ctx(t, today)
    q = QUARTER.search(t)
    if q:
        k = int(q.group(1) or q.group(2) or q.group(len(_ORD) + 4) or next(int(x[1:]) for x, v in q.groupdict().items() if v and x.startswith("o")))
        y = year if year else (today.year if dt.date(today.year, 3 * k - 2, 1) <= today else today.year - 1)
        a = dt.date(y, 3 * k - 2, 1)
        return _clamp(a, _month_end(y, 3 * k), today)
    for rx, first in SEASONS:
        if re.search(rf"\b(?:{rx})", t):
            if year is not None:
                y0 = year
            else:   # the latest complete season
                y0 = today.year
                while _month_end(*((y0 + 1, 2) if first == 12 else (y0, first + 2))) > today:
                    y0 -= 1
            a = dt.date(y0, first, 1)
            b = _month_end(y0 + 1, 2) if first == 12 else _month_end(y0, first + 2)
            return _clamp(a, b, today)
    # month range «from March to May», «von März bis Mai», «da marzo a maggio», «de mars à mai»
    mons = [(m, _month_of(m)) for m in _MON_ONE.finditer(t)
            if not (_month_of(m) == 5 and m.group(0).lower() == "mai" and re.search(r"\b(e-?mail|mail)\b", t) and "may" not in t)]
    if len(mons) >= 2 and re.fullmatch(r"\s*(?:20\d\d\s*)?" + RANGE_SEP, t[mons[0][0].end():mons[1][0].start()], re.I):
        m1, m2 = mons[0][1], mons[1][1]
        y2 = year if year else (today.year if m2 <= today.month else today.year - 1)
        y1 = y2 if m1 <= m2 else y2 - 1
        return _clamp(dt.date(y1, m1, 1), _month_end(y2, m2), today)
    if mons:
        m = mons[0][1]
        y = year if year else (today.year if m <= today.month else today.year - 1)
        return _clamp(dt.date(y, m, 1), _month_end(y, m), today)
    if year is not None:
        if re.search(THIS_YEAR_RX, t) and year == today.year:
            return f"{year}-01-01", today.isoformat()
        return _clamp(dt.date(year, 1, 1), dt.date(year, 12, 31), today)
    return None


COMPARE_SPLIT = re.compile(r"\s(?:vs\.?|versus|against|compared (?:to|with)|in comparison (?:to|with)|im vergleich (?:zu[mr]?|mit)|verglichen mit|gegenüber|"
                           r"rispetto (?:a|al|all'|alla|allo)|in confronto (?:a|al|con)|confrontato con|par rapport (?:à|au|aux)|comparé (?:à|au)|contre)\s", re.I)


def compare(text: str, today: dt.date) -> tuple[tuple[str, str], tuple[str, str]] | None:
    """«Q3 vs Q3 last year», «summer 2026 compared to summer 2025», «October vs September», «Q3 compared to last year»:
    the two periods of a comparison (first = the one asked about, second = the reference)."""
    t = (text or "").lower()
    parts = COMPARE_SPLIT.split(t, maxsplit=1)
    if len(parts) != 2:
        return None
    left, right = parts
    a = _single(left, today)
    if not a:
        return None
    b = _single(right, today)
    shift = re.search(LAST_YEAR_RX + r"|\bthe year before|previous year|same period", right)
    if b and (b[0][:4] != b[1][:4] or b[0][5:] != "01-01" or b[1][5:] != "12-31") and b != a:
        return a, b
    if shift or (b and b[0][5:] == "01-01" and b[1][5:] == "12-31"):   # «… vs last year»: the same period one year earlier
        d1, d2 = dt.date.fromisoformat(a[0]), dt.date.fromisoformat(a[1])
        return a, (_add_months(d1, -12).isoformat(), _add_months(d2, -12).isoformat())
    return None


def season_in(text: str) -> bool:
    t = (text or "").lower()
    return any(re.search(rf"\b(?:{rx})", t) for rx, _ in SEASONS)


def resolve(text: str, today: dt.date) -> tuple[str, str] | None:
    """The one period the question asks about (for a comparison: the first one)."""
    t = (text or "").lower()
    parts = COMPARE_SPLIT.split(t, maxsplit=1)
    return _single(parts[0], today) or (_single(t, today) if len(parts) == 2 else None)


LAST_YEAR = re.compile(r"(compared?|vs\.?|versus|than) (to |with )?(the )?(last|previous) year|year before|a year ago|"
                       r"vorjahr|im vergleich zum letzten jahr|rispetto all'anno scorso|anno precedente|par rapport à l'an(née)? dernier|l'année précédente", re.I)


def fill(tool_params: dict, args: dict, text: str, today: dt.date) -> dict:
    """Overwrite date_from/date_to when the question names a period and the tool takes dates."""
    props = (tool_params or {}).get("properties", {})
    n = re.search(r"(?:next|nächsten|prossimi|prochains)\s+(\d{1,3})\s*(?:days|tage|tagen|giorni|jours)", (text or "").lower())
    if n and "days" in props:
        args = {**args, "days": int(n.group(1))}
    if "months" in props:   # «in 7 months and 27 days», «within 8 months», «in einem Jahr», «entro 6 mesi»: deadline counted in code
        m = re.search(r"(?:in|within|innerhalb von|in|entro|tra|fra|dans|d'ici)\s+(\d{1,3})\s*(?:months?|monate?n?|mesi|mois)"
                      r"(?:\s*(?:and|und|e|et)\s*(\d{1,2})\s*(?:days?|tage?n?|giorni|jours))?", (text or "").lower())
        y = re.search(r"(?:in|within|innerhalb von|entro|tra|fra|dans)\s+(\d{1,2}|one|a|einem|un)\s*(?:years?|jahre?n?|anni|anno|ans?)\b", (text or "").lower())
        if m:
            args = {**args, "months": int(m.group(1)) + (1 if m.group(2) and int(m.group(2)) >= 15 else 0)}
        elif y:
            n = y.group(1)
            args = {**args, "months": 12 * (int(n) if n.isdigit() else 1)}
        elif "amount" in props and "target_chf" not in props:
            args = {k: v for k, v in args.items() if k != "months"}   # no date said: the model must not invent a deadline
    if n and "date_from" in props and "date_to" in props:   # «next 30 days» = today and the following 29 days
        return {**args, "date_from": today.isoformat(), "date_to": (today + dt.timedelta(days=int(n.group(1)) - 1)).isoformat()}
    if "compare_last_year" in props and LAST_YEAR.search(text or ""):
        args = {**args, "compare_last_year": True}
    ln = LAST_N.search((text or "").lower())
    if ln and "months" in props and _unit(ln.group(2) or ln.group(4) or ln.group(6)) in ("month", "year") and "target_chf" not in props and "amount" not in props:
        # «over the last 6 months» on a per-month tool: N full months (the tool's own convention), not a cut at today's day
        num = int(ln.group(1) or ln.group(3) or ln.group(5))
        num *= 12 if _unit(ln.group(2) or ln.group(4) or ln.group(6)) == "year" else 1
        return {k: v for k, v in {**args, "months": num}.items() if k not in ("date_from", "date_to")}
    if "date_from" not in props:
        return args
    p = resolve(text, today)
    if not p:
        return args
    cmp = compare(text, today)
    if cmp and "compare_from" in props:   # «Q3 vs Q3 last year»: both periods from code
        args = {**args, "compare_from": cmp[1][0], "compare_to": cmp[1][1]}
    return {**args, "date_from": p[0], "date_to": p[1]}


_MULT = [(r"k|tsd\.?|tausend|thousand|mila|mille|'000", 1_000), (r"m|mio\.?|mn|million|millions|millionen|milioni|mln", 1_000_000)]


def expand_amounts(text: str) -> str:
    """«10K», «10k CHF», «2.5 Mio», «5 mila», «3 mille», «20 Tausend» → plain numbers, in every language, before routing."""
    def repl(m):
        num = float(m.group(1).replace("'", "").replace("’", "").replace(",", "."))
        unit = m.group(2).lower()
        mult = next(v for rx, v in _MULT if re.fullmatch(rx, unit))
        val = num * mult
        return f"{val:,.0f}".replace(",", "'") if val == int(val) else f"{val:,.2f}".replace(",", "'")
    return re.sub(r"(?<![\w.])(\d+(?:[.,]\d+)?)\s?(k|K|tsd\.?|Tsd\.?|tausend|Tausend|thousand|mila|mille|m|M|mio\.?|Mio\.?|mn|million|millions|Millionen|milioni|mln)(?![\w])",
                  repl, text or "")


_MONTH_YEAR = re.compile(r"\b(" + "|".join(f"{n}|{n.split('|')[0][:3]}" for n in MONTHS.values()) + r")(?![a-zäöüéûè])\.?\s+(20\d\d)\b", re.I)
_DMY = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(20\d\d)\b|\b(20\d\d)-(\d{2})-(\d{2})\b")
_D_MON_Y = re.compile(r"\b(\d{1,2})(?:\.|st|nd|rd|th|er)?\s+(" + "|".join(f"{n}|{n.split('|')[0][:3]}" for n in MONTHS.values()) + r")(?![a-zäöüéûè])\.?\s+(20\d\d)\b", re.I)


def stated_periods(reply: str) -> list[tuple[str, str, str]]:
    """Dates and months written in an answer, as (first day, last day, the text) — for the period post-check."""
    out, taken = [], []
    for m in _D_MON_Y.finditer(reply or ""):
        mon = _mon_num(m.group(2))
        if mon:
            try:
                d = dt.date(int(m.group(3)), mon, int(m.group(1))).isoformat()
            except ValueError:
                continue
            out.append((d, d, m.group(0)))
            taken.append(m.span())
    for m in _DMY.finditer(reply or ""):
        try:
            d = (dt.date(int(m.group(3)), int(m.group(2)), int(m.group(1))) if m.group(1) else
                 dt.date(int(m.group(4)), int(m.group(5)), int(m.group(6)))).isoformat()
        except ValueError:
            continue
        out.append((d, d, m.group(0)))
    for m in _MONTH_YEAR.finditer(reply or ""):
        if any(a <= m.start() < b for a, b in taken):
            continue
        mon = _mon_num(m.group(1))
        if mon:
            y = int(m.group(2))
            out.append((f"{y}-{mon:02d}-01", _month_end(y, mon).isoformat(), m.group(0)))
    return out


def period_mismatch(reply: str, ran: list[tuple[str, str]], sources: str) -> str | None:
    """The first date or month in the answer that lies outside every period the tools ran on and that no tool result
    mentions: the answer speaks about a different period than the one computed."""
    if not ran:
        return None
    src = sources or ""
    for a, b, text in stated_periods(reply):
        if any(not (b < f or a > t) for f, t in ran):
            continue
        d = dt.date.fromisoformat(a)
        forms = {a, b, a[:7], f"{d:%d.%m.%Y}", f"{d.day}.{d.month}.{d.year}"}
        if any(x in src for x in forms):
            continue
        return text
    return None


# «Q4», «4. Quartal» … as one period (used by the mortgage payments per period)
QUARTER_LEGIT = re.compile(r"\bq([1-4])\b|\b([1-4])\.?\s*(?:quartal|quarter|trimestre)|\b(first|second|third|fourth|erste[nms]?|zweite[nms]?|dritte[nms]?|vierte[nms]?|"
                     r"primo|secondo|terzo|quarto|premier|deuxième|troisième|quatrième)\s+(?:quartal|quarter|trimestre)|"
                     r"\b(this|current|dieses|diesem|laufenden|questo|ce)\s+(?:quartal|quarter|trimestre)|\b([1-4])(?:st|nd|rd|th|er|e|ème)\s+(?:quarter|trimestre)", re.I)
_QWORD = {"first": 1, "erste": 1, "primo": 1, "premier": 1, "second": 2, "zweite": 2, "secondo": 2, "deuxième": 2,
          "third": 3, "dritte": 3, "terzo": 3, "troisième": 3, "fourth": 4, "vierte": 4, "quarto": 4, "quatrième": 4}


def quarter(text: str, today: dt.date) -> tuple[str, str] | None:
    """«Q4», «4. Quartal», «fourth quarter», «quarto trimestre», «this quarter» → that quarter of the named (or current) year."""
    m = QUARTER_LEGIT.search(text or "")
    if not m:
        return None
    if m.group(4):
        q = (today.month - 1) // 3 + 1
    else:
        g = m.group(1) or m.group(2) or m.group(5)
        q = int(g) if g else _QWORD.get(re.sub(r"[nms]$", "", m.group(3).lower()) if m.group(3).lower().startswith(("erste", "zweite", "dritte", "vierte")) else m.group(3).lower(), 0)
        if m.group(3) and m.group(3).lower().startswith(("erste", "zweite", "dritte", "vierte")):
            q = _QWORD.get(m.group(3).lower().rstrip("nms") if not m.group(3).lower().endswith("e") else m.group(3).lower(), 0) or q
    if not q:
        return None
    year = re.search(r"\b(20[12]\d)\b", text or "")
    y = int(year.group(1)) if year else today.year
    return f"{y}-{3 * q - 2:02d}-01", _month_end(y, 3 * q).isoformat()
