# TrustRoom architecture (team Stregoni)

The demo uses a Docker Compose network for the frontend, TrustRoom backend, banking API, OCR and local speech-to-text. SQLite stays in the TrustRoom container's data mount. The backend calls the OpenAI-compatible Apertus endpoint for semantic scope, tool selection, wording and review (Apertus v1.5 8B), and for categorising payees the keyword rules do not know (Apertus v1.5 70B, one cached call per new payee, 8B as fallback). No closed model is called. The default is CSCS Keera, which ti&m treats as inside the bank for this challenge. A self-hosted Apertus 8B with the team's adapter is optional. [Runtime overview](../README.md#architecture-and-stack) · [Technical report](../technical_report.md#2-architecture)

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
    STT["whisper<br/>(local faster-whisper)"]
  end

  subgraph Model["Apertus endpoint (OpenAI-compatible)"]
    CSCS["CSCS / Keera gateway<br/>apertus-v1-5-8b (default: router, answers, reviewer)<br/>apertus-v1-5-70b (payee categories, cached)"]
    OWN["vLLM 0.34 + LoRA<br/>apertus-8b-trustroom-2026-11-27 (option)"]
  end

  Front -- "serves" --> EB
  TRUI -- "POST /api/chat" --> TR
  TR -- "GET /customer /accounts /bookings /cards /loans ... (customer's own token)" --> API
  TR -- "POST /documents" --> API
  TR -- "POST /convert" --> OCR
  TR -- "POST /transcribe (audio)" --> STT
  TR <--> DB
  TR -- "question + tool catalogue / tool results<br/>(no booking IDs, no token)" --> CSCS
  TR -. "alternative" .-> OWN
  TR -- "POST or PATCH confirmed dashboard widget" --> API
  EB -- "GET /api/widget-data/{key} (monthly refresh)" --> TR
```

The reference `mcp-server` also starts in Compose. TrustRoom uses the REST connection shown here for live data. [Request workflow](../README.md#what-happens-when-a-customer-sends-a-prompt) · [Page 19 control mapping and prototype limits](workshop/README.md#page-19-implementation-check)
