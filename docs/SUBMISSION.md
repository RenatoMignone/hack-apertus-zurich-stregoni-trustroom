# Submission and judging

**Cutoff is Saturday, 28 November 2026 at 14:30 Zurich local time (CET).** The opening deck explicitly says CET, the schedule gives 14:30, and ti&m repeated 14:30 in the workshop. The public upload walkthrough labels the time CEST. Check the live Sprintd countdown for the operative cutoff. [Organizer schedule](https://hackapertus.ch/regions/zurich) · [Opening deck](https://hackapertus.ch/deck-zurich) · [Workshop timestamp](WORKSHOP.md#clarifications)

## Required package

| Item | Requirement |
| --- | --- |
| GitHub repository URL | Create the repository from the [official ti&m template](https://github.com/HackApertus/zurich-ti8m) and keep its layout. The submission URL must be public for judging and stay open source afterward. The judges must be able to run the prototype end to end. |
| Technical report | Update the root [`technical_report.md`](../technical_report.md). Place `TeamName_Report.pdf` at the repository root as directed by the ti&m template. The PDF limit is six pages excluding references according to the template. It should cover the system, data flow and sovereignty boundary, guardrails, Apertus use, other models and roles, data, limitations and reproducibility. |
| Demo video | Share an accessible URL for a video of at most two minutes. Add it to the Demo field in `technical_report.md`. |
| Pitch deck | PDF of at most 10 slides. Include one slide showing exactly where Apertus is used. |
| Sprintd upload | Submit the repository URL, demo URL and a project ZIP with the pitch and report PDFs. Confirm the exact fields in the live form. Sprintd accepts one shared submission per team. |

[ti&m template README](https://github.com/HackApertus/zurich-ti8m#-submission-requirements--deliverables) · [Organizer upload walkthrough](https://hackapertus.notion.site/How-What-to-Submit-044b4fec112a83bf9ee48124896b27c5) · [Sprintd submission guide](https://app.sprintd.org/events/hack-apertus-zurich/submit/guide)

## Verification before upload

- [ ] The documented setup runs end to end against the supplied synthetic environment.
- [ ] Figures can be checked against their source transactions. The demo and report identify what Apertus performs and what was actually tested.
- [ ] The report lists the version and role of every model used during development and runtime, with any evaluation models identified. It describes the deployment dependency and data boundaries.
- [ ] Review tracked files for publication, then make the repository public. Check the repository and video signed out. Check that both PDFs open from the ZIP and that the submitted code revision is identifiable.
- [ ] Complete the event-work attestation and select **Submit project** on Sprintd. Verify the final entry shows as submitted after any edits.

## Live pitches

Use the [partner rubric and product language](CHALLENGE.md#product-language-for-the-pitch) to choose what the live demo and pitch deck should prove. Tie each claim to what the prototype actually demonstrates or to a documented check.

Partner judging is scheduled for 15:00–16:45. Check the assigned room and order in Sprintd. The pitch guide gives a seven-minute slot plus two minutes of Q&A, while the opening deck describes five to seven minutes. Confirm the slot on-site. ti&m advances two teams under its [partner rubric](CHALLENGE.md#partner-judging). The finals announcements are scheduled for 17:30 and finals start at 18:30, with five minutes per finalist and one jury question. [Pitch guide](https://hackapertus.notion.site/Pitching-how-to-761b4fec112a8285876a0153fd1be21e) · [Zurich jury guide](https://hackapertus.notion.site/zurich-main-jury-awards)

## Zurich Finals scoring

The ti&m starter says the main jury scores each of these six criteria from **0 to 5**. The organizer's jury guide defines what each criterion covers.

| Criterion | What the jury looks for |
| --- | --- |
| Purposeful use of AI | Apertus v1.5 performs the core AI task and fits that task. |
| Technical rigour | The prototype works in the demo and has been tested and evaluated. |
| Value, cost and scalability | The solution has value to the partner, with a credible cost and scaling story. |
| Sovereign deployability | A viable air-gapped, on-premises or sovereign Swiss cloud deployment. |
| Implementation feasibility | The partner could realistically adopt and operate the solution. |
| Pitch and presentation | A clear explanation, a working demo and concise answers within the allotted time. |

[ti&m starter evaluation guide](../starter/README.md#how-teams-are-ranked) · [Zurich jury guide](https://hackapertus.notion.site/zurich-main-jury-awards)
