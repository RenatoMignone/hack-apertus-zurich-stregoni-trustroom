# TrustRoom (team Stregoni)

The customer's own AI space in the ti&m e-banking: questions by text or voice, answers as a figure, check, chart,
table or widget, every figure computed in Python from the banking API and linked to the bookings behind it.

```
browser ── banking-frontend (ti&m, :8090) ──iframe──► trustroom (this app, :3001)
                                                       ├─► banking-api  (customer data, token-scoped)
                                                       ├─► ocr          (uploaded documents, ti&m)
                                                       ├─► Apertus v1.5 8B (tool choice + wording only)
                                                       └─► Whisper      (voice, self-hosted, optional)
```

## Run
```bash
bash src/start-demo.sh        # from the repo root (or double-click src/start-demo.command on macOS, src/start-demo.cmd on Windows)
# same as: cd starter && docker compose -f docker-compose.yml -f ../src/compose.trustroom.yml up -d --build
# e-banking: http://localhost:8090  (lukas/lukas2026, jana/jana2026, daniela/daniela2026, marco/marco2026)
```
Model settings: copy `.env.example` to `.env` (gateway or our fine-tuned 8B).

## Code map
| File | Role |
|---|---|
| `app.py` | chat loop: input guardrail → tool router (8B picks ≤4 tools) → tools in code → answer → output guard (no number that is not in a tool result) |
| `ledger.py` | customer data from the banking API only; card purchases replace card bills; own transfers flagged |
| `analytics.py`, `tools_*.py` | calculation tools (integer centimes, booking IDs on every figure, a pre-computed verdict for the model) |
| `guardrails.py` | injection, banking secrecy, advice → advisor, no credit, payments only as proposals, off-topic |
| `documents.py`, `tools_documents.py` | upload → bank documents API → ti&m OCR → cross-checks against bookings |
| `tax.py`, `tax_export.py`, `ech0196_pdf.py` | tax dossier (no tax calculation), PDF, eCH-0196 preview with PDF417 barcodes |
| `store.py`, `calls.py` | SQLite: conversations, artifacts, goals, category fixes, tool calls (per customer, deletable) |
| `static/index.html` | the page in the iframe: chat, charts, «Show transactions», pin, refine, history, voice |

Reference-question runs: `src/eval/old_runners/reference_questions.py`, `src/eval/old_runners/ref_documents.py`. Work log: `docs/WORKLOG.md`.
