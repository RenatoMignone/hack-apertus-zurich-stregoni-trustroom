# TrustRoom challenge requirements

The assigned track is ti&m's **TrustRoom**, a private, customer-controlled AI space within retail e-banking. The customer can use their own banking records and uploaded documents to ask financial questions and create or refine analyses, charts, reports and widgets. ti&m contrasted it with reactive bank assistants and bank-defined proactive alerts. In TrustRoom the customer chooses the use case and the result. [Official brief](../challenge_description.md) · [Workshop notes](WORKSHOP.md)

## Expected scope

- Deliver a working prototype inside the mock banking experience. Reference questions cover spending and upcoming payments, document-to-account comparisons, mortgages and budget scenarios. The partner presents these as examples. The workshop expressly allows a focused slice of the broader concept.
- Customer requests should produce the requested type of output and support refinement in natural language. Text is sufficient. Voice and avatars are optional. Figures must come from customer records, with a way to inspect the supporting transactions.
- The focus is reliable output, useful customer control and realistic integration. The brief says the exact quality of transaction categorization is secondary. It expects a nontechnical customer to get a first result within a few minutes and acceptable inference response times. [Success criteria and examples](../challenge_description.md)

## Model, data and customer boundaries

| Area | Requirement or clarification |
| --- | --- |
| Core AI | Apertus v1.5 8B or 70B performs the core reasoning, analysis and generation. The event permits adapted Apertus models. The workshop confirms adaptation is optional and distinct from changing ti&m's mock banking API. |
| Model usage | Closed models and coding assistants are allowed in development. At runtime, use Apertus and self-hostable open-weight supporting models where needed, such as OCR or speech recognition. Closed models and proprietary AI APIs are excluded at runtime. Disclose models, versions and roles in the report. |
| Data sovereignty | The target is an on-premises banking environment. The partner explicitly treats the CSCS Apertus cluster as inside the bank's boundary for this challenge. Customer records and uploaded documents stay within that boundary and are neither reused for other purposes nor used as training data. The provided personas and fixtures are synthetic. |
| Grounding and tone | Use the active customer's data and trace the result back to it. Keep language clear and respectful, including when a customer is under financial stress. |
| Advice and actions | Explain existing products and transactions within the customer's data. Exclude regulated investment advice and new-credit promotion. The workshop distinguishes explaining existing pillar 3a activity from recommending a provider or giving personalized tax advice. The mock supports payment proposals with user review and no execution. |

[Partner brief](../challenge_description.md) · [Event model requirements](https://hackapertus.notion.site/zurich-challenges-model-requirements) · [Workshop Q&A](WORKSHOP.md#clarifications)

## Partner judging

| Criterion | Weight | What to show the partner |
| --- | ---: | --- |
| **Customer value and freedom** | 30% | Start with a realistic customer question. Show the result the customer asked for and let them refine it in their own words. Explain what the result helps them understand or do. |
| **Reliable output and traceability** | 30% | Follow a displayed figure back to its transactions or document evidence. Show how you checked the result against the supplied records. |
| **Technical rigour and sovereign architecture** | 20% | Point to the core task Apertus performs and explain the model choice. Show where data is processed and which controls keep it within the authorized customer and banking boundaries. |
| **Feasibility and integration** | 20% | Demonstrate the workflow inside the supplied e-banking interface. Identify the existing integration points and any work the bank would still need before adoption. |

The partner advances its top two teams to the Zurich Finals. The finals have their own criteria. [Partner scoring](../challenge_description.md#evaluation-criteria) · [Zurich jury process](https://hackapertus.notion.site/zurich-main-jury-awards)

## Product language for the pitch

**Customer interface** is the business reason ti&m gave for TrustRoom. The bank wants customers to be able to answer their own financial questions inside e-banking while keeping sensitive records in the banking environment. **Customer-controlled** is the product promise. The customer chooses the question, shapes the output and decides what to do with it. **Traceability** is the proof of trust. The customer can check where a figure came from. **Digital sovereignty** is the deployment claim to substantiate with the actual data flow and runtime dependencies. [Workshop notes](WORKSHOP.md#clarifications) · [Official brief](../challenge_description.md)

Use one customer story to connect these points. Show the initial question, the requested result, a meaningful refinement and the evidence behind it. Close with how it fits the bank's existing app. Customer value and traceability account for **60% of ti&m's score**, so devote the core of the demo to those. The workshop explicitly allowed a focused scope and prioritized the customer problem over fine-tuning for its own sake. [Partner judging](#partner-judging) · [Workshop Q&A](WORKSHOP.md#clarifications)
