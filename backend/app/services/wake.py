"""Cloud wake-ups: run the job runner exactly when something is due, without a tick every minute.

Cloud Scheduler calls POST /api/v1/internal/tick for the periodic work: hourly during the day, not at night (see
deploy.yml). In between, this module books one-off Cloud Tasks that call the same endpoint:
  - right away, when someone queues work in the app (generate a post, render a video, publish now);
  - at the exact time of the next scheduled post or the next queued job (a retry, a catch-up slot), when that comes
    before the next regular tick.
So posts go out on the minute, the database (Neon) can sleep in between, and Cloud Run is only billed while working.

Task names are the target time rounded to 15 seconds, so asking twice for the same moment books one task.
Locally (DEPLOY_MODE=local) or without TASKS_QUEUE everything here does nothing.

WAKE_MODE=daily (to keep Neon and Cloud Run asleep): the app wakes on its own only once a day. Cloud Scheduler's
daily call ("X-Wake: daily") runs `daily_run`: every periodic task, every queued job, and every post planned for the
next 24 hours is brought forward and published in that run (continued by a few back-to-back Cloud Tasks if it needs
more than one 25-minute request). No wake-ups are booked for post times, retries or rate-limit waits. The only other
wake-ups come from someone using the app: work queued in a request ("X-Wake: user") runs straight away, jobs only,
and keeps going while it leads to more jobs due right now. Tasks booked before the switch ("X-Wake: task") are ignored.
"""

from __future__ import annotations

import contextvars
import logging
import os
import time
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import func, select

from app.core.config import get_settings

log = logging.getLogger("wake")
_META = "http://metadata.google.internal/computeMetadata/v1"
_META_H = {"Metadata-Flavor": "Google"}
_cache: dict = {}
_booked: dict[int, float] = {}  # bucket -> when booked (this instance)
BUCKET = 15
# set by jobs.enqueue during a request, so the API books a wake-up after the request
queued_in_request: contextvars.ContextVar[list | None] = contextvars.ContextVar("dm_queued", default=None)


def note_queued() -> None:
    box = queued_in_request.get()
    if box is not None:
        box.append(1)


def enabled() -> bool:
    s = get_settings()
    return bool(s.cloud and s.tasks_queue and s.cron_secret and s.automation_enabled)


async def _meta(path: str) -> str:
    async with httpx.AsyncClient(timeout=3) as c:
        r = await c.get(f"{_META}/{path}", headers=_META_H)
        r.raise_for_status()
        return r.text


async def _token() -> str:
    tok = _cache.get("token")
    if tok and tok[1] > time.time() + 60:
        return tok[0]
    async with httpx.AsyncClient(timeout=3) as c:
        r = await c.get(f"{_META}/instance/service-accounts/default/token", headers=_META_H)
        r.raise_for_status()
        d = r.json()
    _cache["token"] = (d["access_token"], time.time() + int(d.get("expires_in", 300)))
    return d["access_token"]


async def _where() -> tuple[str, str, str]:
    """(project id, region, this service's run.app URL)."""
    if "where" not in _cache:
        s = get_settings()
        project = s.gcp_project or await _meta("project/project-id")
        number = await _meta("project/numeric-project-id")
        region = s.gcp_region or (await _meta("instance/region")).rsplit("/", 1)[-1]
        service = os.environ.get("K_SERVICE", "")
        url = s.tick_url or f"https://{service}-{number}.{region}.run.app"
        _cache["where"] = (project, region, url.rstrip("/"))
    return _cache["where"]


async def book(at: datetime | None = None, kind: str = "task") -> bool:
    """Book a tick for `at` (now when None). Returns True when a task was created (or already existed).
    kind goes in X-Wake: task (exact time) | user (work someone queued) | daily-N (the daily run, part N)."""
    if not enabled():
        return False
    now = datetime.now(UTC)
    at = max(at or now, now)
    bucket = int(at.timestamp()) // BUCKET
    if bucket in _booked:
        return True
    s = get_settings()
    try:
        project, region, url = await _where()
        name = f"projects/{project}/locations/{region}/queues/{s.tasks_queue}/tasks/tick-{kind.replace('-', '')}-{bucket}"
        body = {"task": {
            "name": name,
            "scheduleTime": datetime.fromtimestamp(bucket * BUCKET + (BUCKET if at > now else 0), UTC)
                                    .isoformat().replace("+00:00", "Z"),
            "dispatchDeadline": "1800s",
            "httpRequest": {"httpMethod": "POST", "url": f"{url}/api/v1/internal/tick",
                            "headers": {"X-Cron-Secret": s.cron_secret, "X-Origin-Verify": s.origin_verify_secret,
                                        "X-Wake": kind}},
        }}
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.post(f"https://cloudtasks.googleapis.com/v2/projects/{project}/locations/{region}/queues/"
                             f"{s.tasks_queue}/tasks", json=body, headers={"Authorization": f"Bearer {await _token()}"})
        if r.status_code not in (200, 409):  # 409: this moment is already booked (by another instance)
            log.warning("couldn't book a wake-up at %s: %s %s", at.isoformat(), r.status_code, r.text[:300])
            return False
    except Exception:  # noqa: BLE001 - the regular tick still runs everything, just later
        log.warning("couldn't book a wake-up", exc_info=True)
        return False
    for b in [b for b in _booked if b < bucket - 400]:
        _booked.pop(b, None)
    _booked[bucket] = time.time()
    return True


async def next_due(horizon: timedelta) -> datetime | None:
    """The earliest queued job or scheduled post due within `horizon` (now if something is due already)."""
    from app.core.db import platform_session
    from app.models import Job, Post

    now = datetime.now(UTC)
    until = now + horizon
    async with platform_session() as s:
        job = await s.scalar(select(func.min(Job.run_after)).where(Job.status == "queued", Job.run_after <= until))
        # only posts still ahead: past-due ones are dispatched (or waiting their catch-up slot as a queued job)
        post = await s.scalar(select(func.min(Post.scheduled_at)).where(
            Post.status.in_(["scheduled", "approved"]), Post.scheduled_at > now, Post.scheduled_at <= until))
    times = [t for t in (job, post) if t is not None]
    return min(times) if times else None


LOOK_AHEAD = timedelta(hours=24)


def horizon() -> timedelta:
    """How far ahead to look: a day, so a post at 3 am gets its own wake-up even though nights have no regular tick.
    (Each tick and each wake-up books the next one, so later posts are covered as the day goes on.)"""
    return max(LOOK_AHEAD, timedelta(minutes=max(get_settings().tick_every_minutes, get_settings().tick_max_gap_minutes) + 1))


async def plan(not_before: timedelta | None = None) -> datetime | None:
    """Book a wake-up for whatever comes due before the next regular tick. Returns the booked time.
    not_before: never sooner than this from now (after a tick that found nothing it could run)."""
    if not enabled() or get_settings().daily:
        return None  # daily: nothing wakes the app at a post's time; the daily run publishes the day's posts
    try:
        at = await next_due(horizon())
    except Exception:  # noqa: BLE001
        log.warning("couldn't look up the next due work", exc_info=True)
        return None
    if at is None:
        return None
    now = datetime.now(UTC)
    if at > now:
        at += timedelta(seconds=2)  # scheduled posts: be a moment after, never before, their time
    elif not_before is not None:
        # The tick just ran and found nothing it could run, yet something is already due (held back, e.g. while the
        # internet check says offline). Waking again a minute later would keep the database awake all day: leave it
        # to the next regular tick.
        return None
    if not_before is not None:
        at = max(at, now + not_before)
    return at if await book(at) else None


# ----------------------------------------------------------------------------- WAKE_MODE=daily
async def due_now(slack: timedelta = timedelta(seconds=30)) -> datetime | None:
    """The run_after of the earliest queued job that is due (within `slack`), if any."""
    from app.core.db import platform_session
    from app.models import Job

    async with platform_session() as s:
        return await s.scalar(select(func.min(Job.run_after)).where(
            Job.status == "queued", Job.run_after <= datetime.now(UTC) + slack))


async def bring_forward(window: timedelta = timedelta(hours=23)) -> int:
    """Daily run: posts scheduled before the next daily run go out in this one (their planned time is kept in
    meta["planned_for"]). Returns how many were moved."""
    from app.core.db import platform_session
    from app.models import Post

    now = datetime.now(UTC)
    n = 0
    async with platform_session() as s:
        posts = (await s.scalars(select(Post).where(
            Post.status.in_(["scheduled", "approved"]), Post.scheduled_at > now, Post.scheduled_at <= now + window,
        ))).all()
        for p in posts:
            p.meta = {**(p.meta or {}), "planned_for": p.scheduled_at.isoformat(), "brought_forward": "daily run"}
            p.scheduled_at = now
            n += 1
        await s.commit()
    return n


USER_WAIT = timedelta(minutes=20)  # work you started resumes by itself after a rate-limit wait up to this long


async def after_user_tick(out: dict) -> datetime | None:
    """A tick started by someone's action: keep going while that work leads to more jobs due now or within USER_WAIT
    (a written post's media, publish now, a short AI rate-limit wait …). Longer waits are left for the daily run or
    the next visit."""
    if not out.get("jobs"):
        return None
    at = await due_now(slack=USER_WAIT)  # due now, or after a short wait (an AI rate limit resetting)
    if at is None:
        # A job backed off a little further (e.g. an analysis that hit a snag and will retry): resume it within the
        # next half hour rather than leaving it for the once-a-day run. Longer waits still fall to the daily run.
        at = await due_now(slack=timedelta(minutes=30))
        if at is None:
            return None
    at = max(at, datetime.now(UTC))
    return at if await book(at, "user") else None


MAX_ROUNDS = 40


async def daily_run(part: int, started_at: datetime | None = None) -> dict:
    """One part (up to daily_run_minutes) of the once-a-day run: periodic tasks, queued jobs, today's posts.
    Books the next part straight away while there is work left, up to daily_run_max_minutes in all."""
    import asyncio

    from app.services.jobs import tick_worker

    st = get_settings()
    t0 = datetime.now(UTC)
    first = started_at or t0
    end = t0 + timedelta(minutes=st.daily_run_minutes)
    hard_end = first + timedelta(minutes=st.daily_run_max_minutes)
    worker = tick_worker()
    totals = {"part": part, "periodic": [], "jobs": 0, "brought_forward": 0, "rounds": 0}
    if part == 1:
        from app.services import scheduler

        totals["aligned"] = await scheduler.realign_to_daily()  # every platform's posts at the daily run time
    mode = "daily" if part == 1 else "due"
    while True:
        left = (min(end, hard_end) - datetime.now(UTC)).total_seconds()
        if left < 20:
            break
        if totals["rounds"] >= MAX_ROUNDS:
            break  # something keeps re-queuing itself: stop rather than keep the database awake
        out = await worker.tick(min(left - 10, 600), periodic=mode)
        mode = "due"  # later rounds: only the every-minute tasks again (the post dispatcher)
        totals["rounds"] += 1
        totals["periodic"] += [p for p in out.get("periodic", []) if p not in totals["periodic"]]
        totals["jobs"] += out.get("jobs", 0)
        moved = await bring_forward()
        totals["brought_forward"] += moved
        if out.get("jobs") or moved:
            continue
        nxt = await due_now(slack=min(end, hard_end) - datetime.now(UTC))  # e.g. a post spaced 20 min after another
        if nxt is None:
            break
        wait = (nxt - datetime.now(UTC)).total_seconds()
        if wait <= 0:
            break  # due yet nothing could run it (held back): don't spin; the next visit or day picks it up
        await asyncio.sleep(min(wait + 1, max(0.0, left - 15)))
    totals["seconds"] = round((datetime.now(UTC) - t0).total_seconds(), 1)
    more = await due_now(slack=hard_end - datetime.now(UTC)) if datetime.now(UTC) < hard_end - timedelta(minutes=1) else None
    if more is not None and ((more <= datetime.now(UTC) and not totals["jobs"]) or totals["rounds"] >= MAX_ROUNDS):
        more = None  # stuck, not waiting: no continuation
    if more is not None and await book(max(more, datetime.now(UTC)), f"daily-{part + 1}-{int(first.timestamp())}"):
        totals["continues_at"] = max(more, datetime.now(UTC)).isoformat()
    return totals
