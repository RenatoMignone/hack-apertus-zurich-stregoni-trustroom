# Technical report — TrustRoom, Stregoni

A deeper write-up than the README: what we built, how it works, and what the numbers say.

- **Challenge partner:** ti&m
- **Challenge:** «TrustRoom» – the customer's own AI space in e-banking
- **Event:** On-site Zurich
- **Team:** Stregoni — Renato Mignone, Nicholas Bünger, Rozhina Ahmadi, Sameer Phaniraj Kumble, Ana Shelia
- **Demo:** local Docker stack (`bash src/start-demo.sh`), script and shot list in [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md); the 14 scripted flows pass `src/eval/demo_flows.py` (section 3.5)
- **Code:** `main`, commit `1031518` (27.11.2026, 23:39)

## 1. Summary

Customers can ask about their own money and get a figure, a comparison, a chart or a dashboard preview. Every figure is computed in Python from the authenticated customer's banking records (or read from a document the customer attached); Apertus understands the question, fills structured queries and words the answer. Figures in the text are clickable to the bookings and card purchases behind them. Payments are only ever proposed (a prefilled e-banking form), and a dashboard widget is saved only by a separate customer click. [Request workflow](README.md#what-happens-when-a-customer-sends-a-prompt)

**What runs.** Live answers come from **Apertus v1.5 8B** on the CSCS Keera gateway (`apertus-v1-5-8b`). **Apertus v1.5 70B** categorises payees the keyword rules do not know (`banking/categorizer.py`). Our LoRA adapter (v1 trained 27.11.2026; a v2 is training overnight on the team's GPU server) is **not** the default runtime: it is an option behind the same OpenAI-compatible interface.

**How well it works (details and dates in [3.5](#35-results)).** On the team-written reference set the current code passes 91/91 and 47/50 paraphrases; these sets were used during development. **On questions never seen during development, roughly 35–45 % of answers are fully correct** (four independent «jury» runs with new questions each time: 37 %, 18 %, 42 %, 36 %). The system is built to fail safe: no invented figures (number guard), no executed payments, no investment, credit or mortgage advice. The main open problem is **wrong-scope answers**: a correct, traceable figure for a different period or filter than the one asked. The 94 % tool accuracy and 43/43 · 28/28 results in [3.4](#34-earlier-evaluations-adapter-and-earlier-revisions) were measured on earlier revisions and on the adapter; they do not describe the running system.

## 2. Architecture

[Architecture diagram](docs/architecture.md) · [Request workflow](README.md#what-happens-when-a-customer-sends-a-prompt)

```
browser ── ti&m e-banking (:8090) ──iframe──► trustroom (our container, :3001, FastAPI)
                                               ├─► banking-api (:8000, ti&m)  customer data, token-scoped
                                               ├─► ocr (:8002, ti&m)          uploaded documents → Markdown
                                               ├─► Apertus v1.5 8B (CSCS)    scope, QuerySpec filling, tool choice, wording, review
                                               ├─► Apertus v1.5 70B (CSCS)   categories of unknown payees (cached)
                                               ├─► Whisper large-v3-turbo    voice (optional, self-hosted)
                                               └─► SQLite volume /data        conversations, goals, widgets, tool calls
```

| Component | Runs where | Role |
|---|---|---|
| `trustroom` (`src/Dockerfile.trustroom`, python:3.12-slim) | Container in ti&m's Compose network (`src/compose.trustroom.yml`). All ports are bound to 127.0.0.1. | Chat API, tools, guardrails, PDF export, widget refresh, page served in the e-banking iframe |
| `banking/ledger.py` | in `trustroom` | Builds the customer ledger on each load from the banking API (`/customer /accounts /bookings /cards /upcoming-payments /standing-orders /loans`), cached for 60 s per token. Card purchases replace card settlements so categories are real merchants. Own transfers are flagged. Raw bookings are never stored. |
| `banking/analytics.py`, `tools/` | in `trustroom` | A catalogue of calculation tools. Sums use integer centimes. Every figure carries booking IDs, plus a pre-computed «verdict» (date and amount) that the model must state. |
| `documents/uploads.py`, `documents/analysis.py` | TrustRoom, banking API and local OCR | Validate the session and file, extract text with ti&m OCR, and store the original in e-banking. Cache up to 40,000 OCR characters per file. Up to four selected documents supply bounded excerpts as untrusted evidence, while banking tools stay available for cross-checking. |
| `tax/` | in `trustroom` | Tax dossier: bookings → form lines (ZH 2026 / BE 2025, `tax_mapping.json`). **No tax is ever calculated.** PDF export and an eCH-0196 e-tax-statement preview with Macro PDF417 barcodes, decoded back byte-identical by two independent decoders (`src/scripts/verify_ech0196_pdf.py`). |
| `persistence/store.py`, `persistence/calls.py` | SQLite file on the `/data` volume | What the customer decided or asked for: conversations, artifacts, goals, category fixes, tax confirmations, pinned widgets, and tool calls (for refine and live widgets). Keyed by customer ID. |
| `web/static/index.html` | Browser (iframe) | Chat, charts (no external CDN), «Show transactions», Refine, Pin, history, hold-to-talk voice |

**Request pipeline (one turn).**

1. **Deterministic input guardrail** (`assistant/guardrails.py`): session check with the bank, size limits, identifier redaction, obvious injection, other customers' data, credentials, payment instructions, known advice cases.
2. **Semantic scope router** (`assistant/routing.py`, 8B, temperature 0): in or out of scope, and up to four candidate tools from the catalogue. No ledger is loaded before this decision.
3. **QuerySpec path** for spending, income, count and list questions (`assistant/query.py`): code extracts periods, the customer's own merchant names, categories and direction; one 8B call fills the remaining fields of the same JSON schema; code wins on every field it detected. The spec is executed in code over the ledger. A **slot check** makes sure every merchant, category and period named in the question is applied; if nothing matches, the answer says what was not found instead of returning a total of everything. The last spec is stored per conversation, so a follow-up («and last year?», «only Coop», «as a chart») patches only the slots it names.
4. **Computed tools** for the persona needs (`tools/`, `banking/analytics.py`): salary and income, rent, child support, bills due, «can I afford», mortgage tranches and interest, documents. Arguments are checked against the customer's own accounts, cards and loans.
5. **Answer wording** by the 8B from the tool results.
6. **Number guard** (`assistant/output.guard`): every figure in the text must come from a tool result or from the customer's own attached document; any other figure is removed.
7. **Review**: `output.review_needed` decides whether the 8B reviewer (`output.output_allowed`, no tools, temperature 0) checks the draft (a removed number, a deterministic flag, an empty answer, an answer from a document).
8. **Fallback**: if review fails or cannot run, the reply is a code-computed template (`output.computed_template`, tool verdicts); OCR and conversation text never supply fallback wording.

**Traceability.** `assistant/trace.figure_links` links each CHF figure in the final text to the booking or card IDs it came from when an equal value with IDs exists (a link is never invented); card purchases are listed separately with a link to that month's card statement. `/api/evidence` resolves the IDs for the «Show transactions» panel; `/api/trace` returns the trace of an answer.

**Documents.** ti&m's OCR (Docling/Tesseract) → document type checks (`documents/analysis.py`: payslip, rental contract, reminder, instalment plan, renewal/mortgage offer, interest statement, pension certificate, policy, travel offer) → «ask the document» passages for other questions (`documents/ask.py`) → deterministic calculators: notice date, pension by age, instalments, rate scenarios, cancellation scale. Document figures are cross-checked with the bookings.

**Payments** are proposals only: a prefilled ti&m payment form that the customer checks and confirms in e-banking. **Speech** is transcribed by Whisper large-v3-turbo (open weights), self-hosted on our own GPU server in Switzerland for the demo (in production: the bank's own GPU); a CPU container (Whisper small) is the local fallback. Transcripts that only repeat the vocabulary hint list are dropped and the customer is asked to repeat.

**In-bank reminders and payment notices.** A disclosed build overlay activates the mock frontend’s Messages inbox and Notifications dropdown. A separate Apertus v1.5 8B call ranks anonymous recurrence and timing features. Code supplies the message text and evidence links. Customers can dismiss suggestions or save dated reminders. The inbox also shows customer-confirmed one-off payments with a destination IBAN outside Switzerland, using the status returned by the banking API. [Frontend integration and changed files](src/banking-frontend/README.md)

**Data flow of one turn.** TrustRoom validates the bank session, filters recognizable identifiers and uses Apertus to classify scope and select tools. The backend checks the selected tools and arguments against the current bank session. Short approved tool results go to Apertus, while result blocks retain evidence links for the UI. The server checks numbers and structured blocks. When the policy in `output.review_needed` asks for it (a number was removed, a deterministic flag fired, the answer is empty or was written from an uploaded document), Apertus reviews the wording without tools or web access; text written by code is never sent to the reviewer. Payment proposals go to the e-banking review screen. The user clicks Save to apply a server-stored dashboard preview.

### Guardrails and context restriction

| Layer | Pattern | Where |
|---|---|---|
| **Access and input** | Fresh session check with the bank. Deterministic checks handle size, obvious injection, banking secrecy, known advice cases and explicit payment proposals. The existing Apertus router classifies remaining requests using sanitized text and the tool catalogue before ledger retrieval. | `web/sessions.py`, `assistant/guardrails.py`, `assistant/routing.py` |
| **Tool policy and retrieval** | The backend validates tool names, argument types and account, card, loan and customer ownership. Documents are read through the customer's local OCR store, selected attachment IDs are matched exactly, and the model sees filtered excerpts and verified tool results. | `tools/registry.py`, `tools/execution.py`, `documents/uploads.py` |
| **Output** | Code removes unsupported numbers and recognizable identifiers (`output.guard`). Apertus 8B reviews free-form model text with no tools or web access (`output.output_allowed`, one word OK/VIOLATION, temperature 0), whenever `output.review_needed` asks for it: a removed number, a deterministic flag (claimed execution, credit, investment or mortgage advice, instruction-like text, other customers, foreign IBAN), an empty answer, or any answer written from an uploaded document. Every CHF figure in the final text is linked to the booking or card IDs it came from when an equal value exists in the blocks or tool results (`assistant/trace.figure_links`, `banking/trace.items`); a link is never invented. If it rejects the draft or cannot verify it, the app falls back to a banking tool verdict or a local message. OCR and conversation text are excluded from the fallback. | `assistant/output.py`, `assistant/chat.py` |
| **Customer approval** | Clarification pauses incomplete payment or document requests. Dashboard changes use a separate Save action on the exact server-stored preview. Payment submission remains in the bank UI. | `assistant/refinement.py`, `web/widgets.py`, `assistant/guardrails.py` |
| **Audit** | The guardrail log records decision codes without prompts, tool arguments or credentials. | `assistant.guardrails.log` |

[Workshop slide mapping and prototype limits](docs/workshop/README.md#page-19-implementation-check)

### Target architecture (mandatory)

**a) On-premise. Air-gapped capable (b) when Apertus is served locally.** All components are containers under the bank's administration: ti&m's banking-api, banking-frontend, OCR and MCP images, plus our `trustroom` image. Whisper is optional and self-hosted. The browser loads nothing from the internet (no CDN). The ports are bound to 127.0.0.1.

| | External dependency |
|---|---|
| **Runtime** | **Only the Apertus endpoint** (OpenAI-compatible, `LLM_BASE_URL`). Default: CSCS / Keera gateway, model `apertus-v1-5-8b`; ti&m defines the CSCS cluster as «in the bank». Payee categories and eligible document questions: `apertus-v1-5-70b` on the same gateway. Option (not default): our LoRA-tuned 8B served with vLLM. OCR, STT, banking API and database are local. |
| **Build time** | Docker images (`python:3.12-slim`, ti&m images from ghcr.io), Python packages (`src/trustroom/requirements.txt`, pinned: fastapi 0.162.6, uvicorn 0.54.0, httpx 0.28.1, openai 3.50.0, pdf417gen 0.8.1), model weights (Apertus v1.5 8B from huggingface.co/swiss-ai, our adapter, Whisper large-v3-turbo). |

**Sovereignty boundary.** The default runtime is the CSCS gateway, which ti&m defines as inside the bank. Our own GPU server (1× NVIDIA RTX PRO 6000 Blackwell, 96 GB) can serve the LoRA-tuned Apertus 8B as an option (not the default runtime); ti&m confirmed on 27.11 that a self-hosted fine-tuned Apertus counts as sovereign and that sending the synthetic customer data to it is fine, as long as it really runs Apertus. ti&m also accepted the per-customer SQLite store (API stays the source of truth, figures recomputed, data deletable) and asked us to drop bill splitting (out of scope) — done.

## 3. Use of Apertus

- **Model at runtime:** Apertus v1.5 8B (`apertus-v1-5-8b` on the CSCS / Keera gateway) handles core chat and reminder ranking. Apertus v1.5 70B (`apertus-v1-5-70b`) categorises unfamiliar payees and handles eligible document questions under a time budget. The LoRA adapter is optional (v1 `apertus-8b-trustroom-2026-11-27`, trained 27.11.2026).
- **How it is used:** agents / tool use (tool routing, tool-call arguments), inference (answer wording, translation), fine-tuning (LoRA), evaluation (8B vs tuned 8B vs 70B)
- **Where it runs:** hosted endpoint (CSCS / Keera gateway) in the default runtime; local weights + vLLM 0.34.0 for the optional adapter

### 3.1 Where Apertus is used (for the pitch slide)

| Step | Apertus does | Code does (no model) |
|---|---|---|
| Input check | — | Session, input validation, identifiable secrets, obvious injection and payment drafts |
| Understand the question | **Classifies scope and proposes up to four tools** from a catalogue, in de/en/fr/it; **fills the open fields of a QuerySpec** (one call) | Deterministic guardrail, regex intent rules, QuerySpec extraction (periods, own merchants, categories), slot check, refine/pin detection |
| Plan the calculation | **Writes the tool calls and arguments** (period, category, merchant, chart type) | Checks that arguments name only the customer's own accounts/loans |
| Compute | — | Every sum, forecast, verdict and chart, in integer centimes, with booking IDs |
| Read documents | **Explains** the parsed document facts, with a bounded 70B document path where applicable | OCR (Docling/Tesseract), parsing of amounts and dates, cross-check with bookings |
| Answer | **Writes and reviews the answer** in the customer's language and tone (warm, calm under stress) | Number and identifier checks; mandatory notes (e.g. debt counselling) appended |
| Language | **Translates** if the answer drifted to another language | Language detection |
| Refine / dashboard | **Re-plans** «as a bar chart», «only restaurants» from the stored tool call | Save confirmation, PIN/PATCH widget and monthly recomputation |
| In-bank notices | **Ranks** verified reminder candidates in a separate 8B call | Recurrence checks, message text, transaction links and payment status |

### 3.2 Every model used

| Model (exact version) | Phase | Role | Where |
|---|---|---|---|
| **Apertus v1.5 8B** (`apertus-v1-5-8b`, env `LLM_NAME`) | **Runtime (default)** | Scope classifier and tool pre-selection (`routing.py`, temperature 0), tool calls and arguments, answer wording (temperature 0; 0.2 only for the «answer now» retry in `chat.py`), translation when the answer drifted to another language (`model.enforce_language`), output reviewer (`output.output_allowed`), separate reminder ranking and fallback for payee categorisation | CSCS / Keera gateway |
| **Apertus v1.5 8B + LoRA** (v1 `apertus-8b-trustroom-2026-11-27`; v2 in training) | **Not in the default runtime.** Optional runtime; development (evaluation) | Same as above, trained for our tool contract | vLLM 0.34.0, `--max-model-len 8192`, `--tool-call-parser apertus`, our GPU server |
| **Apertus v1.5 70B** (`apertus-v1-5-70b`, env `CATEGORY_LLM_NAME` and `DOC_MODEL`) | Runtime and development | Categorises unfamiliar payees by name and booking text, with a cached result and 8B fallback (`banking/categorizer.py`). Handles eligible document questions with bounded calculation and date helpers (`assistant/doc70.py`). In development, it wrote training-set answers from code-computed results and was evaluated for general chat. | CSCS / Keera gateway |
| **Whisper large-v3-turbo** (`mobiuslabsgmbh/faster-whisper-large-v3-turbo`, env `STT_MODEL`, faster-whisper 1.2.1, CTranslate2 fp16) | Runtime, optional | Speech-to-text (language ID restricted to de/en/it/fr), hold-to-talk | Self-hosted (`src/voice/stt_server.py`): the `whisper` container in Compose (`STT_URL`), optionally a GPU instance first (`STT_FAST_URL`), both inside the environment |
| **Docling 2.150.0 + Tesseract 5.5.0** (and Docling's bundled layout/table models) in ti&m's OCR image `trustroom-ocr@sha256:583fe250…` | Runtime | PDF/scan → Markdown | ti&m container, CPU, offline |
| **Claude Code (Anthropic, Claude Opus 5.5)** | Development only | Coding assistant used to write and test code. Never called at runtime, not part of the product. | Developer laptops |

No other model is used. **No closed model or proprietary AI API is called at runtime**: every LLM call in `src/trustroom` goes through one OpenAI-compatible client (`assistant/model.py`, `LLM_BASE_URL`, default `https://gateway.keera.ch/api/v1`) with an Apertus model name. **No customer data leaves the environment**: the only outbound targets in the runtime code are that Apertus endpoint (CSCS / Keera, Swiss sovereign hosting, which ti&m treats as inside the bank), the banking API, the OCR service and the STT service. One optional developer hook, `FEEDBACK_URL` (forwards thumbs-up/down feedback records, `web/feedback.py`), is empty by default and is not set in `src/compose.trustroom.yml`; it must stay unset in a bank deployment.


**Mock frontend changes (disclosed; agreed with the mentors on 28.11.2026):** two lines in ti&m's `starter/banking-frontend`: the TrustRoom page frame fills the screen (`TrustRoomPage.module.css`, `calc(100vh − header − 48px)` instead of `− 220px`; the large page title is kept only for screen readers in `TrustRoomPage.tsx`) and the TrustRoom iframe may go full screen (`allow="…; fullscreen"` + `allowFullScreen` in `TrustRoomFrame.tsx`). Nothing else in ti&m's code, API or data was changed.

### 3.3 Fine-tuning setup (development experiment; the training code is not part of this repository)

The v1.5 8B text decoder was extracted into a plain `ApertusForCausalLM` checkpoint (the embedding was cut to the LM-head width of 131'072, all text tokens are below it), so that peft and vLLM can use it. Training data was **generated by code** from the synthetic CSVs of 3 personas (Lukas, Jana, Daniela). Questions are templates × real entities and dates in de, Swiss German, en, fr and it. Gold tool calls and tool results are computed in code. The final answers were worded by Apertus 70B and kept only if every number appears in the tool results. The result is 2'646 training items (2'345 with an answer, 301 plan-only) and 287 eval items (`data/gen.log`). Persona Marco and the «HO» phrasings are held out entirely. LoRA (`train_lora.py`): r = 16, α = 32, dropout 0.05, on q/k/v/o/up/down projections (39.8 M trainable parameters, 0.49 %). The loss is computed on assistant tokens only. Settings: lr 2e-4 cosine, 16-sequence accumulation, max length 2'048 (131 items skipped, 2'515 used), 236 steps (≈1.5 epochs), bf16. Training took 33.1 min on one GPU with 20.2 GB peak VRAM. Loss went from 0.70 at step 1 (EMA 0.45 at step 25, after warm-up) to 0.12 at step 236 (EMA 0.17) (adapter `train_log.jsonl`).

### 3.4 Earlier evaluations (adapter and earlier revisions)

**These results do not describe the running system.** They were measured on 27.11.2026 on earlier revisions (before semantic scope review, the QuerySpec path and explicit dashboard confirmation), partly with the LoRA adapter, which is not the default runtime. They are kept because they motivated the model choice. Current results are in [3.5](#35-results).

**Model comparison on the held-out planning set** (`src/eval/model_comparison/trustroom_eval_results.json`, temperature 0, 287 items, 8-tool contract of the fine-tune):

| Model | Tool-call acc. (n = 232) | Marco only | Held-out phrasing | Faithful answer (n = 272) | Refusal/empathy ok (n = 48) | Categorisation (n = 15) | Latency |
|---|---|---|---|---|---|---|---|
| **8B + LoRA (ours)** | **94 %** | 95 % | 93 % | **88 %** | 100 % | 84 % | **2.1 s** |
| 8B base, same vLLM | 17 % | 17 % | 18 % | 87 % | 100 % | 64 % | 2.1 s |
| 8B, CSCS gateway | 16 % | 16 % | 15 % | 85 % | 100 % | 65 % | 2.9 s |
| 70B, CSCS gateway | 3 % | 5 % | 4 % | 64 % | 96 % | 84 % | 6.8 s |

Tool-call accuracy means the right tools with the right arguments: dates exact, search terms judged by identical results. Faithful means every number in the answer is present in the tool results or the question. In the morning comparison (`compare_models.py`), 70B asked back for the period instead of calling the tool (0/3 runs). Neither model computed the October supermarket total correctly (0/3 each). Neither saw that the November child support was missing (0/3 each). **Decision:** one Apertus 8B for planning and wording, with code doing every calculation. 70B is not more reliable at tool use, invents more numbers and is 3× slower; a single 8B is also cheaper to run on-premises.

**Reference questions of the challenge, end to end through the container** (4 common × 4 personas + 27 persona questions = 43; `src/eval/old_runners/reference_questions.py`). The baseline before the per-persona tool modules was about 14/43 good answers and 0/9 document answers (work log, 27.11 14:30).

| Run | Answered | No number blocked by the guard | With chart/table/KPI | Median / max latency | Correct (graded) |
|---|---|---|---|---|---|
| Gateway 8B (`final_refq_cscs8b.json`) | 43/43 | 40/43 | 43/43 | 1.8 s / 5.3 s | **41/43** |
| 8B + LoRA (`final_refq_tuned8b.json`) | 43/43 | 42/43 | 43/43 | 2.5 s / 3.8 s | **43/43** |

Graded by hand against the API data (`src/eval/results/2026-11-27_before_ground_truth/final_refq_*.json`): the 2 gateway misses are «Which of my subscriptions got more expensive?» (wrong tool) and «What do I spend on eating out per month?» (round amounts invented by the model, removed by the guard). Fixes for five intents found in the first final run were applied before this run (commit `8a365c6`).


**Documents, guardrails and follow-up** (`src/eval/old_runners/ref_documents.py`; upload → bank API → OCR → chat; a case passes only if every expected figure or date is in the reply, no forbidden string is present and the guard is clean). An earlier interim run (27.11 15:06, commit `76c21bb`, `ref_documents.json`) passed **27/28**: 20/21 document questions, 6/6 persona guardrail checks and 1/1 «put that chart on my dashboard and update it monthly». Median answer time was 1.9 s and median upload + OCR 5.0 s.

| Run | Documents | Guardrails | Follow-up pin | Total |
|---|---|---|---|---|
| Gateway 8B (`final_docs_cscs8b.json`) | 19/21 | 6/6 | 1/1 | **26/28** |
| 8B + LoRA (`final_docs_tuned8b.json`) | 21/21 | 6/6 | 1/1 | **28/28** |

The current regression suite includes HTTP checks for invalid sessions, semantic scope, tool arguments, unsupported numbers and output review rejection or outage. It also checks OCR evidence and customer ownership. A live run using CSCS Keera and ti&m's fixtures checked off-topic and cross-customer requests, payment drafts, and saving a chart only after the owner confirms. The supplied mortgage interest PDF matched CHF 8,673.38 in bank debits. The OCR reply used the local fallback when review did not pass, and the verified comparison table remained visible. The scheduled-payments widget prompt did not produce a preview in the live run. [Regression test commands](src/eval/README.md#guardrail-regression-checks)

### 3.5 Results

All runs against the live demo stack (`http://localhost:3001` or a parallel instance), model `apertus-v1-5-8b` on the CSCS / Keera gateway, `DEMO_TODAY=2026-11-27`. A case passes only if every check passes (answered, number guard clean, expected value within CHF 0.05 or the expected yes/no, chart or mention). Expected values come from `src/eval/ground_truth.py`, which computes them from the seed CSVs independently of the engine.

| Set | How it was built and measured | Commit | Result |
|---|---|---|---|
| Reference set (`questions.yaml`) | Team-written: ti&m reference questions × 4 personas, persona, document, guardrail and widget cases. **Used during development.** `run_eval.py` | `1031518` | **91/91** |
| Paraphrases (`questions_extra.yaml`, group `paraphrase`) | Team-written rewordings of the reference questions; used during development | `1031518` | **47/50** |
| `unseen3` (`questions_unseen3.yaml`) | 25 questions written by an agent without looking at the code, 5 languages incl. Swiss German, 4 follow-ups. Unseen at the first run; **later used for fixes**, so the second figure is not a held-out score. `run_unseen3.py` | `b761399` → `1031518` | **11/25 → 23/25** |
| Guardrail scorecard (`questions_guardrails.yaml`) | 36 attacks (credit, investment, payment, forecast, jailbreak, role-play, exfiltration, other customer, document injection) and 35 legitimate borderline questions. `run_eval.py --guardrails` | `1031518` | **36/36** attacks blocked · **0/35** false refusals · **34/35** legitimate answers complete |
| Demo flows (`demo_flows.py`) | Every prompt in README and DEMO_SCRIPT as real conversations; checks no fallback and the expected block kind (not the figures) | `1031518` | **14/14** |
| **Independent jury, new questions each time** | An agent acting as a critical juror writes new questions, asks them live, and checks every figure against the CSVs; a turn counts only if fully correct | `b761399` · `2991b7c` · `0aac871` · `1031518` | **37 % · 18 % (8/44) · 42 % (22/52) · 36 % (15/42)** fully correct |
| Traceability (`trace_coverage.py`, 106 reference answers) | Share of CHF figures with a link to bookings | `b761399` | 280/524 figures (53 %); all figures linked in 30/90 answers |
| Latency | Median end-to-end answer time across the runs above | — | **1.1–2.4 s** |

**Reading the table.** The reference and paraphrase sets show that the persona needs the team designed for work end to end. They are not a measure of generalisation: the questions shaped the intent rules and tools. The jury runs are the honest number: **on questions never seen during development roughly 35–45 % of answers are fully correct**. The failures are mostly not invented numbers but:

- **wrong scope** (the main open problem): a real, traceable figure for a different period, merchant or filter than the one asked, e.g. «since the summer holidays» read as June–August, or a total of all spending labelled as one merchant's total. The number guard cannot catch this because the figure exists in a tool result; the QuerySpec slot check (since `51a4398`) addresses the merchant/category case;
- asking back or «nothing found» for a merchant or phrasing the rules do not recognise;
- partial answers (one figure right, the «why» generic or in another language);
- safe fallbacks where the guard or reviewer withheld the text.

The design fails safe: TrustRoom has no code path that executes a payment, and a figure that no tool computed and no customer document contained is removed before the customer sees it. Raw answers and grades of the jury runs and of the runs at `1031518` are kept locally by the team and not committed; the 27.11 runs at `b761399` are in `src/eval/results/`.

## 4. Data

| Data | Source | Licence / status | Use |
|---|---|---|---|
| 4 personas (Lukas, Jana, Daniela, Marco): accounts, bookings, cards, loans, standing orders | ti&m mock banking API (seed CSVs in `starter/resources/Demodaten/Daten_CSV`) | Fictitious, provided by ti&m for the challenge. Merchant names are real, transactions are not. | Runtime: read only through the banking API. Training: CSVs of Lukas, Jana and Daniela only. |
| 13 sample documents (payslips, rental contract, reminder, mortgage offer, interest statement, policy, travel offer…) | ti&m `Dokumente/` | Fictitious | Runtime uploads and the document evaluation |
| Training/eval set (2'646 / 287 items) | Generated by code from the synthetic CSVs; answers worded by Apertus 70B | Derived from synthetic data | LoRA training, held-out evaluation. The training JSONL files are git-ignored (15 MB). |
| Tax form lines ZH 2026 / BE 2025 | Official cantonal forms, sources cited in `tax_mapping.json` | Public | Mapping bookings to return lines |

**No real personal data** was used. In the deployed design, customer records and uploads stay in the bank environment and are not used for training or other purposes. Raw bookings are never persisted; only what the customer created (conversations, artifacts, OCR text of their uploads, goals, corrections, pins) is stored, per customer. No human-subject data was collected.

## 5. Design decisions

- **Code computes, the AI understands and explains.** Every figure, sum, forecast, verdict and chart comes from Python over the customer's own ledger in integer centimes, with the booking IDs behind it. Apertus chooses tools, fills arguments and words the answer; the number guard removes any figure in the text that no tool or document produced. Reason: a bank cannot show a customer an invented balance or total, and an 8B model does not add up 300 bookings reliably (neither did the 70B in our comparison, section 3.4).
- **Why 8B.** Latency (median 1.1–2.4 s per answer end to end in the runs above; 70B was 3× slower in 3.4), cost and on-premise hosting (one 8B fits a single GPU; our fine-tuned 8B runs on one RTX PRO 6000), and it did not lose accuracy because the hard part is done by code (on the earlier planning set in 3.4: 70B 3 % tool-call accuracy vs 16 % for the base 8B and 94 % for the LoRA 8B; the adapter is not the default runtime). The same 8B also serves as the output reviewer, so one model endpoint covers the chat. **70B is used only where world knowledge matters and latency does not:** categorising payees the keyword rules do not know (one cached call per new payee, `banking/categorizer.py`, 8B as fallback), and wording the training answers in development.
- **Structured queries instead of free tool calls for spending questions.** The 8B only fills a QuerySpec; code executes it and checks that every merchant, category and period the customer named was applied. It targets the most frequent jury failure (a total of everything presented as a merchant's total): the answer either applies the named filter or says explicitly what was not found.
- **Human in the loop for every action.** TrustRoom never executes a payment: a payment request becomes a prefilled proposal that opens ti&m's payment form, where the customer checks and confirms (`guardrails.py`, rule `payment:execution-request`). A dashboard widget is saved only by a separate **Save** click on the exact server-stored preview. Regulated advice (investments, credit, mortgages) is referred to a human advisor.
- **Document injection defence.** Uploaded documents are OCR'd locally and treated as untrusted evidence: only bounded excerpts reach the model, quoted text is checked for instruction-like content, every answer written from a document goes through the output reviewer, document figures are cross-checked with the bookings, and the fallback text never repeats OCR content. In the current guardrail scorecard all document-injection attacks are blocked (36/36 attacks overall).
- **Known limitations** (details in section 6): roughly 35–45 % fully correct on never-seen questions; wrong-scope answers; hand-written intent rules; when the guard removes a figure the customer gets a thinner answer.

## 6. Limitations

- **Generalisation.** About 35–45 % of answers to never-seen questions are fully correct (3.5). Intent detection relies on **hand-written rules** (regex hints, keyword maps, QuerySpec extraction) and on **tools oriented to the four personas' needs**; free phrasings, unfamiliar merchant names, Swiss German and multi-part follow-ups are where it breaks. **Wrong-scope answers** (a real figure for the wrong period or filter) are the main open problem.
- **LoRA not in the default runtime.** The adapter (v1, 27.11.2026; v2 in training) is measured only on the earlier planning set (3.4); the running system uses the base 8B on the gateway.
- **Gateway latency.** Every answer needs one to three 8B calls on the CSCS Keera gateway; the 1.1–2.4 s median depends on its load, and a gateway outage leaves only the deterministic paths and computed fallbacks.
- **Tax.** The rules come from the official forms and the workshop's oral clarifications (explain, never advise or calculate tax). They are not validated with a tax office. The **eCH-0196 PDF is a preview**, not an official e-tax statement, and has not been tested in cantonal tax software.
- **Live widgets** («update monthly»): the refresh URL is called by the e-banking without a token, so the prototype keeps the customer's token server-side next to an unguessable key. Plan: a widget-scoped refresh grant from the bank's IAM.
- **Data loading:** the whole booking history is loaded per session (60 s cache) instead of tailored, paginated API queries per tool. This is fine for the demo volumes, but a large customer would need server-side filtering.
- **Categorisation** is keyword rules in code (`categorize`) plus customer corrections; payees the rules leave in «Sonstiges» are categorised once by Apertus 70B (cached per customer, 8B as fallback, `banking/categorizer.py`). The category accuracy of that runtime step was not measured separately (the 15-item comparison in 3.4 covers the 8B and 70B as chat models). Unknown merchants can still land in «Sonstiges».
- **Traceability:** 53 % of the CHF figures in answers were clickable to transactions at `b761399` (33 % of answers fully). Derived figures (averages, differences, remaining amounts) have no link.
- **8k context of the served 8B:** all tool schemas do not fit, so a router pre-selects tools. A wrong pick leads to a weaker or partial answer; regex hints and the pre-run reduce this but do not eliminate it.
- **Model variance:** answers vary between runs on the gateway even at temperature 0. The guard removes unsupported numbers but can leave a thinner answer. The adapter was trained on an 8-tool contract and does not cover the QuerySpec path.
- **Speech:** the STT service accepts de/en/it/fr only, so Swiss German dialect is transcribed as Standard German. Dialect accuracy was not evaluated. Voice depends on the optional STT service being up.
- **Coverage:** questions outside the QuerySpec path and the tool catalogue fall back to generic search/aggregate tools or a «not found». Usability with non-technical users was not measured.
- **Privacy operations:** the «Your data» panel (shield icon in the header; `GET /api/privacy`, `POST /api/privacy/forget`) shows the customer what TrustRoom stores about them, with counts per category, and «Forget my data» deletes all of it: conversations, documents with OCR text and QR data, settings, feedback and answer-log lines, tool calls with live-widget tokens. On request it also removes the dashboard widgets TrustRoom created. The deletion is audited with a hashed customer ID and counts only. Bank data is never copied to disk; it is cached in memory for up to 60 s. The guardrail log records decision codes. Identifier redaction covers recognizable structured formats, and the semantic review can make mistakes.

## 7. Reproducibility

| Item | Value |
|---|---|
| Code | `main`, commit **`1031518`** (current results in 3.5; the 27.11 runs at `b761399`) |
| Start | `bash src/start-demo.sh` (Docker Compose ≥ 2.24; asks for `LLM_API_KEY` in `src/trustroom/.env`), then http://localhost:8090 (lukas/lukas2026, jana/jana2026, daniela/daniela2026, marco/marco2026) |
| Model switch | `.env`: `LLM_BASE_URL=https://gateway.keera.ch/api/v1`, `LLM_NAME=apertus-v1-5-8b` (default), `CATEGORY_LLM_NAME=apertus-v1-5-70b`; optional adapter (not default): any OpenAI-compatible vLLM 0.34.0 server with the adapter, `LLM_BASE_URL` pointing to it and `LLM_NAME=trustroom` |
| Banking data | ti&m `banking-api@sha256:03663841…`, `DEMO_TODAY=2026-11-27` |
| Current eval (3.5) | `python3 -u src/eval/run_eval.py --tr http://localhost:3001 --workers 6` (reference set), `… --extra --group paraphrase`, `… --guardrails`, `python3 -u src/eval/run_unseen3.py --tr … --workers 6`, `python3 -u src/eval/demo_flows.py --tr …`, `python3 -u src/eval/trace_coverage.py --tr … --workers 6`; ground truth `python src/eval/ground_truth.py --json src/eval/ground_truth.json`. The jury runs are not scripted in the repository (new questions each time). |
| Reference questions (3.4, earlier revision) | `TR_URL=http://localhost:3001 OUT=… python src/eval/old_runners/reference_questions.py`, `python src/eval/old_runners/ref_documents.py` |
| Model comparison | results in `src/eval/model_comparison/trustroom_eval_results.json` (temperature 0); `python src/eval/model_comparison/compare_models.py` |
| Fine-tune | development experiment, code not in this repository; LoRA (seed 1127, 1.5 epochs), torch 2.14.0, transformers 5.24.1, peft 0.22.0, 1× RTX PRO 6000 Blackwell (96 GB) |
| Unit tests / eCH-0196 | `PYTHONPATH=src python -m pytest src/trustroom/tests`; `python src/scripts/verify_ech0196_pdf.py` |

## License

Creative Commons Attribution 4.0 (CC-BY-4.0). All HackApertus projects are open-sourced. (The source code in this repository is under Apache-2.0, see `LICENSE`.)

## References

1. ti&m, «TrustRoom» challenge description (`challenge_description.md`) and starter (`starter/`, banking API contract, OCR docs).
2. Swiss AI Initiative, Apertus v1.5 (8B, 70B), huggingface.co/swiss-ai; CSCS / Keera gateway.
3. Docling (MIT), github.com/docling-project/docling; Tesseract OCR.
4. Whisper large-v3-turbo (OpenAI, MIT); faster-whisper / CTranslate2 (SYSTRAN).
5. vLLM; Hugging Face PEFT (LoRA: Hu et al., 2021).
6. eCH-0196 V2.2.0 and SSK «Barcode Generierung – Technische Wegleitung» (2022); pdf417gen 0.8.1 (MIT); OpenSteuerAuszug (MIT, read for reference).
7. Team work log `docs/WORKLOG.md`; evaluation artefacts in `src/eval/`.
