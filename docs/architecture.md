# TrustRoom architecture (team Stregoni)

Referenced from [`technical_report.md`](../technical_report.md) §2. Everything inside the dashed box runs as
containers in one Docker Compose network on the bank's own infrastructure; the only runtime call that leaves the
TrustRoom container for a model is the OpenAI-compatible Apertus endpoint (by default the CSCS / Keera gateway, which
ti&m defines as «inside the bank» for this challenge; optionally our self-served Apertus 8B + LoRA).

```mermaid
flowchart LR
  subgraph Browser["Customer's browser"]
    EB["ti&m e-banking UI<br/>(banking-frontend :8090)"]
    TRUI["TrustRoom page<br/>(iframe, static/index.html)"]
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

## Request pipeline inside `trustroom` (one chat turn)

```
customer message
  │
  ├─1 input guardrail (guardrails.check, regex, no model) ── refuse / redirect / advisor ──► fixed answer, LLM never called
  │
  ├─2 refine / pin detection (calls.py: tool call behind the result being refined; «put that on my dashboard» → no LLM)
  │
  ├─3 tool router: Apertus 8B picks ≤4 of 47 tools from a one-line catalogue (+ regex hints, + 3 core tools)
  │      pre-run: multi-part questions (e.g. mortgage interest AND tranche maturity) → each tool run in code first
  │      attachment: read_document run in code (OCR text + parsed amounts + cross-checks with bookings)
  │
  ├─4 tool loop (≤5 rounds): Apertus 8B emits tool calls → check_tool_args (own accounts/loans/cards only)
  │      → tools run in Python on the customer's ledger (integer centimes, booking IDs, pre-computed verdict)
  │      → result to the model WITHOUT booking-ID lists; charts/tables built in code WITH booking IDs
  │
  ├─5 answer wording by Apertus 8B (system prompt: tone, tax wording, no advice/credit, state the verdict)
  ├─6 language enforcement (answer language ≠ question language → 8B translates once, numbers kept)
  └─7 output number guard: every number must occur in a tool result or the customer's message;
         abbreviations («6.8k») expanded to the exact figure, otherwise the sentence is removed
  ▼
reply + blocks (KPI / chart / table / forecast / proposal / advisor) with «Show transactions» → /movements?ids=…
```
