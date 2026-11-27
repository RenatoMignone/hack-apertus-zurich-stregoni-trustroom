"""Figure links: a figure in the answer links to the evidence with the same value, never to anything else."""

from types import SimpleNamespace

from trustroom.assistant import trace


def _blocks():
    return [{"kind": "table", "title": "Online shops", "booking_ids": ["BK-1", "BK-2", "BK-3"],
             "spec": {"rows": [{"shop": "IKEA", "amount": 328.31, "_booking_ids": ["BK-1"]},
                               {"shop": "Zalando", "amount": 305.97, "_booking_ids": ["BK-2"]}],
                      "footer": {"shop": "Total", "amount": 634.28}}}]


def test_row_total_and_unknown_figure():
    reply = "You spent CHF 634.28 (IKEA CHF 328.31, Zalando 305.97 CHF). Refunds: CHF 59.00 on 01.10.2026."
    links = trace.figure_links(reply, _blocks(), [])
    by = {l["text"]: l for l in links}
    assert by["CHF 328.31"]["ids"] == ["BK-1"]
    assert by["305.97"]["ids"] == ["BK-2"]
    assert by["CHF 634.28"]["ids"] == ["BK-1", "BK-2", "BK-3"]
    assert "CHF 59.00" not in by                       # no evidence: stays plain
    assert all(reply[l["start"]:l["end"]] == l["text"] for l in links)


def test_dates_and_plain_counts_are_not_figures():
    assert trace.figures("On 01.10.2026 you made 10 purchases.") == []
    assert [f["value"] for f in trace.figures("CHF 1'269.60 and 73.4 CHF")] == [1269.6, 73.4]


def test_tool_result_entry_ids_and_document():
    trace.start_turn()
    led = SimpleNamespace(entries=[SimpleNamespace(id="TX-9", link_ids=["BK-9"])])
    res = {"bookings": [{"id": "TX-9", "amount": -42.5, "text": "Coop"}]}
    trace.record("search_bookings", res, led)
    doc = {"doc_id": "doc-1", "document": "lease.pdf", "excerpt": "[section «Rent»] Monthly rent CHF 1'850.00 net"}
    links = trace.figure_links("Coop CHF 42.50; your rent is CHF 1'850.00.", [],
                               [("search_bookings", res), ("read_document", doc)])
    assert links[0]["ids"] == ["BK-9"]
    assert links[1]["source"] == "document" and links[1]["section"] == "Rent" and "1'850.00" in links[1]["passage"]
