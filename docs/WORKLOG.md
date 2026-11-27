# Work log (branch `nico`)

Every change on this branch is a git commit; this file is the human-readable timeline (what, why, how verified).

For current file locations, see the [TrustRoom code map](../src/trustroom/README.md#code-map).

| When (27.11.2026) | What | Verified |
|---|---|---|
| 13:16–13:50 | LoRA fine-tune of Apertus v1.5 8B on code-labelled TrustRoom data (236 steps, loss 0.44 → 0.12), adapter `apertus-8b-trustroom-2026-11-27` on our GPU server | training log |
| 13:30 | Probe of ti&m's example TrustRoom: total balance wrong in 5/5 runs for Lukas, 2/5 for Marco (`src/eval/old_runners/probe_example_total.py`) | API ground truth |
| 13:41 | `src/trustroom/ledger.py`: customer ledger built only from the banking API; card purchases replace card settlements; link IDs kept | Daniela/Jana loads |
| 13:42 | `src/trustroom/analytics.py`: cashflow, spending by category, recurring payments, liquidity forecast (3 layers), savings goal, bill split — integer centimes, every figure with booking IDs | Daniela: negative on 23.12, child support of Nov missing |
| 13:46 | `src/trustroom/tax_mapping.json`: ZH 2026 / BE 2025 return lines from official forms | sources in file |
| 13:58 | `src/trustroom/app.py`: chat backend (tools run in code, output guard, pin to dashboard); dev model = Apertus 8B + LoRA on our GPU server via SSH tunnel; e-banking iframe now points to it (`TRUSTROOM_URL=http://localhost:3001`) | «How much money do I have?» → total 171'930.41 correct, EN + DE |
| 14:00 | Guard fix: date regex no longer eats decimals before a sentence («171'930.41. Dabei») | unit check |
| 14:30 | Requirements review: success is measured on ti&m's reference questions (4 common + 5–8 per persona + 9 with documents); baseline ≈14/43 good, documents 0/9 (`src/eval/reference_questions_run.json`) → tool modules per persona started | `src/eval/old_runners/reference_questions.py` |
| 14:31 | TrustRoom runs as container `trustroom` next to ti&m's 5 services (`src/compose.trustroom.yml`), nothing in `starter/` changed | chat answered from the container |
| 14:33 | eCH-0196 e-tax statement preview as PDF with Macro PDF417 barcodes (SSK guide), decoded back byte-identical by two independent decoders | `src/scripts/verify_ech0196_pdf.py` |
| 14:36 | Marco: 7/7 mortgage reference questions answered correctly (interest 2025 = 8'673.38, matches the bank's interest statement) | `src/eval/ref_marco.json` |
| 14:40 | **Decision: Apertus v1.5 8B only** (fine-tuned LoRA) for tool choice and answer writing; code computes every figure and the verdict. 70B kept only as a measured alternative writer (A/B on the reference questions). Reason: 94% vs 3% tool accuracy, 2.1 s vs 6.8 s, one small model is cheaper to run on-premises | eval 27.11 |
