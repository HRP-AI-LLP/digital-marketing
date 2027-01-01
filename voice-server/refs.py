"""Reference clips the cloned voice is made from, picked from her own recordings.

Chatterbox copies a speaker from a short clip: the first ~6 seconds set the voice and accent, the first ~10 seconds
the sound. So the clip matters more than anything else. From the recordings the studio sends (up to ~2 minutes of
natural speech), this picks, for each language, the clearest 7-10 second stretch of continuous speech:

  ref_en.wav  English sentences she read (used for English text)
  ref_hi.wav  Hindi sentences she read (used for Hindi / Hinglish text)

Speaking English text from a Hindi clip (or the other way round) is what makes the clone drift towards another
accent, so each sentence is spoken from the clip in its own language. The consent paragraph is skipped (it is read
more stiffly). Languages come from a speech recogniser (faster-whisper, MIT licence, runs on the CPU); without it,
the clearest stretch of the whole recording is used for both.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import numpy as np
import soundfile as sf

VERSION = 3  # clips made by an older version are made again (3: breaths and mouth noises removed from the clip)
TARGET_S = (7.0, 10.5)  # Chatterbox uses up to 10 s of the clip
MAX_GAP_S = 0.8
PAD_S = 0.12
STIFF = re.compile(r"\b(agree|consent|withdraw|synthetic copy|recordings of my voice)\b", re.I)
_whisper = None


def _recogniser():
    global _whisper
    if _whisper is None:
        from faster_whisper import WhisperModel  # noqa: PLC0415

        _whisper = WhisperModel("small", device="cpu", compute_type="int8")
    return _whisper


def lang_of_text(text: str) -> str:
    deva = len(re.findall(r"[\u0900-\u097F]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    return "hi" if deva and deva >= latin * 0.4 else "en"


def _spoken_lang(model, audio16, start: float, end: float, text: str) -> str:
    """Hindi or English from the sound itself (the recogniser sometimes writes Hindi speech in English letters, so
    the text alone can't tell). Hindi and Urdu sound the same: both count as Hindi."""
    piece = audio16[int(start * 16000):int(end * 16000)]
    try:
        _, _, probs = model.detect_language(audio=piece)
        p = dict(probs or [])
        return "hi" if p.get("hi", 0) + p.get("ur", 0) > p.get("en", 0) else "en"
    except Exception:  # noqa: BLE001 - older faster-whisper: go by the letters
        return lang_of_text(text)


def _segments(src: Path) -> list[dict]:
    from faster_whisper.audio import decode_audio  # noqa: PLC0415

    model = _recogniser()
    audio16 = decode_audio(str(src), sampling_rate=16000)
    try:
        segs, _ = model.transcribe(audio16, multilingual=True, vad_filter=True, beam_size=1)
    except TypeError:  # older faster-whisper without multilingual
        segs, _ = model.transcribe(audio16, vad_filter=True, beam_size=1)
    out = []
    for s in segs:
        text = (s.text or "").strip()
        if not text:
            continue
        out.append({"start": float(s.start), "end": float(s.end), "text": text,
                    "lang": _spoken_lang(model, audio16, float(s.start), float(s.end), text),
                    "logprob": float(getattr(s, "avg_logprob", -1.0)), "nospeech": float(getattr(s, "no_speech_prob", 0.0))})
    return out


def _hindi_words(src_audio16, start: float, end: float) -> str:
    """The clip's words written in Hindi (Devanagari), for IndicF5."""
    model = _recogniser()
    piece = src_audio16[int(start * 16000):int(end * 16000)]
    segs, _ = model.transcribe(piece, language="hi", beam_size=5)
    return " ".join((s.text or "").strip() for s in segs).strip()


def _windows(segs: list[dict]) -> list[dict]:
    """Runs of consecutive same-language segments, 7-10.5 s long, with no long pause inside."""
    found = []
    for i in range(len(segs)):
        run = [segs[i]]
        for j in range(i + 1, len(segs)):
            nxt = segs[j]
            if nxt["lang"] != segs[i]["lang"] or nxt["start"] - run[-1]["end"] > MAX_GAP_S:
                break
            if nxt["end"] - run[0]["start"] > TARGET_S[1]:
                break
            run.append(nxt)
        dur = run[-1]["end"] - run[0]["start"]
        if dur < 3.0:
            continue
        text = " ".join(s["text"] for s in run)
        score = (min(dur, TARGET_S[1]) / TARGET_S[1]) * 2 + sum(s["logprob"] for s in run) / len(run) \
            - sum(s["nospeech"] for s in run) / len(run) - (1.5 if STIFF.search(text) else 0) \
            - (0.5 if dur < TARGET_S[0] else 0) \
            - (0.8 if segs[i]["lang"] == "hi" and re.search(r"[A-Za-z]", text) else 0)  # pure Hindi for IndicF5
        found.append({"start": run[0]["start"], "end": run[-1]["end"], "lang": segs[i]["lang"], "text": text,
                      "score": score})
    return found


def _loudest_window(audio: np.ndarray, sr: int) -> tuple[int, int]:
    """No recogniser: the 9 s stretch with the most steady speech energy."""
    win, hop = int(9 * sr), int(0.5 * sr)
    if len(audio) <= win:
        return 0, len(audio)
    frame = int(0.05 * sr)
    energy = np.convolve(audio.astype(np.float64) ** 2, np.ones(frame) / frame, mode="same")
    voiced = energy > (np.median(energy) * 0.5)
    best, at = -1.0, 0
    for s in range(0, len(audio) - win, hop):
        v = voiced[s:s + win].mean()
        if v > best:
            best, at = v, s
    return at, at + win


def _level(clip: np.ndarray) -> np.ndarray:
    """Even level (about -20 dB RMS), no compression: her dynamics stay as they are."""
    rms = float(np.sqrt(np.mean(clip.astype(np.float64) ** 2)) or 1e-6)
    out = clip * (10 ** (-20 / 20) / rms)
    peak = float(np.max(np.abs(out)) or 1.0)
    return (out / peak * 0.89 if peak > 0.89 else out).astype(np.float32)


def align(heard: str, script: list[str]) -> str:
    """The exact words of the clip: the run of script sentences that best matches what the recogniser heard (IndicF5
    needs the clip's words exactly; the recogniser's spelling of Hindi is not always right)."""
    from difflib import SequenceMatcher

    sents = [s.strip() for block in script for s in re.split(r"(?<=[.!?।…])\s+", block) if s.strip()]
    best, best_r = heard, 0.0
    for i in range(len(sents)):
        for j in range(i + 1, min(i + 5, len(sents)) + 1):
            cand = " ".join(sents[i:j])
            r = SequenceMatcher(None, heard.lower(), cand.lower()).ratio()
            if r > best_r:
                best, best_r = cand, r
    return best if best_r >= 0.6 else heard


def build(src: Path, out_dir: Path, script: list[str] | None = None) -> dict:
    """Writes ref_<lang>.wav (+ .txt) in out_dir and returns what was picked."""
    out_dir.mkdir(parents=True, exist_ok=True)
    audio, sr = sf.read(str(src), dtype="float32", always_2d=False)
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    picked: dict = {}
    try:
        segs = _segments(src)
        for lang in ("en", "hi"):
            cands = sorted((w for w in _windows(segs) if w["lang"] == lang), key=lambda w: -w["score"])
            if cands:
                picked[lang] = cands[0]
        method = "speech recogniser"
    except Exception as e:  # noqa: BLE001 - no recogniser installed: one clip for both languages
        a, b = _loudest_window(audio, sr)
        picked["any"] = {"start": a / sr, "end": b / sr, "text": "", "lang": "any", "score": 0.0}
        method = f"loudest stretch ({type(e).__name__})"
    for lang, w in picked.items():
        a = max(0, int((w["start"] - PAD_S) * sr))
        b = min(len(audio), int((w["end"] + PAD_S) * sr))
        import cleanup  # noqa: PLC0415 - breaths and mouth noises in the clip would be copied into every voice-over

        sf.write(str(out_dir / f"ref_{lang}.wav"), _level(cleanup.tidy(audio[a:b], sr, max_pause=0.4)), sr, subtype="PCM_16")
        if lang == "hi" and not re.search(r"[\u0900-\u097F]", w["text"] or ""):
            try:  # heard in English letters: write it down again in Hindi
                from faster_whisper.audio import decode_audio  # noqa: PLC0415

                w["text"] = _hindi_words(decode_audio(str(src), sampling_rate=16000), w["start"], w["end"]) or w["text"]
            except Exception:  # noqa: BLE001
                pass
        if script and w["text"]:
            w["text"] = align(w["text"], script)
        (out_dir / f"ref_{lang}.txt").write_text(w["text"], encoding="utf-8")
    info = {"version": VERSION, "method": method, "clips": {k: {"start": round(v["start"], 2), "end": round(v["end"], 2), "text": v["text"]}
                                        for k, v in picked.items()}}
    (out_dir / "refs.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    return info


def pick(out_dir: Path, lang: str) -> tuple[Path | None, bool]:
    """The clip for this language and whether it matches (False: the other language's clip had to be used)."""
    own = out_dir / f"ref_{lang}.wav"
    if own.exists():
        return own, True
    for other in ("any", "en", "hi"):
        p = out_dir / f"ref_{other}.wav"
        if p.exists():
            return p, other == "any"
    return None, False
