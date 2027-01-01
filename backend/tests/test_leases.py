"""Slots shared by every server instance (database leases): a render slot held by a server that stopped frees itself,
and the computer's GPU runs one job at a time even across instances."""
import asyncio
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from app.core.db import platform_session
from app.services import leases


async def test_slots_are_shared_and_a_stopped_holder_frees_its_slot(client):
    a = await leases.try_acquire("t-render", 1, ttl=60)
    assert a is not None and await leases.try_acquire("t-render", 1, ttl=60) is None  # taken
    two = await leases.try_acquire("t-builds", 2, ttl=60)
    assert two is not None and await leases.try_acquire("t-builds", 2, ttl=60) is not None
    assert await leases.try_acquire("t-builds", 2, ttl=60) is None
    # the holder stopped (no renewal): once its time is up, the slot is free again
    a._task.cancel()
    past = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    async with platform_session() as s:
        await s.execute(text("UPDATE system_state SET value = CAST(:v AS json) WHERE key = :k"),
                        {"k": a.key, "v": f'{{"holder": "{a.holder}", "until": "{past}"}}'})
        await s.commit()
    b = await leases.try_acquire("t-render", 1, ttl=60)
    assert b is not None
    await a.release()  # a late release by the old holder doesn't free the new holder's slot
    assert await leases.try_acquire("t-render", 1, ttl=60) is None
    await b.release()
    assert (c := await leases.try_acquire("t-render", 1, ttl=60)) is not None
    await c.release()


async def test_the_gpu_runs_one_job_at_a_time_across_instances(client):
    one, other = leases.GpuLock(ttl=30), leases.GpuLock(ttl=30)  # two server instances
    order = []

    async def job(lock, name):
        async with lock:
            order.append(f"{name} in")
            await asyncio.sleep(0.5)
            order.append(f"{name} out")

    await asyncio.gather(job(one, "a"), job(other, "b"))
    assert order in (["a in", "a out", "b in", "b out"], ["b in", "b out", "a in", "a out"])
