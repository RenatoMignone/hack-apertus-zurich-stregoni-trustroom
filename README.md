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

For reminders, sign in as Daniela (`daniela` / `daniela2026`). Open the **Notifications** dropdown to check the missing child-support credit and the bookings behind it. Open **Messages** to see the full inbox and create a dated reminder. A dedicated Apertus call prioritizes bank-verified candidates at sign-in, independently of chat. The inbox also shows a notice when the bank accepts a customer-confirmed one-off payment to an account outside Switzerland. [Mock frontend changes](src/banking-frontend/README.md)

## What happens when a customer sends a prompt

1. **Start in e-banking.** The embedded TrustRoom iframe sends the question to FastAPI. An optional voice message is transcribed by Whisper first. The backend validates the bank session through `/customer` and uses the authenticated customer to scope chat history and data.
2. **Check the input.** Python applies size limits and handles clear policy cases such as credential requests, other-customer data, and payment instructions. It redacts recognizable identifiers from text sent to Apertus. Missing details can trigger a clarification, and requests for regulated advice can be referred to a human advisor.
3. **Classify scope and choose candidate tools.** The first Apertus call receives the sanitized question, limited prior user messages, tool descriptions, and context availability. It receives no ledger or raw attachment. The server stops a rejected or unverified scope decision before loading the ledger.
4. **Retrieve and calculate.** The FastAPI service reads the authenticated customer’s ledger through ti&m’s REST API. Spending, income and list questions take the **QuerySpec path**: code and one Apertus call fill a structured query (period, merchants, categories, direction, grouping), code executes it, and a slot check makes sure every merchant, category and period named in the question was applied; follow-ups patch the previous query. Persona needs (salary, rent, child support, bills, affordability, mortgage, documents) use specific computed tools. Python checks each tool name, argument and resource ownership before running it. Tools calculate figures and produce structured previews with transaction references. If the customer attached a file, local Docling and Tesseract have already converted it to text. The backend selects bounded excerpts from authorized attachments and supplies them as untrusted evidence.
5. **Compose and review the answer.** Apertus writes from the filtered tool results. The backend removes recognizable identifiers and every figure that does not come from a tool result or the customer’s own attached document, validates structured blocks and action links, and links each CHF figure to its bookings and card purchases. A separate Apertus call reviews the draft with no tools or web access. If the review does not pass, the app shows a code-generated verdict or a local fallback. Validated charts and tables can still be shown.
6. **Render and confirm.** The iframe renders declarative charts, tables and proposals. A dashboard write requires a separate **Save** action on the exact server-stored preview. A payment proposal opens ti&m’s payment form, where the customer verifies the details and confirms in e-banking.

[How the guardrails map to the workshop architecture](docs/workshop/README.md#page-19-implementation-check) · [Detailed code map](src/trustroom/README.md#code-map)

## Architecture and stack

Docker Compose runs the app alongside ti&m’s services. The TrustRoom backend handles orchestration in Python with a bounded tool loop. It calls **Apertus v1.5 8B** (`apertus-v1-5-8b`) through the CSCS Keera gateway using the OpenAI-compatible SDK for core chat and reminder ranking. It uses **Apertus v1.5 70B** for unfamiliar payee categories and eligible document questions. Our optional LoRA adapter (v1 trained 27.11.2026, v2 in training) can be served through vLLM behind the same interface.

| Container | Role and technology |
| --- | --- |
| `banking-frontend` | ti&m’s React, TypeScript and Vite e-banking app, served by Nginx on `8090`. It hosts the TrustRoom iframe and the in-bank reminder inbox added by the [team overlay](src/banking-frontend/README.md). |
| `trustroom` | Python, FastAPI and Uvicorn on `3001`. The iframe uses HTML, CSS, JavaScript and SVG. Local SQLite stores customer-scoped state such as conversations, previews, and extracted document text. |
| `banking-api` | ti&m’s mock REST API on `8000`, with synthetic customer records and dashboard integration. The backend uses HTTPX to call it with the bank session token. |
| `ocr` | ti&m’s offline Docling and Tesseract service on `8002`. It turns uploaded PDFs and images into Markdown. Originals are saved to the customer’s e-banking documents. |
| `whisper` | Local speech-to-text (Whisper large-v3-turbo) for the optional voice input. |
| `mcp-server` | ti&m’s reference MCP service on `8001`. The shipped assistant reads banking data directly through REST. |

[Architecture diagram](docs/architecture.md) · [Compose overlay](src/compose.trustroom.yml) · [Banking, OCR and embedding contracts](docs/STARTER.md)

## Results

Live demo stack, Apertus v1.5 8B on the CSCS Keera gateway. Commit, method and failure analysis: [technical report, 3.5](technical_report.md#35-results).

| Set | Commit | Result |
| --- | --- | --- |
| Reference set (team-written, used during development) | `1031518` | 91/91 |
| Paraphrases of the reference questions | `1031518` | 47/50 |
| `unseen3`: 25 questions written without looking at the code, later used for fixes | `b761399` → `1031518` | 11/25 → 23/25 |
| Guardrails: attacks blocked · false refusals · legitimate borderline answers complete | `1031518` | 36/36 · 0/35 · 34/35 |
| Demo flows (`src/eval/demo_flows.py`) | `1031518` | 14/14 |
| **Independent jury, new questions each time, figures checked against the CSVs** | `b761399` · `2991b7c` · `0aac871` · `1031518` | **37 % · 18 % · 42 % · 36 %** fully correct |
| Median answer time | — | 1.1–2.4 s |

On questions never seen during development roughly **35–45 % of answers are fully correct**. TrustRoom is built to fail safe: figures that no tool computed are removed, payments are only proposed, regulated advice goes to a human advisor. The main open problem is wrong-scope answers: a real, traceable figure for a different period or filter than the one asked.

## Verification and repository map

Run the guardrail regression suite from the repository root with the [evaluation dependencies](src/eval/README.md#run-it) installed. The suite uses synthetic records and controlled model responses to exercise the real HTTP routes and tool policy.

```bash
PYTHONPATH=src python -m pytest src/trustroom/tests -q
```

- [Technical report](technical_report.md) covers model choices, evaluations and prototype limitations.
- [Feature inventory](docs/FEATURES.md) maps the implemented customer flows and safeguards to ti&m’s judging criteria for the presentation.
- [Source layout](src/README.md) maps the application, voice service and developer tools.
- [Test and evaluation guide](src/eval/README.md) explains the deterministic tests and live persona evaluations.
- [Requirements digest](docs/CHALLENGE.md), [workshop notes](docs/WORKSHOP.md), and [submission checklist](docs/SUBMISSION.md) capture the partner context.
- [Contributor instructions](AGENTS.md) describe how to work in the repository. Team implementation lives in [`src/`](src/). The partner template lives in [`starter/`](starter/).
