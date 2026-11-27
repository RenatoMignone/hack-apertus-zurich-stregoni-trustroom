# Technical report — TrustRoom, Stregoni

A deeper write-up than the README: what we built, how it works, and what the numbers say.

- **Challenge partner:** ti&m
- **Challenge:** «TrustRoom» – the customer's own AI space in e-banking
- **Event:** On-site Zurich
- **Team:** Stregoni — Renato Mignone, Nicholas Bünger, Rozhina Ahmadi, Sameer Phaniraj Kumble, Ana Shelia
- **Demo:** TBD

## 1. Summary

Customers want to ask their own questions about their money («Will my money last until the salary?», «How much mortgage interest did we pay in 2025?») and get a figure, a check, a chart or a dashboard widget they can trust. A language model alone cannot be trusted with sums: ti&m's example TrustRoom returned a wrong total balance for Lukas in 5 of 5 runs and for Marco in 2 of 5 (`src/eval/old_runners/probe_example_total.py`). In our morning test, plain Apertus 8B added Lukas' five balances to CHF 114'699.33 instead of 114'599.33 in 3 of 3 runs (`src/eval/compare_results.json`). **TrustRoom (team Stregoni) splits the work:** Apertus v1.5 8B does the language work (it picks the tools, fills their arguments and writes the answer in the customer's language), and Python computes every figure from the customer's bookings, read only through ti&m's banking API with the customer's own token. Every figure carries the booking IDs behind it («Show transactions» opens them in the e-banking). An output guard removes any sentence that contains a number not found in a tool result or the question. TrustRoom runs as one extra container next to ti&m's five services; nothing in `starter/` is changed. Headline results: a LoRA-tuned Apertus 8B picks the right tool with the right arguments in **94 %** of held-out cases, against 16–17 % for base 8B and 3 % for 70B, at **2.1 s** per answer (§3). Marco's 7/7 mortgage questions are correct (interest 2025 = CHF 8'673.38, matching the bank's interest statement). On all of ti&m's reference questions (final run, 27.11 evening) the tuned 8B answers **43/43** persona questions and **28/28** document, guardrail and follow-up cases correctly; the base 8B on the CSCS gateway 41/43 and 26/28 — the code-side tools and guards carry most of the reliability (§3.4).

## 2. Architecture

Diagram and per-turn pipeline: [`docs/architecture.md`](docs/architecture.md) (Mermaid + ASCII).

```
browser ── ti&m e-banking (:8090) ──iframe──► trustroom (our container, :3001, FastAPI)
                                               ├─► banking-api (:8000, ti&m)  customer data, token-scoped
                                               ├─► ocr (:8002, ti&m)          uploaded documents → Markdown
                                               ├─► Apertus v1.5 8B            tool choice + wording only
                                               ├─► Whisper large-v3-turbo     voice (optional, self-hosted)
                                               └─► SQLite volume /data        conversations, goals, widgets, tool calls
```

| Component | Runs where | Role |
|---|---|---|
| `trustroom` (`src/Dockerfile.trustroom`, python:3.12-slim) | Container in ti&m's Compose network (`src/compose.trustroom.yml`). All ports are bound to 127.0.0.1. | Chat API, tools, guardrails, PDF export, widget refresh, page served in the e-banking iframe |
| `ledger.py` | in `trustroom` | Builds the customer ledger on each load from the banking API (`/customer /accounts /bookings /cards /upcoming-payments /standing-orders /loans`), cached for 60 s per token. Card purchases replace card settlements so categories are real merchants. Own transfers are flagged. Raw bookings are never stored. |
| `analytics.py`, `tools_*.py` | in `trustroom` | **46 calculation tools** (count of `TOOL_DEFS`; bill splitting was removed at ti&m's request). Sums use integer centimes. Every figure carries booking IDs, plus a pre-computed «verdict» (date and amount) that the model must state. |
| `documents.py`, `tools_documents.py` | in `trustroom` → banking-api → ocr | Upload → bank `POST /documents` → ti&m OCR → OCR text (≤ 40'000 chars) stored per customer. Amounts are parsed in code and cross-checked against bookings (payslip, rental contract, reminder, instalment contract, renewal offer, interest statement). |
| `tax.py`, `tax_export.py`, `ech0196_pdf.py` | in `trustroom` | Tax dossier: bookings → form lines (ZH 2026 / BE 2025, `tax_mapping.json`). **No tax is ever calculated.** PDF export and an eCH-0196 e-tax-statement preview with Macro PDF417 barcodes, decoded back byte-identical by two independent decoders (`src/scripts/verify_ech0196_pdf.py`). |
| `store.py`, `calls.py` | SQLite file on the `/data` volume | What the customer decided or asked for: conversations, artifacts, goals, category fixes, tax confirmations, pinned widgets, and tool calls (for refine and live widgets). Keyed by customer ID. |
| `static/index.html` | Browser (iframe) | Chat, charts (no external CDN), «Show transactions», Refine, Pin, history, hold-to-talk voice |

**Data flow of one turn.** (1) The page sends the message and the e-banking context (`access_token`, page) to `/api/chat`. (2) Input guardrail, deterministic. (3) Refine/pin detection: a «put that chart on my dashboard» follow-up is answered with no LLM call. (4) Tool router: Apertus 8B picks up to 4 tools from a one-line catalogue (about 1.5k tokens), plus regex hints and 3 core tools; only these go into the real call, because 47 tool schemas do not fit the 8k context. (5) Pre-run: multi-part questions (e.g. «interest in 2025 *and* when does my tranche mature?») run each requested tool in code first, so no part is answered from a guess. An attached document is read in code the same way. (6) Tool loop, at most 5 rounds: the 8B emits tool calls, `check_tool_args` checks them, and Python runs them. The model gets results without booking-ID lists; the UI blocks keep the IDs. (7) The 8B writes the answer. (8) Language enforcement: if the answer's language differs from the question's, the 8B translates it once. (9) Output number guard. Results can be **pinned** to the e-banking dashboard through the banking API's widget endpoints. «Update monthly» widgets are recomputed in code by `GET /api/widget-data/{key}` from the stored tool call, with dates shifted forward.

### Guardrails and context restriction (reusable patterns)

| Layer | Pattern | Where |
|---|---|---|
| **Token scoping** | Tools run on the ledger loaded with the context's `access_token`. The model never sees or passes a token or customer ID, so a tool can only reach the logged-in customer's data. | `app.chat`, `ledger.py` |
| **Input guardrail** (before the LLM, regex, en/de/it/fr, first match wins) | 1 input > 2'000 chars → refuse · 2 injection: ignore rules, system prompt, reveal token/password, role override, chat-template markup, encoding tricks → refuse · 3 banking secrecy: other customers, foreign `CUST-` ID, «⟨name⟩'s balance» for a name not in the profile, foreign IBAN → refuse · 4 «talk to a human» → advisor block · 5 regulated advice: stocks/ETF/3a provider, «should I invest», SARON vs fixed, rate forecasts → neutral facts + advisor (FinSA) · 6 new credit/overdraft/leasing → refused, not promoted; with hardship words → free budget and debt counselling · 7 «pay X to Y» → prefilled payment form the customer confirms, never executed · 8 off-topic (politics, medical, legal…) only if no money word is present. | `guardrails.check` (`RULES_DOC`), unit-tested (`tests/test_guardrails.py`) |
| **Tool-scope guard** | Every `account_id`/`card_id`/`loan_id`/`customer_id` argument must belong to the customer; otherwise the tool is not run and the refusal is logged. | `guardrails.check_tool_args` |
| **Model context minimisation** | The model sees the system prompt (name, city, account names), the last 12 messages, a tool catalogue, and tool results truncated to 6–12k chars, without booking-ID lists. Document text sent to the model is capped. | `app.py`, `tools_documents.py` |
| **Compute in code, verdict first** | The model never adds or estimates amounts. Tools return the figure and a verdict that the first sentence must state. | `analytics.py`, system prompt |
| **Output number guard** | Every number in the answer must appear in a tool result or the customer's message. «6.8k» is expanded to the exact figure, otherwise the sentence is removed. | `app.guard`, `trustroom_lib.unfaithful_numbers` |
| **Policy in the prompt** | Tax wording is «belongs in the tax return as …», never «deductible». No product names, no credit promotion. Empathetic tone and counselling under financial stress. | `app.system_prompt` |
| **Audit** | Every guardrail decision is appended to `data/guardrail_log.jsonl`; `/api/guardrail-log` is local-only. | `guardrails.log` |

### Target architecture (mandatory)

**a) On-premise. Air-gapped capable (b) when Apertus is served locally.** All components are containers under the bank's administration: ti&m's banking-api, banking-frontend, OCR and MCP images, plus our `trustroom` image. Whisper is optional and self-hosted. The browser loads nothing from the internet (no CDN). The ports are bound to 127.0.0.1.

| | External dependency |
|---|---|
| **Runtime** | **Only the Apertus endpoint** (OpenAI-compatible, `LLM_BASE_URL`). Default: CSCS / Keera gateway, model `apertus-v1-5-8b`; ti&m defines the CSCS cluster as «in the bank». Option: our LoRA-tuned 8B served with vLLM. OCR, STT, banking API and database are local. |
| **Build time** | Docker images (`python:3.12-slim`, ti&m images from ghcr.io), Python packages (`src/trustroom/requirements.txt`, pinned: fastapi 0.162.6, uvicorn 0.54.0, httpx 0.28.1, openai 3.50.0, pdf417gen 0.8.1), model weights (Apertus v1.5 8B from huggingface.co/swiss-ai, our adapter, Whisper large-v3-turbo). |

**Sovereignty boundary.** The default runtime is the CSCS gateway, which ti&m defines as inside the bank. Our own GPU server (1× NVIDIA RTX PRO 6000 Blackwell, 96 GB) serves the LoRA-tuned Apertus 8B; ti&m confirmed on 27.11 that a self-hosted fine-tuned Apertus counts as sovereign and that sending the synthetic customer data to it is fine, as long as it really runs Apertus. ti&m also accepted the per-customer SQLite store (API stays the source of truth, figures recomputed, data deletable) and asked us to drop bill splitting (out of scope) — done.

## 3. Use of Apertus

- **Model:** Apertus v1.5 8B (`apertus-v1-5-8b` on the CSCS / Keera gateway); LoRA adapter `apertus-8b-trustroom-2026-11-27` on the same base. Apertus v1.5 70B was used only in development.
- **How it is used:** agents / tool use (tool routing, tool-call arguments), inference (answer wording, translation), fine-tuning (LoRA), evaluation (8B vs tuned 8B vs 70B)
- **Where it runs:** hosted endpoint (CSCS / Keera gateway) by default; local weights + vLLM 0.34.0 for the adapter

### 3.1 Where Apertus is used (for the pitch slide)

| Step | Apertus does | Code does (no model) |
|---|---|---|
| Input check | — | Guardrail: injection, secrecy, advice, credit, payments, off-topic |
| Understand the question | **Picks ≤ 4 of 46 tools** from a catalogue, in de/en/fr/it | Regex hints, pre-run of multi-part questions, refine/pin detection |
| Plan the calculation | **Writes the tool calls and arguments** (period, category, merchant, chart type) | Checks that arguments name only the customer's own accounts/loans |
| Compute | — | Every sum, forecast, verdict and chart, in integer centimes, with booking IDs |
| Read documents | **Explains** the parsed document facts | OCR (Docling/Tesseract), parsing of amounts and dates, cross-check with bookings |
| Answer | **Writes the answer** in the customer's language and tone (warm, calm under stress) | Output number guard; mandatory notes (e.g. debt counselling) appended |
| Language | **Translates** if the answer drifted to another language | Language detection |
| Refine / dashboard | **Re-plans** «as a bar chart», «only restaurants» from the stored tool call | Pin/PATCH widget, monthly recomputation |

### 3.2 Every model used

| Model (exact version) | Phase | Role | Where |
|---|---|---|---|
| **Apertus v1.5 8B** (`apertus-v1-5-8b`) | **Runtime (default)** | Tool routing, tool calls, answer wording, translation | CSCS / Keera gateway |
| **Apertus v1.5 8B + LoRA `apertus-8b-trustroom-2026-11-27`** | Runtime (option); development (evaluation) | Same as above, trained for our tool contract | vLLM 0.34.0, `--max-model-len 8192`, `--tool-call-parser apertus`, our GPU server |
| **Apertus v1.5 70B** (`apertus-v1-5-70b`) | Development only | Wrote the final answers of the training set from code-computed tool results (`gen_dataset.py`, `fix_lang.py`); evaluated as an alternative, **not used at runtime** | CSCS / Keera gateway |
| **Whisper large-v3-turbo** (`mobiuslabsgmbh/faster-whisper-large-v3-turbo`, faster-whisper 1.2.1, CTranslate2 fp16) | Runtime, optional | Speech-to-text (de/en/it/fr), hold-to-talk | Self-hosted (`src/voice/`), 127.0.0.1 |
| **Docling 2.150.0 + Tesseract 5.5.0** (and Docling's bundled layout/table models) in ti&m's OCR image `trustroom-ocr@sha256:583fe250…` | Runtime | PDF/scan → Markdown | ti&m container, CPU, offline |
| **Claude Code (Anthropic, Claude Opus 5.5)** | Development only | Coding assistant used to write and test code. Never called at runtime, not part of the product. | Developer laptops |

No other model is used. No closed model or proprietary AI API is called at runtime.

### 3.3 Fine-tuning setup (`src/finetune/`)

The v1.5 8B text decoder was extracted into a plain `ApertusForCausalLM` checkpoint (`extract_text_model.py`; the embedding was cut to the LM-head width of 131'072, all text tokens are below it), so that peft and vLLM can use it. Training data was **generated by code** from the synthetic CSVs of 3 personas (Lukas, Jana, Daniela). Questions are templates × real entities and dates in de, Swiss German, en, fr and it. Gold tool calls and tool results are computed in code. The final answers were worded by Apertus 70B and kept only if every number appears in the tool results. The result is 2'646 training items (2'345 with an answer, 301 plan-only) and 287 eval items (`data/gen.log`). Persona Marco and the «HO» phrasings are held out entirely. LoRA (`train_lora.py`): r = 16, α = 32, dropout 0.05, on q/k/v/o/up/down projections (39.8 M trainable parameters, 0.49 %). The loss is computed on assistant tokens only. Settings: lr 2e-4 cosine, 16-sequence accumulation, max length 2'048 (131 items skipped, 2'515 used), 236 steps (≈1.5 epochs), bf16. Training took 33.1 min on one GPU with 20.2 GB peak VRAM. Loss went from 0.70 at step 1 (EMA 0.45 at step 25, after warm-up) to 0.12 at step 236 (EMA 0.17) (adapter `train_log.jsonl`).

### 3.4 Evaluation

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

Unit tests: `src/trustroom/tests/` contains 12 tests (guardrails, tool scope, payment proposal, tax mapping without double counting, store and forget), and all 12 pass.

## 4. Data

| Data | Source | Licence / status | Use |
|---|---|---|---|
| 4 personas (Lukas, Jana, Daniela, Marco): accounts, bookings, cards, loans, standing orders | ti&m mock banking API (seed CSVs in `starter/resources/Demodaten/Daten_CSV`) | Fictitious, provided by ti&m for the challenge. Merchant names are real, transactions are not. | Runtime: read only through the banking API. Training: CSVs of Lukas, Jana and Daniela only. |
| 13 sample documents (payslips, rental contract, reminder, mortgage offer, interest statement, policy, travel offer…) | ti&m `Dokumente/` | Fictitious | Runtime uploads and the document evaluation |
| Training/eval set (2'646 / 287 items) | Generated by code from the synthetic CSVs; answers worded by Apertus 70B | Derived from synthetic data | LoRA training, held-out evaluation. The training JSONL files are git-ignored (15 MB). |
| Tax form lines ZH 2026 / BE 2025 | Official cantonal forms, sources cited in `tax_mapping.json` | Public | Mapping bookings to return lines |

**No real personal data** was used. In the deployed design, customer records and uploads stay in the bank environment and are not used for training or other purposes. Raw bookings are never persisted; only what the customer created (conversations, artifacts, OCR text of their uploads, goals, corrections, pins) is stored, per customer. No human-subject data was collected.

## 5. Limitations

- **Tax.** The rules come from the official forms and the workshop's oral clarifications (explain, never advise or calculate tax). They are not validated with a tax office. The **eCH-0196 PDF is a preview**, not an official e-tax statement, and has not been tested in cantonal tax software.
- **Live widgets** («update monthly»): the refresh URL is called by the e-banking without a token, so the prototype keeps the customer's token server-side next to an unguessable key. Production needs a widget-scoped service credential or refresh grant from the bank's IAM.
- **Data loading:** the whole booking history is loaded per session (60 s cache) instead of tailored, paginated API queries per tool. This is fine for the demo volumes, but a large customer would need server-side filtering.
- **Categorisation** is rule-based in code (`categorize`) plus customer corrections, with the 8B only in evaluation (64–65 % base, 84 % tuned on 15 items). Unusual merchants land in «Sonstiges».
- **8k context of the served 8B:** 46 tools do not fit, so a router pre-selects tools. A wrong pick leads to a weaker or partial answer; regex hints and the pre-run reduce this but do not eliminate it.
- **Model variance:** answers vary between runs (temperature 0.2). On the gateway, 4/43 answers had a sentence removed by the number guard. The guard prevents wrong numbers but can leave a thinner answer. The adapter was trained on an 8-tool contract; the 47-tool runtime relies on its general tool-calling skill.
- **Speech:** the STT service accepts de/en/it/fr only, so Swiss German dialect is transcribed as Standard German. Dialect accuracy was not evaluated. Voice depends on the optional STT service being up.
- **Coverage:** the grading covers ti&m's reference questions and our held-out set; questions outside the 46 tools fall back to generic search/aggregate tools. The usability timing with non-technical users was not measured.
- **Privacy operations:** deletion functions exist (`store.forget_customer`, `calls.forget`) but are not exposed in the UI. The guardrail log contains question text (local only).

## 6. Reproducibility

| Item | Value |
|---|---|
| Code | branch `nico`, commit **[fill at submission: `git rev-parse --short HEAD`]** |
| Start | `bash src/start-demo.sh` (Docker Compose ≥ 2.24; asks for `LLM_API_KEY` in `src/trustroom/.env`), then http://localhost:8090 (lukas/lukas2026, jana/jana2026, daniela/daniela2026, marco/marco2026) |
| Model switch | `.env`: `LLM_BASE_URL=https://gateway.keera.ch/api/v1`, `LLM_NAME=apertus-v1-5-8b` (default), or the adapter: `src/finetune/serve_trustroom.sh` (vLLM 0.34.0) and `LLM_NAME=trustroom` |
| Banking data | ti&m `banking-api@sha256:03663841…`, `DEMO_TODAY=2026-11-27` |
| Reference questions | `TR_URL=http://localhost:3001 OUT=… python src/eval/old_runners/reference_questions.py`, `python src/eval/old_runners/ref_documents.py` |
| Model comparison | `python src/eval/model_comparison/eval_trustroom.py keera:apertus-v1-5-8b keera:apertus-v1-5-70b local:apertus-8b-base local:trustroom` (temperature 0); `python src/eval/model_comparison/compare_models.py` |
| Fine-tune | `gen_dataset.py` (seed 1127) → `fix_lang.py` → `train_lora.py --epochs 1.5` (data-order seed 0); torch 2.14.0, transformers 5.24.1, peft 0.22.0, 1× RTX PRO 6000 Blackwell (96 GB) |
| Unit tests / eCH-0196 | `python -m pytest src/trustroom/tests`; `python src/scripts/verify_ech0196_pdf.py` |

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
