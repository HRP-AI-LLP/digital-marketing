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
REFERENCE_S = 18.0  # (old method) length of the clip the voice was cloned from
REFERENCE_SKIP_S = 6.0  # (old method) skipped start
REF_VERSION = 4  # 4: her recordings as she spoke them (no noise-cancelled copy) are what the voice is cloned from
SOURCE_MAX_S = 300.0  # at most this much of her recordings goes to the voice server (English and Hindi)
QUIET_ROOM_DB = -38.0  # background quieter than this: her recording is used exactly as recorded
# A noisier room gets only this gentle clean-up for cloning. The strong one (RNNoise) is for listening: its artefacts
# would be copied into the cloned voice and make it sound synthetic.
GENTLE_CLEAN = "highpass=f=70,afftdn=nr=6:nf=-42:tn=1"


def is_quiet(analysis: dict) -> bool:
    """No noise measured (None: silences are pure silence) or a quiet room."""
    n = (analysis or {}).get("noise_db")
    return n is None or n <= QUIET_ROOM_DB


def cloning_source(smp: dict) -> tuple[str, str]:
    """(stored path, ffmpeg filters) of the version of a recording the voice is cloned from."""
    if smp.get("raw_path"):
        return smp["raw_path"], ("" if is_quiet(smp.get("analysis")) else GENTLE_CLEAN)
    return smp["path"], ""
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


PROCESSED_TIP = ("This recording was already cleaned by the browser or recording app (its pauses are completely "
                 "silent). The voice copies that processed sound and comes out artificial: record it again here (the "
                 "studio now records your voice untouched) or with a phone's voice-recorder app, in a quiet room.")


async def clipped_runs(path: Path) -> int:
    """How many times the sound really hit the ceiling: runs of 3+ samples in a row at full scale (flattened,
    distorted tops). A single peak touching 0 dB is not distortion: browsers' compressed recordings often have some."""
    import numpy as np

    with tempfile.TemporaryDirectory() as tmp:
        raw = Path(tmp) / "a.raw"
        await _ffmpeg_text(["-y", "-i", str(path), "-ac", "1", "-f", "s16le", "-acodec", "pcm_s16le", str(raw)])
        x = np.abs(np.fromfile(raw, dtype=np.int16).astype(np.int32))
    top = x >= 32600
    if not top.any():
        return 0
    edges = np.diff(np.concatenate(([0], top.astype(np.int8), [0])))
    starts, ends = np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)
    return int(((ends - starts) >= 3).sum())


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
    clips = await clipped_runs(path) if peak is not None and peak >= -0.3 else 0
    if clips >= 5:
        tips.append("Some parts are clipped (distorted): keep the microphone further away or lower the input level.")
        score -= 25
    if noise is not None and noise > -45:  # the hiss of a laptop microphone in a quiet room is about -50 dB
        tips.append("There is background noise (fan, AC, traffic or echo): record in a quieter room.")
        score -= 25 if noise > -38 else 10
    if rate and rate < 16000:
        tips.append("This recording is low quality (phone-call or voice-note quality): use a voice-recorder app.")
        score -= 20
    if duration and speech / duration < 0.45:
        tips.append("Most of this recording is silence.")
        score -= 10
    processed = "-inf" in (stats or "") and speech > 5
    if processed:
        tips.append(PROCESSED_TIP)
        score -= 20
    return {"seconds": round(duration, 1), "speech_seconds": round(speech, 1), "mean_db": mean, "peak_db": peak,
            "noise_db": noise, "source_rate": rate or None, "score": max(0, score), "tips": tips,
            "processed": processed, "clipped_runs": clips}


def _num(pattern: str, text: str) -> float | None:
    m = re.findall(pattern, text)
    if not m:
        return None
    try:
        v = float(m[-1])
    except ValueError:
        return None
    return round(v, 1) if v not in (float("inf"), float("-inf")) else None


RNNOISE_MODEL = Path(__file__).resolve().parent.parent / "data" / "rnnoise" / "sh.rnnn"


def clean_filters() -> str:
    """Noise cancellation that keeps only the speaker's voice: cut rumble and hiss outside the voice band, then an
    RNNoise speech model (trained to remove background noise and other voices), then a light spectral clean-up of
    what steady noise is left (fan, AC)."""
    chain = ["highpass=f=80", "lowpass=f=11000"]
    if RNNOISE_MODEL.exists():
        m = str(RNNOISE_MODEL).replace("\\", "/").replace(":", "\\:")
        chain.append(f"arnndn=m='{m}':mix=0.9")
    chain.append("afftdn=nr=8:nf=-50:tn=1")
    return ",".join(chain)


async def _to_wav(src: Path, dst: Path, extra_filters: str = "", start: float | None = None,
                  length: float | None = None, clean: bool = False) -> None:
    args = []
    if start:
        args += ["-ss", f"{start:.2f}"]
    args += ["-i", str(src)]
    if length:
        args += ["-t", f"{length:.2f}"]
    af = (clean_filters() if clean else "highpass=f=70") + (f",{extra_filters}" if extra_filters else "")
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
        plain = Path(tmp) / "plain.wav"
        await _to_wav(src, plain)
        wav = Path(tmp) / "clean.wav"
        await _to_wav(src, wav, clean=True)  # noise and other voices removed, only her voice kept
        info = await analyse(src)
        before, after = await analyse(plain), await analyse(wav)
        cleaned = after["speech_seconds"] >= max(5.0, 0.6 * before["speech_seconds"])
        if not cleaned:  # the clean-up took away too much (unusual voice or very noisy room): keep the plain one
            wav = plain
        info["speech_seconds"] = (after if cleaned else before)["speech_seconds"]
        info["noise_cancelled"] = cleaned
        if info["speech_seconds"] < 5:
            raise VoiceError("No speech was found in this recording. Check that the right file was chosen and the "
                             "microphone was on.")
        rel = _store(prof.organization_id, wav.read_bytes(), "sample")
        before_wav = Path(tmp) / "before.wav"  # as recorded (only converted), to compare before / after
        await _ffmpeg_text(["-y", "-i", str(src), "-ac", "1", "-ar", str(SAMPLE_RATE), "-sample_fmt", "s16", str(before_wav)])
        raw_rel = _store(prof.organization_id, before_wav.read_bytes(), "sample")
    sample = {"id": uuid.uuid4().hex[:12], "path": rel, "name": (filename or "recording")[:120],
              "seconds": info["seconds"], "speech_seconds": info["speech_seconds"], "analysis": info, "cleaned": cleaned, "raw_path": raw_rel,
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
    if any(s["analysis"].get("processed") or (s["analysis"].get("noise_db") is None and "processed" not in s["analysis"])
           for s in samples) and PROCESSED_TIP not in tips:  # older recordings were made with the browser's clean-up on
        tips.insert(0, PROCESSED_TIP)
    if speech < MIN_SPEECH_S:
        tips.insert(0, f"Record at least {int(MIN_SPEECH_S - speech) + 1} more seconds of speech to make the voice.")
    elif speech < GOOD_SPEECH_S:
        tips.insert(0, "Enough to make the voice. Reading the whole script (about 2 minutes of speech) makes it "
                       "sound more like her.")
    quality = best["analysis"].get("score", 0) if best else 0
    prof.analysis = {"speech_seconds": speech, "quality": quality, "recordings": len(samples), "tips": tips,
                     "script_version": SCRIPT_VERSION}
    prof.analysis["ref_version"] = REF_VERSION
    old_ref = prof.reference_path
    if best and speech >= MIN_SPEECH_S:
        # The voice server picks her clearest English and Hindi sentences from this (see voice-server/refs.py), so it
        # gets her natural speech: the best recordings as she spoke them, pauses and dynamics kept, only an even level.
        ranked = sorted(samples, key=lambda s: (-s["analysis"].get("score", 0), -float(s.get("speech_seconds") or 0)))
        with tempfile.TemporaryDirectory() as tmp:
            parts, total = [], 0.0
            for k, smp in enumerate(ranked):
                if total >= SOURCE_MAX_S:
                    break
                rel_src, gentle = cloning_source(smp)  # as she spoke: no noise-cancelled copy
                src = Path(tmp) / f"s{k}.wav"
                src.write_bytes(load(rel_src, "sample"))
                gain = -20.0 - float(smp["analysis"].get("mean_db") or -20.0)
                part = Path(tmp) / f"p{k}.wav"
                length = min(float(smp.get("seconds") or SOURCE_MAX_S), SOURCE_MAX_S - total)
                level = f"volume={max(-12.0, min(gain, 18.0)):.1f}dB,alimiter=limit=0.89"
                await _to_wav(src, part, f"{gentle},{level}" if gentle else level, length=length,
                              clean=("cleaned" not in smp and not smp.get("raw_path")))
                parts.append(part)
                total += length
            ref = Path(tmp) / "ref.wav"
            if len(parts) == 1:
                ref = parts[0]
            else:
                lst = Path(tmp) / "list.txt"
                lst.write_text("".join(f"file '{p_}'\n" for p_ in parts))
                await _ffmpeg_text(["-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(ref)])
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
        storage.delete(s.get("raw_path"))
    prof.samples = keep


def delete_files(prof: VoiceProfile) -> None:
    for s in prof.samples or []:
        storage.delete(s.get("path"))
        storage.delete(s.get("raw_path"))
    storage.delete(prof.reference_path)
    from app.services import step_cache

    step_cache.drop_tag(str(prof.organization_id), voice_tag(prof))  # nothing spoken in this voice is kept


def voice_tag(prof: VoiceProfile) -> str:
    """Groups the kept voice-over pieces spoken in this voice (see step_cache), so they go with the voice."""
    return f"voice-{prof.id.hex[:16]}"


async def as_in_video(wav: Path, out: Path, music: Path | None) -> None:
    """The voice the way a video plays it: the same MP3 voice-over step, soft music ducked under the voice (like the
    lesson videos), and the video's AAC audio. Writes an .m4a."""
    tmp_mp3 = out.with_suffix(".vo.mp3")
    await _ffmpeg_text(["-y", "-i", str(wav), "-c:a", "libmp3lame", "-q:a", "2", str(tmp_mp3)])
    if music is not None and music.exists():
        fc = ("[0:a]aformat=sample_rates=44100:channel_layouts=stereo,asplit=2[v][key];"
              "[1:a]aformat=sample_rates=44100:channel_layouts=stereo,volume=0.12,afade=t=in:st=0:d=1[m];"
              "[m][key]sidechaincompress=threshold=0.03:ratio=12:attack=20:release=400:makeup=1[duck];"
              "[v][duck]amix=inputs=2:normalize=0:duration=first[a]")
        from app.services.media_render import probe

        try:  # loop the music just enough times, never endlessly (an endless input can keep ffmpeg from exiting)
            vdur = float((await probe(tmp_mp3)).get("duration") or 0)
            mdur = float((await probe(music)).get("duration") or 0)
            loops = max(0, int(vdur // mdur) + 1) if mdur > 1 else 60
        except Exception:  # noqa: BLE001
            loops = 60
        args = ["-y", "-i", str(tmp_mp3), "-stream_loop", str(loops), "-i", str(music), "-filter_complex", fc, "-map", "[a]"]
    else:
        args = ["-y", "-i", str(tmp_mp3)]
    await _ffmpeg_text([*args, "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2", str(out)])
    tmp_mp3.unlink(missing_ok=True)


# ---------------------------------------------------------------------------------------------- speaking
async def server(session: AsyncSession) -> ProviderConfig | None:
    return await session.scalar(select(ProviderConfig).where(ProviderConfig.provider == "voice_clone",
                                                             ProviderConfig.enabled.is_(True)))


async def default_profile(session: AsyncSession) -> VoiceProfile | None:
    return await session.scalar(select(VoiceProfile).where(VoiceProfile.is_default.is_(True),
                                                           VoiceProfile.status == "ready"))


async def choice_for(session: AsyncSession, post) -> "VoiceProfile | str | None":
    """Whose voice speaks this post: the post's own choice, else its course's, else its social account's, else the
    default voice (None). Each level is a voice id, "standard" (the standard voices) or unset / "default" (ask the
    next level). A chosen voice that isn't ready (deleted, switched off, too few recordings) counts as unset."""
    import uuid as _uuid

    from app.models import Organization
    from app.models.academy import Course

    m = getattr(post, "meta", None) or {}
    picks = [m.get("voice_profile")]
    if m.get("course_id"):
        try:
            course = await session.get(Course, _uuid.UUID(str(m["course_id"])))
        except (ValueError, TypeError):
            course = None
        picks.append(((course.settings or {}).get("voice_profile")) if course is not None else None)
    if getattr(post, "social_account_id", None):
        org = await session.get(Organization, post.organization_id)
        by_account = (((org.publishing or {}) if org is not None else {}).get("voices") or {})
        picks.append(by_account.get(str(post.social_account_id)))
    for pick in picks:
        if not pick or pick == "default":
            continue
        if pick == "standard":
            return "standard"
        try:
            prof = await session.get(VoiceProfile, _uuid.UUID(str(pick)))
        except (ValueError, TypeError):
            prof = None
        if prof is not None and prof.status == "ready":
            return prof
    return None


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


ENGINES = {
    "chatterbox": {"label": "Chatterbox (free, on your computer)", "where": "computer",
                   "note": "English and Hindi. Open source (MIT), runs on your computer's GPU."},
    "indicf5": {"label": "IndicF5 for Hindi (free, on your computer)", "where": "computer",
                "note": "AI4Bharat's Indian-language model (MIT) speaks the Hindi sentences, usually closest to an "
                        "Indian speaker; English sentences stay with Chatterbox. Needs the one-time IndicF5 set-up."},
    "elevenlabs": {"label": "ElevenLabs (paid, cloud)", "where": "cloud",
                   "note": "Instant voice cloning from her recordings, English and Hindi (Multilingual v2). Needs an "
                           "ElevenLabs API key with a plan that allows voice cloning; charged per character."},
}


async def elevenlabs_cfg(session: AsyncSession) -> ProviderConfig | None:
    return await session.scalar(select(ProviderConfig).where(ProviderConfig.provider == "elevenlabs",
                                                             ProviderConfig.enabled.is_(True)))


async def engine_config(session: AsyncSession, prof: VoiceProfile, engine: str | None = None) -> ProviderConfig | None:
    """The connection a voice's model needs: ElevenLabs, or the voice server on your computer."""
    return await (elevenlabs_cfg(session) if (engine or prof.engine) == "elevenlabs" else server(session))


async def speak_with(session: AsyncSession, prof: VoiceProfile, text: str, out_wav: Path,
                     engine: str | None = None) -> ProviderConfig:
    """Text → WAV in the voice, with its model (or `engine`, to compare models). Returns the connection used.
    A voice whose model was never chosen on its page follows Task routing → Voice-over (its first custom-voice step)."""
    eleven_model = None
    if engine is None and not (prof.engine_settings or {}).get("engine_chosen"):
        engine, eleven_model = await route_engine(session)
    engine = engine or prof.engine or "chatterbox"
    if eleven_model and engine == "elevenlabs":
        prof.engine_settings = {**(prof.engine_settings or {}), "eleven_model": eleven_model}
    cfg = await engine_config(session, prof, engine)
    if cfg is None:
        raise VoiceError("Add your ElevenLabs API key in Settings → Integrations first." if engine == "elevenlabs"
                         else "Connect the voice server first (Settings → Integrations → Your computer's helper).")
    from app.core.db import release

    await release(session)  # minutes of speaking: don't hold a database connection open meanwhile
    if engine == "elevenlabs":
        await eleven_speak(cfg, prof, text, out_wav)
    else:
        await speak(cfg, prof, text, out_wav, engine=engine)
    return cfg


async def route_engine(session: AsyncSession) -> tuple[str | None, str | None]:
    """The voice model Task routing → Voice-over names: (engine, ElevenLabs model) from its first custom-voice step."""
    from app.models import TaskRoute

    route = await session.scalar(select(TaskRoute).where(TaskRoute.task == "tts"))
    for st in (route.chain if route else []) or []:
        try:
            cfg = await session.get(ProviderConfig, uuid.UUID(str(st.get("provider_id"))))
        except (ValueError, TypeError):
            continue
        if cfg is None or not cfg.enabled:
            continue
        model = str(st.get("model") or "").strip()
        if cfg.provider == "voice_clone":
            return (model if model in ("chatterbox", "indicf5") else None), None
        if cfg.provider == "elevenlabs":
            return "elevenlabs", (model or None)
    return None, None


def _script_header(prof: VoiceProfile) -> str:
    """What she read (minus the consent paragraph), so the helper can give the model the exact words of each clip."""
    import base64
    import json

    lines = [s["text"] for s in script(prof.speaker_name, "the studio") if not s.get("consent")]
    return base64.b64encode(json.dumps(lines, ensure_ascii=False).encode()).decode()


TTS_POLL_S = 3.0


async def _tts_request(c: httpx.AsyncClient, cfg: ProviderConfig, body: dict, deadline: float) -> httpx.Response:
    """Speak through the voice server's job API (start, then collect), so a long take never hits the tunnel's
    100-second limit (Cloudflare 524). An older voice server without it gets the plain request.
    Holds the computer's GPU lock meanwhile: one GPU job at a time (voice, ComfyUI, 3D), so videos made in parallel
    never fill the 8 GB GPU."""
    from app.services.llm.client import LOCAL_GPU_LOCK

    async with LOCAL_GPU_LOCK:
        from app.services import local_gpu

        try:
            local_gpu.remember("voice", _base(cfg), _headers(cfg))
        except Exception:  # noqa: BLE001 - only used to ask it to unload later
            pass
        await local_gpu.switch_to("voice")
        return await _tts_request_unlocked(c, cfg, body, deadline)


async def _tts_request_unlocked(c: httpx.AsyncClient, cfg: ProviderConfig, body: dict, deadline: float) -> httpx.Response:
    import asyncio
    import time as _time

    base = _base(cfg)
    r = await c.post(f"{base}/tts/jobs", json=body)
    if r.status_code in (404, 405) and "unknown voice" not in r.text:
        return await c.post(f"{base}/tts", json=body)  # older voice server
    if r.status_code >= 400 or r.content[:4] == b"RIFF":
        return r
    jid = r.json().get("id")
    end = _time.monotonic() + deadline
    while True:
        await asyncio.sleep(TTS_POLL_S)
        r = await c.get(f"{base}/tts/jobs/{jid}")
        if r.status_code != 202:
            return r
        if _time.monotonic() > end:
            try:  # free the computer's GPU for the next take
                await c.delete(f"{base}/tts/jobs/{jid}")
            except httpx.HTTPError:
                pass
            raise VoiceError(f"The voice server is still busy after {deadline / 60:.0f} minutes (timed out).")


async def speak(cfg: ProviderConfig, prof: VoiceProfile, text: str, out_wav: Path, engine: str = "chatterbox") -> None:
    """Text → WAV in the custom voice, from the voice server. Uploads the reference clip the first time."""
    if not prof.reference_path:
        raise VoiceError(f"{prof.name} isn't ready: it needs more recordings.")
    _reachable(cfg)
    vid = voice_id(prof)
    es = prof.engine_settings or {}
    body = {"voice_id": vid, "text": text, "language": language_of(text), "engine": engine,
            "exaggeration": float(es.get("exaggeration", 0.5)), "cfg_weight": float(es.get("cfg_weight", 0.5))}
    timeout = httpx.Timeout(max(600.0, 60 + len(text) * 0.6), connect=15)  # first upload: clips are picked
    try:
        async with httpx.AsyncClient(timeout=timeout, headers=_headers(cfg)) as c:
            r = await _tts_request(c, cfg, body, deadline=float(timeout.read or 600) * 2)
            if r.status_code == 404 and "unknown voice" in r.text:  # the server doesn't have this voice yet: send it
                up = await c.put(f"{_base(cfg)}/voices/{vid}", content=load(prof.reference_path, "reference"),
                                 headers={"Content-Type": "audio/wav", "X-Script": _script_header(prof)})
                if up.status_code >= 400:
                    raise VoiceError(f"The voice server refused the voice sample: {up.status_code} {up.text[:200]}")
                r = await _tts_request(c, cfg, body, deadline=float(timeout.read or 600) * 2)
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


async def make_preview(session: AsyncSession, prof: VoiceProfile, text: str, as_video: bool = False,
                       engine: str | None = None) -> tuple[bytes, str]:
    """A line in the voice: (audio bytes, media type). as_video: processed the way a video plays it."""
    from app.services.tts import speakable

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "preview.wav"
        await speak_with(session, prof, speakable(text) if as_video else text, out, engine=engine)
        if not as_video:
            return out.read_bytes(), "audio/wav"
        from app.services.media import music_files

        files = music_files()
        m4a = Path(tmp) / "in-video.m4a"
        await as_in_video(out, m4a, files[0] if files else None)
        return m4a.read_bytes(), "audio/mp4"


# ---------------------------------------------------------------------------------------------- ElevenLabs
ELEVEN_MODEL = "eleven_multilingual_v2"


def _eleven(cfg: ProviderConfig) -> tuple[str, dict]:
    from app.services.llm import keys as _keys

    key = _keys.secrets_of(cfg).get("api_key")
    if not key:
        raise VoiceError("Add your ElevenLabs API key in Settings → Integrations → ElevenLabs.")
    return (cfg.base_url or "https://api.elevenlabs.io/v1").rstrip("/"), {"xi-api-key": key}


def _eleven_error(r: httpx.Response, what: str) -> VoiceError:
    try:
        d = r.json().get("detail")
        msg = d.get("message") if isinstance(d, dict) else str(d)
    except ValueError:
        msg = r.text[:200]
    low = (msg or "").lower()
    if r.status_code == 401:
        return VoiceError("ElevenLabs refused the API key. Check it in Settings → Integrations → ElevenLabs.")
    if "instant voice cloning" in low or "can_not_use_instant_voice_cloning" in low or "subscription" in low:
        return VoiceError("Your ElevenLabs plan doesn't include voice cloning. Upgrade the plan (Starter or higher) "
                          "or choose another voice model.")
    if "quota" in low or r.status_code == 429:
        return VoiceError(f"ElevenLabs: the plan's characters or rate limit are used up ({msg[:160]}).")
    return VoiceError(f"ElevenLabs {what}: {r.status_code} {msg[:200]}")


async def _eleven_save(prof: VoiceProfile, settings: dict) -> None:
    """Saved at once in its own transaction, so a voice is never cloned twice (each uses a slot on the plan)."""
    from app.core.db import SessionLocal, set_tenant

    prof.engine_settings = settings
    async with SessionLocal() as s:
        set_tenant(s, prof.organization_id)
        row = await s.get(VoiceProfile, prof.id)
        if row is not None:
            row.engine_settings = settings
            await s.commit()


async def eleven_voice(cfg: ProviderConfig, prof: VoiceProfile) -> str:
    """The voice's ElevenLabs voice id, cloned from her best recordings the first time (and again when they change)."""
    es = dict(prof.engine_settings or {})
    if es.get("eleven_voice_id") and es.get("eleven_ref") == prof.reference_hash:
        return es["eleven_voice_id"]
    if not prof.reference_path:
        raise VoiceError(f"{prof.name} isn't ready: it needs more recordings.")
    base, h = _eleven(cfg)
    files = []
    ranked = sorted(prof.samples or [], key=lambda s: (-s["analysis"].get("score", 0), -float(s.get("speech_seconds") or 0)))
    with tempfile.TemporaryDirectory() as tmp:
        for k, smp in enumerate(ranked[:4]):
            rel_src, _gentle = cloning_source(smp)
            src = Path(tmp) / f"s{k}.wav"
            src.write_bytes(load(rel_src, "sample"))
            mp3 = Path(tmp) / f"s{k}.mp3"
            await _ffmpeg_text(["-y", "-i", str(src), "-t", "180", "-ac", "1", "-c:a", "libmp3lame", "-b:a", "128k", str(mp3)])
            files.append(("files", (f"{prof.speaker_name}-{k + 1}.mp3", mp3.read_bytes(), "audio/mpeg")))
    data = {"name": f"{prof.name} (HRP studio)"[:100], "remove_background_noise": "false",
            "description": f"{prof.speaker_name}'s voice, cloned with her recorded consent."}
    async with httpx.AsyncClient(timeout=180) as c:
        r = await c.post(f"{base}/voices/add", headers=h, data=data, files=files)
        if r.status_code >= 400:
            raise _eleven_error(r, "voice cloning")
        new_id = r.json().get("voice_id")
        if not new_id:
            raise VoiceError("ElevenLabs didn't return a voice id.")
        if es.get("eleven_voice_id"):  # the recordings changed: the old clone goes
            try:
                await c.delete(f"{base}/voices/{es['eleven_voice_id']}", headers=h)
            except httpx.HTTPError:
                pass
    es.update(eleven_voice_id=new_id, eleven_ref=prof.reference_hash)
    await _eleven_save(prof, es)
    return new_id


async def eleven_speak(cfg: ProviderConfig, prof: VoiceProfile, text: str, out_wav: Path) -> None:
    """Spoken group by group of sentences, each with the delivery its mood needs (livelier for excitement, steadier
    for a warning), with the neighbouring text passed along so the flow stays natural."""
    from app.services import voice_mood

    base, h = _eleven(cfg)
    vid = await eleven_voice(cfg, prof)
    es = prof.engine_settings or {}
    parts = voice_mood.groups(text) or [("normal", text)]
    pieces: list[Path] = []
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(60 + len(text) * 0.2, connect=15)) as c:
            for k, (m, chunk) in enumerate(parts):
                stab, style = voice_mood.ELEVEN.get(m, (None, None))
                body = {"text": chunk, "model_id": es.get("eleven_model") or ELEVEN_MODEL,
                        "voice_settings": {"stability": float(stab if stab is not None else es.get("stability", 0.45)),
                                           "similarity_boost": float(es.get("similarity", 0.9)),
                                           "style": float(style if style is not None else es.get("style", 0.0)),
                                           "use_speaker_boost": True}}
                if k:
                    body["previous_text"] = parts[k - 1][1][-300:]
                if k + 1 < len(parts):
                    body["next_text"] = parts[k + 1][1][:300]
                r = await c.post(f"{base}/text-to-speech/{vid}", params={"output_format": "mp3_44100_128"}, json=body,
                                 headers=h)
                if r.status_code == 404:  # the clone was deleted on ElevenLabs: make it again once
                    await _eleven_save(prof, {k_: v for k_, v in es.items() if k_ not in ("eleven_voice_id", "eleven_ref")})
                    return await eleven_speak(cfg, prof, text, out_wav)
                if r.status_code >= 400:
                    raise _eleven_error(r, "voice-over")
                mp3 = out_wav.with_suffix(f".el{k}.mp3")
                mp3.write_bytes(r.content)
                pieces.append(mp3)
    except httpx.HTTPError as e:
        raise VoiceError(f"ElevenLabs can't be reached right now ({type(e).__name__}).") from e
    try:
        if len(pieces) == 1:
            await _ffmpeg_text(["-y", "-i", str(pieces[0]), "-ac", "1", "-ar", str(SAMPLE_RATE), "-sample_fmt", "s16",
                                str(out_wav)])
        else:
            lst = out_wav.with_suffix(".list.txt")
            lst.write_text("".join(f"file '{p}'\n" for p in pieces))
            await _ffmpeg_text(["-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-ac", "1", "-ar", str(SAMPLE_RATE),
                                "-sample_fmt", "s16", str(out_wav)])
            lst.unlink(missing_ok=True)
    finally:
        for p in pieces:
            p.unlink(missing_ok=True)


async def eleven_delete(cfg: ProviderConfig | None, prof: VoiceProfile) -> None:
    vid = (prof.engine_settings or {}).get("eleven_voice_id")
    if not vid or cfg is None:
        return
    try:
        base, h = _eleven(cfg)
        async with httpx.AsyncClient(timeout=30) as c:
            await c.delete(f"{base}/voices/{vid}", headers=h)
    except (VoiceError, httpx.HTTPError) as e:
        log.info("couldn't delete the ElevenLabs voice: %s", e)


async def health(cfg: ProviderConfig, timeout: float = 15) -> dict:
    _reachable(cfg)
    try:
        async with httpx.AsyncClient(timeout=timeout, headers=_headers(cfg)) as c:
            r = await c.get(f"{_base(cfg)}/health")
    except httpx.HTTPError as e:
        raise VoiceOffline(f"The voice server at {_base(cfg)} can't be reached ({type(e).__name__}).") from e
    if r.status_code >= 400:
        from app.services.llm.discovery import readable_error

        raise VoiceError(readable_error(r.status_code, r.text, f"{_base(cfg)}/health")
                         or f"The voice server answered {r.status_code}: {r.text[:200]}")
    try:
        return r.json()
    except ValueError as e:
        raise VoiceError("That address answered, but it isn't the voice server.") from e


def public(prof: VoiceProfile) -> dict:
    return {
        "id": str(prof.id), "name": prof.name, "speaker_name": prof.speaker_name, "status": prof.status,
        "is_default": prof.is_default, "when_offline": prof.when_offline, "engine": prof.engine or "chatterbox",
        "engine_settings": {k: v for k, v in (prof.engine_settings or {}).items() if k not in ("eleven_ref",)},
        "consent_at": prof.consent_at.isoformat() if prof.consent_at else None,
        "samples": [{**{k: s.get(k) for k in ("id", "name", "seconds", "speech_seconds", "analysis", "added_at")},
                     "has_before": bool(s.get("raw_path")), "cleaned": bool(s.get("cleaned"))}
                    for s in prof.samples or []],
        "analysis": prof.analysis or {}, "ready": prof.status == "ready",
        "created_at": prof.created_at.isoformat() if prof.created_at else None,
    }
