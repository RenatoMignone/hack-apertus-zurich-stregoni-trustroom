#!/usr/bin/env bash
# Serve Apertus v1.5 8B (text) + TrustRoom LoRA on the Blackwell, OpenAI-compatible, 127.0.0.1:18020 only.
# Models: "apertus-8b-base" (no adapter) and "trustroom" (LoRA). Start: bash serve_trustroom.sh
# Stop:   systemctl --user stop trustroom-vllm
set -euo pipefail
ADAPTER=${ADAPTER:-/srv/modelli/adapters/apertus-8b-trustroom-2026-11-27}
systemd-run --user --unit=trustroom-vllm --collect -p Nice=10 \
  /opt/blackwell/venv-hack/bin/vllm serve /srv/modelli/apertus-v1.5-8b-text \
  --served-model-name apertus-8b-base --host 127.0.0.1 --port 18020 \
  --gpu-memory-utilization 0.25 --max-model-len 8192 --max-num-seqs 16 \
  --enable-auto-tool-choice --tool-call-parser apertus --chat-template-content-format string \
  --enable-lora --max-lora-rank 16 --max-loras 1 --lora-modules trustroom="$ADAPTER"
echo "started; logs: journalctl --user -u trustroom-vllm -f ; stop: systemctl --user stop trustroom-vllm"
