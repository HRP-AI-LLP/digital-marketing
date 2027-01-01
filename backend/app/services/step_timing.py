"""How long each kind of step took inside one attempt of a background task (voice-over, AI pictures, AI text, frame
capture, encoding...). Background tasks shows it per attempt, so the slow step is plain to see instead of guessed.

run_job starts a fresh tally for every attempt (begin()); functions marked @timed("voice-over") add their time to it.
Steps running side by side each count their own time, so the parts can add up to more than the attempt's length."""

from __future__ import annotations

import functools
import time
from contextvars import ContextVar

_TALLY: ContextVar[dict | None] = ContextVar("step_tally", default=None)
# The running job's progress writer (JobContext.progress), so a step can say what it's doing in Background tasks.
_NOTE: ContextVar = ContextVar("step_note", default=None)
LABELS = {"voice-over": "Making the voice-over", "AI pictures": "Making the AI pictures", "AI clips": "Making AI video clips",
          "frame capture": "Drawing the video frames", "encoding": "Putting the video together",
          "AI text": "Writing with AI", "checking": "Checking the finished video (sound, noise, what it says)",
          "links": "Checking the links"}


def begin(note=None) -> object:
    _NOTE.set(note)
    return _TALLY.set({})


async def say(name: str) -> None:
    """Show what the running job is doing now (once per change of step), e.g. "Making the voice-over…"."""
    note, t = _NOTE.get(), _TALLY.get()
    if note is None or t is None or t.get("_said") == (name, 0):
        return
    t["_said"] = (name, 0)
    try:
        await note(LABELS.get(name, name) + "…")
    except Exception:  # noqa: BLE001 - only a progress note
        pass


def end(token: object) -> None:
    _TALLY.reset(token)


def current() -> dict:
    """{step: {"seconds": s, "count": n}} of the attempt running in this context (rounded), or {}."""
    t = _TALLY.get()
    if not t:
        return {}
    real = [(k, v) for k, v in t.items() if not k.startswith("_")]  # "_in:…" / "_said" are bookkeeping
    return {k: {"seconds": round(v[0], 1), "count": v[1]} for k, v in sorted(real, key=lambda kv: -kv[1][0])}


def add(name: str, seconds: float) -> None:
    t = _TALLY.get()
    if t is None:
        return
    s, n = t.get(name, (0.0, 0))
    t[name] = (s + seconds, n + 1)


def timed(name: str):
    """Decorator for an async function: its running time counts as `name` in the attempt's tally. A call made from
    inside another step of the same name isn't counted twice."""
    def deco(fn):
        @functools.wraps(fn)
        async def wrapper(*a, **kw):
            t = _TALLY.get()
            if t is None or t.get("_in:" + name):
                return await fn(*a, **kw)
            t["_in:" + name] = (0.0, 0)
            await say(name)
            t0 = time.perf_counter()
            try:
                return await fn(*a, **kw)
            finally:
                t.pop("_in:" + name, None)
                add(name, time.perf_counter() - t0)
        return wrapper
    return deco
