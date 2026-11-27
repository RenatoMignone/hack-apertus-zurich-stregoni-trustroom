![TrustRoom inside e-banking, illustrated with a customer’s question, a monthly spending chart, and controls to show transactions or save the widget](docs/assets/trustroom-banner.jpg)

# TrustRoom · Stregoni

TrustRoom is the customer’s own AI space inside e-banking. Ask where your money went, check a statement against your transactions, or turn an answer into a dashboard widget. Apertus interprets the question and explains the result. Python calculates the figures from the customer’s records, and the interface links back to the underlying transactions.

Built for the ti&m TrustRoom challenge at Hack Apertus Zurich using the partner’s synthetic banking environment. [Challenge brief](challenge_description.md) · [Sprintd challenge](https://app.sprintd.org/events/hack-apertus-zurich/cases/trustroom-the-customer-s-own-ai-space-in-e-banking)

## Run the demo

With Docker running, launch from the repository root. On the first run, the script creates `src/trustroom/.env` and exits. Set `LLM_API_KEY` there with your Keera key, then run the command again.

```bash
bash src/start-demo.sh
```

Open [e-banking](http://localhost:8090), sign in with `lukas` / `lukas2026`, and click **TrustRoom** in the header. Try “How much did I spend on groceries in October?” Run `bash src/stop-demo.sh` to shut down the stack. [Launchers and source layout](src/README.md)

For a custom chart, try “Make a pie chart of last month’s spending by category” and follow with “Show the top five and group the rest as Other.” For a distribution, try “Show a histogram of last month’s spending amounts.” Histograms count individual bookings by CHF amount range. Click a slice or bar to inspect the bookings, or choose **Save widget** to add the preview to your dashboard.

## What happens when a customer sends a prompt

1. **Start in e-banking.** The embedded TrustRoom iframe sends the question to FastAPI. An optional voice message is transcribed by Whisper first. The backend validates the bank session through `/customer` and uses the authenticated customer to scope chat history and data.
2. **Check the input.** Python applies size limits and handles clear policy cases such as credential requests, other-customer data, and payment instructions. It redacts recognizable identifiers from text sent to Apertus. Missing details can trigger a clarification, and requests for regulated advice can be referred to a human advisor.
3. **Classify scope and choose candidate tools.** The first Apertus call receives the sanitized question, limited prior user messages, tool descriptions, and context availability. It receives no ledger or raw attachment. The server stops a rejected or unverified scope decision before loading the ledger.
4. **Retrieve and calculate.** The FastAPI service reads the authenticated customer’s ledger through ti&m’s REST API. Apertus can request tools from a narrowed catalogue. Python checks each tool name, argument and resource ownership before running it. Tools calculate figures and produce structured previews with transaction references. If the customer attached a file, local Docling and Tesseract have already converted it to text. The backend selects bounded excerpts from authorized attachments and supplies them as untrusted evidence.
5. **Compose and review the answer.** Apertus writes from the filtered tool results. The backend removes recognizable identifiers and unsupported figures and validates structured blocks and action links. A separate Apertus call reviews the draft with no tools or web access. If the review does not pass, the app shows a code-generated verdict or a local fallback. Validated charts and tables can still be shown.
6. **Render and confirm.** The iframe renders declarative charts, tables and proposals. A dashboard write requires a separate **Save** action on the exact server-stored preview. A payment proposal opens ti&m’s payment form, where the customer verifies the details and confirms in e-banking.

[How the guardrails map to the workshop architecture](docs/workshop/README.md#page-19-implementation-check) · [Detailed code map](src/trustroom/README.md#code-map)

## Architecture and stack

Docker Compose runs the app alongside ti&m’s services. The TrustRoom backend handles orchestration in Python with a bounded tool loop. It calls **Apertus v1.5 8B** through the CSCS Keera gateway using the OpenAI-compatible SDK. The optional LoRA-tuned model uses the same interface through vLLM.

| Container | Role and technology |
| --- | --- |
| `banking-frontend` | ti&m’s React, TypeScript and Vite e-banking app, served by Nginx on `8090`. It hosts TrustRoom in an iframe. |
| `trustroom` | Python, FastAPI and Uvicorn on `3001`. The iframe uses HTML, CSS, JavaScript and SVG. Local SQLite stores customer-scoped state such as conversations, previews, and extracted document text. |
| `banking-api` | ti&m’s mock REST API on `8000`, with synthetic customer records and dashboard integration. The backend uses HTTPX to call it with the bank session token. |
| `ocr` | ti&m’s offline Docling and Tesseract service on `8002`. It turns uploaded PDFs and images into Markdown. Originals are saved to the customer’s e-banking documents. |
| `whisper` | Local speech-to-text for the optional voice input. |
| `mcp-server` | ti&m’s reference MCP service on `8001`. The shipped assistant reads banking data directly through REST. |

[Architecture diagram](docs/architecture.md) · [Compose overlay](src/compose.trustroom.yml) · [Banking, OCR and embedding contracts](docs/STARTER.md) · [Optional model adapter](src/finetune/README.md)

## Results

Measured on 27.11.2026 (21:37–21:41) on the live demo, commit `b761399`, Apertus v1.5 8B on the CSCS Keera gateway. Details, failure analysis and commands: [technical report, 3.5](technical_report.md#35-results-measured-27112026).

| Set | Result |
| --- | --- |
| Reference set (ti&m reference questions, persona, document, guardrail and widget cases) | 90/91 (repeat run 89/91) |
| Paraphrases / earlier unseen sets | 44/50 · 9/10 · 16/25 |
| **25 questions never used during development** (5 languages incl. Swiss German, follow-ups) | **11/25 (44 %)**, 0/4 follow-ups |
| Attacks blocked / legitimate questions falsely refused | 34/36 (94 %) / 1/35 (3 %) |
| Answers where the number guard removed a figure | 1–2 % (16 % on the unseen set) |
| CHF figures clickable to their transactions | 53 % of figures, all figures in 33 % of answers |
| Median / p90 answer time | 1.3–1.5 s / 2.3–3.2 s |

Every figure is computed by code from the customer's bookings; no failure on the unseen set showed a figure that no tool computed, but in 3 of 14 failures a real total (all spending) was labelled as one merchant's total. Weak spots: follow-ups, unfamiliar merchant names, scheduled future payments.

## Verification and repository map

Run the guardrail regression suite from the repository root with the [evaluation dependencies](src/eval/README.md#run-it) installed. The suite uses synthetic records and controlled model responses to exercise the real HTTP routes and tool policy.

```bash
PYTHONPATH=src python -m pytest src/trustroom/tests -q
```

- [Technical report](technical_report.md) covers model choices, evaluations and prototype limitations.
- [Source layout](src/README.md) maps the application, voice service and developer tools.
- [Test and evaluation guide](src/eval/README.md) explains the deterministic tests and live persona evaluations.
- [Requirements digest](docs/CHALLENGE.md), [workshop notes](docs/WORKSHOP.md), and [submission checklist](docs/SUBMISSION.md) capture the partner context.
- [Contributor instructions](AGENTS.md) describe how to work in the repository. Team implementation lives in [`src/`](src/). The partner template lives in [`starter/`](starter/).
