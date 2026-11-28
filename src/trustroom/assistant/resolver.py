"""Payee resolver: the customer's own words («Hort und Mittagstisch für Lina», «Steuern», «die Garage») → the exact
counterparty names / category names of THIS customer's ledger.

Used by query.py only when the code-side extraction found no payee for a question that clearly names a specific thing.
One Apertus 70B call (temperature 0, strict JSON); every name it returns is validated against the candidate list built
from the customer's own bookings, so an invented or foreign name can never become a filter."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import unicodedata
from collections import defaultdict

RESOLVER_MODEL = os.getenv("RESOLVER_MODEL") or "apertus-v1-5-70b"
RESOLVER_TIMEOUT = float(os.getenv("RESOLVER_TIMEOUT") or 8)
MAX_CANDIDATES = 250
_CACHE: dict[tuple[str, str], dict] = {}
EMPTY = {"payees": [], "categories": [], "confidence": 0.0}


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", (s or "").lower())
    return " ".join(re.findall(r"[a-z0-9]+", "".join(c for c in s if not unicodedata.combining(c))))


def candidates(led) -> tuple[list[dict], list[str]]:
    """Distinct counterparties of the customer (most frequent, then most recent first; own transfers excluded) with a
    short sample booking text, the category and the number of bookings; and the category names that exist."""
    by: dict[str, dict] = {}
    cats: set[str] = set()
    for e in led.entries:
        if e.category:
            cats.add(e.category)
        cp = (e.counterparty or "").strip()
        if not cp or e.own_transfer:
            continue
        d = by.setdefault(cp, {"name": cp, "n": 0, "last": "", "sample": "", "category": e.category, "dir": set()})
        d["n"] += 1
        d["dir"].add("out" if e.amount < 0 else "in")
        if e.date >= d["last"]:
            d["last"], d["sample"], d["category"] = e.date, (e.text or "")[:70], e.category
    rows = sorted(by.values(), key=lambda d: (d["n"], d["last"]), reverse=True)[:MAX_CANDIDATES]
    return rows, sorted(cats)


def _cache_key(led, question: str) -> tuple[str, str]:
    cust = str((getattr(led, "customer", None) or {}).get("customer_id") or (getattr(led, "customer", None) or {}).get("id")
               or id(led))
    return cust, _norm(question)


PROMPT = ("You map a bank customer's own words to entries of THEIR booking list. Below are the customer's payees (name | "
          "category | number of bookings | sample booking text) and the category names. Return the payees and/or categories "
          "the question refers to: a payee only when the question clearly means that specific payee (its name, what it is, "
          "or the sample text says so, e.g. «Steuern» → a tax office, «Hort» → a school childcare payee, «Garage» → a car "
          "garage). For each payee give as evidence the word of ITS name or sample text that matches what the customer said. "
          "Return the smallest set: do not add related but different payees (a Kita is not a Hort, a doctor is not a "
          "physiotherapist). Copy names EXACTLY as listed. Never invent a name. If the question is general (all spending, a "
          "whole month, a balance) or no payee clearly matches, return empty lists. Answer ONLY with JSON: "
          '{"payees": [{"name": "..", "evidence": ".."}], "categories": [..], "confidence": 0.0-1.0}')


async def _call(question: str, rows: list[dict], cats: list[str]) -> str:
    from .model import llm
    listing = "\n".join(f"- {r['name']} | {r['category']} | {r['n']} | {r['sample']}" for r in rows)
    resp = await llm.chat.completions.create(
        model=RESOLVER_MODEL, temperature=0, max_tokens=200, timeout=RESOLVER_TIMEOUT,
        messages=[{"role": "system", "content": PROMPT},
                  {"role": "user", "content": f"PAYEES:\n{listing}\n\nCATEGORIES: {', '.join(cats)}\n\nQUESTION: {question[:400]}"}])
    return resp.choices[0].message.content or ""


def validate(raw: str, rows: list[dict], cats: list[str]) -> dict:
    """Keep only names that are in the customer's own list (exact, or the same name up to case/accents/punctuation)."""
    m = re.search(r"\{.*\}", raw or "", re.S)
    if not m:
        return dict(EMPTY)
    try:
        d = json.loads(m.group(0))
    except ValueError:
        return dict(EMPTY)
    if not isinstance(d, dict):
        return dict(EMPTY)
    by_norm = {_norm(r["name"]): r for r in rows}
    cat_norm = {_norm(c): c for c in cats}
    pay = []
    for p in d.get("payees") or []:
        name, ev = (p, None) if isinstance(p, str) else (p.get("name"), p.get("evidence")) if isinstance(p, dict) else (None, None)
        row = by_norm.get(_norm(name)) if isinstance(name, str) else None
        if not row:
            continue   # not one of this customer's payees: dropped
        if ev is not None and not (isinstance(ev, str) and len(_norm(ev)) >= 3
                                   and _norm(ev)[:5] in _norm(row["name"] + " " + row["sample"])):
            continue   # the evidence is not in the payee's own name / booking text: dropped
        if row["name"] not in pay:
            pay.append(row["name"])
    cat = []
    for c in d.get("categories") or []:
        hit = cat_norm.get(_norm(c)) if isinstance(c, str) else None
        if hit and hit not in cat:
            cat.append(hit)
    try:
        conf = max(0.0, min(1.0, float(d.get("confidence") or 0)))
    except (TypeError, ValueError):
        conf = 0.0
    return {"payees": pay[:6], "categories": cat[:3], "confidence": conf}


def narrow(question: str, out: dict, rows: list[dict]) -> dict:
    """When some returned payees carry a specific word of the question in their own name / booking text («Hort»), keep
    only those: a related payee chosen through a word shared by many payees (a child's name) is dropped."""
    if len(out["payees"]) < 2:
        return out
    hay = {r["name"]: _norm(r["name"] + " " + r["sample"]) for r in rows}
    qw = [w for w in _norm(question).split() if len(w) >= 4]
    specific = [w for w in qw if 1 <= sum(1 for h in hay.values() if w[:5] in h) <= 2]
    strong = [p for p in out["payees"] if any(w[:5] in hay.get(p, "") for w in specific)]
    return {**out, "payees": strong} if strong else out


async def resolve(question: str, led, call=None) -> dict:
    """{payees: [exact counterparty names], categories: [ledger category names], confidence}. Never raises: on a
    timeout / error / unparsable answer it returns nothing found (the caller keeps today's behaviour)."""
    key = _cache_key(led, question)
    if key in _CACHE:
        return _CACHE[key]
    rows, cats = candidates(led)
    if not rows:
        return dict(EMPTY)
    try:
        raw = await (call or _call)(question, rows, cats)
    except Exception as exc:
        print(f"resolver error: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
        return dict(EMPTY)
    out = narrow(question, validate(raw, rows, cats), rows)
    print("resolver " + json.dumps({"q": question[:80], **out}, ensure_ascii=False), flush=True)
    if len(_CACHE) > 2000:
        _CACHE.clear()
    _CACHE[key] = out
    return out


# ------------------------------------------------------------------------------------------------ rent
RENT_TEXT = re.compile(r"\bmiete\b|mietzins|\bwohnung\b|\brent\b|\bloyer\b|\baffitto\b|\bpigione\b", re.I)


def rent_bookings(led) -> list:
    """The rent: the recurring monthly payment to the landlord (the standing order flagged as rent, or bookings whose
    text says Miete / Mietzins / Wohnung) — never a one-off invoice of a similar size in the same category."""
    rent_payees = {_norm(s.get("payee_name")) for s in (led.standing_orders or [])
                   if re.search(r"rent|miete", f"{s.get('standing_order_id')} {s.get('payee_id')} {s.get('purpose') or ''}", re.I)
                   and s.get("payee_name")}
    out = [e for e in led.entries if e.amount < 0 and not e.own_transfer
           and (_norm(e.counterparty) in rent_payees or RENT_TEXT.search(f"{e.text} {e.counterparty}"))
           and not re.search(r"nebenkosten.?abrechnung|kaution|depot", e.text or "", re.I)]
    n = defaultdict(int)
    for e in out:
        n[_norm(e.counterparty)] += 1
    rec = [e for e in out if n[_norm(e.counterparty)] >= 2 or _norm(e.counterparty) in rent_payees]   # recurring only
    return sorted(rec, key=lambda e: e.date)
