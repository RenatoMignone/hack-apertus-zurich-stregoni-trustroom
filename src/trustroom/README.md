# TrustRoom (team Stregoni)

The customer's own AI space in ti&m e-banking. Python calculates figures from the banking API and keeps links to the supporting bookings. The [request workflow and container map](../../README.md#what-happens-when-a-customer-sends-a-prompt) describe the end-to-end architecture.

```
browser ── banking-frontend (ti&m, :8090) ──iframe──► trustroom (this app, :3001)
                                                       ├─► banking-api  (customer data, token-scoped)
                                                       ├─► ocr          (uploaded documents, ti&m)
                                                       ├─► Apertus v1.5 8B (scope, tool choice, wording, review)
                                                       └─► Whisper      (voice, self-hosted, optional)
```

## Run
```bash
bash src/start-demo.sh        # from the repo root (or double-click src/start-demo.command on macOS, src/start-demo.cmd on Windows)
# same as: cd starter && docker compose -f docker-compose.yml -f ../src/compose.trustroom.yml up -d --build
# e-banking: http://localhost:8090  (lukas/lukas2026, jana/jana2026, daniela/daniela2026, marco/marco2026)
```
Configure the gateway or adapter in `src/trustroom/.env`. Shut down the stack with `bash src/stop-demo.sh` from the repository root.

## Code map

| Path | Responsibility |
| --- | --- |
| [`app.py`](app.py) | FastAPI entry point. Registers the routers and serves the iframe. |
| [`assistant/`](assistant/) | `chat.py` runs a turn. `routing.py` classifies scope and selects tools, `guardrails.py` checks input and redacts model-bound data, `output.py` checks replies, and `refinement.py` handles follow-ups. `reminders.py` ranks verified inbox candidates in a separate call. |
| [`tools/`](tools/README.md) | Tool catalogue, argument validation, execution, and banking features grouped by task. |
| [`banking/`](banking/) | Token-scoped ledger from the banking API, transaction categorization, and reusable calculations. |
| [`documents/`](documents/) | `uploads.py` reads documents with ti&m OCR and saves the originals to the bank. `analysis.py` selects relevant excerpts and checks supported figures against bookings. |
| [`tax/`](tax/) | Dossier, PDF and eCH-0196 exports. The form mapping and official schemas live with the code that uses them. |
| [`persistence/`](persistence/) | SQLite for conversations, artifacts, goals, category overrides, tool calls, and customer reminder state. Local data lives in `trustroom/data/`. |
| [`web/`](web/) | Bank session checks, dashboard confirmation and refresh, alerts, the reminder inbox API, conversation history, voice proxy, and the embedded [frontend](web/static/index.html). |
| [`tests/`](tests/) | Unit and guardrail regression tests using synthetic fixtures. |

For a chat turn, start at [`assistant/chat.py`](assistant/chat.py) and follow the call to [`tools/execution.py`](tools/execution.py). Dashboard writes start at [`web/widgets.py`](web/widgets.py) after the customer confirms a preview. The [end-to-end evaluation](../eval/README.md) exercises the same HTTP entry points.

## Attach evidence to a question

Use the paperclip to add up to four PDFs, images (PNG, JPEG, TIFF, WebP or BMP), or Word documents. Wait for each file to show **text ready** and ask a question, such as “What is the total on this invoice, and did I pay it?” The file chips stay available for follow-up turns in the open chat. Remove a chip to stop sending its excerpts on later turns. The original stays in the customer's e-banking documents.

OCR runs in ti&m's local container. The model receives relevant Markdown excerpts as untrusted evidence alongside any banking tool results. OCR can miss text in blurry scans, handwriting or QR codes, so verify unclear amounts against the original. [Partner OCR guide](../../starter/docs/ocr.md)
