"""HRP Digital Marketing Studio: your computer's helper — custom voice and live code runs.

Voice: speaks text in a cloned voice (below). Code: runs the code in Academy lessons (POST /run) with the tools
installed on this computer — Python, Node.js, Java, C/C++, .NET, SQL (SQLite), PySpark, and Excel / VBA through
Microsoft Excel — so the lesson videos show real output, real errors and real charts.

Speaks any text in a cloned voice with Chatterbox Multilingual (Resemble AI, MIT licence: free for commercial use,
English and Hindi among 23 languages). The studio sends the voice's reference clip once (PUT /voices/{id}) and then
asks for voice-overs (POST /tts). Nothing leaves your computer except the audio it returns to the studio.

Run it with start.bat. It listens on http://127.0.0.1:8765. Publish it through your Cloudflare Tunnel (protected by
Cloudflare Access) so the cloud studio can reach it, the same way as ComfyUI.

Only clone voices of people who have agreed to it. The studio records each speaker's consent.
"""
from __future__ import annotations

import io
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

import cleanup
import prosody
import refs
import runner

HOST = os.environ.get("VOICE_SERVER_HOST", "127.0.0.1")
PORT = int(os.environ.get("VOICE_SERVER_PORT", "8765"))
VOICES = Path(os.environ.get("VOICE_DIR", Path(__file__).with_name("voices")))
FAKE = os.environ.get("VOICE_SERVER_FAKE") == "1"  # tests: a tone instead of the model
MAX_CHUNK = 260  # characters per generation: longer text is spoken sentence by sentence
LANGS = {"en", "hi"}
VOICES.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="HRP custom voice server")
_lock = threading.Lock()  # one generation at a time on the GPU
_busy: dict = {}  # what the GPU is speaking now (shown on /health): {"since", "chars", "engine"}
_waiting = [0]    # requests waiting for the GPU
LOG = Path(__file__).with_name("logs") / "tts.log"


def tlog(msg: str) -> None:
    """One line per take in logs/tts.log (kept to about 2 MB): how long it waited and how long each part took."""
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line)
    try:
        LOG.parent.mkdir(exist_ok=True)
        if LOG.exists() and LOG.stat().st_size > 2_000_000:
            LOG.replace(LOG.with_suffix(".old.log"))
        with LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
_model = None
_device = "cpu"
_last_use = [0.0]
# Only what is in use stays on the GPU: Chatterbox loads when a voice-over is asked for and unloads after this many
# idle seconds (or at once when the studio needs the GPU for pictures or video: POST /unload).
VOICE_IDLE_S = int(os.environ.get("VOICE_IDLE_SECONDS", "240"))
# ComfyUI is asked to let go of its models after this many seconds with nothing to do.
COMFY_IDLE_S = int(os.environ.get("COMFY_IDLE_SECONDS", "300"))


def model():
    global _model, _device
    _last_use[0] = time.time()
    if _model is None:
        import torch
        from chatterbox.mtl_tts import ChatterboxMultilingualTTS

        _device = "cuda" if torch.cuda.is_available() else "cpu"
        t0 = time.time()
        _model = ChatterboxMultilingualTTS.from_pretrained(device=_device)
        tlog(f"loaded Chatterbox on {_device} in {time.time() - t0:.0f}s")
    return _model


def unload_model(reason: str) -> bool:
    """Take Chatterbox off the GPU (never in the middle of a take). True when it was loaded and is now gone."""
    global _model
    if _model is None or not _lock.acquire(blocking=False):
        return False
    try:
        _model = None
        import gc

        gc.collect()
        try:
            import torch

            torch.cuda.empty_cache()
        except Exception:  # noqa: BLE001
            pass
        tlog(f"unloaded Chatterbox ({reason}); {(_free_gb() or 0):.1f} GB of the GPU free")
        return True
    finally:
        _lock.release()


def _comfy_stats(base: str) -> tuple[bool, float] | None:
    """(queue empty, GB ComfyUI holds on the GPU) or None when ComfyUI isn't there."""
    import urllib.request

    try:
        with urllib.request.urlopen(f"{base}/queue", timeout=3) as r:
            q = json.loads(r.read() or b"{}")
        with urllib.request.urlopen(f"{base}/system_stats", timeout=3) as r:
            st = json.loads(r.read() or b"{}")
        held = sum(float(d.get("torch_vram_total") or 0) for d in st.get("devices") or []) / 2**30
        return (not q.get("queue_running") and not q.get("queue_pending")), held
    except Exception:  # noqa: BLE001
        return None


def _housekeeping() -> None:
    """Every 30 s: unload Chatterbox when idle, and ask ComfyUI to free its models when it has been idle a while."""
    comfy_idle_since: dict[str, float] = {}
    while True:
        time.sleep(30)
        try:
            if _model is not None and time.time() - _last_use[0] > VOICE_IDLE_S and not _busy:
                unload_model(f"idle for {VOICE_IDLE_S // 60} min")
            for u in COMFY_URLS:
                st = _comfy_stats(u)
                if st is None:
                    continue
                idle, held = st
                if not idle:
                    comfy_idle_since.pop(u, None)
                    break
                since = comfy_idle_since.setdefault(u, time.time())
                if held > 0.3 and time.time() - since > COMFY_IDLE_S:
                    if _post(f"{u}/free", {"unload_models": True, "free_memory": True}):
                        tlog(f"ComfyUI idle for {COMFY_IDLE_S // 60} min: asked it to free {held:.1f} GB")
                    comfy_idle_since[u] = time.time()
                break
        except Exception as e:  # noqa: BLE001 - housekeeping must never stop
            print(f"housekeeping: {e}")


def device_name() -> str:
    if FAKE:
        return "test mode"
    try:
        import torch

        if torch.cuda.is_available():
            return f"cuda:0 {torch.cuda.get_device_name(0)}"
    except Exception:  # noqa: BLE001
        pass
    return "CPU (slow: no NVIDIA GPU found)"


def gpu_info() -> dict | None:
    """How full the GPU is (all programs) and what this server holds: a full GPU makes Chatterbox crawl."""
    if FAKE:
        return None
    try:
        import torch

        if not torch.cuda.is_available():
            return {"cuda": False}
        free, total = torch.cuda.mem_get_info(0)
        info = {"cuda": True, "free_gb": round(free / 2**30, 2), "total_gb": round(total / 2**30, 2),
                "this_server_gb": round(torch.cuda.memory_allocated(0) / 2**30, 2), "chatterbox_on": _device}
        if _model is not None:
            try:
                info["chatterbox_dtype"] = str(next(_model.t3.parameters()).dtype)
                info["chatterbox_param_device"] = str(next(_model.t3.parameters()).device)
            except Exception:  # noqa: BLE001
                pass
        return info
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)[:200]}


def _vpath(voice_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{4,80}", voice_id or ""):
        raise HTTPException(400, "Bad voice id.")
    return VOICES / f"{voice_id}.wav"


_SPEAKABLE = re.compile(r"[A-Za-z0-9\u0900-\u097F]")
_UNSPOKEN = re.compile(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D#*_~`|<>\[\]{}^\\]+")


def speakable(text: str) -> str:
    """What can be spoken: emoji, symbols and markup out (a piece with no words at all breaks the voice models)."""
    t = _UNSPOKEN.sub(" ", text or "")
    return re.sub(r"\s+", " ", t).strip()


def chunks(text: str) -> list[str]:
    """Sentences (English or Hindi full stops), packed into pieces of at most MAX_CHUNK characters. A piece never
    mixes an English sentence with a Hindi one, so each is spoken from the clip in its own language. Pieces without
    a single letter or digit (an emoji, a dash) are left out."""
    parts = [p.strip() for p in re.split(r"(?<=[.!?।…])\s+", speakable(text)) if _SPEAKABLE.search(p)]
    out: list[str] = []
    for p in parts:
        while len(p) > MAX_CHUNK:  # a very long sentence: break at a comma or space
            cut = max(p.rfind(",", 0, MAX_CHUNK), p.rfind(" ", 0, MAX_CHUNK))
            cut = cut if cut > 40 else MAX_CHUNK
            out.append(p[:cut + 1].strip())
            p = p[cut + 1:].strip()
        if (out and len(out[-1]) + len(p) + 1 <= MAX_CHUNK and refs.lang_of_text(out[-1]) == refs.lang_of_text(p)
                and prosody.mood(out[-1].rsplit(". ", 1)[-1]) == prosody.mood(p) == "normal"):
            # only plain sentences are joined: a lively, curious or serious one gets its own delivery
            out[-1] = f"{out[-1]} {p}"
        elif p:
            out.append(p)
    return [p for p in out if _SPEAKABLE.search(p)]


def ref_dir(voice_id: str) -> Path:
    return VOICES / voice_id


def ensure_refs(voice_id: str, script: list[str] | None = None) -> Path:
    """The per-language clips for a voice, made from its recordings the first time."""
    d = ref_dir(voice_id)
    info = d / "refs.json"
    if not info.exists() or json.loads(info.read_text(encoding="utf-8")).get("version") != refs.VERSION:
        refs.build(_vpath(voice_id), d, script)
    return d


INDICF5 = os.environ.get("INDICF5_URL", "http://127.0.0.1:8766")
TRIPOSR = os.environ.get("TRIPOSR_URL", "http://127.0.0.1:8767")
# 3D models, each its own helper in its own folder: name -> (address, folder)
MODELS_3D = {"sf3d": (os.environ.get("SF3D_URL", "http://127.0.0.1:8768"), "sf3d"),
             "triposr": (TRIPOSR, "tripo3d"),
             "hunyuan3d": (os.environ.get("HUNYUAN3D_URL", "http://127.0.0.1:8769"), "hunyuan3d")}


NEED_FREE_GB = float(os.environ.get("VOICE_NEEDS_FREE_GB", "1.5"))
COMFY_URLS = [u for u in [os.environ.get("COMFY_URL", ""), "http://127.0.0.1:8000", "http://127.0.0.1:8188"] if u]


def _post(url: str, body: dict | None = None, timeout: float = 8) -> bool:
    import json as _json
    import urllib.request

    try:
        req = urllib.request.Request(url, data=_json.dumps(body or {}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status < 400
    except Exception:  # noqa: BLE001
        return False


def _free_gb() -> float | None:
    try:
        import torch

        return torch.cuda.mem_get_info(0)[0] / 2**30 if torch.cuda.is_available() else None
    except Exception:  # noqa: BLE001
        return None


def make_room(need_indic: bool = False) -> None:
    """Before speaking: if the GPU is (nearly) full, ask the other GPU programs on this computer to let go of their
    models (the 3D helpers, ComfyUI, and IndicF5 when no Hindi is needed). With the GPU full, Windows moves part of
    Chatterbox into ordinary memory and it speaks 10-20x slower than normal."""
    free = _free_gb()
    if free is None or free >= NEED_FREE_GB:
        return
    freed = []
    for name, (base, _folder) in MODELS_3D.items():
        if _post(f"{base}/unload"):
            freed.append(name)
    for u in COMFY_URLS:
        if _post(f"{u}/free", {"unload_models": True, "free_memory": True}):
            freed.append("ComfyUI")
            break
    if not need_indic and _post(f"{INDICF5}/unload"):
        freed.append("IndicF5")
    try:
        import torch

        torch.cuda.empty_cache()
    except Exception:  # noqa: BLE001
        pass
    time.sleep(1.5)
    after = _free_gb()
    tlog(f"GPU nearly full ({free:.1f} GB free): asked {', '.join(freed) or 'nobody'} to free memory; now "
         f"{after:.1f} GB free" + ("" if (after or 0) >= NEED_FREE_GB else
                                    " - still full: close other programs using the GPU"))


def helper_ok(base: str) -> bool:
    import urllib.request

    try:
        with urllib.request.urlopen(f"{base}/health", timeout=2) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def indicf5_ok() -> bool:
    import urllib.request

    try:
        with urllib.request.urlopen(f"{INDICF5}/health", timeout=2) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


INDICF5_TIMEOUT = 90        # one Hindi sentence normally takes a few seconds
INDICF5_REST_S = 15 * 60    # after a failure or a very slow answer, Chatterbox speaks Hindi this long
_indic_off_until = [0.0]


def indicf5_speak(text: str, ref: Path, ref_text: str):
    """Hindi from IndicF5 (its own helper on port 8766) as float32 audio at 24 kHz, or None if it isn't running."""
    import urllib.request

    import numpy as np
    import soundfile as sf

    req = urllib.request.Request(f"{INDICF5}/speak", method="POST", headers={"Content-Type": "application/json"},
                                 data=json.dumps({"text": text, "ref_audio": str(ref.resolve()),
                                                  "ref_text": ref_text}).encode())
    if time.time() < _indic_off_until[0]:
        return None  # it failed or was too slow a moment ago: Chatterbox speaks for now
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=INDICF5_TIMEOUT) as r:
            audio, sr = sf.read(io.BytesIO(r.read()), dtype="float32")
    except Exception as e:  # noqa: BLE001
        _indic_off_until[0] = time.time() + INDICF5_REST_S
        tlog(f"IndicF5 failed after {time.time() - t0:.0f}s ({e}); Chatterbox speaks Hindi for the next "
             f"{INDICF5_REST_S // 60} minutes")
        return None
    took = time.time() - t0
    if took > max(25.0, len(text) * 0.6):  # far slower than it should be (the GPU is probably full): rest it
        _indic_off_until[0] = time.time() + INDICF5_REST_S
        tlog(f"IndicF5 took {took:.0f}s for {len(text)} characters (the GPU's memory is probably full: close ComfyUI "
             f"or other GPU programs); Chatterbox speaks Hindi for the next {INDICF5_REST_S // 60} minutes")
    return audio if sr == 24000 else np.interp(np.linspace(0, len(audio), int(len(audio) * 24000 / sr)),
                                               np.arange(len(audio)), audio).astype(np.float32)


class Cancelled(Exception):
    pass


def speak(text: str, rdir: Path, language: str, exaggeration: float, cfg_weight: float,
          engine: str = "chatterbox", cancel: threading.Event | None = None) -> bytes:
    import numpy as np
    import soundfile as sf

    pieces = chunks(text)
    if FAKE:
        sr = 24000
        audio = np.concatenate([np.sin(2 * np.pi * 220 * np.arange(int(sr * 0.08 * len(p))) / sr) * 0.2 for p in pieces])
    else:
        m = model()
        sr = m.sr
        parts = []
        t_wait = time.time()
        _waiting[0] += 1
        _lock.acquire()
        _waiting[0] -= 1
        waited = time.time() - t_wait
        _busy.update(since=time.time(), chars=len(text), engine=engine)
        make_room(need_indic=engine == "indicf5" and language == "hi")
        used = {"chatterbox": 0.0, "indicf5": 0.0}
        failed: list[str] = []
        try:
            for p in pieces:
                if cancel is not None and cancel.is_set():  # the studio stopped waiting: free the GPU
                    raise Cancelled("stopped: the studio no longer needs this take")
                lang = refs.lang_of_text(p) if language in LANGS else "en"
                ref, same = refs.pick(rdir, lang)
                ex, cw, pause = prosody.params(prosody.mood(p), exaggeration, cfg_weight)
                gap = np.zeros(int(sr * pause), dtype=np.float32)
                hi_txt = rdir / "ref_hi.txt"
                # IndicF5 speaks the Hindi sentences (all Devanagari: it can't read Latin letters); the rest stay here
                if (engine == "indicf5" and lang == "hi" and same and not re.search(r"[A-Za-z]", p)
                        and hi_txt.exists() and hi_txt.read_text(encoding="utf-8").strip()):
                    t1 = time.time()
                    audio = indicf5_speak(p, ref, hi_txt.read_text(encoding="utf-8").strip())
                    used["indicf5"] += time.time() - t1
                    if audio is not None:
                        if sr != 24000:
                            audio = np.interp(np.linspace(0, len(audio), int(len(audio) * sr / 24000)),
                                              np.arange(len(audio)), audio).astype(np.float32)
                        parts += [cleanup.tidy(audio.astype(np.float32), sr), gap]
                        continue
                # a clip in the other language would pull the accent over: then the text guides, not the clip
                t1 = time.time()
                try:
                    wav = m.generate(p, language_id=lang, audio_prompt_path=str(ref),
                                     exaggeration=ex, cfg_weight=cw if same else 0.0)
                except Exception as e:  # noqa: BLE001 - one odd sentence doesn't lose the whole take
                    used["chatterbox"] += time.time() - t1
                    failed.append(p[:60])
                    tlog(f"skipped a sentence the model couldn't speak ({str(e)[:120]}): {p[:80]!r}")
                    continue
                used["chatterbox"] += time.time() - t1
                # the words only: breaths, air, pops and hiss the model adds around and between them are removed
                parts += [cleanup.tidy(wav.squeeze(0).detach().cpu().numpy().astype(np.float32), sr), gap]
        finally:
            _busy.clear()
            _last_use[0] = time.time()
            _lock.release()
        if not parts and pieces:
            raise RuntimeError(f"none of the {len(pieces)} sentences could be spoken (first: {failed[:1]})")
        audio = np.concatenate(parts[:-1]) if parts else np.zeros(sr // 2, dtype=np.float32)
        spoken = len(audio) / sr
        work = used["chatterbox"] + used["indicf5"]
        tlog(f"spoke {len(text)} chars ({len(pieces)} parts, {spoken:.0f}s of audio) in {work:.0f}s "
             f"[chatterbox {used['chatterbox']:.0f}s, indicf5 {used['indicf5']:.0f}s] after waiting {waited:.0f}s"
             + (f" - SLOW: {work / max(spoken, 1):.1f}x the audio length (is the GPU's memory full?)"
                if spoken and work / spoken > 3 else ""))
    buf = io.BytesIO()
    sf.write(buf, audio, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


class UnloadIn(BaseModel):
    helpers: bool = False  # also the 3D helpers (pictures and video need the whole GPU)


@app.post("/unload")
def unload(body: UnloadIn | None = None):
    """The studio needs the GPU for something else (pictures, video, 3D): let go of the voice models now. They load
    again, in seconds, with the next voice-over."""
    done = []
    if unload_model("the studio needs the GPU"):
        done.append("chatterbox")
    if _post(f"{INDICF5}/unload"):
        done.append("indicf5")
    if body and body.helpers:
        for name, (base, _folder) in MODELS_3D.items():
            if _post(f"{base}/unload"):
                done.append(name)
    return {"ok": True, "unloaded": done, "gpu": gpu_info()}


@app.get("/health")
def health():
    clips = {}
    for p in VOICES.glob("*.wav"):
        info = ref_dir(p.stem) / "refs.json"
        clips[p.stem] = json.loads(info.read_text(encoding="utf-8")) if info.exists() else None
    return {"ok": True, "model": "test tone" if FAKE else "Chatterbox Multilingual", "device": device_name(),
            "voices": sorted(clips), "clips": clips,
            "engines": {"chatterbox": True, "indicf5": indicf5_ok(),
                        **{k: helper_ok(base) for k, (base, _) in MODELS_3D.items()}},
            "runner": runner.available(), "ai": runner.ai_info(),
            "busy": ({"seconds": round(time.time() - _busy["since"]), "chars": _busy.get("chars"),
                      "engine": _busy.get("engine")} if _busy.get("since") else None),
            "waiting": _waiting[0], "indicf5_resting": max(0, round(_indic_off_until[0] - time.time())),
            "chatterbox_loaded": _model is not None, "unloads_after_idle_s": VOICE_IDLE_S,
            "gpu": gpu_info()}


class RunIn(BaseModel):
    language: str
    code: str = Field(min_length=1, max_length=40000)
    setup: str = ""  # Excel / VBA: cells to fill first, "A1: value" per line
    stdin: str = ""
    timeout: int = Field(90, ge=2, le=300)  # AI lessons wait for a model


@app.post("/run")
async def run(body: RunIn):
    try:
        return await run_in_threadpool(runner.run, body.language, body.code, body.setup, body.stdin, body.timeout)
    except runner.Unavailable as e:
        raise HTTPException(501, str(e)) from e
    except runner.Refused as e:
        raise HTTPException(400, str(e)) from e


@app.post("/3d")
async def to_3d(request: Request, remove_background: bool = True, engine: str = ""):
    """An image → a 3D model (.glb) from Stable Fast 3D, TripoSR or Hunyuan3D (each its own helper, see their
    folders' README.md). No engine: the best one running."""
    import urllib.error
    import urllib.request

    if engine and engine not in MODELS_3D:
        raise HTTPException(400, f"Unknown 3D model: {engine}")
    names = [engine] if engine else list(MODELS_3D)
    base = next((MODELS_3D[n][0] for n in names if helper_ok(MODELS_3D[n][0])), None)
    if base is None:
        folder = MODELS_3D[engine][1] if engine else "sf3d, tripo3d or hunyuan3d"
        raise HTTPException(501, f"That 3D model isn't running on this computer (set it up with {folder}\\setup.bat).")
    data = await request.body()
    req = urllib.request.Request(f"{base}/to3d?remove_background={str(remove_background).lower()}", data=data,
                                 method="POST", headers={"Content-Type": "application/octet-stream"})

    def call() -> bytes:
        with urllib.request.urlopen(req, timeout=900) as r:
            return r.read()

    try:
        glb = await run_in_threadpool(call)
    except urllib.error.HTTPError as e:
        raise HTTPException(e.code, e.read().decode("utf-8", "replace")[:400]) from e
    return Response(glb, media_type="model/gltf-binary")


@app.put("/voices/{voice_id}")
async def put_voice(voice_id: str, request: Request):
    data = await request.body()
    if not data.startswith(b"RIFF") or len(data) > 30 * 1024 * 1024:
        raise HTTPException(400, "Send a WAV file of at most 30 MB.")
    _vpath(voice_id).write_bytes(data)
    d = ref_dir(voice_id)
    (d / "refs.json").unlink(missing_ok=True)
    script = None
    if request.headers.get("x-script"):
        import base64

        try:
            script = json.loads(base64.b64decode(request.headers["x-script"]).decode())
        except ValueError:
            script = None
    info = await run_in_threadpool(ensure_refs, voice_id, script)
    return {"saved": voice_id, "clips": json.loads((d / "refs.json").read_text(encoding="utf-8"))
            if (d / "refs.json").exists() else info}


@app.delete("/voices/{voice_id}")
def delete_voice(voice_id: str):
    import shutil

    _vpath(voice_id).unlink(missing_ok=True)
    shutil.rmtree(ref_dir(voice_id), ignore_errors=True)
    return {"deleted": voice_id}


class TtsIn(BaseModel):
    voice_id: str
    text: str = Field(min_length=1, max_length=20000)
    language: str = "en"
    exaggeration: float = Field(0.5, ge=0.0, le=2.0)  # 0.5 natural; higher is more expressive
    cfg_weight: float = Field(0.5, ge=0.0, le=1.0)  # lower for a fast speaker's pacing
    engine: str = "chatterbox"  # chatterbox | indicf5 (Hindi sentences from IndicF5)


@app.post("/tts")
async def tts(body: TtsIn):
    if not _vpath(body.voice_id).exists():
        raise HTTPException(404, "unknown voice")
    lang = body.language if body.language in LANGS else "en"
    t0 = time.time()
    try:
        rdir = await run_in_threadpool(ensure_refs, body.voice_id)
        wav = await run_in_threadpool(speak, body.text, rdir, lang, body.exaggeration, body.cfg_weight, body.engine)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"Couldn't speak this text: {e}") from e
    return Response(wav, media_type="audio/wav", headers={"X-Seconds": f"{time.time() - t0:.1f}"})


# Speaking long text can take minutes, and the Cloudflare tunnel cuts any request after 100 seconds (error 524).
# So the studio starts the work here and asks for the result: POST /tts/jobs, then GET /tts/jobs/{id}.
_tts_jobs: dict[str, dict] = {}
_tts_jobs_lock = threading.Lock()


def _run_tts_job(jid: str, body: "TtsIn", lang: str) -> None:
    try:
        with _tts_jobs_lock:
            ev = (_tts_jobs.get(jid) or {}).get("cancel")
        rdir = ensure_refs(body.voice_id)
        wav = speak(body.text, rdir, lang, body.exaggeration, body.cfg_weight, body.engine, cancel=ev)
        with _tts_jobs_lock:
            if jid in _tts_jobs:  # gone: the studio cancelled it
                _tts_jobs[jid].update(state="done", wav=wav, finished=time.time())
    except Exception as e:  # noqa: BLE001
        with _tts_jobs_lock:
            if jid in _tts_jobs:
                _tts_jobs[jid].update(state="error", error=str(e)[:500], finished=time.time())


@app.post("/tts/jobs")
async def tts_job_start(body: TtsIn):
    if not _vpath(body.voice_id).exists():
        raise HTTPException(404, "unknown voice")
    lang = body.language if body.language in LANGS else "en"
    now = time.time()
    with _tts_jobs_lock:
        for k in [k for k, v in _tts_jobs.items() if now - v.get("finished", now) > 3600 or now - v["started"] > 7200]:
            _tts_jobs.pop(k, None)  # results nobody collected
        jid = uuid.uuid4().hex
        _tts_jobs[jid] = {"state": "working", "started": now, "cancel": threading.Event()}
    threading.Thread(target=_run_tts_job, args=(jid, body, lang), daemon=True).start()
    return {"id": jid}


@app.delete("/tts/jobs/{jid}")
async def tts_job_cancel(jid: str):
    """The studio gave up on a take (it timed out): stop it at the next sentence so the GPU is free for the next."""
    with _tts_jobs_lock:
        job = _tts_jobs.pop(jid, None)
    if job is not None:
        job["cancel"].set()
        tlog(f"take {jid[:8]} cancelled by the studio after {time.time() - job['started']:.0f}s")
    return {"ok": True}


@app.get("/tts/jobs/{jid}")
async def tts_job_result(jid: str):
    with _tts_jobs_lock:
        job = _tts_jobs.get(jid)
        if job is None:
            raise HTTPException(404, "unknown job")
        if job["state"] == "working":
            return JSONResponse({"state": "working", "seconds": round(time.time() - job["started"], 1)}, status_code=202)
        _tts_jobs.pop(jid, None)
    if job["state"] == "error":
        raise HTTPException(500, f"Couldn't speak this text: {job['error']}")
    return Response(job["wav"], media_type="audio/wav", headers={"X-Seconds": f"{job['finished'] - job['started']:.1f}"})


if __name__ == "__main__":
    import uvicorn

    if not FAKE:
        # Nothing is loaded at start: each model loads when it is needed and unloads when idle (see _housekeeping)
        print(f"Ready on {device_name()}. Chatterbox loads with the first voice-over and unloads after "
              f"{VOICE_IDLE_S // 60} idle minutes.")
        threading.Thread(target=_housekeeping, daemon=True).start()
    uvicorn.run(app, host=HOST, port=PORT)
