"""TrustRoom speech-to-text service (self-hosted, open weights).

POST /transcribe  (multipart field `audio`: webm/opus, mp4/aac, wav, ...)
  -> {"text": str, "language": "de"|"en"|"it"|"fr", "seconds": float}
GET  /health

Model: Whisper large-v3-turbo via faster-whisper (CTranslate2, fp16, CUDA).
Audio is decoded with ffmpeg to 16 kHz mono PCM in memory; the upload is held in a
temp file only for the duration of the request and deleted afterwards.
Bind to 127.0.0.1 only (see serve_stt.sh).
"""
from __future__ import annotations

import asyncio
import os
import re
import subprocess
import tempfile
import time

import numpy as np
from fastapi import FastAPI, File, HTTPException, UploadFile
from faster_whisper import WhisperModel

MODEL = os.environ.get("STT_MODEL", "mobiuslabsgmbh/faster-whisper-large-v3-turbo")
CACHE = os.environ.get("STT_CACHE", os.path.expanduser("~/bench/stt-cache"))
DEVICE = os.environ.get("STT_DEVICE", "cuda")
COMPUTE = os.environ.get("STT_COMPUTE", "float16")
ALLOWED = ("de", "en", "it", "fr")
MAX_BYTES = 25 * 1024 * 1024
SR = 16000

app = FastAPI(title="trustroom-stt")
model = WhisperModel(MODEL, device=DEVICE, compute_type=COMPUTE, download_root=CACHE,
                     cpu_threads=int(os.environ.get("STT_THREADS") or os.cpu_count() or 4))
BEAM = int(os.environ.get("STT_BEAM", "5"))   # beam 5: ~0.3 s slower on a CPU than greedy, but fewer mis-hearings
# words a banking customer says that Whisper otherwise mishears («Solando»)
HOTWORDS = os.environ.get("STT_HOTWORDS", "TrustRoom, Zalando, Galaxus, Digitec, Migros, Coop, Denner, TWINT, SBB, Swisscom, Salt, "
                                          "Helsana, CSS, Mythen, IKEA, Klarna, SARON, Hypothek, Säule 3a, Lohn, Miete, Steuern, CHF")
lock = asyncio.Lock()  # one transcription at a time on the shared GPU


def decode(path: str) -> np.ndarray:
    p = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", path,
         "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"],
        capture_output=True, timeout=60,
    )
    if p.returncode != 0 or not p.stdout:
        raise HTTPException(400, f"cannot decode audio: {p.stderr.decode(errors='ignore')[-300:]}")
    return np.frombuffer(p.stdout, np.int16).astype(np.float32) / 32768.0


def pick_language(audio: np.ndarray) -> str:
    """Whisper language ID restricted to de/en/it/fr (Swiss users)."""
    try:
        _, _, probs = model.detect_language(audio)  # faster-whisper >= 1.1
        scores = {lang: p for lang, p in probs if lang in ALLOWED}
        if scores:
            return max(scores, key=scores.get)
    except Exception:
        pass
    return "de"


HOT = {w.strip().lower() for w in HOTWORDS.split(",") if w.strip()}

# Whisper's classic «ghost» lines on silence or noise (learned from YouTube subtitles)
GHOST = re.compile(r"thanks? (you )?for watching|see you in the next video|(please|like and) subscribe|link .{0,30}description|"
                   r"untertitel(ung)? (im auftrag|von|der)|vielen dank (fürs|für's|für das) zu(sehen|schauen)|bis zum nächsten mal|"
                   r"sottotitoli (creati|a cura)|amara\.org|grazie per la visione|"
                   r"sous-titres (réalisés|par)|merci d'avoir regardé|"
                   r"(\bbye\b[ .!,]*){3,}|(\bciao\b[ .!,]*){3,}|(\btschüss\b[ .!,]*){3,}", re.I)
# a clip that is only one of these is what Whisper says on noise, not what a customer asks
GHOST_ALONE = {"thank you", "thanks", "thank you very much", "you", "bye", "okay", "ok", "take care", "goodbye", "good bye", "thank you for listening", "thanks for listening", "danke", "danke schön", "dankeschön",
               "vielen dank", "tschüss", "grazie", "grazie mille", "ciao", "merci", "merci beaucoup", "au revoir", "amen", "hmm", "mhm"}
MIN_PEAK = float(os.environ.get("STT_MIN_PEAK") or 0.01)        # quieter than this = no voice in the clip
MIN_RMS = float(os.environ.get("STT_MIN_RMS") or 0.004)


def hallucinated(text: str) -> bool:
    """Whisper sometimes «transcribes» the hotword list (or repeats one phrase) when the audio is not a banking question:
    «Säule 3a, Lohn, Säule 3a, Lohn, Miete, Steuern, Hypothek, …». Such a text is dropped, the app asks to repeat."""
    if GHOST.search(text) or re.sub(r"[^\w\s']", "", text).strip().lower() in GHOST_ALONE or not re.search(r"\w", text):
        return True
    parts = [x.strip(" .!?").lower() for x in text.split(",") if x.strip(" .!?")]
    if len(parts) >= 4 and sum(x in HOT for x in parts) >= 0.6 * len(parts):
        return True
    words = text.lower().split()
    return len(words) >= 8 and len(set(words)) <= 0.35 * len(words)


def silent(audio: np.ndarray) -> bool:
    """No voice in the clip: Whisper invents text on silence, so it is not transcribed at all."""
    if len(audio) < SR // 3:
        return True
    return float(np.abs(audio).max()) < MIN_PEAK or float(np.sqrt(np.mean(audio ** 2))) < MIN_RMS


def run(audio: np.ndarray) -> tuple[str, str]:
    if silent(audio):
        return "", "de"
    lang = pick_language(audio)
    # VAD only for long recordings: on a short question it cut off the first, quieter words («How much …»)
    segs, _ = model.transcribe(audio, language=lang, beam_size=BEAM, vad_filter=len(audio) > 30 * 16000,
                               condition_on_previous_text=False, hotwords=HOTWORDS)
    segs = [s for s in segs if not (s.no_speech_prob > 0.6 and s.avg_logprob < -0.8)]   # the model itself says: no speech
    text = " ".join(s.text.strip() for s in segs).strip()
    if hallucinated(text):
        print(f"STT dropped a hallucinated transcript ({len(text)} chars)", flush=True)
        return "", lang
    return text, lang


@app.get("/health")
def health() -> dict:
    return {"ok": True, "model": MODEL, "device": DEVICE, "compute": COMPUTE}


@app.post("/transcribe")
async def transcribe(audio: UploadFile = File(...)) -> dict:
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
        print(f"STT clip {len(pcm) / 16000:.2f} s, peak {float(np.abs(pcm).max()) if len(pcm) else 0:.3f}, "
              f"first 0.5 s peak {float(np.abs(pcm[:8000]).max()) if len(pcm) else 0:.3f}", flush=True)
        if os.environ.get("STT_KEEP_LAST"):   # debugging only: keep the last decoded clip (16 kHz float32)
            np.save("/tmp/last.npy", pcm)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    async with lock:
        text, lang = await asyncio.to_thread(run, pcm)
    return {"text": text, "language": lang, "seconds": round(time.perf_counter() - t0, 3),
            "audio_seconds": round(len(pcm) / SR, 2)}
