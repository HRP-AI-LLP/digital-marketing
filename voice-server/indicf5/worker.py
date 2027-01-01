"""IndicF5 (AI4Bharat, MIT licence): speaks Hindi in her voice from a short clip of her Hindi and its exact words.

A small helper next to the main voice server, in its own Python environment (its packages differ from Chatterbox's).
The main server (server.py) calls it on http://127.0.0.1:8766 for Hindi sentences when a voice uses IndicF5.
Set it up once with setup.bat; start.bat in the folder above starts it together with the main server.
"""
from __future__ import annotations

import io
import os
import threading
import time

import numpy as np
import soundfile as sf
from fastapi import FastAPI, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel, Field

PORT = int(os.environ.get("INDICF5_PORT", "8766"))
REPO = os.environ.get("INDICF5_MODEL", "ai4bharat/IndicF5")
app = FastAPI(title="IndicF5 helper")
_lock = threading.Lock()
_model = None


def model():
    global _model
    if _model is None:
        import torch
        from transformers import AutoModel

        _model = AutoModel.from_pretrained(REPO, trust_remote_code=True)
        if torch.cuda.is_available():
            _model = _model.to("cuda")
    return _model


class SpeakIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    ref_audio: str
    ref_text: str = Field(min_length=1)


def _speak(body: SpeakIn) -> bytes:
    with _lock:
        audio = model()(body.text, ref_audio_path=body.ref_audio, ref_text=body.ref_text)
        _last_use[0] = time.time()
    audio = np.asarray(audio)
    if audio.dtype == np.int16:
        audio = audio.astype(np.float32) / 32768.0
    buf = io.BytesIO()
    sf.write(buf, audio.astype(np.float32), 24000, format="WAV", subtype="PCM_16")
    return buf.getvalue()


# ---- GPU sharing: loaded on the first Hindi sentence, freed after some idle minutes or when the voice server asks
IDLE_S = int(os.environ.get("INDICF5_IDLE_SECONDS", "300"))
_last_use = [0.0]


def _unload_when_idle() -> None:
    while True:
        time.sleep(30)
        if _model is not None and _last_use[0] and time.time() - _last_use[0] > IDLE_S and not _lock.locked():
            unload()


threading.Thread(target=_unload_when_idle, daemon=True).start()

@app.post("/unload")
def unload():
    """The voice server needs the GPU memory: free the model now (it loads again on the next request)."""
    global _model
    if _model is None or _lock.locked():
        return {"freed": False}
    with _lock:
        _model = None
        try:
            import gc

            import torch

            gc.collect()
            torch.cuda.empty_cache()
        except Exception:  # noqa: BLE001
            pass
    print("Model freed from the GPU (asked by the voice server).")
    return {"freed": True}


@app.get("/health")
def health():
    return {"ok": True, "model": REPO, "loaded": _model is not None}


@app.post("/speak")
async def speak(body: SpeakIn):
    if not os.path.exists(body.ref_audio):
        raise HTTPException(400, "The reference clip isn't on this computer.")
    try:
        return Response(await run_in_threadpool(_speak, body), media_type="audio/wav")
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"IndicF5 couldn't speak this: {e}") from e


if __name__ == "__main__":
    import uvicorn

    print(f"IndicF5 ready on http://127.0.0.1:{PORT} (the model loads on the first Hindi sentence; the first time "
          "it downloads about 1.4 GB)")
    uvicorn.run(app, host="127.0.0.1", port=PORT)
