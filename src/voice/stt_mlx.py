"""TrustRoom speech-to-text on Apple Silicon (MLX, open weights) — same API as stt_server.py.

POST /transcribe  (multipart field `audio`) -> {"text", "language", "seconds", "audio_seconds"}
GET  /health

Model: Whisper large-v3-turbo (mlx-community/whisper-large-v3-turbo) on the Mac GPU via mlx-whisper.
Lets a team share one good transcriber on a laptop: teammates set STT_FAST_URL=http://<mac>:18031/transcribe.
Run: uvicorn stt_mlx:app --host 0.0.0.0 --port 18031  (set STT_TOKEN to require ?token=… on /transcribe)
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import tempfile
import time

import mlx_whisper
import numpy as np
from fastapi import FastAPI, File, HTTPException, Request, UploadFile

MODEL = os.environ.get("STT_MODEL", "mlx-community/whisper-large-v3-turbo")
ALLOWED = ("de", "en", "it", "fr")
MAX_BYTES = 25 * 1024 * 1024
SR = 16000
TOKEN = os.environ.get("STT_TOKEN", "")
HOTWORDS = os.environ.get("STT_HOTWORDS", "TrustRoom, Zalando, Galaxus, Digitec, Migros, Coop, Denner, TWINT, SBB, Swisscom, Salt, "
                                          "Helsana, CSS, Mythen, IKEA, Klarna, SARON, Hypothek, Säule 3a, Lohn, Miete, Steuern, CHF")
HOT = {w.strip().lower() for w in HOTWORDS.split(",") if w.strip()}

app = FastAPI(title="trustroom-stt-mlx")
lock = asyncio.Lock()


def decode(path: str) -> np.ndarray:
    p = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", path,
                        "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"], capture_output=True, timeout=60)
    if p.returncode != 0 or not p.stdout:
        raise HTTPException(400, "cannot decode audio")
    return np.frombuffer(p.stdout, np.int16).astype(np.float32) / 32768.0


def hallucinated(text: str) -> bool:
    """Same filter as stt_server.py: a hotword list or one phrase repeated is not a transcript."""
    parts = [x.strip(" .!?").lower() for x in text.split(",") if x.strip(" .!?")]
    if len(parts) >= 4 and sum(x in HOT for x in parts) >= 0.6 * len(parts):
        return True
    words = text.lower().split()
    return len(words) >= 8 and len(set(words)) <= 0.35 * len(words)


def run(audio: np.ndarray) -> tuple[str, str]:
    kw = dict(path_or_hf_repo=MODEL, temperature=0.0, condition_on_previous_text=False, verbose=None)
    r = mlx_whisper.transcribe(audio, **kw)
    lang = r.get("language") or "de"
    if lang not in ALLOWED:   # Swiss users: restrict to de/en/it/fr (Swiss German is often detected as something else)
        lang = "de"
        r = mlx_whisper.transcribe(audio, language=lang, **kw)
    text = (r.get("text") or "").strip()
    if hallucinated(text):
        print(f"STT dropped a hallucinated transcript ({len(text)} chars)", flush=True)
        return "", lang
    return text, lang


@app.on_event("startup")
async def warm() -> None:
    await asyncio.to_thread(run, np.zeros(SR, dtype=np.float32))


@app.get("/health")
def health() -> dict:
    return {"ok": True, "model": MODEL, "device": "mlx", "compute": "float16"}


@app.post("/transcribe")
async def transcribe(request: Request, audio: UploadFile = File(...)) -> dict:
    if TOKEN and request.query_params.get("token") != TOKEN:
        raise HTTPException(403, "forbidden")
    data = await audio.read()
    if not data:
        raise HTTPException(400, "empty audio")
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "audio too large")
    t0 = time.perf_counter()
    fd, path = tempfile.mkstemp(prefix="stt-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        del data
        pcm = await asyncio.to_thread(decode, path)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    async with lock:
        text, lang = await asyncio.to_thread(run, pcm)
    return {"text": text, "language": lang, "seconds": round(time.perf_counter() - t0, 3),
            "audio_seconds": round(len(pcm) / SR, 2)}
