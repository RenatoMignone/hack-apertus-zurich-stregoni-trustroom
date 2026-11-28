# Source layout

| Path | What belongs here |
| --- | --- |
| [`trustroom/`](trustroom/README.md) | The FastAPI app, embedded UI, banking and document tools, guardrails, and app tests |
| [`banking-frontend/`](banking-frontend/README.md) | Disclosed overlay for the mock e-banking header, Messages and Notifications |
| [`eval/`](eval/README.md) | Ground truth, engine tests, end-to-end evaluation, and previous model comparisons |
| [`voice/`](voice/) | Whisper service and its Docker image. TrustRoom talks to it through `STT_URL` |
| [`scripts/`](scripts/) | Developer utilities to generate an eCH-0196 demo export and independently verify its barcodes and XML |

The launchers and Compose configuration live here at the top level. From the repository root, run `bash src/start-demo.sh`. The macOS and Windows launchers are `start-demo.command` and `start-demo.cmd`. The Compose overlay runs our services alongside the partner's [starter environment](../starter/README.md).

Run `bash src/stop-demo.sh` from the repository root to shut down the demo stack. TrustRoom's local SQLite data stays on disk. The mock banking API's in-memory data resets on the next launch.

For challenge requirements and workshop context, start with [the repository README](../README.md).
