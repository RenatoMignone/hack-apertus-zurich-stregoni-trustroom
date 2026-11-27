# ti&m workshop slides

[Open the original 40-page workshop deck](TrustRoom_Workshop_Hack-Apertus_Lokal.pdf). Page numbers below refer to the PDF.

| Pages | What to find |
| --- | --- |
| 18–19 | Banking assistant and its guardrail architecture |
| 20–25 | Reactive and proactive assistants, TrustRoom, the pension example, and e-banking integration |
| 27–29 | Challenge summary, synthetic personas, and suggested starting points |
| 30–32 | Ground rules, submission and partner judging |
| 34–35 | Apertus, mock e-banking, the REST API, MCP, OCR, and synthetic data |

## Page 19 implementation check

| Workshop layer | What TrustRoom does | Prototype limit |
| --- | --- | --- |
| E-banking access | The iframe checks its parent origin. TrustRoom verifies the bank token with `GET /customer` before chat or voice processing, then uses token-scoped banking endpoints. | Bank-managed network access and production egress restrictions belong to the deployment. |
| Input | Code handles request limits, clear violations and payment drafts. Recognizable credentials and personal identifiers are removed from model-bound text. The existing Apertus router classifies intent using text, capabilities and tool descriptions before the app loads the ledger. | Pattern-based identifier redaction protects recognizable formats. Detection of identities in free-form text is best effort. |
| Policy and tools | The backend validates the permitted tool name, argument types and ownership. The same check covers the main loop, multi-question planning, widget data tools and refreshes. | The semantic router proposes tools. The bank session and server policy determine access. |
| Retrieval | The prototype reads the signed-in customer's records through the bank API and uses local OCR. Selected attachment IDs must match exactly. The model receives shortened, filtered tool results. The UI keeps source IDs for navigation. | Calculations still use the current customer's cached ledger. There is no vector index, and page 34 lists vector search as optional. |
| Output | Code removes unsupported numbers and recognizable sensitive identifiers and checks structured result types and internal action links. Apertus reviews free-form replies without tools or web access. If it rejects the draft or cannot verify it, the backend returns a verdict produced by a banking tool or a local message. OCR and conversation text are excluded from the fallback. | The semantic review is probabilistic. Number checks test source presence rather than every relationship asserted in prose. Production deployment still needs policy and privacy evaluation. |
| Human in the loop | Incomplete payment and unavailable document requests pause for clarification. A payment draft is reviewed in e-banking. Widget creation, monthly refresh setup and widget updates require a Save click on the exact server-stored preview. The confirmation endpoint retrieves the preview under the customer's bank identity. | The mock bank's widget refresh uses a scoped, unguessable link. The prototype keeps the bank token server-side for that refresh. Production needs a widget-scoped bank grant. |

Page 30 explicitly limits financial actions to payment proposals and forbids investment advice and new-loan promotion. Preserve those constraints when changing tool or model routing. The [technical report](../../technical_report.md) distinguishes historical model evaluations from the current guardrail behavior. The [workshop notes](../WORKSHOP.md) capture additional oral clarifications.
