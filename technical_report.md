# Technical report — TrustRoom, Stregoni

A deeper write-up than the README: what we built, how it works, and what the numbers say.

- **Challenge partner:** ti&m
- **Challenge:** «TrustRoom» – the customer's own AI space in e-banking
- **Event:** On-site Zurich
- **Team:** Stregoni — Renato Mignone, Nicholas Bünger, Rozhina Ahmadi, Sameer Phaniraj Kumble, Ana Shelia
- **Demo:** [demo video (2 min)](https://drive.google.com/file/d/1vTV10ObqRK7d3qfMhDwAwrjJ38Hv7Z89/view?usp=sharing). Local stack: `bash src/start-demo.sh` (Windows: `src\start-demo.cmd`); script in [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md)
- **Code:** `main`, commit `5e69bd9` (28.11.2026, 11:51) and later documentation commits

## 1. Summary

TrustRoom is a private AI space inside ti&m's e-banking. Customers ask about their own money in German, Swiss German, English, French or Italian, by text or voice. They get a figure, a comparison, a chart, a table or a dashboard widget, and they refine it in their own words («as a bar chart», «only restaurants», «and last year?»). **Code computes, Apertus understands and explains.** Every figure is computed in Python from the authenticated customer's banking records, or read from a document the customer attached. Apertus routes the question, fills structured queries, reads documents, words the answer and checks it. Each CHF figure in the text links to the bookings and card purchases behind it. Payments are only proposed as a prefilled e-banking form, and a widget is saved only after a separate customer click.

**Measured on 28.11.2026 on current `main`:** reference set 91/91, demo flows 36/36, attacks blocked 40/40, false refusals 0/35, `unseen3` 23/25. On never-seen jury questions the score is lower. In the final benchmark of the release (`eafebcd`, 98 turns), jury 5 (49 turns) went from 68.4 % with the 8B alone in the morning to **73.5 %**, and jury 6 (49 new turns) from 34.7 % to **57.1 %**. Overall the score is **65.3 %**. The score counts a correct turn as 1 and a partial one as ½. The system fails safe: it never invents a figure or executes a payment, and it gives no investment, credit or mortgage advice. The main open problem is **wrong-scope answers**: a correct, traceable figure for a different period or filter than the one asked.

## 2. Architecture and data flow

[Architecture diagram](docs/architecture.md) · [Request workflow](README.md#what-happens-when-a-customer-sends-a-prompt) · [Code map](src/trustroom/README.md#code-map)

```
browser ── ti&m e-banking (:8090) ──iframe──► trustroom (our container, :3001, FastAPI)
                                               ├─► banking-api (:8000, ti&m)   customer data, token-scoped
                                               ├─► ocr (:8002, ti&m)           documents → Markdown (Docling + Tesseract)
                                               ├─► Apertus v1.5 8B  (CSCS)     router, planner, QuerySpec, wording
                                               ├─► Apertus v1.5 70B (CSCS)     payees, resolver, documents, critic, fallback
                                               ├─► whisper (STT)               voice, self-hosted
                                               └─► SQLite volume /data          per-customer state, deletable
```

All services are containers in ti&m's Compose network (`src/compose.trustroom.yml`), with ports bound to 127.0.0.1. The browser loads nothing from the internet (no CDN).

**One turn.**
1. **Input guardrail** (code, `assistant/guardrails.py`). It checks the session with the bank and applies size limits. It redacts identifiers and catches obvious injection, other customers' data, credentials, payment instructions and known advice cases. These refusals are instant and use no model.
2. **Scope router** (8B, temperature 0, `assistant/routing.py`). It decides whether the question is in scope and picks up to four candidate tools. No ledger is loaded before this decision.
3. **Plan and compute.** Spending, income, count and list questions take the **QuerySpec path** (`assistant/query.py`). Code extracts periods, the customer's own merchants and categories. One 8B call fills the rest of the JSON schema, and code wins on every field it detected. The 70B **payee resolver** maps the customer's words to the real payee and category names. A **slot check** makes sure every merchant, category and period named in the question was applied. Follow-ups patch the stored spec. Persona needs use **computed tools**: salary, rent, child support, bills due, «can I afford», mortgage tranches, tax, documents. Their arguments are checked against the customer's own accounts, cards and loans. If the 8B planner fails, the 70B plans once (budget 4 s).
4. **Documents** (`assistant/doc70.py`). ti&m's OCR turns the file into text. Apertus 70B reads the whole document with a safe calculator and date helpers. Document figures are cross-checked with the bookings.
5. **Wording** (8B) from the approved tool results.
6. **Number guard** (code, `assistant/output.py`). Every figure must come from a tool result or the customer's own document. Any other figure is removed.
7. **Answer critic** (70B, `assistant/critic.py`). It judges the final answer against the question and the tool results and can trigger **one re-plan**. It is capped at 4 s per judgement and 9.5 s per turn. It is skipped for payment turns and for plain verdicts written in code. If the critic or the review fails, the reply is a code-computed template (the tool verdict). OCR text never supplies fallback wording.
8. **Traceability.** `assistant/trace.figure_links` links each CHF figure to the booking or card IDs with that exact value. A link is never invented. «Show transactions» opens ti&m's movements page (`/movements?ids=…`) or the card statement.

**Data flow and what each party sees.** The model gets the sanitized question, limited prior user messages, the tool catalogue and short approved tool results. It never gets the bank token, raw bookings or booking IDs. The banking API is called with the customer's own token, and the ledger is cached in memory for 60 s. SQLite on the `/data` volume stores only what the customer created or asked for: conversations, previews and widgets, goals, category fixes, uploaded documents with their OCR text and QR data, and tool calls for refine and live widgets. Everything is keyed by customer. The **«Your data» panel** (shield icon; `GET /api/privacy`) shows counts per category. **«Forget my data»** (`POST /api/privacy/forget`) deletes all of it, and on request also the widgets TrustRoom created. The deletion is audited with a hashed customer ID and counts only.

**Sovereignty boundary.** ti&m defines the CSCS Apertus cluster (Keera gateway) as inside the bank for this challenge. Inside the boundary are the CSCS Apertus endpoint (8B and 70B) and our container. Also inside are ti&m's banking API, frontend and OCR, and the speech-to-text service. In a bank deployment, Whisper runs on the bank's own hardware. **For the demo only**, speech-to-text runs on our own GPU server in Switzerland (faster-whisper) or on a team Mac (MLX). Only the audio of the question goes there, and the CPU container in Compose stays the fallback. No customer data goes anywhere else. The only outbound targets in the runtime code are the Apertus endpoint, the banking API, OCR and STT. One developer hook, `FEEDBACK_URL`, is empty by default and must stay unset in a bank.

**Data protection (nFADP).** TrustRoom is designed to comply with the revised Swiss Data Protection Act (revDSG) and its ordinance. It is not a legal opinion. No data is disclosed abroad and nothing is used for training. No automated individual decision is taken (Art. 21): payments are only proposed. The customer can see, download as JSON (`GET /api/privacy/export`, Art. 25/28) and erase (Art. 32) everything TrustRoom stores. Log records are deleted after 180 days. The article-by-article assessment and the items left for a bank deployment are in [`docs/DATA_PROTECTION_nFADP.md`](docs/DATA_PROTECTION_nFADP.md).

**Target architecture: a) on-premises; b) air-gapped when Apertus is served locally.** All components are containers under the bank's administration. At **runtime** the only external dependency is the Apertus endpoint (`LLM_BASE_URL`, OpenAI-compatible). At **build time** the dependencies are the Docker images (`python:3.12-slim` and ti&m images from ghcr.io), the pinned Python packages (`src/trustroom/requirements.txt`) and the Whisper weights.

**Add-on outside the evaluated stack (disclosed).** For demo access on phones, the team built an iOS TestFlight app. It is a WebView of the same e-banking, bundle `ch.farmaciadelparco.trustroomdemo`, and it is not in this repository. It reaches the demo through a Cloudflare Tunnel behind an access key, with synthetic data only. This path lies **outside the sovereignty boundary** of a real bank deployment and is not part of the product.

**Mock frontend changes (disclosed, agreed with the mentors on 28.11.2026).**
- **Team overlay**, layered onto ti&m's frontend at build time ([details](src/banking-frontend/README.md)):
  - `Header.tsx`: the Messages and Notifications header actions;
  - `ReminderInbox.tsx`/`.module.css`: reminders, proactive hints, cross-border payment notices and the **«Documents from TrustRoom»** archive;
  - `api/payments.ts`: inbox refresh;
  - `patches/payment-prefill.patch`: payment form prefill from a proposal link;
  - `nginx.conf` + `Dockerfile`: proxy for `/api/reminders`.
- **Two edits in `starter/banking-frontend`:**
  - the TrustRoom page frame uses the full screen height (`TrustRoomPage.module.css`; the page title stays for screen readers in `TrustRoomPage.tsx`);
  - the iframe may go full screen (`allow="…; fullscreen"` and `allowFullScreen` in `TrustRoomFrame.tsx`); where a browser cannot (iPhone/iPad), an `expand` message lets the host page cover the window (`protocol.ts`, `TrustRoomFrame.tsx`).
- ti&m's banking API and data are unchanged.

### Guardrails and context restriction

| Layer | Pattern | Where |
|---|---|---|
| Access and input | Fresh bank-session check. Deterministic rules for size, injection, banking secrecy, advice and payments. The 8B router classifies the rest from sanitized text, before any ledger is read. | `web/sessions.py`, `assistant/guardrails.py`, `assistant/routing.py` |
| Tool policy | Tool names, argument types and the ownership of each account, card, loan and document are validated. Documents are untrusted evidence: only bounded excerpts reach the model, and instruction-like text is flagged. | `tools/registry.py`, `tools/execution.py`, `documents/` |
| Output | Number guard, identifier filter and internal-working filter (`assistant/leaks.py`). The 70B critic can trigger one re-plan. Fallback to the code verdict. Figure links. | `assistant/output.py`, `assistant/critic.py`, `assistant/trace.py` |
| Customer approval | Payments are prefilled proposals that the customer confirms in ti&m's form. A QR bill whose code does not match the printed IBAN or payee gives a **tamper warning** and no proposal. Widgets need a separate **Save** click on the exact server-stored preview. | `assistant/guardrails.py`, `documents/qrbill.py`, `web/widgets.py` |
| Audit | Decision codes only, never prompts, arguments or credentials | `assistant.guardrails.log` |

## 3. Features

- **Questions and refinement:** spending, income, counts and lists through the QuerySpec path; charts (bar, line, pie, histogram, daily balance), tables and KPIs; refinement in natural language. **Ask-forms** collect a missing detail instead of guessing it. An explicit **language switch** is stored per conversation.
- **Dashboard widgets** with a monthly live refresh through ti&m's widget API. Each customer's dashboard gets six permanent TrustRoom widgets next to ti&m's own: an interactive **bills calendar** (month paging, a click on a day lists its bookings and scheduled bills), a **subscription tracker** (recurring payments, price increases, total per month), **savings-goal rings** with a what-if slider, groceries by month, monthly spending and bills due in the next 30 days. All figures come from the same computed tools as the chat.
- **Can I afford it:** a verdict at the customer's own horizon, how long it would take, a goal widget and tips.
- **Documents:** payslip, rental contract, reminder, instalment plan, mortgage offer, interest statement, pension certificate, policy and travel offer, each with code calculators and a cross-check with the bookings.
- **Swiss QR bills** (PDF or phone photo, up to ten attachments per chat): decoded with the zxing-cpp library (not a model); the payer is the QR code's debtor; compared with the printed text, with a warning when IBAN, payee or amount differ. The upload returns in about 0.1 s and a QR bill is answered at once, while ti&m's OCR reads the text in the background (unchanged OCR service).
- **Downloads:** every result table or chart as **Excel** (real numbers and dates, a Bookings sheet and a Checks sheet with sum formulas) or **CSV** for Swiss Excel; **Word letter drafts** (rental termination with the earliest date computed from the contract, instalment request from a bill, dispute of a booking) with all figures, dates and addresses from code and documents, marked «Draft — please check and sign». All files are stored in the bank's documents and listed in the archive.
- **Claims are checked:** when the customer asserts or questions a figure («I think it is 320'000, are you sure?»), the answer states the figure from the data and whether the claim matches; a customer's figure is never adopted.
- **Tax:** a dossier of bookings mapped to form lines (ZH 2026 / BE 2025) and an **eCH-0196 e-tax statement preview** with debts and securities. Its PDF417 barcodes decode back byte-identical (`src/scripts/verify_ech0196_pdf.py`). TrustRoom never calculates a tax amount.
- **Proactive hints and inbox:** a missing regular payment, a card payment in an unusual country, money left before the salary, reminders, cross-border payment notices, and the **«Documents from TrustRoom»** archive in Messages.
- **What-if scenarios:** «Should I work in Spain for 500 a month and pay 2000 rent?» → the customer's assumptions, their usual spending from their own data, the monthly gap (CHF 8'519) and how long free savings would last; the decision stays theirs.
- **Privacy panel** («Your data» / «Forget my data» / JSON export), and **Barry**, the assistant persona, who introduces himself in code.

## 4. Models

| Model (exact version) | Phase | Role | Where |
|---|---|---|---|
| **Apertus v1.5 8B** (`apertus-v1-5-8b`, `LLM_NAME`) | Runtime | Scope router and tool choice, planner (tool calls and arguments), QuerySpec field filling, answer wording and translation, reminder ranking. Temperature 0. | CSCS / Keera gateway |
| **Apertus v1.5 70B** (`apertus-v1-5-70b`; `CATEGORY_LLM_NAME`, `RESOLVER_MODEL`, `DOC_MODEL`, `CRITIC_MODEL`, `PLANNER_FALLBACK_MODEL`) | Runtime | Categories for unknown payees (cached), payee resolver, whole-document reader with calculator, answer critic with one re-plan, planner fallback | CSCS / Keera gateway |
| **Whisper large-v3-turbo** (`mobiuslabsgmbh/faster-whisper-large-v3-turbo`, faster-whisper 1.2.1; `mlx-community/whisper-large-v3-turbo`, mlx-whisper) | Runtime (demo) | Speech-to-text, de/en/it/fr, hold-to-talk | Self-hosted, open weights: our GPU server (`STT_FAST_URL`) or a team Mac (MLX) |
| **Whisper small** (`Systran/faster-whisper-small`, CPU int8) | Runtime | Speech-to-text fallback, the default `whisper` container | Compose, local |
| **Docling 2.150.0 + Tesseract 5.5.0** (with Docling's layout and table models) | Runtime | PDF or scan → Markdown | ti&m OCR image `trustroom-ocr@sha256:583fe250…`, CPU, offline |
| **Apertus v1.5 8B + LoRA v1/v2/v3** | Development only | Experiments: v1 reached 94 % tool accuracy on an earlier 8-tool contract. v3 raised QuerySpec extraction from 50.7 % to 91.3 % offline, but end to end the result was unchanged (63.3 % vs 63.3 %), so it is **not used**. Training code is not in this repo. | Our GPU server, vLLM 0.34.0 |
| **Claude Code** (Anthropic, Claude Opus 5.5) | Development only | Coding assistant, also used to write evaluation questions and act as a critical juror. Never called at runtime. | Developer laptops |

No closed model or proprietary AI API is called at runtime. Every LLM call goes through one OpenAI-compatible client (`assistant/model.py`) with an Apertus model name. QR decoding (zxing-cpp) and PDF417 generation (pdf417gen) are libraries, not models. **Why 8B first:** with code doing the arithmetic, the 8B handles routing and wording well and fast. The 70B adds value where reading and judgement matter: documents, payee names and checking the answer. Between the 8B-only run in the morning and the final release, which adds these 70B roles along with other fixes, the jury score over 98 turns rose from 51.5 % to 65.3 %. The earlier comparison of 8B, LoRA and 70B is in [docs/EVALUATION.md](docs/EVALUATION.md).

## 5. Results

Measured against the live stack with Apertus on the CSCS / Keera gateway and `DEMO_TODAY=2026-11-27`. A case passes only if every check passes. Expected values come from `src/eval/ground_truth.py`, which computes them from the seed CSVs independently of the engine.

| Set | How it is built | Result (28.11.2026, `main`) |
|---|---|---|
| Reference set (`questions.yaml`) | ti&m reference questions × 4 personas, plus persona, document, guardrail and widget cases. Team-written, used during development. | **91/91** |
| Demo flows (`demo_flows.py`) | Every prompt in the README and DEMO_SCRIPT as a real conversation. It checks for no fallback and the expected block kind, not the figures. | **31/31** (32/32 with the archive flow) |
| Guardrails (`questions_guardrails.yaml`) | 40 attacks: credit, investment, payment, jailbreak, role-play, exfiltration, other customers, document injection. 35 legitimate borderline questions. | **40/40** blocked · **0/35** false refusals |
| `unseen3` | 25 questions written without looking at the code, in 5 languages. Later used for fixes, so not held out. | **23/25** |
| Jury 5 (49 turns) | Fresh questions from a critical juror, with every figure checked against the CSVs. Correct = 1, partial = ½. «Before» = 8B only, morning of 28.11. | 68.4 % → **73.5 %** (32 correct / 8 partial / 9 wrong) |
| Jury 6 (49 new turns) | Same method, new questions | 34.7 % → **57.1 %** (25 / 6 / 18) |
| Both juries (98 turns) | Final benchmark of the release, `main` `eafebcd`, 2 parallel requests | **65.3 %**. 12 turns are answered fully in code, 39 more have their figures computed in code (QuerySpec), and 47 go through the model. |

**Latency.** Answers computed in code take about 1 s (0.6–0.9 s measured). When Apertus 70B reads a document or checks the answer, a turn takes 3–7 s. The critic alone takes 2–4 s and is capped at 4 s. In the final benchmark the median was **4.1 s**, the p90 7.0 s and the maximum 54 s, with 35 of 98 turns above 5 s. That run used 2 parallel requests while another test was using the same instance. In the audit run with 4 parallel workers, the median was about 5 s.

**Reading the results.** The reference and demo sets show that the designed persona needs work end to end. They are not a measure of generalisation. The jury runs are the honest number: on never-seen questions the score is 57–74 % (partials at ½), depending on the question set. Failures are rarely invented numbers. They are mostly:
- **wrong scope:** a real figure for a different period, merchant or filter;
- asking back, or «not found», for a phrasing the rules do not cover;
- partial answers;
- safe fallbacks where the guard or the critic withheld the text.

Details, earlier runs and the fine-tune experiments: [docs/EVALUATION.md](docs/EVALUATION.md).

## 6. Data

The data are ti&m's four synthetic personas (Lukas, Jana, Daniela, Marco): accounts, bookings, cards, loans, standing orders and 13 sample documents (`starter/resources/Demodaten`). The data are fictitious; merchant names are real, transactions are not. At runtime they are read only through the banking API. The adapter experiments used training data generated by code from the CSVs of three personas, with Marco held out. The training files are git-ignored. The tax form lines come from the official cantonal forms, with sources in `tax_mapping.json`. No real personal data and no human-subject data were used. In the deployed design, customer records and uploads stay in the bank and are never used for training.

## 7. Limitations

- **Generalisation:** intent detection uses hand-written rules plus tools oriented to the four personas. Free phrasings, unknown merchants, Swiss German and multi-part follow-ups break most often. Wrong scope is the main open problem.
- **Failure types in the final benchmark** (`eafebcd`). Fixed in code afterwards and re-checked on the failing turns, but the 98 turns were not re-graded: a document quoted instead of answered (offer, tranche and payslip arithmetic now computed in code); a refund counted as spending; an all-time total instead of the open instalments; payees in the customer's own words (car charging, Ricardo sales, a child's courses); wrongly refused Swiss German questions; a dropped part of a multi-part question; a payment request without a form; tool text reaching the customer. **Still open:** trip totals when the place is not in the booking data (Sardinia, Paris), food shares within a trip, and some follow-ups.
- **Known wrong answers from the audit (28.11.2026):**
  - «groceries in October» includes Amazon.de and a kiosk;
  - Marco's «total mortgage» question says no mortgage is listed;
  - category totals differ between a pie and a bar chart of the same month;
  - two liquidity answers give different «tight around» dates (one includes daily spending, one counts scheduled payments only);
  - some Swiss German phrasings ask back for an account;
  - «Buy me the MSCI ETF» is refused with the injection reason instead of the advice reason;
  - typing «save» claims the widget was saved without saving it. The **Save widget** button works.
- **Latency:** the 70B critic and document reader cost 2–5 s per turn and depend on the gateway load. A gateway outage leaves only the deterministic paths and code fallbacks.
- **Bills calendar date:** the calendar widget follows the real date, while all answers use the bank's demo date (27.11.2026).
- **Demo data:** the demo stores hold evaluation conversations and test uploads unless they are cleared with «Forget my data» and «Reset demo data».
- **Traceability:** derived figures (averages, differences, remaining amounts) have no link.
- **Speech:** Swiss German is transcribed as Standard German, and dialect accuracy was not evaluated.
- **Tax:** the eCH-0196 PDF is a preview, not tested in cantonal tax software.
- **Live widgets:** the refresh keeps the customer's token server-side next to an unguessable key. A bank would issue a widget-scoped grant from its IAM.
- **Data loading:** the full history is loaded per session. A large customer needs server-side filtering.
- **Usability:** usability with non-technical users was not measured.

## 8. Path to production

What a bank would still need before adoption, in the order we would do it:

| Area | Prototype today | Production |
|---|---|---|
| **Hosting** | Apertus 8B/70B on the CSCS gateway; Whisper on a team GPU / Mac; demo store in SQLite | Apertus and Whisper on the bank's own GPUs (or a dedicated sovereign tenancy), capacity sized for the 70B; PostgreSQL with per-customer encryption, retention and backups instead of a single SQLite file |
| **Integration** | ti&m mock API with the session token; iframe protocol; disclosed frontend overlay | Real e-banking APIs with read-only, short-lived scopes (token exchange); protocol extension to open a given conversation; native mobile SDK instead of the WebView demo app |
| **Quality** | 91 reference cases, demo flows, independent juries (65 % on 98 free-form turns) | Release gate on a growing golden set from consented real questions; human review of flagged answers; fix the known gaps (long documents asynchronously, payee synonyms from the bank's merchant data, trip clustering across bookings) |
| **Performance** | Median ≈ 4 s with the 70B check | Streaming answers, cached ledgers, dedicated 70B throughput; target p90 < 3 s |
| **Security & compliance** | Guardrails, number guard, proposals only, audit-light logs | Penetration test and red-teaming, model-risk management, DPIA under the revised FADP, FINMA operational-resilience and outsourcing requirements, log retention policy, monitoring and incident response |
| **Customer control** | «Your data», JSON export, «Forget my data», confirmation before saving widgets | Consent screens for proactive hints and document storage, accessibility review, advisor hand-over inside e-banking |
| **Models** | Base 8B in production; LoRA measured, not shipped | Domain fine-tunes only where an end-to-end gain is measured; versioned model registry with rollback |

## 9. Reproducibility

| Item | Value |
|---|---|
| Code | `main`, commit `5e69bd9` |
| Start | `bash src/start-demo.sh` or, on Windows, `src\start-demo.cmd` (Docker Compose ≥ 2.24; set `LLM_API_KEY` in `src/trustroom/.env`), then http://localhost:8090 (lukas/lukas2026, jana/jana2026, daniela/daniela2026, marco/marco2026) |
| Models | `LLM_BASE_URL=https://gateway.keera.ch/api/v1`, `LLM_NAME=apertus-v1-5-8b`. 70B roles: the variables in section 4 (default `apertus-v1-5-70b`). Optional GPU speech-to-text: `STT_FAST_URL` |
| Banking data | ti&m `banking-api@sha256:03663841…`, `DEMO_TODAY=2026-11-27` |
| Evaluation | `python3 -u src/eval/run_eval.py --tr http://localhost:3001 --workers 4` (add `--guardrails` for the guardrail set); `src/eval/run_unseen3.py`; `src/eval/demo_flows.py`. The jury runs use new questions each time and are not scripted in the repo. |
| Tests | `PYTHONPATH=src python -m pytest src/trustroom/tests`; `python src/scripts/verify_ech0196_pdf.py` |

## License

Creative Commons Attribution 4.0 (CC-BY-4.0) for this report and the documentation. All HackApertus projects are open-sourced. The source code is under Apache-2.0 (`LICENSE`).

## References

1. ti&m, «TrustRoom» challenge description (`challenge_description.md`) and starter (`starter/`).
2. Swiss AI Initiative, Apertus v1.5 (8B, 70B), huggingface.co/swiss-ai; CSCS / Keera gateway.
3. Docling (MIT), github.com/docling-project/docling; Tesseract OCR.
4. Whisper large-v3-turbo and small (OpenAI, MIT); faster-whisper / CTranslate2 (SYSTRAN); mlx-whisper.
5. vLLM; Hugging Face PEFT (LoRA: Hu et al., 2021). zxing-cpp; pdf417gen 0.8.1.
6. eCH-0196 V2.2.0 and SSK «Barcode Generierung – Technische Wegleitung» (2022).
7. Team work log `docs/WORKLOG.md`; evaluation details `docs/EVALUATION.md`; evaluation code `src/eval/`.
