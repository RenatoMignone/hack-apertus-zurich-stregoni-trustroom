"""Raw model working never reaches the customer.

Apertus sometimes writes its tool calls and reasoning as plain text instead of real tool calls: «<call>{"expression":
"1330.00 * 5"}</call>», «<|tools_prefix|>…», «Now I'll provide the complete answer…», «Result from Step 1: …»,
«calc(…)». `strip_working` removes those pieces; `has_working` says whether anything of the kind is still there
(the caller then treats the answer as failed and answers another way). `text_calls` reads the calculator expressions
the model wrote as text, so their results can still be computed in code."""

from __future__ import annotations

import json
import re

TOOL_NAMES = r"(?:calc|add_months|end_of_month|date_diff_days|tool_call|function_call)"

# a block the model wrote instead of a real tool call
_BLOCKS = [
    re.compile(r"<call>.*?</call>", re.S | re.I),
    re.compile(r"<tool_call>.*?</tool_call>", re.S | re.I),
    re.compile(r"<invoke\b.*?</invoke>", re.S | re.I),
    re.compile(r"<function[=\s].*?</function>", re.S | re.I),
    re.compile(r"<\|[a-z_]+\|>\s*(?:\[[^\]]*\]|\{[^{}]*\})?", re.I),   # <|tools_prefix|>[{…}] / <|tools_suffix|>
    re.compile(r"```(?:json)?\s*\{[^`]*?\"(?:expression|name|arguments|date_from|date)\"[^`]*?\}\s*```", re.S | re.I),
    re.compile(r"\[?\{\s*\"(?:expression|name|arguments)\"\s*:[^{}]*\}\]?", re.S),   # bare JSON tool call
]
_TAGS = re.compile(r"</?(?:call|tool_call|invoke|function|parameter)\b[^>]*>|<\|[a-z_]+\|>", re.I)

# a line that is the model talking about its own working («Now I'll provide…», «Result from Step 2: …»)
_WORK_LINE = re.compile(
    r"^\s*(?:[-*]\s*)?(?:"
    r"(?:first|next|then|now|finally)?,?\s*(?:let me|let's|i(?:'ll| will| need to| am going to)|we(?:'ll| will| need to))\s+"
    r"(?:now\s+)?(?:compute|calculate|sum|add|multiply|subtract|provide|give|check|use|call|write|determine|find|look)\b"
    r"|now i(?:'ll| will)\b|now,? (?:the|with the) (?:complete|final) answer"
    r"|result (?:from|of) step\s*\d+|step\s*\d+\s*[:.)-]|schritt\s*\d+\s*[:.)-]|passo\s*\d+\s*[:.)-]|[ée]tape\s*\d+\s*[:.)-]"
    r"|(?:jetzt|nun|zuerst) (?:berechne|rechne|summiere|gebe|liefere) ich\b|ora (?:calcolo|sommo|fornisco)\b|maintenant je (?:calcule|fournis|additionne)\b"
    r"|(?:tool|function) (?:call|result)s?\b|using the (?:calc|calculator|tool)"
    r"|expression\s*:|(?:now|first|next|then),?\s+(?:executing|computing|calculating|compute|calculate|sum|add)\b"
    r")", re.I)
_TOOL_WORD = re.compile(r"\b" + TOOL_NAMES + r"\b\s*(?:\(|:|tool|function)?", re.I)
_TOOL_CALL_SYNTAX = re.compile(r"\b" + TOOL_NAMES + r"\s*\(", re.I)
_EXPR_KEY = re.compile(r"\"(?:expression|arguments)\"\s*:", re.I)
_STEP_LINE = re.compile(r"^\s*(?:[-*]\s*)?(?:step|schritt|passo|[ée]tape)\s*\d+\s*[:.)-]", re.I | re.M)


def has_working(text: str) -> bool:
    """True when the text still carries raw working: tool-call markup, JSON tool calls, tool names, self-talk lines
    («Now I'll provide…», «Result from Step 1»), or a chain of «Step N:» lines."""
    t = text or ""
    if not t.strip():
        return False
    if _TAGS.search(t) or _EXPR_KEY.search(t) or _TOOL_CALL_SYNTAX.search(t):
        return True
    if re.search(r"\b(?:add_months|end_of_month|date_diff_days)\b|\bcalc\b(?!\w)", t, re.I):
        return True
    if re.search(r"result (?:from|of) step\s*\d+|now i(?:'ll| will) (?:provide|sum|give|compute|calculate|write)|"
                 r"let me (?:now )?(?:compute|calculate|sum)|i will now (?:compute|calculate|sum|provide)|"
                 r"^\s*expression\s*:|\b(?:now|first|next|then),?\s+(?:executing|computing|calculating|compute|calculate)\b", t, re.I | re.M):
        return True
    if len(_STEP_LINE.findall(t)) >= 2 and re.search(r"=|result|ergebnis|risultato|résultat", t, re.I):
        return True
    return False


def strip_working(text: str) -> str:
    """Removes tool-call blocks, special tokens and self-talk lines; keeps the customer-facing sentences."""
    t = text or ""
    for rx in _BLOCKS:
        t = rx.sub("", t)
    t = _TAGS.sub("", t)
    lines = []
    for line in t.splitlines():
        if _WORK_LINE.search(line) or _EXPR_KEY.search(line) or _TOOL_CALL_SYNTAX.search(line):
            continue
        if re.fullmatch(r"\s*[{}\[\]]+\s*,?\s*", line):
            continue
        line = re.sub(r"\s*\((?:[^()]*\b" + TOOL_NAMES + r"\b[^()]*)\)", "", line)
        if re.search(r"\b" + TOOL_NAMES + r"\b", line, re.I):
            continue
        lines.append(line)
    out = "\n".join(lines)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out


def text_calls(text: str) -> list[dict]:
    """The calculator / date-helper calls the model wrote as text («<call>{"expression": "1330 * 5"}</call>»)."""
    out = []
    for m in re.finditer(r"\{[^{}]*\}", text or ""):
        try:
            d = json.loads(m.group(0))
        except ValueError:
            continue
        if isinstance(d, dict):
            args = d.get("arguments") if isinstance(d.get("arguments"), dict) else d
            if isinstance(args, dict) and any(k in args for k in ("expression", "date", "date_from")):
                name = d.get("name") if isinstance(d.get("name"), str) else (
                    "calc" if "expression" in args else "date_diff_days" if "date_from" in args else
                    "add_months" if "n" in args else "end_of_month")
                out.append({"name": name, "args": {k: v for k, v in args.items() if k != "name"}})
    return out[:8]


_ACC_LIST = re.compile(r"\s*\((?:z\.\s?B\.|e\.g\.|ad es\.|p\.\s?ex\.|zum Beispiel|for example|par exemple|per esempio)?\s*ACC-[A-Z0-9_-]+(?:\s*(?:,|und|and|e|et|oder|or|o|ou)\s*ACC-[A-Z0-9_-]+)*\s*\)")
_ACC_ID = re.compile(r"\bACC-[A-Z0-9_-]+\b")


def strip_account_ids(text: str) -> str:
    """Internal account IDs (ACC-PRIV, ACC-SAV, ACC-KID) are bank-internal keys, never customer wording."""
    if not text or "ACC-" not in text:
        return text
    t = _ACC_LIST.sub("", text)
    t = _ACC_ID.sub("", t)
    t = re.sub(r"\(\s*[,;]?\s*\)", "", t)
    t = re.sub(r"\s+([,.;:!?])", r"\1", t)
    t = re.sub(r"([,;])\s*(?:[,;]\s*)+", r"\1 ", t)
    return re.sub(r"[ \t]{2,}", " ", t).strip()
