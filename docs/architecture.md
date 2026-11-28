# TrustRoom architecture (team Stregoni)

The demo uses a Docker Compose network for the frontend, TrustRoom backend, banking API, OCR and local speech-to-text. SQLite stays in the TrustRoom container's data mount. The backend calls the OpenAI-compatible Apertus endpoint: Apertus v1.5 8B for semantic scope, planning, QuerySpec and wording; Apertus v1.5 70B for payee categories, the payee resolver, whole-document reading with a calculator, the answer critic (one re-plan) and the planner fallback. No closed model is called. The endpoint is CSCS Keera, which ti&m treats as inside the bank for this challenge. LoRA adapters v1/v2/v3 on Apertus 8B were development experiments only and are not used at runtime. Speech-to-text: Whisper small in the local container; for the demo, Whisper large-v3-turbo self-hosted on our GPU server or a Mac (MLX) and reached via `STT_FAST_URL`, carrying only the audio. An iOS TestFlight app (WebView of the same e-banking) reaches the demo through a Cloudflare Tunnel with an access key: a demo-access add-on outside the sovereignty boundary, not part of the product. [Runtime overview](../README.md#architecture-and-stack) · [Technical report](../technical_report.md#2-architecture)

```mermaid
flowchart LR
  subgraph Browser["Customer's browser"]
    EB["ti&m e-banking UI"]
    TRUI["TrustRoom page<br/>(iframe, web/static/index.html)"]
    EB --- TRUI
  end

  subgraph Bank["Bank environment: Docker Compose network, ports bound to 127.0.0.1"]
    Front["banking-frontend :8090<br/>(React static app)"]
    TR["trustroom container :3001<br/>FastAPI (app.py)"]
    API["banking-api :8000<br/>(ti&m, token-scoped)"]
    OCR["ocr :8002<br/>(ti&m: Docling + Tesseract)"]
    DB[("SQLite /data<br/>conversations, artifacts,<br/>goals, category fixes, tool calls")]
    STT["whisper<br/>(local Whisper small, CPU;<br/>demo: large-v3-turbo GPU / MLX)"]
  end

  subgraph Model["Apertus endpoint (OpenAI-compatible)"]
    CSCS["CSCS / Keera gateway<br/>apertus-v1-5-8b (router, planner, QuerySpec, wording)<br/>apertus-v1-5-70b (payees, resolver, documents, critic, planner fallback)"]
  end

  Front -- "serves" --> EB
  TRUI -- "POST /api/chat" --> TR
  TR -- "GET /customer /accounts /bookings /cards /loans ... (customer's own token)" --> API
  TRUI -- "POST /api/evidence, /api/trace<br/>(figure → bookings, card purchases)" --> TR
  TR -- "POST /documents" --> API
  TR -- "POST /convert" --> OCR
  TR -- "POST /transcribe (audio)" --> STT
  TR <--> DB
  TR -- "question + tool catalogue / tool results<br/>(no booking IDs, no token)" --> CSCS
  TR -- "POST or PATCH confirmed dashboard widget" --> API
  EB -- "GET /api/widget-data/{key} (monthly refresh)" --> TR
```

The reference `mcp-server` also starts in Compose. TrustRoom uses the REST connection shown here for live data. [Request workflow](../README.md#what-happens-when-a-customer-sends-a-prompt) · [Page 19 control mapping and prototype limits](workshop/README.md#page-19-implementation-check)

**Inside the `trustroom` container, one turn:** deterministic input guardrail → semantic scope router (8B) → QuerySpec path for spending, income and list questions (code + one 8B call fill a structured query, code executes it, slot check, follow-ups patch the stored spec) or specific computed tools (salary, rent, child support, bills, affordability, mortgage, documents) → 8B answer wording (70B for whole documents) → number guard (figures only from tool results or the customer's own attached document) → 70B answer critic with one re-plan → computed-template fallback. SQLite state is per customer and deletable from the UI («Your data» / «Forget my data»). Each CHF figure in the reply is linked to its bookings and card purchases. Payments are prefilled proposals in ti&m's form, never executed. [Pipeline details](../technical_report.md#2-architecture)
