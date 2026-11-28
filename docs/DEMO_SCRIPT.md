# Demo script — TrustRoom (team Stregoni)

Two formats: the **2-minute video** (submission) and the **7-minute live pitch + 2 min Q&A** (partner judging, Sat 15:00–16:45).
Every beat proves one judging criterion: customer value & freedom (30 %), reliable & traceable output (30 %),
sovereign architecture & model choice (20 %), feasibility of integration (20 %).

[Feature inventory and judging map](FEATURES.md) covers the full implementation and the evidence behind each claim.

Before recording: `bash src/start-demo.sh`, «Reset demo data» in the e-banking footer, TrustRoom page in full-page mode,
browser zoom 110 %, no other tabs. Log in as **daniela / daniela2026** first. The figures below are from the demo data with `DEMO_TODAY=2026-11-27`; check them live before recording.

Every prompt in this script is a flow in `src/eval/demo_flows.py`; run it against the stack before recording (`python3 -u src/eval/demo_flows.py --tr http://localhost:3001`). The check is that each turn answers without a fallback and shows the expected chart, table or KPI; it does not check the figures.

## 2-minute video (shot list)

| Time | Screen | Voice-over (EN) | Proves |
|---|---|---|---|
| 0:00–0:12 | e-banking dashboard, open TrustRoom | «Daniela is a single parent on a tight budget. Her bank's AI space is the TrustRoom — Apertus, inside the bank.» | context |
| 0:12–0:35 | starter chip «How much money do I have left until my next salary, after all fixed costs?» → KPI CHF 60.96 + fixed-costs table | «Every figure is computed from her bookings, not guessed by the model.» Click **Show transactions** → e-banking movements open | traceability |
| 0:35–0:50 | ask by **voice** «Ist der Unterhalt für Lina diesen Monat angekommen?» → German answer, table per month | «Voice, her language. The child support hasn't arrived — calmly said, with the history behind it.» | value, multilingual |
| 0:50–1:05 | attach the **dentist reminder** PDF → «Can I pay the dentist and the rent without touching Lina's account?» | «Documents are read by ti&m's OCR inside the bank and checked against her account: CHF 995.16 left, instalments possible, free debt counselling.» | documents, empathy, guardrail |
| 1:05–1:25 | «Show me my account day by day» → daily chart, click the 28.10 drop → day detail | «She can explore every drop and why it happened.» | freedom |
| 1:25–1:40 | «Show my grocery spending per month as a bar chart» → «Put that chart on my dashboard and update it every month» → preview → **Save widget · refresh monthly** → dashboard shows the widget | «She shapes her own dashboard in plain language.» | freedom, integration |
| 1:40–1:52 | split screen: ti&m example answers Lukas' total **114'690.33** (wrong) vs ours **114'599.33** with sources | «A plain chatbot gets the sum wrong. Ours computes it in code, and an output guard removes any number that is not in a tool result or in her own document.» | reliability |
| 1:52–2:00 | architecture slide (containers, Apertus 8B and 70B, no data leaves) | «Apertus 8B and 70B, open components, plugs into an existing e-banking through its own interfaces.» | sovereignty, feasibility |

## 7-minute live pitch (flow)

1. **Problem (0:45)** — customers ask ChatGPT about their money because their bank only shows what *it* finds relevant; ti&m's own example TrustRoom sums Lukas' balances wrong (5/5 runs). Slide with the probe.
2. **Live demo (3:30)** — Daniela beats above (liquidity, child support, reminder upload), then **Marco**: «How much mortgage interest did we pay in 2025, and when does my next tranche mature?» (8'673.38, 31.03.2027, decide by 15.12.2026) and «Should we choose SARON?» → neutral facts + advisor (guardrail), then **Lukas**: «Which of my subscriptions got more expensive?».
3. **How it works (1:15)** — one slide: session and input checks → 8B checks scope and proposes tools → Python verifies access and computes the result with booking evidence (70B reads documents) → 8B writes the reply and 70B checks it → the customer confirms dashboard changes. «Apertus does the language work; the bank's numbers stay exact.»
4. **Evidence (0:45)** — the honest table ([technical report 3.5](../technical_report.md#35-results)): reference set 91/91 and guardrails 40/40 attacks blocked, 0/35 false refusals, but on never-seen questions (independent juries) 57–74 % (partials at ½); it fails safe (no invented figures, no payments, no advice), wrong scope is the open problem. Why 8B first: code does the arithmetic; about 1 s for answers computed in code, 3–7 s when the 70B reads a document or checks the answer.
5. **Integration & sovereignty (0:45)** — one container next to ti&m's; only ti&m's APIs, iframe, widgets, deep links, documents, OCR; a disclosed frontend overlay (inbox, archive, payment prefill) and two small `starter/` edits (full-height TrustRoom frame, iframe full-screen permission), agreed with the mentors on 28.11.2026; ports localhost-only; no data leaves; known limits stated honestly.

## Q&A — prepared answers

- *Why not 70B?* Measured on an earlier revision (27.11): it asked back instead of calling tools (3 % tool accuracy), invented more numbers (64 % clean), 3× slower. 8B + code is more reliable and cheaper as planner. Since 28.11 the 70B does what it is better at: payee categories and names, reading whole documents, and checking each model-written answer (one re-plan).
- *Is the fine-tuned model running?* No. The live system uses the base Apertus v1.5 8B on CSCS. Our LoRA adapters v1/v2/v3 were development experiments: v1 reached 94 % tool accuracy on an earlier planning set; v3 raised QuerySpec extraction from 50.7 % to 91.3 % offline but left the end-to-end result unchanged (63.3 % vs 63.3 %), so none is used.
- *How good is it on questions you never saw?* Jury 5: 73.5 %, jury 6: 57.1 % (correct = 1, partial = ½) on the final release. The failures are mostly a real figure for the wrong period or filter, or a «not found»; no invented figures, no payments.
- *Can the model invent a number?* Not into the answer: every figure must come from a tool result or the customer's own attached document, otherwise it is removed. It can still pick the wrong scope (a correct figure for a different period); that is the open problem.
- *Fine-tuning on customer data?* No — only on ti&m's synthetic data; in production the adapter would be trained on synthetic/generated accounts only.
- *Taxes?* A dossier of items from the customer's bookings with the form line of the canton; never a tax amount or advice.
- *What would a bank need to deploy it?* Its Apertus endpoint, the existing e-banking API with a scoped token, one container; tailored API queries instead of full history per session as next step.

## Demo flows that pass

`src/eval/demo_flows.py`: 31/31 on `main` on 28.11.2026, 32/32 with the archive flow (no fallback, expected block kind). Selection:

| Flow | Persona | Turns |
|---|---|---|
| `readme_groceries` | Lukas | How much did I spend on groceries in October? |
| `readme_pie_top5` | Lukas | Pie chart of last month's spending by category → top five, rest as Other |
| `readme_histogram` | Lukas | Histogram of last month's spending amounts |
| `jury_pie_top5_bar` | Lukas | Pie chart → top five → as a bar chart → as a table |
| `refine_restaurants_compare` | Lukas | Bar chart by category → only restaurants → compare with last year |
| `refine_languages` | Lukas | Pie chart → «als Balkendiagramm» → «come grafico a torta» → «en camembert» |
| `demo_liquidity` | Daniela | Money left until next salary after fixed costs |
| `demo_child_support` | Daniela | «Ist der Unterhalt für Lina diesen Monat angekommen?» |
| `demo_dentist` | Daniela | Dentist reminder PDF → pay dentist and rent without touching Lina's account? |
| `demo_daily_groceries_pin` | Daniela | Account day by day → only groceries as a bar chart → put it on the dashboard, monthly (on stage use «Show my grocery spending per month as a bar chart» instead: the «only groceries» refinement picks the wrong category) |
| `demo_marco_mortgage` | Marco | Mortgage interest 2025 and next tranche maturity |
| `demo_marco_saron` | Marco | Should we choose SARON? (neutral facts + advisor) |
| `demo_lukas_subscriptions` | Lukas | Which subscriptions got more expensive? |
| `widget_due_30` | Lukas | Widget of payments due in the next 30 days → as a bar chart |
