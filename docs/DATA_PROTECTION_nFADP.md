# TrustRoom: data protection under the Swiss nFADP

Self-assessment of TrustRoom against the revised Federal Act on Data Protection (nFADP / revDSG, SR 235.1, in force
since 1.9.2023) and the Data Protection Ordinance (DPO / DSV, SR 235.11). **TrustRoom is designed to comply; this is
an engineering self-assessment, not a legal opinion or a certification.**

**Roles.** The bank is the controller. TrustRoom runs inside the bank's perimeter as part of its e-banking. The
processors are the Apertus endpoint (CSCS, Keera gateway, Switzerland), ti&m's OCR and banking API, and the
speech-to-text service (faster-whisper on our own GPU server in Switzerland for the demo, or on the bank's hardware in
production).

**What is stored** (SQLite on the `/data` volume, keyed by `customer_id`): conversations and messages, generated files
and widgets, goals, category fixes, reminders, uploaded documents' OCR text and QR data, tool calls (used for refine
and live widgets), plus the feedback and answer logs (`feedback.jsonl`, `answers.jsonl`, redacted).
**What is not stored:** bank bookings, accounts and cards. They are read live with the customer's token and held in
memory for at most 60 s (`banking/ledger.py:24`). The original uploaded files stay in the bank's document store.

Status: ✅ compliant · ◐ partial (residual work for a production deployment) · ✗ gap.

| Article | Requirement | How TrustRoom complies | Evidence | Status |
|---|---|---|---|---|
| Art. 6(1)-(2) | Lawful, in good faith, proportionate | Processing is limited to the authenticated customer's own data, for questions the customer asks. A token-bound session is used, and the customer ID is never taken from the request body. | `web/sessions.py:13`, `web/privacy.py` (customer from the token) | ✅ |
| Art. 6(3) | Purpose limitation, recognisable purpose | Only finance questions about the customer's own money are answered. Other topics, other customers' data and foreign IBANs are refused. The purpose is stated in the privacy API (`purpose`). | `assistant/guardrails.py:689` (foreign IBAN), `web/privacy.py:243` | ✅ |
| Art. 6(2), 6(4) | Data minimisation, storage limitation | No copy of bookings is kept. The model gets sanitised questions and short tool results, never the token, raw bookings or booking IDs. **New:** feedback and answer logs are deleted after `TRUSTROOM_LOG_RETENTION_DAYS` (default 180). The chat history is kept until the customer deletes it. | `web/feedback.py:65-110` (`prune_logs`), `banking/ledger.py:24` | ◐ (production: retention period for inactive chats) |
| Art. 6(5) | Accuracy | Every CHF figure is computed in code and linked to the bookings behind it. An answer critic and a claim check run against the computed figures. Wrong category fixes can be changed. | `assistant/critic.py`, `assistant/claims.py` | ✅ |
| Art. 7 | Privacy by design and by default | Nothing is used for training. Widgets are saved only after a separate click, and payments are only prefilled forms. Logs are redacted (IBAN, card numbers and others). The `FEEDBACK_URL` hook is off by default. | `assistant/guardrails.py:817` (`redact`), `web/feedback.py:56` | ✅ |
| Art. 8 + DPO Art. 1-6 | Data security (confidentiality, integrity, availability, traceability) | The bank token is sent only in the `Authorization` header (never in a URL), and live-widget tokens are kept server-side. Every query is scoped by `customer_id`. Deletions are audited with a salted hash and counts only. Atomic file rewrites are used. | `web/privacy.py:272` (`_audit`), `web/feedback.py` (export via header) | ◐ (production: encryption at rest per customer, backups, access logging; see report §8) |
| Art. 9 | Processors | All processors (CSCS/Keera, ti&m OCR and banking API, STT) are in Switzerland and named in the report. | `technical_report.md` §2 | ◐ (data processing agreements are the bank's to sign) |
| Art. 12 | Record of processing activities | The table above and the «What is stored» list cover categories, purposes, recipients and retention. | this file | ◐ (the bank keeps the formal record) |
| Art. 16-17 | Disclosure abroad | No disclosure abroad. The language model runs at CSCS, speech recognition runs on our own machines, and OCR and the banking API belong to the bank. The runtime code calls only these endpoints. | `assistant/model.py:15`, `web/support.py:270`, `web/privacy.py:246` | ✅ (keep `FEEDBACK_URL` unset) |
| Art. 19-20 | Duty to inform | The «Your data» panel states what is stored and where, what is not stored, retention, training, no disclosure abroad and no automated decisions, and how to delete. The API also returns `purpose`, `automated_decisions`, `cross_border` and `export`. | `web/privacy.py:176-248`, `web/static/index.html` («Your data») | ✅ |
| Art. 21 | Automated individual decisions | None. TrustRoom explains and proposes. Payments open a prefilled form that the customer confirms, and nothing is approved or refused automatically. This is stated in the panel. | `assistant/guardrails.py:723-737`, `tools/payments.py:3`, `web/privacy.py:244` | ✅ |
| Art. 22-23 | Data protection impact assessment | High-risk factors: financial data, possible health data in documents, and AI. Mitigations: no training, everything in Switzerland, per-customer scoping, redaction, deletion, no automated decisions. | this file | ◐ (formal DPIA by the bank before production) |
| Art. 24 | Breach notification to the FDPIC | Deletions are audited and errors are logged without content. Notifying the FDPIC is the controller's process. | `web/privacy.py:272` | ◐ (bank's incident process) |
| Art. 25-26 | Right of access | `GET /api/privacy` shows counts and dates per category. **New:** `GET /api/privacy/export` returns the full content. | `web/privacy.py:176`, `web/privacy.py:307-326` | ✅ |
| Art. 28 | Data portability | **New:** `GET /api/privacy/export` downloads all of the customer's TrustRoom data as one JSON file (one key per category, without server-side bank tokens). `GET /api/feedback/export` returns the logs. | `web/privacy.py:307-326`, `tests/test_privacy.py` | ✅ |
| Art. 32 | Rectification, erasure, objection | «Forget my data» (`POST /api/privacy/forget`, confirmation word) deletes every SQLite table, the log lines, OCR cache files and memory caches. On request it also deletes the widgets TrustRoom created in the e-banking. Single chats and goals can be deleted one by one, and categories can be corrected. | `web/privacy.py:252`, `persistence/store.py:374`, `tests/test_privacy.py` | ✅ |
| Art. 5 lit. g-h | High-risk profiling | No profile is built. Spending patterns are computed on request for the customer only and are not stored, shared or scored. | `tools/spending_patterns.py` (computed live) | ✅ |
| Art. 5 lit. c | Sensitive data (e.g. health data on a dentist or doctor bill) | The text of uploaded documents can contain health data. It is stored only for the customer's own questions, never sent abroad or used for training, and deleted with «Forget my data». | `documents/uploads.py:85`, `web/privacy.py:116` (OCR cache) | ◐ (production: shorter retention or encryption for document texts) |

## Changes made for this assessment (28.11.2026)

- `GET /api/privacy/export`: all of the customer's TrustRoom data as machine-readable JSON (Art. 25, 28).
- Log retention: feedback and answer-log records older than `TRUSTROOM_LOG_RETENTION_DAYS` (default 180, 0 keeps them) are deleted, checked at most once an hour when a record is written (Art. 6(4)).
- Privacy notice: the panel now states that no automated decision is taken (Art. 21), that no data is disclosed abroad (Art. 16), the log retention period, and the export. The API returns the same as `purpose`, `automated_decisions`, `cross_border` and `export`.
- Tests: `tests/test_privacy.py` (export is complete and scoped to the customer, without tokens; retention removes only old records; notices are present).

## Residual items for a bank deployment

Formal DPIA and record of processing (bank), data processing agreements with CSCS, ti&m and the STT host, encryption at
rest per customer (PostgreSQL), a retention period for inactive chats and document texts, and the breach-notification
process.
