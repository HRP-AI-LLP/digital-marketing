"""How long each kind of step took inside one attempt of a background task (voice-over, AI pictures, AI text, frame
capture, encoding...). Background tasks shows it per attempt, so the slow step is plain to see instead of guessed.

run_job starts a fresh tally for every attempt (begin()); functions marked @timed("voice-over") add their time to it.
Steps running side by side each count their own time, so the parts can add up to more than the attempt's length."""

from __future__ import annotations

import functools
import time
from contextvars import ContextVar

_TALLY: ContextVar[dict | None] = ContextVar("step_tally", default=None)


def begin() -> object:
    return _TALLY.set({})


def end(token: object) -> None:
    _TALLY.reset(token)


def current() -> dict:
    """{step: {"seconds": s, "count": n}} of the attempt running in this context (rounded), or {}."""
    t = _TALLY.get()
    if not t:
        return {}
    return {k: {"seconds": round(v[0], 1), "count": v[1]} for k, v in sorted(t.items(), key=lambda kv: -kv[1][0])}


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
            t0 = time.perf_counter()
            try:
                return await fn(*a, **kw)
            finally:
                t.pop("_in:" + name, None)
                add(name, time.perf_counter() - t0)
        return wrapper
    return deco
