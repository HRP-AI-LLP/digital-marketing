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


async def test_waiting_video_gives_its_worker_slot_back():
    """Laptop too: when enough videos are building, the next one is requeued (WaitForNetwork) instead of holding one
    of the worker's task slots while it waits, so other tasks keep running."""
    import pytest as _pytest

    from app.services import leases as _leases
    from app.services import media_render
    from app.services.jobs import WaitForNetwork

    held = []
    for _ in range(media_render.HEAVY_SLOTS + 1):
        held.append(await _leases.try_acquire("builds", media_render.HEAVY_SLOTS + 1, 60))
    try:
        with _pytest.raises(WaitForNetwork) as e:
            async with media_render.heavy_zone():
                pass
        assert "videos ahead" in str(e.value) and e.value.delay == 20
    finally:
        for h in held:
            if h is not None:
                await h.release()
    assert media_render.HEAVY_SLOTS == 2  # the laptop renders two at a time (the cloud one)


async def test_videos_never_take_every_worker_slot(client):
    """With enough video builds running, the worker claims other tasks first, whatever the videos' priority."""
    import uuid as _uuid

    from sqlalchemy import delete

    from app.models import Job
    from app.services import media_render
    from app.services.jobs import Worker

    async with platform_session() as s:
        await s.execute(delete(Job).where(Job.status.in_(["queued", "running"])))
        for _ in range(media_render.HEAVY_SLOTS + 1):
            s.add(Job(kind="post.generate", payload={"post_id": str(_uuid.uuid4())}, status="running",
                      locked_at=datetime.now(UTC), locked_by="other:1"))
        s.add(Job(kind="post.generate", payload={"post_id": str(_uuid.uuid4())}, status="queued", priority=-1000,
                  run_after=datetime.now(UTC) - timedelta(minutes=1)))
        s.add(Job(kind="post.voice_audit", payload={}, status="queued", priority=5,
                  run_after=datetime.now(UTC) - timedelta(minutes=1), progress="Waiting for the videos ahead of it"))
        await s.commit()
    job = await Worker()._claim(False)
    assert job is not None and job.kind == "post.voice_audit" and job.progress is None
    async with platform_session() as s:
        await s.execute(delete(Job).where(Job.status.in_(["queued", "running"])))
        await s.commit()


async def test_machine_takes_only_its_kinds(client, monkeypatch):
    """WORKER_SKIP_KINDS / WORKER_ONLY_KINDS: a second machine takes only the work it's suited to; and the slow lane
    leaves publishing to the publishing lane."""
    import uuid as _uuid

    from sqlalchemy import delete

    from app.core.config import get_settings
    from app.models import Job
    from app.services.jobs import Worker

    async with platform_session() as s:
        await s.execute(delete(Job).where(Job.status.in_(["queued", "running"])))
        past = datetime.now(UTC) - timedelta(minutes=1)
        s.add(Job(kind="post.generate", payload={"post_id": str(_uuid.uuid4())}, status="queued", run_after=past, priority=1))
        s.add(Job(kind="post.publish", payload={"post_id": str(_uuid.uuid4())}, status="queued", run_after=past, priority=0))
        s.add(Job(kind="intel.crawl", payload={"x": 1}, status="queued", run_after=past, priority=2))
        await s.commit()
    monkeypatch.setattr(get_settings(), "worker_skip_kinds", "post.generate")
    j = await Worker()._claim(False)
    assert j.kind == "intel.crawl"  # not the video (skipped here), not publishing (the other lane)
    monkeypatch.setattr(get_settings(), "worker_skip_kinds", "")
    monkeypatch.setattr(get_settings(), "worker_only_kinds", "post.publish")
    j = await Worker()._claim(True)
    assert j.kind == "post.publish" and await Worker()._claim(False) is None
    async with platform_session() as s:
        await s.execute(delete(Job).where(Job.status.in_(["queued", "running"])))
        await s.commit()
