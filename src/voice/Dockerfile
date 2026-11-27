# Local speech-to-text for the TrustRoom: Whisper (open weights) via faster-whisper on the CPU, no GPU needed.
# The model is downloaded once at build time; at runtime the container needs no network.
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir faster-whisper==1.2.1 numpy fastapi uvicorn python-multipart
ARG STT_MODEL=Systran/faster-whisper-small
ENV STT_MODEL=${STT_MODEL} STT_CACHE=/models STT_DEVICE=cpu STT_COMPUTE=int8 HF_HUB_OFFLINE=0
RUN python -c "from faster_whisper import WhisperModel; WhisperModel('${STT_MODEL}', device='cpu', compute_type='int8', download_root='/models')"
ENV HF_HUB_OFFLINE=1
WORKDIR /app
COPY stt_server.py /app/stt_server.py
EXPOSE 18030
CMD ["uvicorn", "stt_server:app", "--host", "0.0.0.0", "--port", "18030", "--workers", "1"]
