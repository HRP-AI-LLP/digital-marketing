"""Slots shared by every server instance, kept in the database: "one video rendering at a time", "one job on the
computer's GPU at a time".

In-memory locks only hold inside one server process. On the cloud there can be several instances, and a request that
is cut off can leave an in-memory lock held by a task that never runs again: every later video then waits "for the
videos ahead of it" that aren't there. A lease lives in the database (system_state), names its holder and expires
on its own (TTL) unless the holder keeps renewing it while it works; a stopped or frozen holder stops renewing, so its
slot frees itself within a few minutes.
"""
from __future__ import annotations

import asyncio
import logging
import os
import socket
import time
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

log = logging.getLogger(__name__)

_ME = f"{socket.gethostname()}:{os.getpid()}"


class Lease:
    def __init__(self, key: str, holder: str, ttl: float):
        self.key, self.holder, self.ttl = key, holder, ttl
        self._task: asyncio.Task | None = None

    def _start_renewing(self) -> None:
        async def renew():
            while True:
                await asyncio.sleep(max(5.0, self.ttl / 3))
                try:
                    await _renew(self)
                except Exception:  # noqa: BLE001 - the next try renews it; at worst it expires
                    log.debug("lease renew failed", exc_info=True)
        self._task = asyncio.create_task(renew())

    async def release(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None
        try:
            await _release(self)
        except Exception:  # noqa: BLE001 - it expires on its own
            log.debug("lease release failed", exc_info=True)


async def _exec(sql: str, params: dict):
    from app.core.db import platform_session

    async with platform_session() as s:
        r = await s.execute(text(sql), params)
        row = r.first()
        await s.commit()
        return row


async def try_acquire(name: str, slots: int = 1, ttl: float = 300) -> Lease | None:
    """One of `slots` slots named name:0..n-1, or None when they're all held (and not expired)."""
    holder = f"{_ME}:{uuid.uuid4().hex[:8]}"
    until = (datetime.now(UTC) + timedelta(seconds=ttl)).isoformat()
    for i in range(max(1, slots)):
        key = f"lease:{name}:{i}"[:40]
        row = await _exec(
            "INSERT INTO system_state (key, value, updated_at) VALUES (:k, CAST(:v AS json), now()) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now() "
            "WHERE (system_state.value->>'until') IS NULL "
            "   OR (system_state.value->>'until')::timestamptz < now() "
            "   OR (system_state.value->>'holder') IS NULL "
            "RETURNING key",
            {"k": key, "v": f'{{"holder": "{holder}", "until": "{until}"}}'})
        if row is not None:
            lease = Lease(key, holder, ttl)
            lease._start_renewing()
            return lease
    return None


async def acquire(name: str, slots: int = 1, ttl: float = 300, *, timeout: float | None = None,
                  poll: float = 2.0, on_wait=None) -> Lease | None:
    """Wait for a slot (None after `timeout` seconds). on_wait: called once when it has to wait."""
    start, waited = time.monotonic(), False
    while True:
        lease = await try_acquire(name, slots, ttl)
        if lease is not None:
            return lease
        if timeout is not None and time.monotonic() - start >= timeout:
            return None
        if not waited and on_wait is not None:
            waited = True
            r = on_wait()
            if asyncio.iscoroutine(r):
                await r
        await asyncio.sleep(poll)


async def _renew(lease: Lease) -> None:
    until = (datetime.now(UTC) + timedelta(seconds=lease.ttl)).isoformat()
    await _exec("UPDATE system_state SET value = CAST(:v AS json), updated_at = now() "
                "WHERE key = :k AND value->>'holder' = :h RETURNING key",
                {"k": lease.key, "h": lease.holder, "v": f'{{"holder": "{lease.holder}", "until": "{until}"}}'})


async def _release(lease: Lease) -> None:
    await _exec("UPDATE system_state SET value = CAST('{}' AS json), updated_at = now() "
                "WHERE key = :k AND value->>'holder' = :h RETURNING key", {"k": lease.key, "h": lease.holder})


async def holders(name: str) -> list[dict]:
    """Who holds the slots of `name` now (for the Video queue)."""
    from app.core.db import platform_session

    async with platform_session() as s:
        rows = (await s.execute(text("SELECT key, value FROM system_state WHERE key LIKE :p"),
                                {"p": f"lease:{name}:%"})).all()
    now = datetime.now(UTC)
    out = []
    for k, v in rows:
        try:
            if v and v.get("until") and datetime.fromisoformat(v["until"]) > now:
                out.append({"slot": k, **v})
        except (ValueError, AttributeError):
            continue
    return out


class GpuLock:
    """One job at a time on the computer's GPU, across every server instance: an in-process semaphore (cheap, for
    this process) plus the database lease "gpu" (for the others). Used as `async with LOCAL_GPU_LOCK:`."""

    def __init__(self, ttl: float = 180):
        self._local = asyncio.Semaphore(1)
        self.ttl = ttl
        self._held: Lease | None = None

    def locked(self) -> bool:
        return self._local.locked()

    async def __aenter__(self):
        await self._local.acquire()
        try:
            if _db_ready():
                self._held = await acquire("gpu", 1, self.ttl, poll=1.5)
        except BaseException:
            self._local.release()
            raise
        return self

    async def __aexit__(self, *exc):
        lease, self._held = self._held, None
        try:
            if lease is not None:
                await lease.release()
        finally:
            self._local.release()
        return False


def _db_ready() -> bool:
    """Leases need the database; off during a few unit tests that don't start one."""
    return os.environ.get("DM_NO_LEASES") != "1"
