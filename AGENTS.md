# Working on TrustRoom

This repository is the submission workspace for the assigned ti&m TrustRoom challenge at Hack Apertus Zurich. Write repository content, code comments and handoffs in English. Keep the shared context useful to any contributor without relying on private recordings or previous chats.

## Routes

- **Application code and tests:** start with the [request workflow](README.md#what-happens-when-a-customer-sends-a-prompt), then use the [TrustRoom code map](src/trustroom/README.md#code-map) and [evaluation guide](src/eval/README.md).
- **Challenge scope, runtime rules or judging:** read [the official brief](challenge_description.md) and [the requirements digest](docs/CHALLENGE.md).
- **API, embedding, widgets, OCR, data or model access:** start with [Provided environment](docs/STARTER.md), then read the linked partner contract for the specific interface.
- **Workshop Q&A or a source discrepancy:** read [the workshop slides and guardrail mapping](docs/workshop/README.md) and [Workshop notes](docs/WORKSHOP.md). Use written rules and contracts as the operational baseline. Label oral guidance and confirm consequential ambiguities with ti&m through [the challenge channel](https://discord.com/channels/1496448433265840189/1570791921671086091).
- **Product framing, demo or pitch:** follow [ti&m's judging priorities and product language](docs/CHALLENGE.md#product-language-for-the-pitch). Use the [feature inventory and evidence map](docs/FEATURES.md) to ground presentation claims. Use [Submission checklist](docs/SUBMISSION.md) and the [root report template](technical_report.md) for deliverables.

## Repository boundaries

- Check the branch, working tree and existing changes before editing. Put new project code under `src/` and keep `starter/` intact as the supplied reference. The workshop allows justified changes to the mock frontend if disclosed. This workspace uses `src/` for team implementation and treats starter edits as a team decision. The supplied banking API and OCR containers are fixtures.
- Preserve the template paths `README.md`, `challenge_description.md`, `technical_report.md`, `LICENSE`, `starter/` and `src/`. Keep synthesized context under `docs/`. The raw workshop transcripts in `docs/raw/` are local-only. Shared docs contain paraphrased notes and timestamp references.
- Separate verified partner facts from proposed choices and from what the project actually demonstrates. Record model names, versions and roles as work happens. Check results against the relevant API contract, fixture or source before reporting them.
- Use the supplied synthetic data for testing and demos. Keep credentials, tokens and private material outside Git and logs. Customer data and user-uploaded documents stay within the permitted banking environment. Gate any publication on a review of the tracked files.
