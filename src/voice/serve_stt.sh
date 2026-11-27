#!/usr/bin/env bash
# TrustRoom STT (Whisper large-v3-turbo, faster-whisper fp16) on the Blackwell, 127.0.0.1:18030 only.
# Copy src/voice/{stt_server.py,serve_stt.sh} to ~/hack on the Blackwell, then: bash ~/hack/serve_stt.sh
# Stop: systemctl --user stop trustroom-stt     Logs: journalctl --user -u trustroom-stt -f
# Mac tunnel: ssh -f -N -L 18030:127.0.0.1:18030 blackwell
set -euo pipefail
PORT=${PORT:-18030}
systemd-run --user --unit=trustroom-stt --collect -p Nice=10 \
  --working-directory="$HOME/hack" \
  -E STT_CACHE="${STT_CACHE:-$HOME/bench/stt-cache}" -E HF_HUB_OFFLINE=1 \
  /opt/blackwell/venv-hack/bin/uvicorn stt_server:app --host 127.0.0.1 --port "$PORT" --workers 1
echo "started; logs: journalctl --user -u trustroom-stt -f ; stop: systemctl --user stop trustroom-stt"
