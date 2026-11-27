"""Build chart data from validated booking results."""

from __future__ import annotations

import re

from trustroom.banking import analytics


CHART_TYPES = {
    "bar_chart": "bar",
    "line_chart": "line",
    "pie_chart": "donut",
    "histogram": "bar",
}

CHART_NAMES = {
    "bar_chart": r"bar charts?|balken-?diagramm\w*|säulen-?diagramm\w*|grafico a barre|diagramme en barres",
    "line_chart": r"line (?:charts?|graphs?)|linien-?diagramm\w*|grafico a linee|graphique en courbes",
    "pie_chart": r"pie charts?|donuts?|doughnuts?|(?:torten|kreis|ring)-?diagramm\w*|grafico a (?:torta|ciambella)|en camembert|diagramme circulaire",
    "histogram": r"histograms?|histogramme?s?|istogramm[ai]",
}

_COUNT_WORDS = {word: count for count, words in enumerate((
    "one ein eins uno una un une", "two zwei due deux", "three drei tre trois", "four vier quattro quatre",
    "five fünf fuenf cinque cinq", "six sechs sei", "seven sieben sette sept", "eight acht otto huit",
    "nine neun nove neuf", "ten zehn dieci dix", "eleven elf undici onze", "twelve zwölf zwoelf dodici douze",
), start=1) for word in words.split()}
_COUNT_PATTERN = r"(?P<count>\d{1,3}|" + "|".join(_COUNT_WORDS) + ")"
TOP_N_RX = re.compile(rf"\btop[ -]+{_COUNT_PATTERN}\b", re.I)
BINS_RX = re.compile(rf"(?<![-\w]){_COUNT_PATTERN}\s+(?:bins?|klassen|intervalli|fasce|classes|tranches)\b", re.I)


def requested_chart(text: str) -> str | None:
    """Recognize a single explicit chart form. The model handles requests naming several forms."""
    matches = [name for name, words in CHART_NAMES.items() if re.search(rf"\b(?:{words})\b", text, re.I)]
    return matches[0] if len(matches) == 1 else None


def requested_count(pattern: re.Pattern[str], text: str) -> int | None:
    if match := pattern.search(text):
        count = match["count"].lower()
        return int(count) if count.isdecimal() else _COUNT_WORDS[count]
    return None


def with_other(groups: list[dict], top_n: int) -> list[dict]:
    """Roll up the omitted groups without changing the total or losing their source links."""
    if len(groups) <= top_n:
        return groups
    ranked = sorted(groups, key=lambda group: -abs(group["total"]))
    rest = ranked[top_n:]
    label = f"Other ({len(rest)} groups)"
    labels = {group["key"] for group in ranked[:top_n]}
    while label in labels:
        label += " (combined)"
    other = {"key": label,
             "total": analytics._chf(sum(analytics._c(group["total"]) for group in rest)),
             "count": sum(group["count"] for group in rest),
             "ids": list(dict.fromkeys(booking_id for group in rest for booking_id in group["ids"]))}
    return [*ranked[:top_n], other]


def amount_histogram(bookings: list[dict], links: dict, bins: int) -> list[dict]:
    """Count individual transactions in equal-width CHF ranges using integer cents."""
    amounts = [abs(analytics._c(float(booking["amount"]))) for booking in bookings]
    if not amounts:
        return []
    low, high = min(amounts), max(amounts)
    span = high - low + 1
    width = (span + bins - 1) // bins
    size = (span + width - 1) // width

    def francs(cents: int) -> str:
        return f"{analytics._chf(cents):,.2f}".replace(",", "'")

    buckets = []
    for i in range(size):
        start = low + width * i
        end = start + width - 1
        label = francs(start) if start == end else f"{francs(start)}–{francs(end)}"
        buckets.append({"label": label, "value": 0, "booking_ids": []})
    for booking, amount in zip(bookings, amounts):
        bucket = buckets[(amount - low) // width]
        bucket["value"] += 1
        bucket["booking_ids"].extend(links.get(booking["booking_id"], []))
    for bucket in buckets:
        bucket["booking_ids"] = list(dict.fromkeys(bucket["booking_ids"]))[:200]
    return buckets
