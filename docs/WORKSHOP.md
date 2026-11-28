# ti&m workshop notes

Notes from the 27 November 2026 TrustRoom deep dive and Q&A. Timestamps are elapsed time within each recording. Recording labels use the time in the source filename. Raw copies are kept locally under `docs/raw/` as `2026-11-27_HH-MM-SS.txt` when available. This page can be used independently of those files.

The [workshop deck and guardrail mapping](workshop/README.md) link the original slides to the implemented controls.

## Clarifications

| Topic | What the partner said | Recording |
| --- | --- | --- |
| Product objective | TrustRoom extends retail e-banking from bank-defined questions and alerts to customer-defined analysis and outputs. Customers can bring their own financial documents and ask for views specific to their situation. | 10:58:59 04:27–05:18 and 05:34–10:54, 11:10:09 03:36–09:06 |
| Proactive example | The presenter used a usual monthly payment with no matching booking this month as an example of a proactive check for the customer. | 11:10:09 04:43–05:43 |
| Scope | A focused part of the TrustRoom is acceptable. The workshop suggests learning the needs of one or two synthetic personas. The listed use cases are illustrations, and additional widgets or chart layouts are welcome. | 11:10:09 09:09–11:05, 11:21:58 02:01–02:38, 11:30:11 05:24–05:54, 11:33:32 00:00–00:51 |
| Data and output | The banking data is synthetic. Answers should use supplied customer data, preserve traceability and stay respectful. Partner judging explicitly checks that claimed amounts match records and that the experience could fit real banking. | 11:16:01 00:00–00:18 and 02:04–04:32 |
| Financial actions and advice | The talk uses customer confirmation as the boundary for payment proposals. It distinguishes explaining a contribution or statement from recommending a pillar 3a provider or predicting an individual's tax outcome. | 11:10:09 01:52–03:15, 11:16:01 03:13–03:27, 11:18:10 00:37–01:24 |
| Starter customization | The banking API and OCR are provided as prebuilt fixtures. The partner permits a justified mock frontend change if disclosed, but the workshop directs most work toward TrustRoom itself. The MCP sample is optional. | 11:21:58 00:01–02:38, 11:36:04 00:47–01:09 |
| Demo behavior | Authentication scopes API access. The presentation showed dashboards and widgets written through the API and an embedded TrustRoom receiving the current page and session context. Its example model answers illustrated the interface. The presenter called out the need to verify their numerical correctness. | 11:30:11 00:00–01:55, 02:20–04:57 and 06:09–07:49, 11:32:04 00:00–01:36 |
| Fine-tuning | A team can use a different Apertus deployment or adaptation under the event's model rules. It is optional. The partner emphasized customer-specific value and the business problem during Q&A. | 11:36:04 00:07–01:44 |

## Source differences and open questions

- **External lookup.** In Q&A, the partner tentatively distinguished generic public lookup from sending customer banking data outside the environment. The written brief and starter emphasize an on-premises path and data confinement. Treat the oral discussion as a qualification to confirm with ti&m before relying on external lookup. It does not establish permission to send merchant text from a booking, uploaded documents or customer context to a third party. 11:16:01 04:39–05:31. [Written rules](../challenge_description.md#legal--compliance-requirements) · [Partner channel](https://discord.com/channels/1496448433265840189/1570791921671086091)
- **History length.** The 11:10:09 recording at 09:09–10:12 mentions 26 months, while the technical walkthrough says three years. The written brief and dataset index both give **36 months**, with exact dates in the [fixture documentation](../starter/resources/Demodaten/README.md). 11:21:58 02:42–03:03.
- **Transcription artifacts.** Automatic transcripts sometimes render Apertus as Apache and ti&m as TIM or T&M. Model names, endpoints, dates and interface details in these notes follow the official written material and starter contracts.

## Recording index

| Local label | Coverage |
| --- | --- |
| `2026-11-27_10-58-59.txt` | Partner introduction, retail banking context and motivation |
| `2026-11-27_11-10-09.txt` | Reactive and proactive assistants, TrustRoom and the four personas |
| `2026-11-27_11-16-01.txt` | Synthetic data, model and data boundaries, judging and external-lookup Q&A |
| `2026-11-27_11-18-10.txt` | Pillar 3a and advice boundary Q&A |
| `2026-11-27_11-21-58.txt` | Starter components, permitted frontend changes and API data |
| `2026-11-27_11-30-11.txt` | Banking walkthrough, example TrustRoom and demo fixtures |
| `2026-11-27_11-32-04.txt` | API contract and custom widget formats |
| `2026-11-27_11-33-32.txt` | Focused submissions and partner availability |
| `2026-11-27_11-36-04.txt` | Apertus adaptation and project scope Q&A |
