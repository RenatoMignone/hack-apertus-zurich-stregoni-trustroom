# Work log (branch `nico`)

Every change on this branch is a git commit; this file is the human-readable timeline (what, why, how verified).

| When (27.11.2026) | What | Verified |
|---|---|---|
| 13:16–13:50 | LoRA fine-tune of Apertus v1.5 8B on code-labelled TrustRoom data (236 steps, loss 0.44 → 0.12), adapter `apertus-8b-trustroom-2026-11-27` on our GPU server | training log |
| 13:30 | Probe of ti&m's example TrustRoom: total balance wrong in 5/5 runs for Lukas, 2/5 for Marco (`src/eval/probe_example_total.py`) | API ground truth |
| 13:41 | `src/trustroom/ledger.py`: customer ledger built only from the banking API; card purchases replace card settlements; link IDs kept | Daniela/Jana loads |
| 13:42 | `src/trustroom/analytics.py`: cashflow, spending by category, recurring payments, liquidity forecast (3 layers), savings goal, bill split — integer centimes, every figure with booking IDs | Daniela: negative on 23.12, child support of Nov missing |
| 13:46 | `src/trustroom/tax_mapping.json`: ZH 2026 / BE 2025 return lines from official forms | sources in file |
| 13:58 | `src/trustroom/app.py`: chat backend (tools run in code, output guard, pin to dashboard); dev model = Apertus 8B + LoRA on our GPU server via SSH tunnel; e-banking iframe now points to it (`TRUSTROOM_URL=http://localhost:3001`) | «How much money do I have?» → total 171'930.41 correct, EN + DE |
| 14:00 | Guard fix: date regex no longer eats decimals before a sentence («171'930.41. Dabei») | unit check |
