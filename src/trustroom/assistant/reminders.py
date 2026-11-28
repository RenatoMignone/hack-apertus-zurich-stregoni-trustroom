"""Prioritize verified reminder candidates independently of the chat pipeline."""

from __future__ import annotations

import asyncio
import json
from collections import OrderedDict
from datetime import date

from openai import OpenAIError

from trustroom.banking.reminders import Candidate

from .model import LLM_NAME, llm


SYSTEM = """You prioritize reminder suggestions inside a customer's private e-banking inbox.
Every candidate was verified by banking code. Pick at most three useful suggestions, most useful first.
Give missed salary and regular incoming support priority. A historical external debit is only a possible
upcoming charge. Suppress redundant or low-value suggestions. Keep a clear late-income signal even if it
is the only candidate. Reply with one JSON object, for example {"selected":[2,1]}, or {"selected":[]}.
Use only the candidate numbers provided. Return no explanation and invent no new reminders."""

_cache: OrderedDict[str, tuple[int, ...]] = OrderedDict()
_pending: dict[str, asyncio.Task] = {}


async def _rank(prompt: str, count: int) -> tuple[int, ...]:
    try:
        result = await asyncio.wait_for(llm.chat.completions.create(
            model=LLM_NAME, temperature=0, max_tokens=80,
            messages=[{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
        ), timeout=5)
        selected = json.loads(result.choices[0].message.content or "")["selected"]
        if (not isinstance(selected, list) or len(selected) > 3
                or any(type(i) is not int or not 1 <= i <= count for i in selected)
                or len(selected) != len(set(selected))):
            raise ValueError("Invalid reminder ranking")
        _cache[prompt] = tuple(selected)
        if len(_cache) > 256:
            _cache.popitem(last=False)
        return tuple(selected)
    except (TimeoutError, OpenAIError, ValueError, KeyError, TypeError, IndexError):
        return tuple(range(1, min(3, count) + 1))  # local, evidence-backed fallback; allow later retries
    finally:
        _pending.pop(prompt, None)


async def prioritize(candidates: list[Candidate], today: date) -> list[Candidate]:
    shortlist = candidates[:8]
    if not shortlist:
        return []
    prompt = json.dumps([
        {"candidate": i, "kind": candidate.kind, "days_past_usual": (today - candidate.expected_by).days,
         "cadence_months": candidate.cadence, "historical_matches": len(candidate.booking_ids)}
        for i, candidate in enumerate(shortlist, 1)
    ])
    selected = _cache.get(prompt)
    if selected is None:
        task = _pending.get(prompt)
        if task is None:
            task = _pending[prompt] = asyncio.create_task(_rank(prompt, len(shortlist)))
        selected = await asyncio.shield(task)
    return [shortlist[i - 1] for i in selected]
