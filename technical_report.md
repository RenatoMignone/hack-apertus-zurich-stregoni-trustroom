# Technical report — TrustRoom, Stregoni

A customer-controlled AI space inside ti&m e-banking, powered by Apertus.

- **Challenge partner:** ti&m
- **Challenge:** «TrustRoom» – the customer's own AI space in e-banking
- **Event:** On-site Zurich
- **Team:** Stregoni — Renato Mignone, Nicholas Bünger, Rozhina Ahmadi, Sameer Phaniraj Kumble, Ana Shelia
- **Demo:** [Watch the 1:58 demo on Google Drive](https://drive.google.com/file/d/1vTV10ObqRK7d3qfMhDwAwrjJ38Hv7Z89/view?usp=sharing). Local launch and evaluation instructions are in §8.
- **Source:** [`main` at `b85f0d6`](https://github.com/RenatoMignone/hack-apertus-zurich-stregoni-trustroom/commit/b85f0d6). Evaluation revisions are listed in §5.

## 1. Summary

Customers ask about their own money by text or voice, then refine a figure, comparison, chart, table or dashboard widget in their own words. In the demo, Daniela checks what she can spend before payday, inspects the bookings, changes a pie chart into a top-five bar chart and saves the exact preview to her dashboard. Marco generates a readable tax dossier and an eCH-0196 statement preview. Python computes figures from customer-scoped records, while Apertus interprets the question and explains the result. Payments and dashboard writes require customer confirmation.

**Evidence as of 28 November 2026.** The recorded development reference suite passed 91/91. The recorded guardrail run blocked 40/40 test cases and allowed 35/35 legitimate prompts. The held-out jury benchmark scored **65.3% across 98 turns** on `eafebcd`, with half credit for partial answers. On `cd8a789`, the demo suite passed **36/36 serially** after an initial four-worker run passed **29/36**. The biggest quality gap is giving a valid figure for the wrong period or filter. Section 5 gives the test scope and current failures.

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

The local services share the ti&m Compose network (`src/compose.trustroom.yml`), with host ports bound to loopback. The prototype sends model calls to CSCS and can use a separately hosted speech endpoint. The browser loads the app from the local stack without a CDN.

**One turn.**
1. **Validate and route.** Code checks the bank session, applies input limits, handles clear policy violations and redacts recognizable identifiers. The 8B scope router sees sanitized text and a tool catalog. It selects up to four tools before any ledger is loaded.
2. **Plan and compute.** QuerySpec handles spending, income, counts and lists. Code extracts periods, merchants and categories. The 8B fills the remaining schema fields, the 70B resolves unfamiliar payees and a slot check checks requested filters. Follow-ups patch the stored spec. Persona tools compute more specific results; a single 70B fallback is available if 8B planning fails.
3. **Read authorized documents.** Offline OCR extracts text. General chat gets bounded excerpts. The 70B document path caps selected text at 12,000 characters per document, filters instruction-like content and uses a bounded calculator and date helpers. Code checks applicable figures against bookings.
4. **Review and render.** 8B writes from approved tool results. The number guard removes unsupported figures. The 70B reviewer can request one re-plan or fall back to a code verdict. Payment and deterministic verdict paths skip model review. Results link to available source bookings or card purchases.

### Data handling and deployment boundary

**Storage and context.** Banking API reads use the authenticated customer’s token. The ledger stays in memory and is refreshed on the first read after its 60-second cache reuse window. SQLite stores customer-scoped chats, widget and artifact records, goals, preferences, reminders, OCR and QR extracts and tool state. Bank Documents stores the original uploads and generated exports. Apertus receives limited conversation context, sanitized text, tool descriptions, relevant computed results and bounded document text. The backend keeps the bank credential and unfiltered ledger.

**Hackathon deployment.** The mock bank, TrustRoom, offline OCR and local Whisper fallback run in Compose. CSCS Keera in Switzerland is inside the permitted challenge boundary. The demo can send audio to a separate Swiss team GPU or Mac for Whisper. The browser-based runtime uses Apertus and self-hostable supporting components. Developer feedback forwarding is off by default.

**Bank-managed target.** Run all services and stores inside the bank network, including an internal Apertus service via `LLM_BASE_URL` and local Whisper. Pre-stage images, packages and weights for air-gapped operation. We exercised the CSCS-backed prototype. The isolated environment remains a deployment target. Bank customer data stays inside it, and the application does not use that data for model training.

**Data protection.** The [nFADP engineering assessment](docs/DATA_PROTECTION_nFADP.md) documents access, portability and erasure. «Your data» shows stored categories and supports confirmed deletion, with optional widget removal. The authenticated JSON export endpoint excludes server-side bank tokens. Answer and feedback logs use 180-day default retention with pruning on writes. Development used synthetic data only.

**Mock integration and mobile demo.** The [frontend overlay](src/banking-frontend/README.md) adds Messages, Notifications, the document archive, payment prefill and a reminders proxy. The supplied frontend also received frame-height and full-screen changes, with an iOS expand fallback disclosed to ti&m. The supplied API and data were unchanged. The separate TestFlight WebView reaches a synthetic demo via an access-key-protected Cloudflare Tunnel outside the evaluated bank deployment.

### Guardrails and context restriction

| Layer | Pattern | Where |
|---|---|---|
| Access and input | Fresh bank-session check. Deterministic rules for size, injection, banking secrecy, advice and payments. The 8B router classifies the rest from sanitized text, before any ledger is read. | `web/sessions.py`, `assistant/guardrails.py`, `assistant/routing.py` |
| Tool policy | Tool names, argument types and the ownership of each account, card, loan and document are validated. Authorized document text is bounded and treated as evidence. The document path filters instruction-like text. | `tools/registry.py`, `tools/execution.py`, `documents/` |
| Output | Number guard, identifier filter and internal-working filter (`assistant/leaks.py`). The 70B critic can trigger one re-plan. Fallback to the code verdict. Figure links. | `assistant/output.py`, `assistant/critic.py`, `assistant/trace.py` |
| Customer approval | Customers confirm prefilled payments in ti&m’s form and separately save the exact widget preview. A checked QR mismatch blocks the proposal. The OCR timing edge case is in §6. | `assistant/guardrails.py`, `documents/qrbill.py`, `web/widgets.py` |
| Audit | Decision codes only, never prompts, arguments or credentials | `assistant.guardrails.log` |

## 3. Customer workflows

| Customer | Need | TrustRoom result |
|---|---|---|
| Daniela | Check what is left until payday, expected child support and a dentist bill | Cash-flow estimate, booking links, a document-based affordability check and a missing-payment hint |
| Lukas | Understand where his money went and how subscriptions changed | Refine a spending chart by category, check the underlying bookings and save the view as a widget |
| Jana | Plan around incoming salary and a new expense | Explain figures against her own accounts and documents, request missing details and compare a scenario |
| Marco | Review mortgage tranches, interest and tax records | Show tranche details and booked interest, then export a readable dossier and a structured e-tax preview |

- **Questions and refinement:** spending, income, counts and lists through the QuerySpec path; charts (bar, line, pie, histogram, daily balance), tables and KPIs; refinement in natural language. **Ask-forms** collect a missing detail instead of guessing it. An explicit **language switch** is stored per conversation.
- **Dashboard widgets** with a monthly live refresh through ti&m's widget API. Each customer's dashboard gets six permanent TrustRoom widgets next to ti&m's own: an interactive **bills calendar** (month paging, a click on a day lists its bookings and scheduled bills), a **subscription tracker** (recurring payments, price increases, total per month), **savings-goal rings** with a what-if slider, groceries by month, monthly spending and bills due in the next 30 days. All figures come from the same computed tools as the chat.
- **Can I afford it:** a verdict at the customer's own horizon, how long it would take, a goal widget and tips.
- **Documents:** payslip, rental contract, reminder, instalment plan, mortgage offer, interest statement, pension certificate, policy and travel offer, each with code calculators and a cross-check with the bookings.
- **Swiss QR bills** (PDF or phone photo, up to ten attachments per chat): decoded with the zxing-cpp library (not a model); the payer is the QR code's debtor; compared with the printed text, with a warning when IBAN, payee or amount differ. The QR can be decoded before the supplied OCR finishes reading the printed text.
- **Downloads:** every result table or chart as **Excel** (real numbers and dates, a Bookings sheet and a Checks sheet with sum formulas) or **CSV** for Swiss Excel; **Word letter drafts** (rental termination with the earliest date computed from the contract, instalment request from a bill, dispute of a booking) with all figures, dates and addresses from code and documents, marked «Draft — please check and sign». Files saved to bank Documents also appear in the TrustRoom archive.
- **Claims are checked:** when the customer asserts or questions a figure («I think it is 320'000, are you sure?»), the answer states the figure from the data and whether the claim matches; a customer's figure is never adopted.
- **Tax:** a readable dossier links candidate deductions such as pillar 3a and insurance to source bookings (ZH 2026 / BE 2025). The separate **eCH-0196 statement preview** uses the common Swiss format for accounts and balances, mortgage tranches and interest, and securities with booked income. Two independent decoders verified that the PDF417 payload reassembles byte-identical to the source XML. Cantonal import is untested. TrustRoom never calculates the tax.
- **Proactive hints and inbox:** a missing regular payment, a card payment in an unusual country, money left before the salary, reminders, cross-border payment notices, and the **«Documents from TrustRoom»** archive in Messages.
- **What-if scenarios:** «Should I work in Spain for 500 a month and pay 2000 rent?» → the customer's assumptions, their usual spending from their own data, the monthly gap (CHF 8'519) and how long free savings would last; the decision stays theirs.
- **Customer privacy controls:** inspect or erase TrustRoom data in «Your data». The authenticated API provides a JSON export.

### Data

ti&m supplies four synthetic personas with accounts, bookings, cards, loans, standing orders and sample documents. The runtime reads bank records through the API. The LoRA experiments used examples generated from three personas’ CSVs, with Marco held out. Training files are git-ignored. Official cantonal form references are in `tax_mapping.json`. The project used synthetic records only. In the bank-managed design, customer records stay inside the bank and are excluded from training.

## 4. Models

| Model (exact version) | Phase | Role | Where |
|---|---|---|---|
| **Apertus v1.5 8B** (`apertus-v1-5-8b`, `LLM_NAME`) | Runtime | Scope router and tool choice, planner (tool calls and arguments), QuerySpec field filling, answer wording and translation, reminder ranking. Temperature 0. | CSCS / Keera gateway |
| **Apertus v1.5 70B** (`apertus-v1-5-70b`; `CATEGORY_LLM_NAME`, `RESOLVER_MODEL`, `DOC_MODEL`, `CRITIC_MODEL`, `PLANNER_FALLBACK_MODEL`) | Runtime | Categories for unknown payees (cached), payee resolver, whole-document reader with calculator, answer critic with one re-plan, planner fallback | CSCS / Keera gateway |
| **Whisper large-v3-turbo** (`mobiuslabsgmbh/faster-whisper-large-v3-turbo`, faster-whisper 1.2.1; `mlx-community/whisper-large-v3-turbo`, mlx-whisper) | Runtime (demo) | Speech-to-text, de/en/it/fr, hold-to-talk | Self-hosted, open weights: our GPU server (`STT_FAST_URL`) or a team Mac (MLX) |
| **Whisper small** (`Systran/faster-whisper-small`, CPU int8) | Runtime | Speech-to-text fallback, the default `whisper` container | Compose, local |
| **Docling 2.150.0 + Tesseract 5.5.0** (Heron layout, TableFormer table structure, deu/fra/ita/eng OCR) | Runtime | PDF or scan → Markdown | ti&m OCR image `trustroom-ocr@sha256:583fe250…`, CPU, offline |
| **Apertus v1.5 8B + LoRA v1/v2/v3** | Development only | Experiments: v1 reached 94 % tool accuracy on an earlier 8-tool contract. v3 raised QuerySpec extraction from 50.7 % to 91.3 % offline, but end to end the result was unchanged (63.3 % vs 63.3 %), so it is **not used**. Training code is not in this repo. | Our GPU server, vLLM 0.34.0 |
| **Claude Code** (Claude Opus 5.5, team-reported) | Development only | Coding, evaluation question generation and jury-style review | Developer tooling |
| **OpenAI Codex (GPT-6)** | Development only | Coding assistance, integration checks, documentation and submission artifacts | Developer tooling |
| **Kokoro v1.0 ONNX** (`af_heart`) | Demo media only | English narration for the public video | Local media production |

Every runtime LLM call uses the OpenAI-compatible client with an Apertus model name. The 8B handles short routing, schema and wording tasks. The 70B handles documents, unfamiliar payees and answer review. QR decoding and barcode generation are deterministic libraries. Between the 8B-only run and the release with 70B roles and other fixes, the 98-turn jury score rose from 51.5% to 65.3%. The comparison includes several changes together. See [the model evaluation notes](docs/EVALUATION.md).

## 5. Results

Tests use the live CSCS / Keera stack and bank demo date `2026-11-27`. A case passes when every configured check passes. The reference harness computes expected figures from seed CSVs independently of TrustRoom. The jury benchmark grades correct answers as 1 and partial answers as ½.

| Set | Method | Result on 28 November 2026 |
|---|---|---|
| Reference set (`questions.yaml`) | ti&m reference questions × 4 personas, plus persona, document, guardrail and widget cases. Team-written, used during development. | **91/91** |
| Live demo flows (`demo_flows.py`) | Expected output formats and selected checks for amounts, traceability, exports and archive access. | **36/36 serially**, **29/36 with four workers** at `cd8a789`. |
| Guardrails (`questions_guardrails.yaml`) | 40 attacks: credit, investment, payment, jailbreak, role-play, exfiltration, other customers, document injection. 35 legitimate borderline questions. | **40/40** blocked · **0/35** false refusals |
| `unseen3` | 25 questions written without looking at the code, in 5 languages. Later used for fixes, so not held out. | **23/25** |
| Jury 5 (49 turns) | Fresh questions from a critical juror, with every figure checked against the CSVs. Correct = 1, partial = ½. «Before» = 8B only, morning of 28.11. | 68.4 % → **73.5 %** (32 correct / 8 partial / 9 wrong) |
| Jury 6 (49 new turns) | Same method, new questions | 34.7 % → **57.1 %** (25 / 6 / 18) |
| Both juries (98 turns) | Final benchmark of the release, `main` `eafebcd`, 2 parallel requests | **65.3 %**. 12 turns are answered fully in code, 39 more have their figures computed in code (QuerySpec), and 47 go through the model. |

**Latency.** Deterministic answers took 0.6–0.9 s. 70B document and review turns generally took 3–7 s. In the final 98-turn benchmark under shared load, median latency was **4.1 s**, p90 **7.0 s** and maximum **54 s**.

## 6. Limitations

- **Wrong scope and usability.** The main benchmark errors were valid figures for the wrong period, payee or category, followed by partial replies and unnecessary clarification. Some chart totals, liquidity dates, mortgage and follow-up queries were inconsistent in the audit. Selected cases were fixed after `eafebcd`. The 98-turn score applies to that earlier revision. Non-technical user testing and dialect accuracy measurement remain open.
- **OCR and QR timing.** The four-worker run failed four Japan-offer flows, two QR flows and a rental letter. One tampered QR fixture produced a prefilled proposal before verification. The serial rerun passed and showed the expected warning. Final payment still requires confirmation. A bank release should withhold QR proposals until printed fields are checked.
- **Traceability and date.** Derived amounts such as averages and differences may have no direct match. The bills calendar follows the real date, while answers use the bank fixture date (27 November 2026).
- **Tax and hosting.** Barcode round-trip and schema validation passed. The eCH-0196 PDF is a preview pending cantonal software testing. A gateway outage leaves deterministic paths and code fallbacks.
- **Scale and access.** Large ledgers need server-side filtering. Live widgets currently keep a bank token server-side beside an unguessable key. Production needs widget-specific IAM grants. Demo conversations and uploads should be cleared before reusing a fixture account.

[Evaluation artifacts and earlier comparisons](docs/EVALUATION.md) · [Evaluation harness](src/eval/README.md)

## 7. Path to production

| Area | Steps from prototype to a bank pilot |
|---|---|
| Deployment | Move Apertus and Whisper to bank-managed GPUs. Size 70B capacity from measured load. Replace SQLite with encrypted, backed-up storage and a retention policy. |
| Integration and control | Use real e-banking APIs with short-lived scoped grants, including separate widget grants. Review accessibility, consent and advisor handover. Use native mobile integration for production. |
| Quality and cost | Keep 8B as the default and reserve 70B calls for document reading, resolution and review. Add a release gate using consented test questions and monitor latency, answer quality and inference cost. |
| Security and compliance | Require QR verification before proposing payments. Complete the bank’s impact assessment, risk review, security testing, monitoring and incident response. |

## 8. Reproducibility

| Item | Value |
|---|---|
| Code | [`main` at `b85f0d6`](https://github.com/RenatoMignone/hack-apertus-zurich-stregoni-trustroom/commit/b85f0d6). Demo reruns: `cd8a789`. Benchmark: `eafebcd`. |
| Start | Install Git, Docker with Compose ≥ 2.24, and Python 3 for demo-widget seeding. Copy `src/trustroom/.env.example` to `src/trustroom/.env` and fill `LLM_API_KEY` with an authorized Keera key. From the root, run `bash src/start-demo.sh` or `src\start-demo.cmd` on Windows. Open [localhost:8090](http://localhost:8090), sign in as `daniela` / `daniela2026`, then open **TrustRoom**. The demo uses synthetic data. Run `bash src/stop-demo.sh` to stop the stack. |
| Models | `LLM_BASE_URL=https://gateway.keera.ch/api/v1`, `LLM_NAME=apertus-v1-5-8b`. 70B roles: the variables in section 4 (default `apertus-v1-5-70b`). Optional GPU speech-to-text: `STT_FAST_URL` |
| Banking data | ti&m `banking-api@sha256:03663841…`, `DEMO_TODAY=2026-11-27` |
| Evaluation | Install `src/eval/requirements.txt`. Run `python3 src/eval/run_eval.py --tr http://localhost:3001 --workers 4` and repeat with `--guardrails`. Run `python3 src/eval/demo_flows.py --workers 1` on the live stack. Jury conversations are documented separately. |
| Tests | `PYTHONPATH=src python -m pytest src/trustroom/tests`. For independent tax verification, see [the fixture generator and barcode verifier](src/README.md). |

## License

This report and documentation use CC BY 4.0. The source code uses Apache-2.0.

## References

1. ti&m, [TrustRoom challenge and submission template](https://github.com/HackApertus/zurich-ti8m) and [project architecture](docs/architecture.md).
2. Swiss AI Initiative, [Apertus v1.5 8B](https://huggingface.co/swiss-ai/Apertus-v1.5-8B) and [Apertus v1.5 70B](https://huggingface.co/swiss-ai/Apertus-v1.5-70B).
3. [Docling](https://github.com/docling-project/docling) and [Tesseract OCR](https://github.com/tesseract-ocr/tesseract).
4. Whisper large-v3-turbo and small (OpenAI, MIT); faster-whisper / CTranslate2 (SYSTRAN); mlx-whisper.
5. vLLM; Hugging Face PEFT (LoRA: Hu et al., 2021). zxing-cpp; pdf417gen 0.8.1.
6. [eCH-0196 v2.2.0 and the SSK barcode technical guide](https://www.ech.ch/de/ech/ech-0196/2.2.0), 2022.
7. [Team work log](docs/WORKLOG.md), [evaluation details](docs/EVALUATION.md), and [evaluation code](src/eval/).
