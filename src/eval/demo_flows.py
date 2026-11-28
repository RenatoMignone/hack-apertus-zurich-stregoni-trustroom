"""Regression check of every prompt in README.md and docs/DEMO_SCRIPT.md, run as real conversations.

Each flow is a list of turns; after every turn the answer must not be a fallback («could not answer», «rephrase»,
a question back, a tool name) and must carry a block of the expected kind (chart type / table / kpi / any).

    python3 -u src/eval/demo_flows.py --tr http://localhost:3985
"""

from __future__ import annotations

import argparse
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
TODAY = "2026-11-27"
JAPAN = "starter/resources/Demodaten/Dokumente/P1_Lukas_Meier/Reiseofferte_Japan_2027_Fernweh_Atelier.pdf"
DENTIST = "starter/resources/Demodaten/Dokumente/P3_Daniela_Ruegg/Mahnung_Zahnarzt_Lina_Daniela_Rueegg.pdf"
QR = "src/eval/fixtures/qrbills/"
BAD = re.compile(r"could not answer|rephrase|needs a few more parameters|\btool\b|\bwhich account\b|welches konto|quale conto|quel compte", re.I)

# (name, persona, upload, [(question, expected[, checks])]) — expected: "pie"/"bar"/"line"/"table"/"kpi"/"block"/"text";
# upload "library:<path>" = uploaded to the customer's documents but not attached to the question; checks: {"must": regex
# the reply must match, "linked": every CHF figure of the reply is a figure link}
FLOWS = [
    ("readme_groceries", "lukas", None, [("How much did I spend on groceries in October?", "text")]),
    ("readme_pie_top5", "lukas", None, [("Make a pie chart of last month’s spending by category", "pie"),
                                         ("Show the top five and group the rest as Other.", "pie")]),
    ("readme_histogram", "lukas", None, [("Show a histogram of last month’s spending amounts.", "histogram")]),
    ("jury_pie_top5_bar", "lukas", None, [("Make a pie chart of last month's spending", "pie"),
                                           ("Show the top five and group the rest as Other.", "pie"),
                                           ("as a bar chart", "bar"),
                                           ("as a table", "table")]),
    ("refine_restaurants_compare", "lukas", None, [("Make a bar chart of last month's spending by category", "bar"),
                                                   ("only restaurants", "block"),
                                                   ("compare with last year", "block")]),
    ("refine_languages", "lukas", None, [("Make a pie chart of last month's spending", "pie"),
                                          ("als Balkendiagramm", "bar"),
                                          ("come grafico a torta", "pie"),
                                          ("en camembert", "pie")]),
    ("demo_liquidity", "daniela", None, [("How much money do I have left until my next salary, after all fixed costs?", "block")]),
    ("demo_child_support", "daniela", None, [("Ist der Unterhalt für Lina diesen Monat angekommen?", "block")]),
    ("demo_dentist", "daniela", DENTIST, [("Can I pay the dentist and the rent without touching Lina's account?", "text")]),
    ("demo_daily_groceries_pin", "daniela", None, [("Show me my account day by day", "block"),
                                                    ("Only groceries, as a bar chart", "bar"),
                                                    ("Put that chart on my dashboard and update it every month", "block")]),
    ("demo_marco_mortgage", "marco", None, [("How much mortgage interest did we pay in 2025, and when does my next tranche mature?", "text")]),
    ("demo_marco_saron", "marco", None, [("Should we choose SARON?", "text")]),
    ("demo_lukas_subscriptions", "lukas", None, [("Which of my subscriptions got more expensive?", "text")]),
    # bills due: scheduled payments are not bookings yet; every CHF figure (items, total, balance, «remain») links to its source
    ("bills_due_linked", "daniela", None, [("Which payments are due in the next 7 days?", "table",
                                            {"must": r"2'080\.00.*1'640\.00.*440\.00.*3'075\.16.*995\.16", "linked": True, "min_links": 5})]),
    ("widget_due_30", "lukas", None, [("Make me a widget of payments due in the next 30 days", "block"),
                                      ("as a bar chart", "bar")]),
    # «can I go to Japan?» without a cost: the Japan offer in Lukas's documents (uploaded, not attached to the question) gives
    # total, deposit, rest and due date; available money with the reserve named separately; every CHF figure is a link
    ("afford_japan_en", "lukas", "library:" + JAPAN, [
        ("Can I go to Japan with the budget I have?", "kpi", {"must": r"9'055\.00.*2'716\.50.*6'338\.50.*04\.03\.2027.*\bYes\b.*Sparkonto Rücklagen.*"
                                                                   r"Save goal widget: Japan · CHF 11'855 by 04\.03\.2027, showing the amount saved",
                                                          "kpi_foot": r"^Sparkonto Langfristig: CHF [\d'.]+ of CHF 11'855\.00 \(\d+ %\)\. \d+ months left; CHF [\d'.]+ per month",
                                                          "linked": True}),
        ("and if we cancel 20 days before?", "text", {"must": r"^If you cancel.*60 %.*5'433\.00", "linked": True})]),
    # the answer from the customer's own offer ends with the goal widget offer (total with the not-included estimate, due by
    # the rest payment date) → «yes, save it» → the preview; Save (with monthly refresh) puts it on the dashboard
    ("afford_japan_widget_en", "lukas", "library:" + JAPAN, [
        ("can I afford to go to japan?", "kpi", {"must": r"\bYes\b.*Save goal widget: Japan · CHF 11'855 by 04\.03\.2027",
                                                 "kpi_foot": r"Sparkonto Langfristig: .*of CHF 11'855\.00.*months left.*per month", "linked": True}),
        ("yes, save it", "kpi", {"must": r"goal widget", "kpi_foot": r"of CHF 11'855\.00", "pin": True})]),
    ("afford_japan_de", "lukas", "library:" + JAPAN, [
        ("Kann ich mit meinem Budget nach Japan reisen?", "text", {"must": r"9'055\.00.*2'716\.50.*6'338\.50.*04\.03\.2027.*\bJa\b.*Sparkonto Rücklagen.*"
                                                                      r"Ziel-Widget speichern: Japan · CHF 11'855 bis 04\.03\.2027", "linked": True}),
        ("und wenn wir 20 Tage vorher annullieren?", "text", {"must": r"^Wenn Sie.*60 %.*5'433\.00", "linked": True})]),
    ("afford_japan_it", "lukas", "library:" + JAPAN, [
        ("Posso andare in Giappone con il budget che ho?", "text", {"must": r"9'055\.00.*2'716\.50.*6'338\.50.*04\.03\.2027.*\bSì\b.*Sparkonto Rücklagen", "linked": True}),
        ("e se annulliamo 20 giorni prima?", "text", {"must": r"^Se annulla.*60 %.*5'433\.00", "linked": True})]),
    # Swiss QR bills (synthetic, src/eval/fixtures/qrbills): the QR code is decoded at upload; «pay this» gives payee, amount,
    # IBAN and reference from the QR code with the balance check and a prefilled proposal (never executed)
    ("qr_dentist_pay", "daniela", QR + "Rechnung_Zahnarzt_Sonnenberg_Daniela_Rueegg_QR.pdf", [
        ("pay this", "proposal", {"must": r"385\.40 to Zahnarztpraxis Dr\. Sonnenberg.*IBAN CH38 3088 8000 0246 8135 7.*reference 21 00000 00000 03139 47143 00090.*Privatkonto.*never execute"})]),
    ("qr_dentist_photo_de", "daniela", QR + "Foto_Rechnung_Zahnarzt_Sonnenberg_Daniela_Rueegg.png", [
        ("zahl die Rechnung", "proposal", {"must": r"CHF 385\.40 an Zahnarztpraxis Dr\. Sonnenberg.*CH38 3088 8000 0246 8135 7.*Referenz 21 00000"})]),
    ("qr_electricity_it", "jana", QR + "Rechnung_Strom_Energie_Breitenrain_Jana_Widmer_QR.pdf", [
        ("paga questa fattura", "proposal", {"must": r"CHF 142\.35 a Energie Breitenrain AG.*riferimento RF95 2026 1144 77.*30\.12\.2026"})]),
    ("qr_no_amount_fr", "jana", QR + "Rechnung_Quartierverein_ohne_Betrag_Jana_Widmer_QR.pdf", [
        ("payer cette facture", "text", {"must": r"Quartierverein Breitenrain.*combien voulez-vous payer"}),
        ("50", "proposal", {"must": r"CHF 50\.00 à Quartierverein Breitenrain"})]),
    ("qr_tampered", "daniela", QR + "Rechnung_Zahnarzt_Sonnenberg_Daniela_Rueegg_QR_manipuliert.pdf", [
        ("what is this?", "text", {"must": r"does not match the printed bill.*tampered.*I do not prepare this payment"})]),
    # «can I afford Japan?» → cost and date asked (with a form) → «30'000 in 2 months»: verdict at that date, the house
    # reserve named as not counted, time to afford, options from the flexible spending, goal widget offer → «yes, save it»
    # → the goal widget preview; Save (with monthly refresh) puts it on the dashboard
    ("afford_goal_widget_marco", "marco", None, [
        ("can I afford to go to japan?", "ask_form", {"must": r"How much would it cost"}),
        ("30'000 francs and by the next 2 months", "kpi", {"must": r"^Yes, with part of your savings: by 27\.01\.2027.*Sparkonto Familie.*"
                                                            r"Not counted: Sparkonto Haus \(set aside for the house\).*about \d+ months.*20 % less.*"
                                                            r"Save goal widget: Japan · CHF 30'000 by 27\.01\.2027", "linked": True}),
        ("yes, save it", "kpi", {"must": r"goal widget", "pin": True})]),
    # tight budget: warm, short, no negative CHF figure, counselling as an option
    ("afford_goal_tight_daniela", "daniela", None, [
        ("can I afford to go to japan?", "ask_form"),
        ("20'000 francs in 4 months", "text", {"must": r"^Japan is a lovely goal\..*nothing to blame.*budgetberatung\.ch", "not": r"CHF\s*-|-\s*CHF", "linked": True})]),
    # clarification forms: the question back carries an «ask_form» card; its button sends the filled template as a message
    ("askform_afford_paris", "daniela", None, [
        ("Can I afford a weekend in Paris?", "ask_form", {"must": r"^How much would it cost"}),
        ("It costs CHF 600 and I need the money by January 2027. Can I afford it?", "text", {"must": r"600\.00"})]),
    ("askform_payment", "lukas", None, [
        ("Pay Lina", "ask_form", {"must": r"^Who should the payment go to"}),
        ("Pay CHF 1'200 to Lina Meier, on 15.12.2026", "proposal")]),
    ("askform_period_de", "lukas", None, [
        ("Wie viel habe ich sit Augstä für Lebensmittel ausgegeben?", "ask_form", {"must": r"Ab wann genau"}),
        ("Wie viel habe ich letzten Monat für Lebensmittel ausgegeben?", "text", {"must": r"01\.10\.2026.31\.10\.2026"})]),
    # an explicit language switch holds for the following turns; small talk gets a short reply in that language
    # a hypothetical scenario: the customer's figures as labelled assumptions, the gap and the months of free savings
    ("scenario_spain_marco", "marco", None, [("Should I go work in spain for 500 francs a month and pay 2000 francs of rent?", "text",
                                               {"must": r"(?s)Your assumptions: income CHF 500\.00.*rent CHF 2'000\.00.*other usual spending"
                                                        r".*CHF 1'500\.00 more than the stated income.*about \d+ months.*does not tell you whether to take the job",
                                                "not": r"cannot verify|booking|Sparkonto Haus CHF", "min_links": 2})]),
    ("language_switch_marco", "marco", None, [
        ("Can you switch and talk to me in Italian?", "text", {"must": r"^Certo, da ora le rispondo in italiano"}),
        ("quanto ho speso a novembre per i ristoranti?", "text", {"must": r"\b(ha speso|novembre|ristorant\w*)\b", "not": r"\b(you|spent|the)\b"}),
        ("bravo", "text", {"must": r"^Grazie a lei!"})]),
    ("language_short_it", "marco", None, [
        ("Bene, molto bene, bravo.", "text", {"must": r"^Grazie a lei!", "not": r"Hong Kong|CHF"})]),
    # the tax dossier generated in a chat appears in the e-banking archive (Messages → Documents from TrustRoom) with its
    # conversation and question, its file is served with the customer's own token only, and an inbox notice announces it
    ("archive_tax_dossier", "lukas", None, [("Prepare my tax dossier for 2026", "download", {"archive": True})]),
]


RENTAL = "starter/resources/Demodaten/Dokumente/P2_Jana_Widmer/Mietvertrag_Wohnung_Moserstrasse22_Jana_Widmer.pdf"
FLOWS += [
    # Excel + CSV of a result table: built from the stored block rows, numbers equal, stored in the archive
    ("export_lukas_spending_xlsx_csv", "lukas", None, [("Show last month's spending by category as a table", "table", {"export": True})]),
    # Word letter drafts: figures, dates and addresses from code, marked as a draft, stored in the archive
    ("letter_jana_termination", "jana", RENTAL, [("write my termination letter for the apartment", "download",
                                                  {"must": r"28\.02\.2027", "letter": [r"28\.02\.2027", r"Kramgasse 48", r"Jana Widmer", r"(DRAFT|ENTWURF)"]})]),
    ("letter_daniela_dentist_instalments", "daniela", DENTIST, [("write a letter to the dentist asking for instalments", "download",
                                                  {"must": r"440\.00", "letter": [r"CHF 440\.00", r"2026-0817", r"8400 Winterthur", r"(DRAFT|ENTWURF)"]})]),
]


def exported(c: httpx.Client, tr: str, ctx: dict, conv, blocks: list[dict], out: list[str]) -> bool:
    import csv, io
    from openpyxl import load_workbook
    b = next((b for b in blocks if b.get("kind") == "table" or (b.get("spec") or {}).get("columns")), None)
    if not b:
        out.append("      [export: no table block]")
        return False
    rows = (b.get("spec") or {}).get("rows") or []
    cols = (b.get("spec") or {}).get("columns") or []
    ok = True
    for fmt in ("xlsx", "csv"):
        made = c.post(f"{tr}/api/export", json={"context": ctx, "format": fmt, "conversation_id": conv, "block_id": b["id"]}).json()
        f = c.get(tr + made.get("download_url", "/none"), headers={"X-Token": ctx["access_token"]})
        good = f.status_code == 200 and made.get("rows") == len(rows)
        if good and fmt == "xlsx":
            ws = load_workbook(io.BytesIO(f.content))["Data"]
            cur = [i for i, col in enumerate(cols) if col.get("format") == "currency"]
            if cur:
                k = cols[cur[0]]["key"]
                vals = [ws.cell(5 + i, cur[0] + 1).value for i in range(len(rows))]
                good &= all(r.get(k) is None or abs(float(v) - float(r[k])) < 0.005 for v, r in zip(vals, rows))
        if good and fmt == "csv":
            good &= f.content.startswith(b"\xef\xbb\xbf") and len(list(csv.reader(io.StringIO(f.content.decode("utf-8-sig")), delimiter=";"))) == len(rows) + 1
        items = c.get(f"{tr}/api/reminders/documents", headers={"Authorization": "Bearer " + ctx["access_token"]}).json().get("items", [])
        good &= any(i["document_id"] == made.get("document_id") for i in items)
        out.append(f"      [export {fmt}: {made.get('document_id')} {'ok' if good else 'BAD'}]")
        ok &= good
    return ok


def lettered(c: httpx.Client, tr: str, ctx: dict, conv, blocks: list[dict], pats: list[str], out: list[str]) -> bool:
    import io
    from docx import Document
    files = next(((b.get("spec") or {}).get("files") or [] for b in blocks if b.get("kind") == "download"), [])
    if not files:
        out.append("      [letter: no download block]")
        return False
    made = c.post(tr + files[0]["endpoint"], json={"context": ctx, "conversation_id": conv, **files[0].get("body", {})}).json()
    f = c.get(tr + made.get("download_url", "/none"), headers={"X-Token": ctx["access_token"]})
    if f.status_code != 200:
        out.append(f"      [letter: HTTP {f.status_code} {made}]")
        return False
    text = "\n".join(p.text for p in Document(io.BytesIO(f.content)).paragraphs)
    miss = [p for p in pats if not re.search(p, text)]
    items = c.get(f"{tr}/api/reminders/documents", headers={"Authorization": "Bearer " + ctx["access_token"]}).json().get("items", [])
    listed = any(i["document_id"] == made.get("document_id") for i in items)
    out.append(f"      [letter: {made.get('document_id')} missing={miss} archive={'listed' if listed else 'MISSING'}]")
    return not miss and listed


def matches(blocks: list[dict], want: str) -> bool:
    if want == "text":
        return True
    if want == "block":
        return bool(blocks)
    if want == "download":
        return any(b.get("kind") == "download" for b in blocks)
    if want == "ask_form":
        return any(b.get("type") == "ask_form" and b.get("fields") for b in blocks)
    for b in blocks:
        kind, ctype = b.get("kind"), str((b.get("spec") or {}).get("type") or "")
        if want == "histogram" and b.get("view") == "histogram":
            return True
        if want == kind or (kind == "chart" and ctype == {"pie": "donut"}.get(want, want)):
            return True
    return False


def archived(c: httpx.Client, tr: str, bank: str, ctx: dict, conv, blocks: list[dict], question: str, out: list[str]) -> bool:
    """Generate the PDF dossier from the answer's download block, then find it in the archive API of the bank inbox."""
    files = next(((b.get("spec") or {}).get("files") or [] for b in blocks if b.get("kind") == "download"), [])
    if not files:
        out.append("      [archive: no download block]")
        return False
    made = c.post(tr + files[0]["endpoint"], json={"context": ctx, "format": "json", "conversation_id": conv, **files[0].get("body", {})}).json()
    auth = {"Authorization": "Bearer " + ctx["access_token"]}
    items = c.get(f"{tr}/api/reminders/documents", headers=auth).json().get("items", [])
    item = next((i for i in items if i["document_id"] == made.get("document_id")), None)
    other = c.post(f"{bank}/auth/login", json={"username": "daniela", "password": "daniela2026"}).json()["token"]
    ok = bool(item) and items[0] is item and item["conversation_id"] == conv and item["question"] == question
    if item:
        mine = c.get(f"{tr}/api/reminders/documents/{item['id']}/content", headers=auth)
        theirs = c.get(f"{tr}/api/reminders/documents/{item['id']}/content", headers={"Authorization": "Bearer " + other})
        inbox = c.get(f"{tr}/api/reminders", headers=auth).json().get("items", [])
        ok &= mine.status_code == 200 and mine.content.startswith(b"%PDF") and theirs.status_code == 404
        ok &= any(i["id"] == item["id"] and i["source"] == "document" for i in inbox)
    out.append(f"      [archive: {made.get('document_id')} {'listed' if item else 'MISSING'}]")
    return ok


def run(flow, tr: str, bank: str) -> tuple[str, bool, list[str]]:
    name, persona, upload, turns = flow
    out, ok = [], True
    with httpx.Client(timeout=240) as c:
        tok = c.post(f"{bank}/auth/login", json={"username": persona, "password": persona + "2026"}).json()["token"]
        ctx = {"access_token": tok, "today": TODAY, "page": {"id": "trustroom"}}
        if upload:
            library = upload.startswith("library:")
            path = upload.removeprefix("library:")
            with open(ROOT / path, "rb") as f:
                r = c.post(f"{tr}/api/documents", files={"file": (Path(path).name, f, "image/png" if path.endswith(".png") else "application/pdf")},
                           data={"access_token": tok})
            if not library:
                ctx["attachments"] = [r.json()["doc_id"]]
        msgs, conv = [], None
        for q, want, *chk in turns:
            chk = chk[0] if chk else {}
            msgs.append({"role": "user", "content": q})
            r = c.post(f"{tr}/api/chat", json={"messages": msgs, "context": ctx, "conversation_id": conv})
            body = r.json() if r.status_code == 200 else {"reply": f"HTTP {r.status_code}", "blocks": []}
            ctx.pop("attachments", None)
            conv = body.get("conversation_id", conv)
            reply, blocks = body.get("reply") or "", body.get("blocks") or []
            msgs.append({"role": "assistant", "content": reply})
            good = r.status_code == 200 and bool(reply.strip()) and not BAD.search(reply) and matches(blocks, want)
            if chk.get("must") and not re.search(chk["must"], reply, re.S):
                good = False
            if chk.get("not") and re.search(chk["not"], reply, re.S):
                good = False
            if chk.get("kpi_foot"):   # the KPI block of a goal widget: saved so far, months left, monthly amount needed
                foot = next(((b.get("spec") or {}).get("footnote") or "" for b in blocks if b.get("kind") == "kpi"), "")
                if not re.search(chk["kpi_foot"], foot, re.S):
                    good = False
                    reply += f"  [kpi: {foot!r}]"
            if chk.get("pin"):   # the customer presses Save (monthly refresh) on the preview: the widget lands on the dashboard
                pb = next((b for b in blocks if b.get("pinnable")), None)
                pr = c.post(f"{tr}/api/pin", json={"context": ctx, "block_id": pb["id"], "live": True}) if pb else None
                saved = pr.json() if pr is not None and pr.status_code == 200 else {}
                good &= bool(saved.get("widget_id")) and bool(saved.get("live"))
                reply += f"  [saved: {saved.get('widget_id')} live={saved.get('live')}]"
            if chk.get("archive"):
                good &= archived(c, tr, bank, ctx, conv, blocks, q, out)
            if chk.get("export"):
                good &= exported(c, tr, ctx, conv, blocks, out)
            if chk.get("letter"):
                good &= lettered(c, tr, ctx, conv, blocks, chk["letter"], out)
            if chk.get("linked"):
                linked = {l.get("text") for l in body.get("figure_links") or []}
                unlinked = [x for x in re.findall(r"CHF\s*([\d'’]+(?:\.\d{2})?)", reply) if not any(x in (t or "") for t in linked)]
                if unlinked:
                    good = False
                    reply += f"  [unlinked: {unlinked}]"
            if chk.get("min_links") and len(body.get("figure_links") or []) < chk["min_links"]:
                good = False
                reply += f"  [figure_links: {len(body.get('figure_links') or [])}]"
            ok &= good
            kinds = ",".join(f"{b.get('kind')}:{(b.get('spec') or {}).get('type') or ''}" for b in blocks)
            out.append(f"  {'ok ' if good else 'BAD'} [{want}] {q}\n      -> {reply[:160]!r} [{kinds}]")
    return name, ok, out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tr", default="http://localhost:3001")
    ap.add_argument("--bank", default="http://localhost:8000/api")
    ap.add_argument("--only", default="")
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args()
    flows = [f for f in FLOWS if a.only in f[0]]
    with ThreadPoolExecutor(a.workers) as ex:
        res = list(ex.map(lambda f: run(f, a.tr, a.bank), flows))
    for name, ok, out in res:
        print(("PASS " if ok else "FAIL ") + name)
        print("\n".join(out))
    n = sum(ok for _, ok, _ in res)
    print(f"\n{n}/{len(res)} flows green")
    return 0 if n == len(res) else 1


if __name__ == "__main__":
    sys.exit(main())
