# Provided environment

The [ti&m starter](../starter/README.md) contains the mock banking app, synthetic data, integration guides and sample TrustRoom. The banking API and OCR service are prebuilt images. The mock frontend, example TrustRoom and example MCP server are available as source. These are partner-provided components and examples. [Workshop walkthrough](WORKSHOP.md#recording-index)

## Where to look

| Topic | Partner reference | What it covers |
| --- | --- | --- |
| Local startup | [Quickstart](../starter/README.md#quick-start), [Docker guide](../starter/docs/docker.md), [Compose file](../starter/docker-compose.yml) | Service ports, image pulls, synthetic logins, demo state and Docker networking |
| Banking data and actions | [API guide](../starter/banking-api-contract/README.md), [OpenAPI contract](../starter/banking-api-contract/openapi.yaml) | Customer, account, booking, payment, card, loan, portfolio, dashboard, widget and document endpoints |
| Banking integration | [Embedding protocol](../starter/docs/trustroom-panel-context.md), [React frontend](../starter/banking-frontend/README.md) | Side panel and full page, session and page context, internal navigation and dashboard notifications |
| Widgets | [Widget contract](../starter/docs/custom-widgets.md) | Declarative charts and tables, HTML widgets, snapshot or refresh semantics and links to source records |
| Document text | [OCR guide](../starter/docs/ocr.md), [sample documents](../starter/resources/Demodaten/Dokumente/README.md) | OCR service, example questions and 13 synthetic German-language PDFs |
| Sample code | [Example TrustRoom](../starter/example-trustroom/README.md), [Example MCP server](../starter/example-mcp/README.md) | Embedding, Apertus requests, sample banking and MCP tool calls |

## Contracts that matter

- The bank opens the configured `TRUSTROOM_URL` in an iframe. Its documented `postMessage` protocol sends page and account context, dashboard selection and the logged-in customer's bearer token. Booking amounts come from the API. IDs such as `ACC-PRIV` and `BK-00001` repeat across customers, so the API session determines whose records an ID refers to. Check the source and origin rules in the embedding contract.
- From the host browser the app is at `localhost:8090` and the banking API at `localhost:8000/api`. From another Compose service the banking API is at `http://banking-api:8000/api`. OCR uses port `8002`, MCP uses `8001` and the example TrustRoom uses `3000` when started explicitly.
- The API stores demo dashboard changes and uploaded documents in its demo state. A banking API restart or reset restores the synthetic baseline and clears these changes. Use its live responses when evaluating outputs. The CSVs are supplied for inspection and cross-checking.
- Widget creation uses the banking API, followed by the `widgets-changed` event to refresh the host dashboard. The starter supports links to supporting bookings at widget, row or chart-point level. Detailed card transactions and account bookings are separate records. See the widget guide for what links the host renders.

## Synthetic customer fixtures

| Persona | Context in the supplied materials |
| --- | --- |
| Lukas Meier | Savings goals, an investment portfolio and the dataset's credit-card history |
| Jana Widmer | Early-career income, first apartment and savings planning |
| Daniela Rüegg | Tight household budget, an instalment contract and upcoming obligations |
| Marco Baumann | Homeowner with three mortgage tranches and an upcoming renewal |

The fixtures cover 36 months of bookings, from 1 December 2023 to 26 November 2026. The demo date is 27 November 2026, available via `GET /system/info`. Transaction descriptions and documents are in German. Bookings lack preset spending categories. The API guide documents pagination, refunds, transfers between own accounts, CHF and original currency, and overlapping records such as a Visa settlement and its itemized purchases or a mortgage charge and its linked booking. [Demo data index](../starter/resources/Demodaten/README.md) · [API guide](../starter/banking-api-contract/README.md)

## Apertus access

The event provides CSCS inference through the Keera OpenAI-compatible endpoint `https://gateway.keera.ch/api/v1`. Obtain access from [Sprintd Perks](https://app.sprintd.org/events/hack-apertus-zurich/perks). The template names `LLM_NAME`, `LLM_BASE_URL` and `LLM_API_KEY` as the runtime configuration variables. The example defaults to `apertus-v1-5-8b` in its sample environment. Its guide says the hosted `-thinking` variants do not expose tool calls. Check the exact alias and supported capability for the mode in use. [Example configuration](../starter/example-trustroom/README.md#configure-the-model) · [Organizer resources](https://hackapertus.notion.site/zurich-resources-tools)
