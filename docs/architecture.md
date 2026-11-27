# TrustRoom architecture (team Stregoni)

Referenced from [`technical_report.md`](../technical_report.md) §2. Everything inside the dashed box runs as
containers in one Docker Compose network on the bank's own infrastructure; the only runtime call that leaves the
TrustRoom container for a model is the OpenAI-compatible Apertus endpoint (by default the CSCS / Keera gateway, which
ti&m defines as «inside the bank» for this challenge; optionally our self-served Apertus 8B + LoRA).

```mermaid
flowchart LR
  subgraph Browser["Customer's browser"]
    EB["ti&m e-banking UI<br/>(banking-frontend :8090)"]
    TRUI["TrustRoom page<br/>(iframe, web/static/index.html)"]
    EB --- TRUI
  end

  subgraph Bank["Bank environment: Docker Compose network, ports bound to 127.0.0.1"]
    TR["trustroom container :3001<br/>FastAPI (app.py)"]
    API["banking-api :8000<br/>(ti&m, token-scoped)"]
    OCR["ocr :8002<br/>(ti&m: Docling + Tesseract)"]
    DB[("SQLite /data<br/>conversations, artifacts,<br/>goals, category fixes, tool calls")]
    STT["Whisper large-v3-turbo<br/>(faster-whisper, optional)"]
  end

  subgraph Model["Apertus v1.5 8B endpoint (OpenAI-compatible)"]
    CSCS["CSCS / Keera gateway<br/>apertus-v1-5-8b (default)"]
    OWN["vLLM 0.34 + LoRA<br/>apertus-8b-trustroom-2026-11-27 (option)"]
  end

  TRUI -- "POST /api/chat {messages, context: access_token}" --> TR
  TR -- "GET /customer /accounts /bookings /cards /loans ... (customer's own token)" --> API
  TR -- "POST /documents, GET content" --> API
  TR -- "POST /convert" --> OCR
  TR -- "POST /transcribe (audio)" --> STT
  TR <--> DB
  TR -- "question + tool catalogue / tool results<br/>(no booking IDs, no token)" --> CSCS
  TR -. "alternative" .-> OWN
  TR -- "PATCH/POST dashboard widgets, deep links /movements?ids=..." --> API
  EB -- "GET /api/widget-data/{key} (monthly refresh)" --> TR
```

## Request pipeline inside `trustroom`

1. Validate the bank session and message. Refuse clear policy violations, prepare eligible payment drafts, and filter recognizable identifiers before model calls.
2. Classify the intent and propose relevant tools in the existing Apertus 8B router. The router receives sanitized user text, the capabilities and tool catalogue. The backend loads the customer ledger only for an authorized request.
3. Validate tool names, argument types and resource ownership. Use the customer's banking API and local OCR. Require exact selected-document IDs and ask for clarification when context is missing.
4. Compute figures and structured result blocks in Python. Keep booking evidence in the UI and give Apertus short, filtered tool results to explain.
5. Check supported numbers and identifiable sensitive fields in the response. Review free-form wording with Apertus without tool or web access. Send approved text or a local fallback alongside the verified blocks.
6. Save dashboard changes only after the customer clicks Save on the preview. The server retrieves the stored block under the current bank identity. Payment drafts open the bank's own review flow.

[Page 19 control mapping and prototype limits](workshop/README.md#page-19-implementation-check)
