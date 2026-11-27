"""Per-turn stage timings (ms), collected across modules through a context variable.

`begin()` starts a turn (in /api/chat); `stage(name)` adds the elapsed time of its block to that turn. Stages that run
more than once in a turn (several LLM rounds, the ledger asked twice) accumulate. Outside a turn it does nothing."""

from __future__ import annotations

import time
from contextlib import contextmanager
from contextvars import ContextVar

_turn: ContextVar[dict | None] = ContextVar("trustroom_timings", default=None)


def begin() -> dict:
    t: dict = {}
    _turn.set(t)
    return t


def add(name: str, ms: float) -> None:
    t = _turn.get()
    if t is not None:
        t[name] = round(t.get(name, 0) + ms)


@contextmanager
def stage(name: str):
    start = time.perf_counter()
    try:
        yield
    finally:
        add(name, (time.perf_counter() - start) * 1000)
