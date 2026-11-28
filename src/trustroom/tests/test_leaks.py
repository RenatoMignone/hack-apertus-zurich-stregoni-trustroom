from trustroom.assistant import doc70, leaks
from trustroom.assistant.chat import no_working

M01_T2 = """First, let me compute the annual difference:
- Today's annual interest: CHF 3'325.00
- 5-year fixed rate annual interest: CHF 4'655.00
- Difference per year: 4'655.00 - 3'325.00

<call>
{
  "expression": "4655.00 - 3325.00"
}
</call>

Now let me compute the total over 5 years:

<call>
{
  "expression": "1330.00 * 5"
}
</call>

Now I'll provide the complete answer with the computed figures:

Laut Offerte kostet die 5-jährige Festhypothek CHF 4'655.00 pro Jahr. Heute beträgt der Zins CHF 3'325.00 pro Jahr. Der jährliche Mehrbetrag beträgt CHF 1'330.00."""

N30_T2 = """Now I will sum the results.

Result from Step 1: CHF 43'125.00
Result from Step 2: CHF 12'500.00
Result from Step 3: CHF 5'000.00

Total yearly imputed cost: CHF 43'125.00 + CHF 12'500.00 + CHF 5'000.00 = CHF 60'625.00"""


def test_detects_jury6_leaks():
    assert leaks.has_working(M01_T2)
    assert leaks.has_working(N30_T2)
    for t in ['<|tools_prefix|>[{"calc": {"expression": "1+1"}}]', '[{"name": "calc", "arguments": {"expression": "2*3"}}]',
              "Mit calc(4655 - 3325) ergibt sich CHF 1'330.", "Step 1: 400000 * 1.05 % = 4200\nStep 2: 350000 * 0.95 % = 3325",
              "Ich verwende add_months für das Datum.", "Now I'll provide the answer: CHF 12."]:
        assert leaks.has_working(t), t


def test_clean_answers_are_not_flagged():
    for t in ["Laut Offerte kostet die 5-jährige Festhypothek CHF 4'655.00 pro Jahr, CHF 1'330.00 mehr als heute; über 5 Jahre CHF 6'650.00.",
              "Il calcolo: CHF 43'125 + 12'500 + 5'000 = CHF 60'625 all'anno, il 32.6 % del reddito.",
              "So gehen Sie vor:\n1. Öffnen Sie «Zahlungen».\n2. Wählen Sie den Empfänger.",
              "Let me know if you want the list as a chart.",
              "Le calcul donne CHF 1'200.00 par an."]:
        assert not leaks.has_working(t), t


def test_strip_and_no_working():
    s = leaks.strip_working(M01_T2)
    assert "<call>" not in s and "expression" not in s and "Now I'll" not in s and "let me" not in s.lower()
    assert "CHF 1'330.00" in s
    assert not leaks.has_working(s)
    assert no_working(N30_T2) in ("", leaks.strip_working(N30_T2)) and not leaks.has_working(no_working(N30_T2))
    assert no_working("CHF 12.00 pro Monat.") == "CHF 12.00 pro Monat."


def test_text_calls_are_computed_for_the_8b_notes():
    calls = leaks.text_calls(M01_T2)
    assert [c["args"]["expression"] for c in calls] == ["4655.00 - 3325.00", "1330.00 * 5"]
    out = doc70.run_helper("calc", calls[1]["args"])
    assert "6650.00" in out
    notes = doc70.partial_notes({"results": [f'calc({{"expression": "1330.00 * 5"}}) = {out}'], "drafts": ["Mehrbetrag CHF 1'330.00 pro Jahr."]})
    import re
    assert "6650.00" in notes and not re.search(r"\bcalc\b", notes) and "expression" not in notes


class _Msg:
    def __init__(self, content):
        self.content, self.tool_calls = content, None


class _Resp:
    def __init__(self, content):
        self.choices = [type("C", (), {"message": _Msg(content)})()]


def test_doc70_answer_with_raw_working_fails_to_partial_notes(monkeypatch):
    import asyncio, datetime as dt
    from types import SimpleNamespace

    class _Comp:
        async def create(self, **kw):
            return _Resp(M01_T2)
    fake = SimpleNamespace(chat=SimpleNamespace(completions=_Comp()))
    monkeypatch.setattr(doc70, "llm", SimpleNamespace(with_options=lambda **k: fake, chat=fake.chat))
    led = SimpleNamespace(accounts=[], standing_orders=[], upcoming=[], loans=[], entries=[], today=dt.date(2026, 11, 27))
    state: dict = {}
    docs = [{"filename": "offerte.pdf", "text": "Festhypothek 5 Jahre Zins/Jahr CHF 4'655.00; heute CHF 3'325.00", "doc_type": "offer"}]
    r = asyncio.run(doc70.answer(docs, "und über die ganzen 5 Jahre?", [], led, "de", [], state=state))
    assert r is None and state.get("leaked")
    notes = doc70.partial_notes(state)
    assert "6650.00" in notes and "<call>" not in notes and "expression" not in notes


def test_working_draft_is_not_handed_on():
    draft = ("First, compute the annual difference as given in the document:\n- Zins/Jahr: CHF 4'655.00\n\nDifference per year = 4655 - 3325\n\n"
             "Now compute the total over 5 years:\nexpression: \"4655 - 3325\"\n\nNow executing the calculations:")
    assert leaks.has_working(draft)


def test_draft_arithmetic_is_verified_in_code():
    st = {"drafts": ["Mehrkosten pro Jahr: CHF 1'330.00\n\nGesamtmehrkosten über 5 Jahre: CHF 1'330.00 × 5 = CHF 6'650.00\nFalsch: 2 × 3 = 7"]}
    added = doc70.verify_draft_arithmetic(st)
    assert len(added) == 1 and "6650.00" in added[0]
    assert "6650.00" in doc70.partial_notes(st)
