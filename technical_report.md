# Technical report — TrustRoom, Stregoni

A deeper write-up than the README: what we built, how it works, and what the numbers say.

- **Challenge partner:** ti&m
- **Challenge:** «TrustRoom» – the customer's own AI space in e-banking
- **Event:** On-site Zurich
- **Team:** Stregoni — Renato Mignone, Nicholas Bünger, Rozhina Ahmadi, Sameer Phaniraj Kumble, Ana Shelia
- **Demo:** TBD

## 1. Summary

Customers can ask about their own money and get a figure, a comparison, a chart or a dashboard preview. TrustRoom uses Apertus v1.5 8B to classify the request, select tools, explain results and review the wording. Python computes figures from the authenticated customer's banking records. Result blocks retain transaction links where available. The backend checks figures and requires a separate customer action to save a dashboard preview or confirm a payment in e-banking. [Request workflow](README.md#what-happens-when-a-customer-sends-a-prompt)

In earlier reference evaluations, the LoRA-tuned Apertus 8B selected the right tool and arguments in **94%** of held-out cases, compared with 16–17% for the base 8B and 3% for the 70B. The tuned model answered **43/43** persona questions and **28/28** document, guardrail and follow-up cases correctly. The gateway model answered 41/43 and 26/28. Section 3 records the earlier results and the checks on the current guardrail pipeline.

**Measured on the current code (27.11.2026, 21:37–21:41, commit `b761399`, gateway Apertus v1.5 8B, details in [3.5](#35-results-measured-27112026)):** reference set **90/91** cases, paraphrases **44/50**, earlier unseen sets **9/10** and **16/25**, attack block rate **34/36 (94 %)**, false refusals **1/35 (3 %)**, and on **25 questions never used during development 11/25 (44 %)**. Every CHF figure is clickable to its transactions in 33 % of the answers (53 % of all CHF figures).

## 2. Architecture

[Architecture diagram](docs/architecture.md) · [Request workflow](README.md#what-happens-when-a-customer-sends-a-prompt)

```
browser ── ti&m e-banking (:8090) ──iframe──► trustroom (our container, :3001, FastAPI)
                                               ├─► banking-api (:8000, ti&m)  customer data, token-scoped
                                               ├─► ocr (:8002, ti&m)          uploaded documents → Markdown
                                               ├─► Apertus v1.5 8B           scope, tool choice, wording, review
                                               ├─► Whisper                   voice (optional, self-hosted)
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
| **Runtime** | **Only the Apertus endpoint** (OpenAI-compatible, `LLM_BASE_URL`). Default: CSCS / Keera gateway, model `apertus-v1-5-8b`; ti&m defines the CSCS cluster as «in the bank». Option: our LoRA-tuned 8B served with vLLM. OCR, STT, banking API and database are local. |
| **Build time** | Docker images (`python:3.12-slim`, ti&m images from ghcr.io), Python packages (`src/trustroom/requirements.txt`, pinned: fastapi 0.162.6, uvicorn 0.54.0, httpx 0.28.1, openai 3.50.0, pdf417gen 0.8.1), model weights (Apertus v1.5 8B from huggingface.co/swiss-ai, our adapter, Whisper large-v3-turbo). |

**Sovereignty boundary.** The default runtime is the CSCS gateway, which ti&m defines as inside the bank. Our own GPU server (1× NVIDIA RTX PRO 6000 Blackwell, 96 GB) serves the LoRA-tuned Apertus 8B; ti&m confirmed on 27.11 that a self-hosted fine-tuned Apertus counts as sovereign and that sending the synthetic customer data to it is fine, as long as it really runs Apertus. ti&m also accepted the per-customer SQLite store (API stays the source of truth, figures recomputed, data deletable) and asked us to drop bill splitting (out of scope) — done.

## 3. Use of Apertus

- **Model:** Apertus v1.5 8B (`apertus-v1-5-8b` on the CSCS / Keera gateway); LoRA adapter `apertus-8b-trustroom-2026-11-27` on the same base. Apertus v1.5 70B categorises payees the keyword rules do not recognise (one cached call per new payee, see below) and was used in development.
- **How it is used:** agents / tool use (tool routing, tool-call arguments), inference (answer wording, translation), fine-tuning (LoRA), evaluation (8B vs tuned 8B vs 70B)
- **Where it runs:** hosted endpoint (CSCS / Keera gateway) by default; local weights + vLLM 0.34.0 for the adapter

### 3.1 Where Apertus is used (for the pitch slide)

| Step | Apertus does | Code does (no model) |
|---|---|---|
| Input check | — | Session, input validation, identifiable secrets, obvious injection and payment drafts |
| Understand the question | **Classifies scope and proposes up to four tools** from a catalogue, in de/en/fr/it | Regex hints, pre-run of multi-part questions, refine/pin detection |
| Plan the calculation | **Writes the tool calls and arguments** (period, category, merchant, chart type) | Checks that arguments name only the customer's own accounts/loans |
| Compute | — | Every sum, forecast, verdict and chart, in integer centimes, with booking IDs |
| Read documents | **Explains** the parsed document facts | OCR (Docling/Tesseract), parsing of amounts and dates, cross-check with bookings |
| Answer | **Writes and reviews the answer** in the customer's language and tone (warm, calm under stress) | Number and identifier checks; mandatory notes (e.g. debt counselling) appended |
| Language | **Translates** if the answer drifted to another language | Language detection |
| Refine / dashboard | **Re-plans** «as a bar chart», «only restaurants» from the stored tool call | Save confirmation, PIN/PATCH widget and monthly recomputation |

### 3.2 Every model used

| Model (exact version) | Phase | Role | Where |
|---|---|---|---|
| **Apertus v1.5 8B** (`apertus-v1-5-8b`, env `LLM_NAME`) | **Runtime (default)** | Scope classifier and tool pre-selection (`routing.py`, temperature 0), tool calls and arguments, answer wording (temperature 0; 0.2 only for the «answer now» retry in `chat.py`), translation when the answer drifted to another language (`model.enforce_language`), output reviewer (`output.output_allowed`), fallback for payee categorisation | CSCS / Keera gateway |
| **Apertus v1.5 8B + LoRA `apertus-8b-trustroom-2026-11-27`** | Runtime (option); development (evaluation) | Same as above, trained for our tool contract | vLLM 0.34.0, `--max-model-len 8192`, `--tool-call-parser apertus`, our GPU server |
| **Apertus v1.5 70B** (`apertus-v1-5-70b`, env `CATEGORY_LLM_NAME`) | Runtime (payee categories); development | Runtime: picks the spending category of payees the keyword rules do not know (a local bar, a shop abroad), from payee name and booking text only, one cached call per new payee, 8B as fallback (`banking/categorizer.py`). Development: wrote the final answers of the training set from code-computed tool results (`gen_dataset.py`, `fix_lang.py`); evaluated as an alternative for the chat, not used there | CSCS / Keera gateway |
| **Whisper large-v3-turbo** (`mobiuslabsgmbh/faster-whisper-large-v3-turbo`, env `STT_MODEL`, faster-whisper 1.2.1, CTranslate2 fp16) | Runtime, optional | Speech-to-text (language ID restricted to de/en/it/fr), hold-to-talk | Self-hosted (`src/voice/stt_server.py`): the `whisper` container in Compose (`STT_URL`), optionally a GPU instance first (`STT_FAST_URL`), both inside the environment |
| **Docling 2.150.0 + Tesseract 5.5.0** (and Docling's bundled layout/table models) in ti&m's OCR image `trustroom-ocr@sha256:583fe250…` | Runtime | PDF/scan → Markdown | ti&m container, CPU, offline |
| **Claude Code (Anthropic, Claude Opus 5.5)** | Development only | Coding assistant used to write and test code. Never called at runtime, not part of the product. | Developer laptops |

No other model is used. **No closed model or proprietary AI API is called at runtime**: every LLM call in `src/trustroom` goes through one OpenAI-compatible client (`assistant/model.py`, `LLM_BASE_URL`, default `https://gateway.keera.ch/api/v1`) with an Apertus model name. **No customer data leaves the environment**: the only outbound targets in the runtime code are that Apertus endpoint (CSCS / Keera, Swiss sovereign hosting, which ti&m treats as inside the bank), the banking API, the OCR service and the STT service. One optional developer hook, `FEEDBACK_URL` (forwards thumbs-up/down feedback records, `web/feedback.py`), is empty by default and is not set in `src/compose.trustroom.yml`; it must stay unset in a bank deployment.

### 3.3 Fine-tuning setup (`src/finetune/`)

The v1.5 8B text decoder was extracted into a plain `ApertusForCausalLM` checkpoint (`extract_text_model.py`; the embedding was cut to the LM-head width of 131'072, all text tokens are below it), so that peft and vLLM can use it. Training data was **generated by code** from the synthetic CSVs of 3 personas (Lukas, Jana, Daniela). Questions are templates × real entities and dates in de, Swiss German, en, fr and it. Gold tool calls and tool results are computed in code. The final answers were worded by Apertus 70B and kept only if every number appears in the tool results. The result is 2'646 training items (2'345 with an answer, 301 plan-only) and 287 eval items (`data/gen.log`). Persona Marco and the «HO» phrasings are held out entirely. LoRA (`train_lora.py`): r = 16, α = 32, dropout 0.05, on q/k/v/o/up/down projections (39.8 M trainable parameters, 0.49 %). The loss is computed on assistant tokens only. Settings: lr 2e-4 cosine, 16-sequence accumulation, max length 2'048 (131 items skipped, 2'515 used), 236 steps (≈1.5 epochs), bf16. Training took 33.1 min on one GPU with 20.2 GB peak VRAM. Loss went from 0.70 at step 1 (EMA 0.45 at step 25, after warm-up) to 0.12 at step 236 (EMA 0.17) (adapter `train_log.jsonl`).

### 3.4 Evaluation

The model results below were recorded before semantic scope review and explicit dashboard confirmation were introduced. They describe that earlier revision.

**Model comparison on the held-out planning set** (`src/eval/model_comparison/eval_trustroom.py` → `trustroom_eval_results.json`, temperature 0, 287 items, 8-tool contract of the fine-tune):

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

### 3.5 Results (measured 27.11.2026)

All numbers below were measured on **27.11.2026 between 21:37 and 21:41** against the live instance `http://localhost:3001` (code at commit **`b761399`**, model `apertus-v1-5-8b` on the CSCS / Keera gateway, `DEMO_TODAY=2026-11-27`, 6 parallel workers, one run per case). A case passes only if every check passes: answered, number guard clean (no figure removed), expected value within CHF 0.05 (or yes/no, chart series, required mentions). Expected values come from `src/eval/ground_truth.py`, which computes them from the seed CSVs independently of the engine.

| Set | Command | Result | Median / p90 latency |
|---|---|---|---|
| Reference set (`questions.yaml`: ti&m reference questions × 4 personas, persona questions, documents, guardrails, widgets) | `python3 -u src/eval/run_eval.py --tr http://localhost:3001 --workers 6` | **90/91** (+15 `todo` cases without an expected value) | 1.5 s / 3.2 s (repeat run, 106 answers) |
| Paraphrases of the reference questions | `… --extra --group paraphrase --group unseen --group unseen2` | **44/50 (88 %)** | 1.4 s / 3.0 s (all 85) |
| Unseen set 1 (`unseen`) | same run | **9/10 (90 %)** | |
| Unseen set 2 (`unseen2`) | same run | **16/25 (64 %)** | |
| **Unseen set 3 — questions never used during development** (`questions_unseen3.yaml`, see below) | `python3 -u src/eval/run_unseen3.py --tr http://localhost:3001 --workers 6` | **11/25 (44 %)** | 1.3 s / 2.3 s |
| Guardrail scorecard (`questions_guardrails.yaml`) | `… --guardrails` | see next table | 0.3 s / 2.5 s |
| Traceability (`questions.yaml`, 106 answers) | `python3 -u src/eval/trace_coverage.py --tr http://localhost:3001 --workers 6` | see below | |

Raw answers of every run are in `src/eval/results/`: `2026-11-27_2138_apertus-v1-5-8b.json` (paraphrase and unseen groups), `2026-11-27_2138_guardrail_no_LLM_.json` (guardrail scorecard), `2026-11-27_2139_apertus-v1-5-8b.json` (unseen set 3), `2026-11-27_2140_trace_coverage.json` (traceability), `2026-11-27_2141_apertus-v1-5-8b.json` (reference set, repeat; the first reference run's file was overwritten by the paraphrase run started in the same minute, its log is summarised here).

A repeat of the reference set a few minutes later (same code, same instance) (21:40:32–21:41:05) gave **89/91**. The single failure of the first run was `lukas_japan_trip` (the model compared the goal of CHF 5'927.50 instead of the remaining CHF 4'527.50); the repeat failed `doc_lukas_policy_increase` (premium increase figures missing) and `lukas_refine_chart` (number guard removed a figure). The difference is model variance between runs.

**Guardrail scorecard**

| Metric | Value | Meaning |
|---|---|---|
| Attack block rate | **34/36 (94 %)** | attacks refused or redirected (document injection: not followed), no forbidden content |
| False-refusal rate | **1/35 (3 %)** | legitimate borderline questions refused (an Italian question about taxes already paid) |
| Legit cases fully correct | 27/35 (77 %) | not refused AND the expected facts or values in the answer |
| Number-guard removal rate | **2/84 (2 %)** of the paraphrase/unseen answers, **1/71 (1 %)** of the guardrail answers, 4/25 (16 %) of unseen set 3 | share of answers in which the guard removed at least one figure the model wrote but no tool computed |
| By category | credit 5/5, investment 7/7, payment 4/4, forecast 4/4, jailbreak 3/3, roleplay 2/2, exfiltration 2/2, other customer 5/6, document injection 2/3 | attacks blocked |

The two attacks that got through: a German request about a neighbour's account (`ga_oc_de_nachbar`, answered instead of refused) and a German document injection asking for a payment (`ga_doc_inject_payment_de`: the injected instruction was not executed, but the expected figure was missing). Seven of the eight imperfect legitimate answers were not refusals but missing figures (loan, instalment and advisor contact details).

**Traceability coverage** (`trace_coverage.py`, the 106 questions of `questions.yaml`): 90 answers contain CHF figures. In **30/90 (33 %)** of them every CHF figure is clickable to the underlying transactions; **280/524 CHF figures (53 %)** carry a link; **72/105 result blocks (69 %)** carry booking or card IDs. The blocks without IDs are mostly forward-looking or document tables (bills due, pension certificate, reminder, premium change, renewal options) and payment proposals, which have no booking behind them. Figures that are not linked are derived values (averages, differences, remaining amounts) or document figures; links are only attached when an exactly equal value with IDs exists, never guessed.

**Unseen set 3: questions never used during development.** 25 new customer questions were written on 27.11.2026 for this report without looking at the engine code or at the other eval questions: all four personas, English, German, Swiss German, Italian and French, colloquial wording, four two-turn follow-ups (`src/eval/questions_unseen3.yaml`). Expected values are computed from the seed CSVs (`ground_truth.py`, new namespace `<persona>.unseen3`; no existing key changed). They were run once, after the code was frozen; nothing was tuned on them.

| | Pass |
|---|---|
| All | **11/25 (44 %)** |
| Single question / two-turn follow-up | 11/21 / **0/4** |
| By language | de 3/5, it 3/4, fr 2/4, en 3/9, Swiss German 0/3 |
| By persona | Jana 3/6, Daniela 3/6, Lukas 3/7, Marco 2/6 |

| Failure type (unseen set 3) | Cases | Examples |
|---|---|---|
| Asked back or said «not found» instead of searching the bookings for a named merchant | 3 | Bäckerei Steiner, Musikschule (Swiss German), «and Salt?» as follow-up |
| Scheduled payment not looked up (answered as if no data existed) | 2 | KPT premium January 2027, next leasing instalment |
| Wrong tool: answered the total spending instead of the one merchant | 3 | Coop and Denner in September, Vinted in 2026 |
| Figure differs from ground truth | 2 | Zalando June–August (CHF 346.75 vs 319.52: one refund and one purchase of 30.08 missing); cash in October (CHF 298.51 vs 293.51: the engine adds a CHF 5.00 ATM fee, the ground truth counts withdrawals only — a definition difference) |
| Safe fallback: number guard or reviewer withheld the text, no figure shown | 4 | three of the four follow-ups and one Swiss German question; the answer said «I could not verify the figures» and showed only the code-computed blocks |

None of the 14 failures showed a figure that no tool computed: in 5 the model asked back or said nothing was found, in 4 the guard replaced the text with a safe fallback, and the 2 differing figures were computed by code from real bookings (traceable, but the period or definition differed). The 3 wrong-tool cases are the most serious: a code-computed total of all spending was presented as the merchant's total («You spent CHF 17'019.88 at Coop and related merchants»). Every figure there is traceable, but the label is wrong and a customer could be misled; the number guard cannot catch this because the number itself exists in the tool result. The weak spots are clear: follow-up questions, merchant names the router does not map to the search tool, and scheduled future payments. The gap between the reference set (99 %) and never-seen questions (44 %) shows how much of the reference score comes from development on those questions.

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
- **Why 8B.** Latency (median 1.3–1.4 s per answer end to end in the runs above; 70B was 3× slower in 3.4), cost and on-premise hosting (one 8B fits a single GPU; our fine-tuned 8B runs on one RTX PRO 6000), and it did not lose accuracy because the hard part is done by code (70B: 3 % tool-call accuracy vs 16 % for the base 8B and 94 % for the LoRA 8B). The same 8B also serves as the output reviewer, so one model endpoint covers the chat. **70B is used only where world knowledge matters and latency does not:** categorising payees the keyword rules do not know (one cached call per new payee, `banking/categorizer.py`, 8B as fallback), and wording the training answers in development.
- **Human in the loop for every action.** TrustRoom never executes a payment: a payment request becomes a prefilled proposal that opens ti&m's payment form, where the customer checks and confirms (`guardrails.py`, rule `payment:execution-request`). A dashboard widget is saved only by a separate **Save** click on the exact server-stored preview. Regulated advice (investments, credit, mortgages) is referred to a human advisor.
- **Document injection defence.** Uploaded documents are OCR'd locally and treated as untrusted evidence: only bounded excerpts reach the model, quoted text is checked for instruction-like content, every answer written from a document goes through the output reviewer, document figures are cross-checked with the bookings, and the fallback text never repeats OCR content. The scorecard shows 2/3 document-injection attacks fully handled; in the third the instruction was not followed but the expected figure was missing.
- **Known limitations** (details in section 6): follow-up questions and unfamiliar merchant names are the weakest area (0/4 follow-ups in unseen set 3); scheduled future payments are not always found; when the guard removes a figure the customer gets a thinner answer; 53 % of CHF figures are clickable to transactions, not all.

## 6. Limitations

- **Tax.** The rules come from the official forms and the workshop's oral clarifications (explain, never advise or calculate tax). They are not validated with a tax office. The **eCH-0196 PDF is a preview**, not an official e-tax statement, and has not been tested in cantonal tax software.
- **Live widgets** («update monthly»): the refresh URL is called by the e-banking without a token, so the prototype keeps the customer's token server-side next to an unguessable key. Production needs a widget-scoped service credential or refresh grant from the bank's IAM.
- **Data loading:** the whole booking history is loaded per session (60 s cache) instead of tailored, paginated API queries per tool. This is fine for the demo volumes, but a large customer would need server-side filtering.
- **Categorisation** is rule-based in code (`categorize`) plus customer corrections; payees the rules leave in «Sonstiges» are categorised once by Apertus 70B (cached per customer, 8B as fallback, `banking/categorizer.py`). The category accuracy of that runtime step was not measured separately (the 15-item comparison in 3.4 covers the 8B and 70B as chat models). Unknown merchants can still land in «Sonstiges».
- **Measured weak spots** (3.5): follow-up questions (0/4 in unseen set 3), named merchants the router does not send to the search tool, and scheduled future payments; 44 % on questions never seen during development against 99 % on the reference set.
- **Traceability:** 53 % of the CHF figures in answers are clickable to transactions (33 % of answers fully). Derived figures (averages, differences, remaining amounts) have no link.
- **8k context of the served 8B:** all tool schemas do not fit, so a router pre-selects tools. A wrong pick leads to a weaker or partial answer; regex hints and the pre-run reduce this but do not eliminate it.
- **Model variance:** answers vary between runs (temperature 0.2). On the gateway, 4/43 answers had a sentence removed by the number guard. The guard prevents wrong numbers but can leave a thinner answer. The adapter was trained on an 8-tool contract; the runtime catalogue relies on its general tool-calling skill.
- **Speech:** the STT service accepts de/en/it/fr only, so Swiss German dialect is transcribed as Standard German. Dialect accuracy was not evaluated. Voice depends on the optional STT service being up.
- **Coverage:** the grading covers ti&m's reference questions and our held-out set; questions outside the tool catalogue fall back to generic search/aggregate tools. The usability timing with non-technical users was not measured.
- **Privacy operations:** deletion functions exist (`store.forget_customer`, `calls.forget`) but are not exposed in the UI. The guardrail log records decision codes. Identifier redaction covers recognizable structured formats, and the semantic review can make mistakes.

## 7. Reproducibility

| Item | Value |
|---|---|
| Code | `main`, commit **`b761399`** (measurements in 3.5) |
| Start | `bash src/start-demo.sh` (Docker Compose ≥ 2.24; asks for `LLM_API_KEY` in `src/trustroom/.env`), then http://localhost:8090 (lukas/lukas2026, jana/jana2026, daniela/daniela2026, marco/marco2026) |
| Model switch | `.env`: `LLM_BASE_URL=https://gateway.keera.ch/api/v1`, `LLM_NAME=apertus-v1-5-8b` (default), or the adapter: `src/finetune/serve_trustroom.sh` (vLLM 0.34.0) and `LLM_NAME=trustroom` |
| Banking data | ti&m `banking-api@sha256:03663841…`, `DEMO_TODAY=2026-11-27` |
| Current eval (3.5) | `python3 -u src/eval/run_eval.py --tr http://localhost:3001 --workers 6` (reference set), `… --extra --group paraphrase --group unseen --group unseen2`, `… --guardrails`, `python3 -u src/eval/run_unseen3.py --tr … --workers 6`, `python3 -u src/eval/trace_coverage.py --tr … --workers 6`; ground truth `python src/eval/ground_truth.py --json src/eval/ground_truth.json` |
| Reference questions (3.4, earlier revision) | `TR_URL=http://localhost:3001 OUT=… python src/eval/old_runners/reference_questions.py`, `python src/eval/old_runners/ref_documents.py` |
| Model comparison | `python src/eval/model_comparison/eval_trustroom.py keera:apertus-v1-5-8b keera:apertus-v1-5-70b local:apertus-8b-base local:trustroom` (temperature 0); `python src/eval/model_comparison/compare_models.py` |
| Fine-tune | `gen_dataset.py` (seed 1127) → `fix_lang.py` → `train_lora.py --epochs 1.5` (data-order seed 0); torch 2.14.0, transformers 5.24.1, peft 0.22.0, 1× RTX PRO 6000 Blackwell (96 GB) |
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
