"""Laptop: don't go to sleep while there is work (videos in the queue, posts being made). Windows is asked to stay
awake only while tasks are queued or running, and allowed to sleep again as soon as the queue is empty. The screen
can still turn off; only sleep is held back. KEEP_AWAKE=false turns it off."""

from __future__ import annotations

import asyncio
import logging
import sys

from sqlalchemy import text

log = logging.getLogger(__name__)
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
CHECK_S = 60
_state = {"awake": False}


def set_awake(on: bool) -> bool:
    """Tell Windows to stay awake (on) or let it sleep again. False elsewhere (nothing to do)."""
    if sys.platform != "win32":
        return False
    import ctypes

    flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0)
    ok = bool(ctypes.windll.kernel32.SetThreadExecutionState(flags))
    if on != _state["awake"]:
        log.info("%s", "work queued: keeping the laptop awake" if on else "queue empty: the laptop may sleep again")
    _state["awake"] = on
    return ok


async def busy() -> bool:
    from app.core.db import platform_session

    async with platform_session() as s:
        n = await s.scalar(text("SELECT count(*) FROM jobs WHERE status = 'running' OR "
                                "(status = 'queued' AND run_after <= now() + interval '5 minutes')"))
    return bool(n)


async def loop(stop: asyncio.Event) -> None:
    from app.core.config import get_settings

    st = get_settings()
    if st.cloud or not st.keep_awake or sys.platform != "win32":
        return
    try:
        while not stop.is_set():
            try:
                set_awake(await busy())
            except Exception:  # noqa: BLE001
                log.exception("keep-awake check failed")
            try:
                await asyncio.wait_for(stop.wait(), timeout=CHECK_S)
            except TimeoutError:
                pass
    finally:
        set_awake(False)
