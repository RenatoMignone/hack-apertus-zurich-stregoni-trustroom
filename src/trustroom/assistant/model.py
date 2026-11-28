"""Apertus configuration and shared model client."""

from __future__ import annotations

import os
import re

from openai import AsyncOpenAI, OpenAIError

from . import guardrails as G
from .timing import stage


# Default = Apertus 8B on the CSCS / Keera gateway (what main and the jury use). The key must come from src/trustroom/.env.
LLM_BASE_URL = os.getenv("LLM_BASE_URL") or "https://gateway.keera.ch/api/v1"
LLM_API_KEY = os.getenv("LLM_API_KEY") or "none"
LLM_NAME = os.getenv("LLM_NAME") or "apertus-v1-5-8b"
if LLM_API_KEY == "none" and "keera" in LLM_BASE_URL:
    print("!! LLM_API_KEY is missing: copy src/trustroom/.env.example to src/trustroom/.env and paste the team's Keera key. "
          "Without it every answer fails.", flush=True)
llm = AsyncOpenAI(base_url=LLM_BASE_URL, api_key=LLM_API_KEY, timeout=90)

# A second planning attempt when the 8B asks the customer for data the system has, or plans no tool for a banking question
PLANNER_FALLBACK_MODEL = os.getenv("PLANNER_FALLBACK_MODEL") or os.getenv("CATEGORY_LLM_NAME") or "apertus-v1-5-70b"
ASKS_FOR_DATA = re.compile(
    r"(account (name|number|id)s?|which account|names? of (your|the) accounts?|provide (me )?(with )?(the |your )?(bookings|transactions|statements?|figures|rates?|data|amounts?|details)|"
    r"(send|share|give|tell) me (the |your )?(bookings|transactions|statements?|rates?|amounts?|figures|account)|"
    r"konto(namen|bezeichnung|nummer)|welche[sn]? konto|welche konten|(nennen|geben|teilen|schicken|senden) sie mir|"
    r"bitte (geben|nennen|teilen|schicken|senden)|stellen sie mir .{0,30}(buchungen|zinss|daten|zahlen)|(ihre|die) buchungen (zur verfügung|an)|"
    r"nome del conto|quale conto|fornir(mi|e) (i|le|gli) (movimenti|dati|tassi|importi)|indicami|mi indichi|"
    r"nom du compte|quel compte|fournir (les|vos) (transactions|données|taux|montants)|indiquez-moi|pourriez-vous me (donner|fournir))", re.I)
LANG_NAME = {"de": "German", "en": "English", "it": "Italian", "fr": "French"}


async def enforce_language(reply: str, lang: str) -> str:
    """Cheap check: if the answer is in another language than the question, ask the 8B once (no tools) to translate.
    The output guard runs afterwards, so a translation that changes a number is still caught."""
    if len(re.findall(r"\w+", reply)) < 6 or G.detect_language(reply, lang) == lang:
        return reply
    try:
        with stage("language"):
            resp = await llm.chat.completions.create(model=LLM_NAME, temperature=0, max_tokens=700, messages=[
                {"role": "system", "content": f"You translate. Output only the translation in {LANG_NAME[lang]}."},
                {"role": "user", "content": f"Translate your answer to {LANG_NAME[lang]}, keep every number exactly (same digits, same separators):\n\n{reply}"}])
        out = (resp.choices[0].message.content or "").strip()
        return out if out and G.detect_language(out, lang) == lang else reply
    except OpenAIError:
        return reply
