"""Listening to the finished voice-over before it's published: a local speech-to-text model (faster-whisper, on the
laptop's processor) writes down what the video actually says, and that is compared with the script. Garbled or
skipped lines, a voice-over cut short, or one that says something else are caught here, before anyone hears them.

Laptop only (VOICE_CHECK=true, the default); skipped when faster-whisper isn't installed or in the cloud."""

from __future__ import annotations

import asyncio
import difflib
import logging
import re
import unicodedata
from pathlib import Path

from app.core.config import get_settings

log = logging.getLogger(__name__)
MODEL = "small"  # multilingual (Hindi and English), about 470 MB, downloaded once
MIN_MATCH = {"en": 0.6, "hi": 0.3}  # share of the script's words heard; Hindi scripts mix scripts and English words
_model = {"m": None, "off_until": 0.0, "loading": None}
_lock = asyncio.Lock()
LOAD_TIMEOUT_S = 600  # the first use downloads the model (~470 MB); never longer than this
REST_S = 30 * 60  # after a failure or time-out the check rests, and videos go on without it


def enabled() -> bool:
    import time

    st = get_settings()
    if st.cloud or not st.voice_check or time.time() < _model["off_until"]:
        return False
    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        return False
    return True


def _words(text: str) -> list[str]:
    t = unicodedata.normalize("NFC", (text or "").lower())
    t = re.sub(r"[^\w\s]", " ", t)  # \w keeps Devanagari letters and marks
    return [w for w in t.split() if w]


def match(script: str, heard: str) -> float:
    """Share of the script's words found, in order, in what was heard (0..1)."""
    a, b = _words(script), _words(heard)
    if not a:
        return 1.0
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    return sum(m.size for m in sm.get_matching_blocks()) / len(a)


def _load_sync():
    import os

    os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "60")  # a stalled download fails instead of hanging
    from faster_whisper import WhisperModel

    return WhisperModel(MODEL, device="cpu", compute_type="int8", cpu_threads=4)


async def ready() -> bool:
    """The model is loaded (downloaded once). Loading happens in the background, never inside a video's task: a video
    that is checked while the model is still loading goes on without the check."""
    if _model["m"] is not None:
        return True
    if _model["loading"] is None:
        async def load():
            import time

            try:
                _model["m"] = await asyncio.wait_for(asyncio.to_thread(_load_sync), timeout=LOAD_TIMEOUT_S)
                log.info("voice-over listener ready (faster-whisper %s)", MODEL)
            except Exception as e:  # noqa: BLE001
                log.warning("voice-over listener couldn't load (%s): videos go on without the check for 30 minutes", e)
                _model["off_until"] = time.time() + REST_S
            finally:
                _model["loading"] = None

        _model["loading"] = asyncio.create_task(load())
    return False


def _transcribe_sync(path: Path, lang: str) -> str:
    segments, _ = _model["m"].transcribe(str(path), language=lang if lang in ("en", "hi") else None, beam_size=1,
                                         vad_filter=True)
    return " ".join(s.text for s in segments)


async def transcribe(path: Path, lang: str = "en", audio_seconds: float = 600) -> str | None:
    """What the video says, or None (check off, model still loading, busy too long, or it failed): never a reason for
    a video to wait. Each run is limited to about 1.5x the audio's length (at least 3 minutes)."""
    import time

    if not enabled() or not await ready():
        return None
    try:
        await asyncio.wait_for(_lock.acquire(), timeout=120)  # one at a time (it uses several cores)
    except TimeoutError:
        return None  # another check has been running a while: skip this one rather than wait
    try:
        return await asyncio.wait_for(asyncio.to_thread(_transcribe_sync, path, lang),
                                      timeout=max(180.0, audio_seconds * 1.5))
    except TimeoutError:
        log.warning("voice-over transcript took too long: skipped, and the check rests for 30 minutes")
        _model["off_until"] = time.time() + REST_S
        return None
    except Exception as e:  # noqa: BLE001 - the other checks still count
        log.info("voice-over transcript failed: %s", e)
        return None
    finally:
        _lock.release()


def script_text(meta: dict) -> tuple[str, str] | None:
    """(what the voice-over should say, language) from a post's script, or None (kids episodes have several voices
    and are checked by their own build)."""
    if meta.get("kids_episode_id"):
        return None
    lang = (meta.get("lang") or "en")[:2]
    if meta.get("lesson_script"):
        lines = [str(s.get("voiceover") or s.get("heading") or "") for s in meta["lesson_script"] if isinstance(s, dict)]
    else:
        lines = [str(s.get("voiceover") or "") for s in meta.get("video_script") or [] if isinstance(s, dict)]
    text = " ".join(x for x in lines if x.strip())
    return (text, lang) if text.strip() else None


async def problem(path: Path, meta: dict) -> str | None:
    """A sentence for the media check when the voice-over doesn't say what the script says, else None."""
    from app.services.tts import speakable

    want = script_text(meta)
    if want is None:
        return None
    from app.services.media_render import probe

    try:
        seconds = float((await probe(path)).get("duration") or 600)
    except Exception:  # noqa: BLE001
        seconds = 600.0
    heard = await transcribe(path, want[1], seconds)
    if heard is None:
        return None
    score = match(speakable(want[0]), heard)
    if score < MIN_MATCH.get(want[1], 0.5):
        return f"the voice-over doesn't say what the script says (only {score:.0%} of its words can be heard)"
    return None
