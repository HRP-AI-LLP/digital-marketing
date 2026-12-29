"""Custom voices: clone a real person's voice (with their consent) and use it for every voice-over.

How it works
  1. Settings → Voice: create a voice for the speaker. She reads the on-screen script, which starts with a consent
     statement in her own voice, and the recording is uploaded (or recorded right in the browser).
  2. Each recording is converted to clean 24 kHz mono, analysed (speech time, loudness, background noise, clipping,
     microphone quality) and stored encrypted. The best stretch becomes the reference clip the voice is cloned from.
  3. The voice server on your own computer (voice-server: open-source Chatterbox Multilingual, MIT licence,
     English and Hindi) speaks any text in that voice. The cloud studio reaches it through a Cloudflare Tunnel,
     like ComfyUI. No paid API is involved.
  4. tts.synthesize uses the default custom voice for every voice-over. If the computer is off, posts with a
     voice-over wait for it (or use the standard voice, if you chose that).
"""
from __future__ import annotations

import hashlib
import logging
import re
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import storage
from app.core.crypto import open_sealed, seal
from app.models import ProviderConfig, VoiceProfile

log = logging.getLogger(__name__)

SCRIPT_VERSION = 1
MIN_SPEECH_S = 30.0  # enough to make the voice
GOOD_SPEECH_S = 120.0  # what we recommend: the whole script
REFERENCE_S = 18.0  # length of the clip the voice is cloned from
REFERENCE_SKIP_S = 6.0  # skip the start (the consent statement is often read more stiffly)
MAX_UPLOAD = 60 * 1024 * 1024
SAMPLE_RATE = 24000


class VoiceError(Exception):
    pass


class VoiceOffline(VoiceError):
    """The voice server on your computer can't be reached right now."""


# ---------------------------------------------------------------------------------------------- the script
def consent_statement(speaker: str, company: str) -> str:
    return (f"My name is {speaker}. I agree that {company} may use these recordings of my voice to create a "
            f"synthetic copy of my voice for its videos and posts. I know I can withdraw this consent at any time, "
            f"and then the recordings and the voice will be deleted.")


def script(speaker: str, company: str) -> list[dict]:
    """What the speaker reads. It covers English and Hindi sounds, questions, excitement, numbers and names, so
    the cloned voice sounds natural in everything the studio writes."""
    return [
        {"title": "1. Consent (please read this first, exactly as written)", "text": consent_statement(speaker, company),
         "consent": True},
        {"title": "2. English: speak naturally, as if explaining to a friend", "text": (
            "Good morning, everyone! Today I want to show you something simple that can save you hours every week. "
            "Have you ever wondered why some teams finish their work early while others are always rushing? "
            "The answer is not magic; it is a good system. First, write down what matters most. Second, do the "
            "hardest task before lunch. Third, take a short break, maybe with a cup of chai, and then review what "
            "you have done. It sounds easy, doesn't it? Yet very few people actually do it. Try it for just seven "
            "days and you will feel the difference. Quick question: what would you do with two extra hours a day? "
            "Think about it, and tell me in the comments.")},
        {"title": "3. हिन्दी: आराम से, स्वाभाविक अंदाज़ में पढ़िए", "text": (
            "नमस्ते दोस्तों! आज हम एक बहुत ही आसान लेकिन ज़रूरी बात सीखेंगे। क्या आपने कभी सोचा है कि कुछ लोग "
            "हर काम समय पर कैसे पूरा कर लेते हैं? इसका राज़ है सही योजना। सबसे पहले अपने काम की एक सूची बनाइए। "
            "फिर सबसे ज़रूरी काम को सबसे पहले कीजिए। बीच-बीच में थोड़ा आराम भी ज़रूरी है। याद रखिए, छोटी-छोटी "
            "आदतें ही बड़े बदलाव लाती हैं। अगर आपको यह वीडियो पसंद आया, तो इसे अपने दोस्तों के साथ ज़रूर शेयर "
            "कीजिए। मिलते हैं अगले वीडियो में!")},
        {"title": "4. Hindi and English together (the way the lessons are written)", "text": (
            "Python में variable एक box की तरह होता है, जिसमें हम data रखते हैं। जैसे name = \"Asha\" लिखने से "
            "name नाम के box में Asha store हो जाता है। अब print(name) चलाइए, और screen पर Asha दिखेगा। "
            "Simple है ना? अगले lesson में हम loops सीखेंगे। Follow कीजिए ताकि कोई भी lesson miss न हो।")},
        {"title": "5. Numbers, names and websites", "text": (
            f"{company}. Visit hrpai.in. The price is four thousand nine hundred and ninety-nine rupees. "
            "The webinar starts at ten thirty A.M. on the fifteenth of January, twenty twenty-seven. "
            "We work with Python, JavaScript, SQL, Excel, Power BI and ChatGPT. "
            "Call us on ninety-eight, seven six five, four three two one zero.")},
        {"title": "6. A little emotion", "text": (
            "Wow, this is amazing! I can't believe how easy that was. "
            "Hmm, wait a second, let me think about that. "
            "I'm really sorry, that didn't work the first time. Let's try again, slowly and calmly. "
            "And that's it. Thank you so much for watching!")},
    ]


TIPS = [
    "A quiet room with soft furnishings (curtains, a sofa) works best: no fan, AC, traffic or TV in the background.",
    "Hold the phone or microphone 15–30 cm (a hand's length) from the mouth, a little to the side.",
    "Read at a natural pace, as if talking to a friend. Pauses are fine; mistakes are fine: just repeat the sentence.",
    "Record the whole script in one go if you can (about 3 minutes), or one section at a time.",
    "Use the phone's voice-recorder app or the Record button here. Avoid WhatsApp voice notes: they are compressed.",
]


# ---------------------------------------------------------------------------------------------- recordings
async def _ffmpeg_text(args: list[str], timeout: float = 180) -> str:
    from app.services.media_render import _exec, ffmpeg_exe

    code, text = await _exec([ffmpeg_exe(), "-hide_banner", "-nostdin", *args], timeout)
    if code != 0 and "-f null" not in " ".join(args):
        raise VoiceError("Couldn't read this recording: " + (text.strip().splitlines() or ["unknown error"])[-1][:200])
    return text


async def analyse(path: Path) -> dict:
    """Speech time, loudness, background noise, clipping and source quality of one recording, with tips."""
    from app.services.media_render import probe

    info = await probe(path)
    duration = float(info.get("duration") or 0)
    vol = await _ffmpeg_text(["-i", str(path), "-af", "volumedetect", "-f", "null", "-"])
    mean = _num(r"mean_volume:\s*(-?[\d.]+) dB", vol)
    peak = _num(r"max_volume:\s*(-?[\d.]+) dB", vol)
    sil = await _ffmpeg_text(["-i", str(path), "-af", "silencedetect=noise=-38dB:d=0.35", "-f", "null", "-"])
    silence = sum(float(x) for x in re.findall(r"silence_duration:\s*([\d.]+)", sil))
    stats = await _ffmpeg_text(["-i", str(path), "-af", "astats=measure_overall=RMS_trough:measure_perchannel=none",
                                "-f", "null", "-"])
    noise = _num(r"RMS trough dB:\s*(-?[\d.inf]+)", stats)
    speech = max(0.0, duration - silence)
    rate = int(info.get("sample_rate") or 0)
    tips: list[str] = []
    score = 100
    if mean is not None and mean < -36:
        tips.append("The voice is quiet: move closer to the microphone or speak a little louder.")
        score -= 20
    if mean is not None and mean > -12:
        tips.append("The voice is very loud: move the microphone a little further away.")
        score -= 10
    if peak is not None and peak >= -0.3:
        tips.append("Some parts are clipped (distorted): keep the microphone further away or lower the input level.")
        score -= 25
    if noise is not None and noise > -50:
        tips.append("There is background noise (fan, AC, traffic or echo): record in a quieter room.")
        score -= 25 if noise > -40 else 12
    if rate and rate < 16000:
        tips.append("This recording is low quality (phone-call or voice-note quality): use a voice-recorder app.")
        score -= 20
    if duration and speech / duration < 0.45:
        tips.append("Most of this recording is silence.")
        score -= 10
    return {"seconds": round(duration, 1), "speech_seconds": round(speech, 1), "mean_db": mean, "peak_db": peak,
            "noise_db": noise, "source_rate": rate or None, "score": max(0, score), "tips": tips}


def _num(pattern: str, text: str) -> float | None:
    m = re.findall(pattern, text)
    if not m:
        return None
    try:
        v = float(m[-1])
    except ValueError:
        return None
    return round(v, 1) if v not in (float("inf"), float("-inf")) else None


async def _to_wav(src: Path, dst: Path, extra_filters: str = "", start: float | None = None,
                  length: float | None = None) -> None:
    args = []
    if start:
        args += ["-ss", f"{start:.2f}"]
    args += ["-i", str(src)]
    if length:
        args += ["-t", f"{length:.2f}"]
    af = "highpass=f=70" + (f",{extra_filters}" if extra_filters else "")
    await _ffmpeg_text(["-y", *args, "-af", af, "-ac", "1", "-ar", str(SAMPLE_RATE), "-sample_fmt", "s16", str(dst)])


def _store(org_id, data: bytes, kind: str) -> str:
    rel, _ = storage.save_bytes(org_id, "voices", seal(data, f"voice:{kind}").encode(), "enc")
    return rel


def load(rel: str, kind: str) -> bytes:
    return open_sealed(storage.abs_path(rel).read_text(), f"voice:{kind}")


async def add_recording(session: AsyncSession, prof: VoiceProfile, data: bytes, filename: str) -> dict:
    """Convert, analyse and store (encrypted) one recording, then rebuild the reference clip."""
    if len(data) > MAX_UPLOAD:
        raise VoiceError("The recording is larger than 60 MB. Upload it in parts, or as MP3 / M4A.")
    if len(data) < 2000:
        raise VoiceError("The recording is empty.")
    ext = (Path(filename or "").suffix or ".webm").lower()[:8]
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / f"in{ext}"
        src.write_bytes(data)
        wav = Path(tmp) / "clean.wav"
        await _to_wav(src, wav)
        info = await analyse(src)
        clean = await analyse(wav)
        info["speech_seconds"] = clean["speech_seconds"]
        if info["speech_seconds"] < 5:
            raise VoiceError("No speech was found in this recording. Check that the right file was chosen and the "
                             "microphone was on.")
        rel = _store(prof.organization_id, wav.read_bytes(), "sample")
    sample = {"id": uuid.uuid4().hex[:12], "path": rel, "name": (filename or "recording")[:120],
              "seconds": info["seconds"], "speech_seconds": info["speech_seconds"], "analysis": info,
              "added_at": datetime.now(UTC).isoformat()}
    prof.samples = [*(prof.samples or []), sample]
    await rebuild(prof)
    return sample


async def rebuild(prof: VoiceProfile) -> None:
    """Overall analysis, readiness and the reference clip (from the best recording)."""
    samples = list(prof.samples or [])
    speech = round(sum(float(s.get("speech_seconds") or 0) for s in samples), 1)
    best = max(samples, key=lambda s: (s["analysis"].get("score", 0), s.get("speech_seconds", 0)), default=None)
    tips = sorted({t for s in samples for t in (s["analysis"].get("tips") or [])})
    if speech < MIN_SPEECH_S:
        tips.insert(0, f"Record at least {int(MIN_SPEECH_S - speech) + 1} more seconds of speech to make the voice.")
    elif speech < GOOD_SPEECH_S:
        tips.insert(0, "Enough to make the voice. Reading the whole script (about 2 minutes of speech) makes it "
                       "sound more like her.")
    quality = best["analysis"].get("score", 0) if best else 0
    prof.analysis = {"speech_seconds": speech, "quality": quality, "recordings": len(samples), "tips": tips,
                     "script_version": SCRIPT_VERSION}
    old_ref = prof.reference_path
    if best and speech >= MIN_SPEECH_S:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "best.wav"
            src.write_bytes(load(best["path"], "sample"))
            ref = Path(tmp) / "ref.wav"
            start = REFERENCE_SKIP_S if float(best.get("seconds") or 0) > REFERENCE_SKIP_S + REFERENCE_S else 0
            # trimmed of long pauses and evened out, so the clone gets a steady, clean sample of her voice
            await _to_wav(src, ref, "silenceremove=start_periods=1:start_threshold=-40dB:stop_periods=-1:"
                                    "stop_duration=0.6:stop_threshold=-40dB,loudnorm=I=-18:TP=-2:LRA=9",
                          start=start, length=REFERENCE_S + 8)
            data = ref.read_bytes()
        prof.reference_path = _store(prof.organization_id, data, "reference")
        prof.reference_hash = hashlib.sha256(data).hexdigest()
        if prof.status == "recording":
            prof.status = "ready"
    else:
        prof.reference_path, prof.reference_hash = None, None
        if prof.status == "ready":
            prof.status = "recording"
    if old_ref and old_ref != prof.reference_path:
        storage.delete(old_ref)


def remove_recording(prof: VoiceProfile, sample_id: str) -> None:
    keep, gone = [], []
    for s in prof.samples or []:
        (gone if s.get("id") == sample_id else keep).append(s)
    if not gone:
        raise VoiceError("That recording isn't part of this voice.")
    for s in gone:
        storage.delete(s.get("path"))
    prof.samples = keep


def delete_files(prof: VoiceProfile) -> None:
    for s in prof.samples or []:
        storage.delete(s.get("path"))
    storage.delete(prof.reference_path)


# ---------------------------------------------------------------------------------------------- speaking
async def server(session: AsyncSession) -> ProviderConfig | None:
    return await session.scalar(select(ProviderConfig).where(ProviderConfig.provider == "voice_clone",
                                                             ProviderConfig.enabled.is_(True)))


async def default_profile(session: AsyncSession) -> VoiceProfile | None:
    return await session.scalar(select(VoiceProfile).where(VoiceProfile.is_default.is_(True),
                                                           VoiceProfile.status == "ready"))


def voice_id(prof: VoiceProfile) -> str:
    return f"{prof.organization_id.hex[:8]}-{prof.id.hex[:12]}-{(prof.reference_hash or '')[:12]}"


def language_of(text: str) -> str:
    """hi when the text is mostly Devanagari (Hindi, or Hindi with English words), otherwise en."""
    deva = len(re.findall(r"[\u0900-\u097F]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    return "hi" if deva and deva >= latin * 0.4 else "en"


def _base(cfg: ProviderConfig) -> str:
    return (cfg.base_url or "http://127.0.0.1:8765").rstrip("/")


def _headers(cfg: ProviderConfig) -> dict:
    from app.services.llm.discovery import access_headers

    return access_headers(cfg)


def _reachable(cfg: ProviderConfig) -> None:
    from app.services.llm.discovery import cloud_cant_reach

    if why := cloud_cant_reach(_base(cfg)):
        raise VoiceError(why)


async def speak(cfg: ProviderConfig, prof: VoiceProfile, text: str, out_wav: Path) -> None:
    """Text → WAV in the custom voice, from the voice server. Uploads the reference clip the first time."""
    if not prof.reference_path:
        raise VoiceError(f"{prof.name} isn't ready: it needs more recordings.")
    _reachable(cfg)
    vid = voice_id(prof)
    body = {"voice_id": vid, "text": text, "language": language_of(text)}
    timeout = httpx.Timeout(60 + len(text) * 0.6, connect=15)
    try:
        async with httpx.AsyncClient(timeout=timeout, headers=_headers(cfg)) as c:
            r = await c.post(f"{_base(cfg)}/tts", json=body)
            if r.status_code == 404:  # the server doesn't have this voice yet (or it changed): send the clip
                up = await c.put(f"{_base(cfg)}/voices/{vid}", content=load(prof.reference_path, "reference"),
                                 headers={"Content-Type": "audio/wav"})
                if up.status_code >= 400:
                    raise VoiceError(f"The voice server refused the voice sample: {up.status_code} {up.text[:200]}")
                r = await c.post(f"{_base(cfg)}/tts", json=body)
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.RemoteProtocolError) as e:
        raise VoiceOffline(f"The voice server at {_base(cfg)} can't be reached ({type(e).__name__}). "
                           "Is the computer on and the voice server running?") from e
    if r.status_code in (502, 503, 504, 521, 522, 523, 530):  # the tunnel is up but the computer isn't
        raise VoiceOffline(f"The voice server isn't answering ({r.status_code}). Is the computer on and the voice "
                           "server running?")
    if r.status_code >= 400:
        raise VoiceError(f"The voice server couldn't speak this text: {r.status_code} {r.text[:300]}")
    if not r.content or r.content[:4] != b"RIFF":
        raise VoiceError("The voice server didn't return audio. Is the address right?")
    out_wav.write_bytes(r.content)


async def health(cfg: ProviderConfig) -> dict:
    _reachable(cfg)
    try:
        async with httpx.AsyncClient(timeout=15, headers=_headers(cfg)) as c:
            r = await c.get(f"{_base(cfg)}/health")
    except httpx.HTTPError as e:
        raise VoiceOffline(f"The voice server at {_base(cfg)} can't be reached ({type(e).__name__}).") from e
    if r.status_code >= 400:
        raise VoiceError(f"The voice server answered {r.status_code}: {r.text[:200]}")
    try:
        return r.json()
    except ValueError as e:
        raise VoiceError("That address answered, but it isn't the voice server.") from e


def public(prof: VoiceProfile) -> dict:
    return {
        "id": str(prof.id), "name": prof.name, "speaker_name": prof.speaker_name, "status": prof.status,
        "is_default": prof.is_default, "when_offline": prof.when_offline,
        "consent_at": prof.consent_at.isoformat() if prof.consent_at else None,
        "samples": [{k: s.get(k) for k in ("id", "name", "seconds", "speech_seconds", "analysis", "added_at")}
                    for s in prof.samples or []],
        "analysis": prof.analysis or {}, "ready": prof.status == "ready",
        "created_at": prof.created_at.isoformat() if prof.created_at else None,
    }
