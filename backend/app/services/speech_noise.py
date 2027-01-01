"""Noises between the words of a voice-over (breaths, air, pops, hiss): the same speech detector the voice server
uses to remove them (voice-server/cleanup.py), used here to find finished videos that still have them."""
from __future__ import annotations

import numpy as np

FRAME_S = 0.025
HOP_S = 0.010
MARGIN_S = 0.12      # kept around voiced sound: consonants at the edges of words
EDGE_KEEP_S = 0.05   # silence left at the start / end
MIN_GAP_S = 0.10     # non-speech shorter than this inside a phrase is left alone
VOICING = 0.42       # normalised autocorrelation at the pitch: above this a frame is voiced
LEVEL_DB = -42.0     # and at least this loud (relative to the loudest part)
UPPER_SHARE = 0.006  # speech: at least this share of its energy above 1 kHz
ATTENUATE = 0.0      # what's left of a removed sound (0 = silence)
FADE_S = 0.012


def _frames(x: np.ndarray, n: int, hop: int) -> np.ndarray:
    if len(x) < n:
        x = np.pad(x, (0, n - len(x)))
    count = 1 + (len(x) - n) // hop
    idx = np.arange(n)[None, :] + hop * np.arange(count)[:, None]
    return x[idx]


def speech_mask(audio: np.ndarray, sr: int) -> np.ndarray:
    """Per sample: True where speech (or a consonant next to it) is."""
    x = audio.astype(np.float32)
    n, hop = int(sr * FRAME_S), int(sr * HOP_S)
    fr = _frames(x, n, hop) * np.hanning(n).astype(np.float32)
    rms = np.sqrt(np.mean(fr ** 2, axis=1) + 1e-12)
    db = 20 * np.log10(rms / (np.max(rms) + 1e-12))
    # normalised autocorrelation in the pitch range, via the FFT
    nfft = 1 << (2 * n - 1).bit_length()
    spec = np.fft.rfft(fr, nfft, axis=1)
    ac = np.fft.irfft(np.abs(spec) ** 2, nfft, axis=1)[:, :n]
    ac = ac / (ac[:, :1] + 1e-12)
    lo, hi = int(sr / 400), min(n - 1, int(sr / 70))
    voiced = (np.max(ac[:, lo:hi], axis=1) > VOICING) & (db > LEVEL_DB)
    # speech has energy above 1 kHz (its formants and consonants); the low "pops" and rumbles a model makes don't
    power = np.abs(spec[:, : nfft // 2 + 1]) ** 2
    freqs = np.fft.rfftfreq(nfft, 1 / sr)
    upper = power[:, freqs >= 1000].sum(axis=1) / (power.sum(axis=1) + 1e-12)
    upper = np.convolve(upper, np.ones(7) / 7, mode="same")
    voiced &= upper > UPPER_SHARE
    # a single voiced frame among noise is a pop, not speech
    v = voiced.astype(np.int8)
    neighbours = np.convolve(v, np.ones(5, dtype=np.int8), mode="same")
    voiced &= neighbours >= 3
    frame_mask = np.convolve(voiced.astype(np.float32), np.ones(2 * int(MARGIN_S / HOP_S) + 1), mode="same") > 0
    # inside a phrase, very short gaps stay (the rhythm of speech)
    gap = int(MIN_GAP_S / HOP_S)
    i = 0
    while i < len(frame_mask):
        if not frame_mask[i]:
            j = i
            while j < len(frame_mask) and not frame_mask[j]:
                j += 1
            if 0 < i and j < len(frame_mask) and j - i < gap:
                frame_mask[i:j] = True
            i = j
        else:
            i += 1
    mask = np.repeat(frame_mask, hop)
    if len(mask) < len(x):
        mask = np.pad(mask, (0, len(x) - len(mask)), constant_values=bool(frame_mask[-1]) if len(frame_mask) else False)
    return mask[:len(x)]


MAX_PAUSE_S = 0.55   # a pause inside a sentence longer than this (the model "thinking" noisily) is shortened to it


def tidy(audio: np.ndarray, sr: int, max_pause: float | None = MAX_PAUSE_S) -> np.ndarray:
    """The speech with the noises around and between the words removed (see the module's description). Long pauses
    inside it are shortened to max_pause (None: kept)."""
    if audio is None or len(audio) < int(sr * 0.2):
        return audio
    x = audio.astype(np.float32)
    mask = speech_mask(x, sr)
    if not mask.any():
        return x  # nothing recognised as speech (odd audio): leave it as it is
    first, last = int(np.argmax(mask)), len(mask) - int(np.argmax(mask[::-1]))
    keep = int(sr * EDGE_KEEP_S)
    a, b = max(0, first - keep), min(len(x), last + keep)
    x, mask = x[a:b], mask[a:b]
    gain = np.where(mask, 1.0, ATTENUATE).astype(np.float32)
    f = max(1, int(sr * FADE_S))
    gain = np.convolve(gain, np.ones(f, dtype=np.float32) / f, mode="same")  # soft edges, no clicks
    y = (x * gain).astype(np.float32)
    if max_pause:
        cap = int(sr * max_pause)
        keep_idx = np.ones(len(y), dtype=bool)
        i = 0
        while i < len(mask):
            if not mask[i]:
                j = i
                while j < len(mask) and not mask[j]:
                    j += 1
                if j - i > cap:  # keep the pause's start and end (the fades), drop its silent middle
                    keep_idx[i + cap // 2: j - cap // 2] = False
                i = j
            else:
                i += 1
        y = y[keep_idx]
    return y


def noise_share(audio: np.ndarray, sr: int) -> float:
    """How much of the sound energy is NOT speech (0-1): for checking finished videos."""
    x = audio.astype(np.float32)
    if len(x) < sr // 2:
        return 0.0
    mask = speech_mask(x, sr)
    total = float(np.sum(x ** 2)) + 1e-12
    return float(np.sum((x * ~mask) ** 2)) / total


ARTIFACT_LIMIT = 2.5  # seconds of noise bursts per minute above which a voice-over counts as noisy


def artifact_seconds_per_minute(audio: np.ndarray, sr: int) -> float:
    """Seconds per minute of sudden sounds in the pauses (louder than the pause's own floor: music under the voice
    is steady and doesn't count; breaths, pops and hiss do)."""
    x = audio.astype(np.float32)
    if len(x) < sr * 5:
        return 0.0
    n, hop = int(sr * FRAME_S), int(sr * HOP_S)
    mask = speech_mask(x, sr)
    fr = _frames(x, n, hop)
    rms = np.sqrt(np.mean(fr ** 2, axis=1) + 1e-12)
    db = 20 * np.log10(rms / (np.max(rms) + 1e-12))
    fm = mask[::hop][: len(db)]
    if len(fm) < len(db):
        db = db[: len(fm)]
    pauses = db[~fm]
    if len(pauses) < 20:
        return 0.0
    floor = float(np.median(pauses))
    bursts = (~fm) & (db > floor + 12) & (db > -50)
    return float(bursts.sum() * HOP_S / (len(x) / sr / 60))
