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
_model = {"m": None}
_lock = asyncio.Lock()


def enabled() -> bool:
    st = get_settings()
    if st.cloud or not st.voice_check:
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


def _transcribe_sync(path: Path, lang: str) -> str:
    from faster_whisper import WhisperModel

    if _model["m"] is None:
        _model["m"] = WhisperModel(MODEL, device="cpu", compute_type="int8", cpu_threads=4)
    segments, _ = _model["m"].transcribe(str(path), language=lang if lang in ("en", "hi") else None, beam_size=1,
                                         vad_filter=True)
    return " ".join(s.text for s in segments)


async def transcribe(path: Path, lang: str = "en") -> str | None:
    if not enabled():
        return None
    async with _lock:  # one at a time: it uses several processor cores
        try:
            return await asyncio.to_thread(_transcribe_sync, path, lang)
        except Exception as e:  # noqa: BLE001 - the other checks still count
            log.info("voice-over transcript failed: %s", e)
            return None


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
    heard = await transcribe(path, want[1])
    if heard is None:
        return None
    score = match(speakable(want[0]), heard)
    if score < MIN_MATCH.get(want[1], 0.5):
        return f"the voice-over doesn't say what the script says (only {score:.0%} of its words can be heard)"
    return None
