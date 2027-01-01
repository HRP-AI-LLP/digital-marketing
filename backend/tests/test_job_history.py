"""Every attempt of a background task is recorded (start, end, how long, how it ended), and the task list shows the
running time, attempts, last run and an estimate of what's left."""
import asyncio
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.core.db import platform_session
from app.models import Job
from app.services import jobs
from app.services.jobs import WaitForNetwork
from tests.test_content import new_org


async def test_every_attempt_is_recorded_with_its_timing(client, monkeypatch):
    o = await new_org(client)
    calls = {"n": 0}

    async def flaky(ctx):
        calls["n"] += 1
        await asyncio.sleep(0.2)
        if calls["n"] == 1:
            raise WaitForNetwork(1, "Waiting for the voice server on your computer")
        if calls["n"] == 2:
            raise RuntimeError("the renderer crashed")
        return {"ok": True}
    monkeypatch.setitem(jobs.HANDLERS, "research.run", flaky)
    async with platform_session() as s:
        j = Job(id=uuid.uuid4(), organization_id=o["id"], kind="research.run", payload={}, status="queued")
        s.add(j)
        s.add(Job(id=uuid.uuid4(), organization_id=o["id"], kind="research.run", payload={"x": 1}, status="done",
                  locked_at=datetime.now(UTC) - timedelta(seconds=120), finished_at=datetime.now(UTC)))
        await s.commit()
    w = jobs.Worker()
    for _ in range(3):  # as the worker claims it (other tests' tasks may be queued too, so not via _claim)
        async with platform_session() as s:
            claimed = (await s.scalars(select(Job).where(Job.id == j.id))).one()
            claimed.status, claimed.locked_at, claimed.locked_by = "running", datetime.now(UTC), "test"
            claimed.attempts += 1
            await s.commit()
            await s.refresh(claimed)
        await w.run_job(claimed)
    async with platform_session() as s:
        done = (await s.scalars(select(Job).where(Job.id == j.id))).one()
    assert done.status == "done"
    outcomes = [h["outcome"] for h in done.history]
    assert outcomes == ["waited", "failed, tried again later", "worked"]
    assert all(h["seconds"] >= 0.2 for h in done.history) and "renderer crashed" in done.history[1]["note"]

    rows = (await client.get("/jobs?limit=50", headers=o["h"])).json()
    me = next(r for r in rows if r["id"] == str(j.id))
    assert me["total_seconds"] >= 0.6 and me["elapsed_seconds"] >= 0.2 and len(me["history"]) == 3 and me["last_ran"]
    old = next(r for r in rows if r["id"] != str(j.id))
    assert 119 <= old["total_seconds"] <= 125  # a task from before the history was kept: from its start and end


async def test_a_waiting_task_shows_how_long_it_usually_takes(client):
    o = await new_org(client)
    async with platform_session() as s:
        for secs in (100, 120, 140):
            s.add(Job(id=uuid.uuid4(), organization_id=o["id"], kind="siteaudit.run", payload={"n": secs}, status="done",
                      locked_at=datetime.now(UTC) - timedelta(seconds=secs), finished_at=datetime.now(UTC)))
        s.add(Job(id=uuid.uuid4(), organization_id=o["id"], kind="siteaudit.run", payload={}, status="queued",
                  run_after=datetime.now(UTC) + timedelta(minutes=5)))
        await s.commit()
    rows = (await client.get("/jobs?status=queued", headers=o["h"])).json()
    q = next(r for r in rows if r["kind"] == "siteaudit.run")
    assert 115 <= q["estimate_seconds"] <= 125 and q["remaining_seconds"] == q["estimate_seconds"]
    assert 290 <= q["starts_in_seconds"] <= 300 and q["total_seconds"] is None


async def test_running_without_a_lock_is_recovered():
    """Jobs left 'running' with no lock (the connection dropped as they saved) don't stay 'running' for ever."""
    import uuid as _uuid
    from datetime import UTC, datetime, timedelta

    from app.core.db import platform_session
    from app.models import Job
    from app.services.jobs import Worker

    old = datetime.now(UTC) - timedelta(days=2)
    async with platform_session() as s:
        done = Job(kind="post.generate", payload={"post_id": str(_uuid.uuid4())}, status="running", created_at=old,
                   finished_at=old, locked_at=None)
        half = Job(kind="post.generate", payload={"post_id": str(_uuid.uuid4())}, status="running", created_at=old,
                   locked_at=None)
        s.add_all([done, half])
        await s.commit()
        ids = (done.id, half.id)
    await Worker()._recover_stale()
    async with platform_session() as s:
        a, b = await s.get(Job, ids[0]), await s.get(Job, ids[1])
        assert a.status == "failed" and "Retry" in a.error
        assert b.status == "queued"
        await s.delete(a)
        await s.delete(b)
        await s.commit()


async def test_each_attempt_records_its_steps():
    """Background tasks shows how long each kind of step took (voice-over, encoding, AI text...) per attempt."""
    import uuid as _uuid

    from app.core.db import platform_session
    from app.models import Job
    from app.services import jobs, step_timing

    @step_timing.timed("voice-over")
    async def voice():
        await encode()  # a step inside another counts on its own

    @step_timing.timed("encoding")
    async def encode():
        return None

    async def handler(ctx):
        await voice()
        await voice()
        return {"ok": True}

    jobs.HANDLERS["test.steps"] = handler
    try:
        async with platform_session() as s:
            j = Job(kind="test.steps", payload={"x": str(_uuid.uuid4())}, status="running", attempts=1)
            s.add(j)
            await s.commit()
            await s.refresh(j)
        await jobs.Worker().run_job(j)
        async with platform_session() as s:
            j = await s.get(Job, j.id)
            assert j.history, (j.status, j.error)
            steps = j.history[-1]["steps"]
            assert j.status == "done" and steps["voice-over"]["count"] == 2 and steps["encoding"]["count"] == 2
            await s.delete(j)
            await s.commit()
    finally:
        jobs.HANDLERS.pop("test.steps", None)


async def test_long_running_task_says_where_it_waits():
    """The stuck-task log names the file and line each running step waits at, and steps show as progress."""
    import asyncio as _asyncio

    from app.services import jobs, step_timing

    notes = []

    async def note(m):
        notes.append(m)

    step_timing.begin(note)
    tally = step_timing._TALLY.get()
    gate = _asyncio.Event()

    @step_timing.timed("voice-over")
    async def voice():
        await gate.wait()

    t = _asyncio.create_task(voice())
    await _asyncio.sleep(0.05)
    text = jobs.where_waiting(tally)
    gate.set()
    await t
    assert "gate.wait()" in text and notes == ["Making the voice-over…"]
