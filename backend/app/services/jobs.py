"""Postgres-backed background jobs and periodic tasks.

- `enqueue(...)` adds a job in the caller's transaction.
- Modules register handlers with `@handler("kind")` and periodic tasks with `@periodic(seconds)`.
- `Worker` claims jobs with SELECT ... FOR UPDATE SKIP LOCKED, runs each handler inside a
  session scoped to the job's organization (RLS applies), retries with backoff, and runs periodic
  tasks. Start it with `python -m app.worker` (start.ps1 does this).
"""

import asyncio
import logging
import os
import socket
import traceback
import uuid
import time
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import SessionLocal, mark_job_session, platform_session, set_tenant, unmark_job_session
from app.models import Job

log = logging.getLogger("worker")


@dataclass
class JobContext:
    job_id: uuid.UUID
    kind: str
    org_id: uuid.UUID | None
    payload: dict
    session: AsyncSession  # scoped to org_id (or bypass for platform jobs)
    attempt: int

    async def progress(self, message: str) -> None:
        async with platform_session() as s:
            await s.execute(update(Job).where(Job.id == self.job_id).values(progress=message[:500], locked_at=datetime.now(UTC)))
            await s.commit()


Handler = Callable[[JobContext], Awaitable[dict | None]]
HANDLERS: dict[str, Handler] = {}
PERIODIC: list[tuple[str, int, Callable[[], Awaitable[None]]]] = []


# Jobs that must never wait behind slow work: they get their own lane (see Worker._lane).
FAST_KINDS = frozenset({"post.publish", "post.metrics", "account.refresh", "webhook.deliver", "security.signin_notice",
                        "inbox.sync"})
# How long a job may run before it's stopped and retried (seconds). A hung network call or renderer can
# otherwise hold a worker slot for ever.
TIME_LIMITS = {
    "post.metrics": 180, "account.refresh": 180, "webhook.deliver": 120, "security.signin_notice": 120, "inbox.sync": 600,
    "post.publish": 1800, "post.generate": 3600, "media.generate": 3600,
    "siteaudit.run": 3 * 3600, "intel.crawl": 3 * 3600, "intel.competitor_crawl": 3 * 3600, "intel.run_all": 3 * 3600,
    "aivis.run": 2 * 3600, "research.run": 2 * 3600, "keywords.rank_check": 2 * 3600,
    "offerings.discover": 3 * 3600,  # renders up to 200 pages, then many AI calls; resumes if stopped
    "kids.character_pack": 12 * 3600,
    "kids.pack_cutout": 30 * 60,  # every waiting clip of every character, one after another on the GPU
    "products.analyse": 12 * 60, "products.ideas": 10 * 60, "demos.capture": 20 * 60,
}
DEFAULT_TIME_LIMIT = 45 * 60
# Jobs that keep what they finish (step_cache) and so may be stopped at the end of a cloud request and carry on in the
# next one, instead of being cut off there and counted as a failed attempt.
RESUMABLE = frozenset({"post.generate", "media.generate", "kids.character_picture"})
MAX_CONTINUATIONS = 10  # about 5 hours of requests; after that it counts as a normal timeout
REQUEST_MARGIN_S = 45.0  # stop this long before the request would be cut off
MIN_WINDOW_S = 20.0


def time_limit(kind: str) -> int:
    return TIME_LIMITS.get(kind, DEFAULT_TIME_LIMIT)


MAX_HISTORY = 60


def attempt_history(current: list | None, started: tuple[datetime, int], values: dict,
                    ended: datetime | None = None, steps: dict | None = None) -> list:
    """The task's history with this attempt added: when it started and ended, how long it ran, how it ended."""
    start, n = started
    end = ended or datetime.now(UTC)
    st = values.get("status")
    note = values.get("error") or values.get("progress") or ""
    if st == "done":
        outcome = "worked"
    elif st == "failed":
        outcome = "failed"
    elif st == "queued" and "attempts" in values:  # handed back without using up an attempt
        outcome = "continues in the next run" if "Carrying on" in (values.get("progress") or "") else "waited"
    elif st == "queued":
        outcome = "failed, tried again later"
    else:
        outcome = st or "ended"
    entry = {"n": n, "started": start.isoformat(), "ended": end.isoformat(),
             "seconds": round(max(0.0, (end - start).total_seconds()), 1), "outcome": outcome,
             "note": str(note)[:300]}
    if steps:
        entry["steps"] = steps  # how long each kind of step took in this attempt (step_timing.py)
    return (list(current or []) + [entry])[-MAX_HISTORY:]


class _Continue(Exception):
    """A resumable job reached the end of its cloud request: it is queued again and carries on."""


class JobTimeout(Exception):
    pass


async def _publish_interrupted(job, message: str) -> None:
    from app.models import Post

    pid = (job.payload or {}).get("post_id")
    if not pid:
        return
    async with platform_session() as s:
        post = await s.get(Post, uuid.UUID(str(pid)))
        if post is not None and post.status == "publishing":
            post.status, post.error = "failed", message
            await s.commit()


def handler(kind: str):
    def deco(fn: Handler) -> Handler:
        HANDLERS[kind] = fn
        return fn
    return deco


def periodic(seconds: int, name: str | None = None, *, offline_ok: bool = False):
    """Run `fn` every `seconds` (by the wall clock, so a sleeping laptop catches up on waking).
    Tasks pause while there's no internet unless offline_ok=True."""
    def deco(fn):
        fn._offline_ok = offline_ok
        PERIODIC.append((name or fn.__name__, seconds, fn))
        return fn
    return deco


class PermanentError(Exception):
    """Raise from a handler to fail the job without retrying."""


# Cloud: when the request running jobs will be cut off (monotonic clock). Unset elsewhere (laptop worker).
REQUEST_ENDS: ContextVar[float | None] = ContextVar("request_ends", default=None)
REQUEST_LIFETIME_S = 28 * 60  # Cloud Scheduler and Cloud Tasks close the request after 30 minutes


class WaitForNetwork(Exception):
    """Raise from a handler when the internet (or our public address) is down: the job waits and runs again
    later, without using up an attempt."""

    def __init__(self, delay: int = 60, reason: str = "Waiting for the internet connection"):
        super().__init__(reason)
        self.delay, self.reason = delay, reason


AI_WAIT_LIMIT = timedelta(days=2)  # after this long waiting for AI rate limits, a task counts its attempts again


def ai_wait(e: BaseException | None) -> int | None:
    """Seconds until an AI provider can be used again, when `e` (or what caused it) is "every AI provider failed"
    and all of them only hit a rate limit or a hiccup. None for any other error."""
    from app.services.llm.router import AllProvidersFailed

    seen = 0
    while e is not None and seen < 6:
        if isinstance(e, AllProvidersFailed):
            return e.retry_after
        e = e.__cause__ or e.__context__
        seen += 1
    return None


async def offline_now(e: BaseException | None = None) -> bool:
    """In the worker: True when `e` (if given) is a network failure and the internet is confirmed down."""
    from app.services import uptime

    if uptime.WATCHDOG is None or (e is not None and not uptime.is_network_error(e)):
        return False
    return await uptime.WATCHDOG.network_failed()


async def enqueue(
    session: AsyncSession,
    kind: str,
    org_id: uuid.UUID | None,
    payload: dict | None = None,
    *,
    run_after: datetime | None = None,
    dedupe_key: str | None = None,
    priority: int = 5,
    max_attempts: int = 3,
    created_by: uuid.UUID | None = None,
) -> Job:
    if dedupe_key:
        existing = await session.scalar(
            select(Job).where(Job.dedupe_key == dedupe_key, Job.status.in_(["queued", "running"]))
        )
        if existing:
            return existing
    job = Job(
        organization_id=org_id, kind=kind, payload=payload or {}, run_after=run_after or datetime.now(UTC),
        dedupe_key=dedupe_key, priority=priority, max_attempts=max_attempts, created_by=created_by,
    )
    session.add(job)
    await session.flush()
    from app.services import wake

    wake.note_queued()  # cloud: the API books a wake-up once the request is done
    return job


async def enqueue_now(kind: str, org_id: uuid.UUID | None, payload: dict | None = None, **kw) -> uuid.UUID:
    """Enqueue in its own committed transaction (for use outside request sessions)."""
    async with platform_session() as s:
        job = await enqueue(s, kind, org_id, payload, **kw)
        await s.commit()
        return job.id


async def org_ids_active() -> list[uuid.UUID]:
    from app.models import Organization

    async with platform_session() as s:
        return list((await s.scalars(select(Organization.id).where(Organization.status == "active"))).all())


_PERIODIC_SAVED: dict[str, datetime] = {}


async def record_periodic(name: str, seconds: int, ok: bool, error: str | None, *, force: bool = False) -> None:
    """Remember when each periodic task last ran (for the system map). Saved at most once a minute per task,
    and always when it fails. Never raises."""
    from app.models import SystemState

    now = datetime.now(UTC)
    last = _PERIODIC_SAVED.get(name)
    if ok and last and (now - last).total_seconds() < 60 and not force:
        return
    _PERIODIC_SAVED[name] = now
    try:
        async with platform_session() as s:
            key = f"p:{name}"[:40]
            row = await s.get(SystemState, key)
            prev = dict(row.value or {}) if row else {}
            value = {"name": name, "last_run": now.isoformat(), "ok": ok, "error": error, "every": seconds,
                     "last_ok": now.isoformat() if ok else prev.get("last_ok")}
            if row is None:
                s.add(SystemState(key=key, value=value))
            else:
                row.value = value
            await s.commit()
    except Exception:  # noqa: BLE001
        log.debug("could not record periodic run for %s", name, exc_info=True)


# Periodic tasks that make no sense in the cloud (the database host keeps its own backups).
def cloud_skip() -> set[str]:
    """Periodic tasks the cloud doesn't run. The nightly backup is off unless CLOUD_NIGHTLY_BACKUP=true (then it goes
    to R2); "Back up now" on Platform -> Backups works either way. WAKE_MODE=daily also leaves out all housekeeping
    (no maintenance runs on its own): only the marketing work runs in the daily run."""
    from app.core.config import get_settings

    st = get_settings()
    skip = set() if st.cloud_nightly_backup else {"backups.daily"}
    if st.daily and not st.cloud_housekeeping:
        skip |= HOUSEKEEPING
    return skip


# housekeeping that WAKE_MODE=daily/manual leaves off unless CLOUD_HOUSEKEEPING=true (the code stays; it just doesn't run)
HOUSEKEEPING = {"webhooks_cleanup", "media.tmp_cleanup", "ai_model_lists_refresh", "ai_price_list_refresh"}


async def _run_periodic_if_due(name: str, seconds: int, fn, now: datetime, slack: float = 5) -> bool:
    """Cloud tick: run a periodic task when its interval has passed since the last run recorded in the database,
    holding an advisory lock so overlapping ticks never run it twice."""
    from app.models import SystemState

    async with platform_session() as s:
        row = await s.get(SystemState, f"p:{name}"[:40])
        last = None
        if row and (row.value or {}).get("last_run"):
            try:
                last = datetime.fromisoformat(row.value["last_run"])
            except ValueError:
                last = None
        # every-minute tasks (the post dispatcher, Telegram polling) run on every tick: a wake-up at a post's time
        # must dispatch it even if the previous tick was moments ago
        if seconds > 60 and last is not None and (now - last).total_seconds() < seconds - slack:
            return False
        got = await s.scalar(text("SELECT pg_try_advisory_lock(hashtext(:n))"), {"n": f"periodic:{name}"})
        if not got:
            return False
        ok, err = True, None
        try:
            await asyncio.wait_for(fn(), timeout=max(60, min(seconds, 600)))
        except Exception as e:  # noqa: BLE001
            ok, err = False, f"{type(e).__name__}: {e}"[:300]
            log.exception("periodic task %s failed", name)
        finally:
            await record_periodic(name, seconds, ok, err, force=True)
            await s.execute(text("SELECT pg_advisory_unlock(hashtext(:n))"), {"n": f"periodic:{name}"})
            await s.commit()
    return True


_TICK_WORKER: "Worker | None" = None


def tick_worker() -> "Worker":
    global _TICK_WORKER
    if _TICK_WORKER is None:
        _TICK_WORKER = Worker()
    return _TICK_WORKER


IDLE_MAX_S = 30.0


def idle_wait(poll: float, idle: int, until: datetime | None = None) -> float:
    """How long to wait after `idle` empty polls in a row: 2 s at first, doubling up to 30 s once the queue has been
    empty for a while (a new task then starts within half a minute). The cloud's short ticks keep polling quickly."""
    if until is not None or idle <= 3:
        return poll
    return min(IDLE_MAX_S, poll * 2 ** (idle - 3))


def where_waiting(tally: dict | None) -> str:
    """The await chain (innermost last) of every asyncio task working for the job whose step tally this is."""
    import linecache

    out = []
    for t in asyncio.all_tasks():
        try:
            if tally is None or t.get_context().get(_step_tally_var()) is not tally:
                continue
        except AttributeError:  # Python < 3.12: no Task.get_context
            continue
        lines, c = [], t.get_coro()
        while c is not None:
            f = getattr(c, "cr_frame", None) or getattr(c, "gi_frame", None) or getattr(c, "ag_frame", None)
            if f is not None:
                code = linecache.getline(f.f_code.co_filename, f.f_lineno).strip()
                lines.append(f"  {f.f_code.co_filename.rsplit('app', 1)[-1]}:{f.f_lineno} {f.f_code.co_name}: {code[:120]}")
            c = getattr(c, "cr_await", None) or getattr(c, "gi_yieldfrom", None) or getattr(c, "ag_await", None)
        if lines:
            out.append("\n".join(lines[-12:]))
    return "\n---\n".join(out) or "  (no task found)"


def _step_tally_var():
    from app.services import step_timing

    return step_timing._TALLY


def machine_kinds() -> tuple[list[str], list[str]]:
    """(kinds this machine never takes, the only kinds it takes) from WORKER_SKIP_KINDS / WORKER_ONLY_KINDS: several
    machines can work on the same database, each taking the work it's suited to."""
    from app.core.config import get_settings

    st = get_settings()
    split = lambda v: [k.strip() for k in (v or "").split(",") if k.strip()]  # noqa: E731
    return split(st.worker_skip_kinds), split(st.worker_only_kinds)


class Worker:
    def __init__(self, concurrency: int | None = None, poll_seconds: float = 2.0):
        from app.core.config import get_settings
        from app.services import uptime

        if concurrency is None:
            st = get_settings()
            concurrency = st.worker_concurrency or (3 if st.cloud else 6)

        self.watchdog = uptime.Watchdog()  # becomes uptime.WATCHDOG once run() starts
        self.concurrency = concurrency
        self.poll_seconds = poll_seconds
        self.name = f"{socket.gethostname()}:{os.getpid()}"
        self._stop = asyncio.Event()
        self._sem = asyncio.Semaphore(concurrency)
        self._fast_sem = asyncio.Semaphore(2)
        self._done_ids: list[uuid.UUID] = []
        self._running: dict[uuid.UUID, tuple] = {}  # job -> (asyncio task, started (monotonic), kind)
        self._started: dict[uuid.UUID, tuple[datetime, int]] = {}  # job -> (this attempt's start, attempt number)
        self._tasks: set[asyncio.Task] = set()

    def stop(self) -> None:
        self._stop.set()

    async def _lane(self, fast: bool, sem: asyncio.Semaphore, until: datetime | None = None,
                    track: set | None = None) -> None:
        idle = 0  # empty polls in a row: the wait grows so an idle laptop doesn't keep the cloud database awake
        while not self._stop.is_set():
            if until is not None and datetime.now(UTC) >= until:
                return  # tick mode: stop claiming; jobs already started finish on their own
            await sem.acquire()
            try:
                await self.watchdog.ensure_fresh()
            except Exception:  # noqa: BLE001
                log.exception("watchdog check failed")
            if self.watchdog.paused:  # no internet: claim nothing, so nothing fails or wastes a retry
                sem.release()
                await self._wait(self.poll_seconds * 5)
                continue
            try:
                job = await self._claim(fast)
            except Exception:  # noqa: BLE001
                log.exception("claim failed")
                job = None
            if job is None:
                sem.release()
                if until is not None and not any(not t.done() for t in (track or ())):
                    return  # tick mode, nothing queued and nothing of ours still running: end early (pay per second)
                idle += 1
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=idle_wait(self.poll_seconds, idle, until))
                except TimeoutError:
                    pass
                continue
            idle = 0

            async def _go(j=job, sm=sem):
                try:
                    await self.run_job(j)
                finally:
                    self._running.pop(j.id, None)
                    sm.release()

            t = asyncio.create_task(_go())
            self._tasks.add(t)
            t.add_done_callback(self._tasks.discard)
            if track is not None:
                track.add(t)

    async def _recover_stale(self, startup: bool = False) -> None:
        """Requeue jobs whose worker died. At startup every job locked by this machine is orphaned
        (one worker per laptop); later, anything running for over 30 minutes is.
        Interrupted publish jobs are NOT requeued: the post may already be live, so they fail with
        a message asking a person to check the platform."""
        from app.models import Post

        host = socket.gethostname()
        async with platform_session() as s:
            now = datetime.now(UTC)
            cond = Job.locked_at < now - timedelta(minutes=30)
            if startup:
                cond = cond | Job.locked_by.startswith(f"{host}:")
            rows = (await s.scalars(select(Job).where(Job.status == "running", cond))).all()
            # a job is only stale once it has run past its own time limit (plus a margin) or its machine restarted
            stale = [j for j in rows if (startup and (j.locked_by or "").startswith(f"{host}:"))
                     or (j.locked_at and now - j.locked_at > timedelta(seconds=time_limit(j.kind) + 600))]
            # "Running" with no lock: its worker never recorded the end (the database connection dropped while it
            # saved). Those that had finished are closed as failed (a person can Retry); the others run again.
            ghosts = (await s.scalars(select(Job).where(
                Job.status == "running", Job.locked_at.is_(None),
                func.coalesce(Job.finished_at, Job.created_at) < now - timedelta(minutes=30)))).all()
            for j in ghosts:
                if j.finished_at is not None or j.kind == "post.publish":
                    j.status = "failed"
                    j.finished_at = j.finished_at or now
                    j.error = j.error or ("It stopped without recording how it ended (the connection to the database "
                                          "dropped). Press Retry if it's still needed.")
                else:
                    stale.append(j)
            for j in stale:
                if j.kind == "post.publish":
                    j.status, j.finished_at = "failed", datetime.now(UTC)
                    j.error = "Interrupted while publishing (the app stopped)."
                    pid = (j.payload or {}).get("post_id")
                    if pid:
                        post = await s.get(Post, uuid.UUID(str(pid)))
                        if post is not None and post.status == "publishing":
                            post.status = "failed"
                            post.error = ("The app stopped while publishing this post. Check the platform: if the post "
                                          "isn't there, press Publish now.")
                else:
                    if j.locked_at:
                        j.history = attempt_history(j.history, (j.locked_at, j.attempts),
                                                    {"status": "interrupted", "progress": "The server stopped during "
                                                     "this attempt; it was queued again."})
                    j.status, j.locked_at, j.locked_by = "queued", None, None
            await s.commit()
            if stale:
                log.info("recovered %d interrupted job(s)", len(stale))

    async def _claim(self, fast: bool | None = None) -> Job | None:
        """Next due job. fast=True: only FAST_KINDS (publishing lane); False: everything else; None: any."""
        lane = ""
        params: dict = {}
        if fast is not None:
            # (the slow lane once had "<> ANY", which is true for every kind, so it took publishing jobs too)
            lane = " AND kind = ANY(:fast)" if fast else " AND kind <> ALL(:fast)"
            params["fast"] = list(FAST_KINDS)
        skip, only = machine_kinds()
        if skip:
            lane += " AND kind <> ALL(:skip)"
            params["skip"] = skip
        if only:
            lane += " AND kind = ANY(:only)"
            params["only"] = only
        async with platform_session() as s:
            if fast is not True:
                # Videos build a few at a time (render slots + 1 preparing). Once that many are running, the other
                # slots go to everything else, so a long line of videos can't take every slot and starve the checks,
                # text posts and analyses queued behind them.
                from app.services.media_render import HEAVY_SLOTS

                busy = await s.scalar(text("SELECT count(*) FROM jobs WHERE status = 'running' AND kind = 'post.generate'"))
                if (busy or 0) >= HEAVY_SLOTS + 1:
                    lane += " AND kind <> 'post.generate'"
            row = await s.execute(
                text(
                    "SELECT id FROM jobs WHERE status = 'queued' AND run_after <= now()" + lane +
                    " ORDER BY priority, run_after LIMIT 1 FOR UPDATE SKIP LOCKED"
                ),
                params,
            )
            job_id = row.scalar()
            if job_id is None:
                await s.rollback()
                return None
            job = await s.get(Job, job_id)
            job.status, job.locked_at, job.locked_by = "running", datetime.now(UTC), self.name
            job.attempts += 1
            if (job.progress or "").startswith("Waiting"):
                job.progress = None  # an old "waiting…" note isn't true any more once it runs
            await s.commit()
            return job

    async def _finish(self, job_id: uuid.UUID, **values) -> None:
        async with platform_session() as s:
            started = getattr(self, "_started", {}).pop(job_id, None)
            if started is not None:  # this attempt goes into the task's history (Background tasks shows it)
                from app.services import step_timing

                cur = await s.scalar(select(Job.history).where(Job.id == job_id))
                values["history"] = attempt_history(cur, started, values, steps=step_timing.current())
            await s.execute(update(Job).where(Job.id == job_id).values(**values))
            await s.commit()

    STUCK_S = 15 * 60

    async def _stuck_loop(self) -> None:
        """Every minute: a task running for over 15 minutes gets the place it's waiting at written to the worker log
        (file, line and code of each step it's inside), once every 15 minutes, so a hang is found, not guessed."""
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=60)
            except TimeoutError:
                pass
            try:
                now = time.monotonic()
                for jid, (tally, started, kind, last) in list(self._running.items()):
                    if now - started < self.STUCK_S or now - last < self.STUCK_S:
                        continue
                    self._running[jid] = (tally, started, kind, now)
                    log.warning("task %s %s has run %d min; waiting at:\n%s", kind, jid, (now - started) // 60,
                                where_waiting(tally))
            except Exception:  # noqa: BLE001
                log.exception("stuck-task check failed")

    async def run_job(self, job: Job) -> None:
        if not hasattr(self, "_started"):
            self._started = {}
        self._started[job.id] = (datetime.now(UTC), job.attempts)
        from app.services import step_timing


        async def note(msg: str, jid=job.id) -> None:
            async with platform_session() as ps:
                await ps.execute(update(Job).where(Job.id == jid).values(progress=msg[:500]))
                await ps.commit()

        step_timing.begin(note)  # this task runs in its own asyncio task, so the tally is its own
        self._running[job.id] = (step_timing._TALLY.get(), time.monotonic(), job.kind, 0.0)
        fn = HANDLERS.get(job.kind)
        if fn is None:
            await self._finish(job.id, status="failed", error=f"No handler for {job.kind}", finished_at=datetime.now(UTC))
            return
        try:
            async with SessionLocal() as session:
                if job.organization_id:
                    set_tenant(session, job.organization_id)
                else:
                    session.info["bypass_rls"] = True
                ctx = JobContext(job.id, job.kind, job.organization_id, job.payload or {}, session, job.attempts)
                token = mark_job_session(session)
                limit, window = time_limit(job.kind), None
                ends = REQUEST_ENDS.get()
                if ends is not None and job.kind in RESUMABLE and ends - time.monotonic() - REQUEST_MARGIN_S < limit:
                    window = max(MIN_WINDOW_S, ends - time.monotonic() - REQUEST_MARGIN_S)  # stop before it's cut off
                try:
                    result = await asyncio.wait_for(fn(ctx), timeout=window or limit)
                except TimeoutError as e:
                    if window is not None and int((job.payload or {}).get("_runs") or 0) < MAX_CONTINUATIONS:
                        raise _Continue() from e
                    raise JobTimeout(f"Stopped after {(window or limit) // 60:.0f} min without finishing (a service "
                                     "didn't answer). It will be retried.") from e
                finally:
                    unmark_job_session(token)
                await session.commit()
            await self._finish(job.id, status="done", result=result or {}, error=None, finished_at=datetime.now(UTC), progress=None)
            self._done_ids.append(job.id)
            del self._done_ids[:-1000]
        except _Continue:
            runs = int((job.payload or {}).get("_runs") or 0) + 1
            log.info("job %s %s carries on in the next run (%s)", job.kind, job.id, runs)
            await self._finish(job.id, status="queued", attempts=max(0, job.attempts - 1), locked_at=None, locked_by=None,
                               run_after=datetime.now(UTC) + timedelta(seconds=5), payload={**(job.payload or {}), "_runs": runs},
                               progress=f"Carrying on in the next run (part {runs + 1}); the finished parts are kept")
        except WaitForNetwork as w:
            await self._finish(job.id, status="queued", attempts=max(0, job.attempts - 1), locked_at=None,
                               locked_by=None, run_after=datetime.now(UTC) + timedelta(seconds=w.delay),
                               progress=w.reason[:500])
        except JobTimeout as e:
            log.warning("job %s %s timed out after %s s", job.kind, job.id, time_limit(job.kind))
            if job.kind == "post.publish":
                await _publish_interrupted(job, "It took too long to publish (the platform didn't answer). Check the "
                                                "platform: if the post isn't there, press Publish now.")
                await self._finish(job.id, status="failed", error=str(e)[:4000], finished_at=datetime.now(UTC))
                return
            permanent = job.attempts >= job.max_attempts
            if permanent:
                await self._finish(job.id, status="failed", error=str(e)[:4000], finished_at=datetime.now(UTC))
                await _on_job_failed(job, str(e))
            else:
                await self._finish(job.id, status="queued", error=str(e)[:4000], locked_at=None, locked_by=None,
                                   run_after=datetime.now(UTC) + timedelta(minutes=5 * job.attempts))
        except Exception as e:  # noqa: BLE001
            if not isinstance(e, PermanentError) and await offline_now(e):
                await self._finish(job.id, status="queued", attempts=max(0, job.attempts - 1), locked_at=None,
                                   locked_by=None, run_after=datetime.now(UTC) + timedelta(seconds=60),
                                   progress="Waiting for the internet connection")
                return
            wait = ai_wait(e)
            if wait and (job.created_at is None or datetime.now(UTC) - job.created_at < AI_WAIT_LIMIT):
                # Every AI provider is rate-limited for now: run again when the first one is free, without using up an
                # attempt (free tiers allow a few thousand tokens a minute, or a daily amount).
                at = datetime.now(UTC) + timedelta(seconds=wait + 5)
                await self._finish(job.id, status="queued", attempts=max(0, job.attempts - 1), locked_at=None,
                                   locked_by=None, run_after=at, error=f"{type(e).__name__}: {e}"[:4000],
                                   progress=f"Waiting for the AI providers' rate limits (again at {at:%H:%M} UTC)")
                return
            permanent = isinstance(e, PermanentError) or job.attempts >= job.max_attempts
            err = f"{type(e).__name__}: {e}"
            log.warning("job %s %s failed (attempt %s): %s", job.kind, job.id, job.attempts, err)
            log.debug(traceback.format_exc())
            if permanent:
                await self._finish(job.id, status="failed", error=err[:4000], finished_at=datetime.now(UTC))
                await _on_job_failed(job, err)
            else:
                backoff = timedelta(seconds=60 * (2 ** (job.attempts - 1)))
                await self._finish(job.id, status="queued", error=err[:4000], run_after=datetime.now(UTC) + backoff,
                                   locked_at=None, locked_by=None)

    async def _wait(self, timeout: float) -> None:
        """Sleep up to `timeout` s; returns early on stop or when the watchdog reports a wake-up."""
        stop = asyncio.create_task(self._stop.wait())
        woken = asyncio.create_task(self.watchdog.wait_woken(timeout))
        try:
            await asyncio.wait({stop, woken}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in (stop, woken):
                t.cancel()

    async def _periodic_loop(self, name: str, seconds: int, fn, index: int = 0) -> None:
        """Runs by the wall clock in short naps, so a task that fell due while the laptop slept runs on waking.
        After any downtime every task runs at once (spread a couple of seconds apart, to be gentle)."""
        await asyncio.sleep(3 + index * 0.3)
        offline_ok = getattr(fn, "_offline_ok", False)
        seq = self.watchdog.wake_seq
        next_due = datetime.now(UTC)
        while not self._stop.is_set():
            try:
                await self.watchdog.ensure_fresh()
            except Exception:  # noqa: BLE001
                log.exception("watchdog check failed")
            if self.watchdog.wake_seq != seq:
                seq = self.watchdog.wake_seq
                next_due = min(next_due, datetime.now(UTC) + timedelta(seconds=index * 2))
            now = datetime.now(UTC)
            if now >= next_due and (offline_ok or not self.watchdog.paused):
                ok, err = True, None
                try:
                    await fn()
                except Exception as e:  # noqa: BLE001
                    ok, err = False, f"{type(e).__name__}: {e}"[:300]
                    log.exception("periodic task %s failed", name)
                await record_periodic(name, seconds, ok, err)
                next_due = datetime.now(UTC) + timedelta(seconds=seconds)
            remaining = (next_due - datetime.now(UTC)).total_seconds()
            await self._wait(max(1.0, min(30.0, remaining)))

    async def _watchdog_loop(self) -> None:
        from app.services.uptime import TICK_SECONDS

        n = 0
        while not self._stop.is_set():
            try:
                await self.watchdog.tick()
                if n % 3 == 0:
                    await self.watchdog.manage_power()
            except Exception:  # noqa: BLE001
                log.exception("watchdog tick failed")
            n += 1
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=TICK_SECONDS)
            except TimeoutError:
                pass

    async def _recovery_loop(self) -> None:
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=300)
            except TimeoutError:
                pass
            try:
                await self._recover_stale()
            except Exception:  # noqa: BLE001
                log.exception("stale job recovery failed")

    # ------------------------------------------------------------------ cloud: one tick per scheduler call
    async def tick(self, budget_seconds: float = 50, periodic: str = "due") -> dict:
        """Run due periodic tasks, then claim jobs for `budget_seconds`, then wait for the jobs started here.
        periodic: "due" (as usual) | "daily" (once-a-day run: everything that is due within the next hour runs now, so
        daily tasks never slip a day) | "skip" (jobs only: work someone just queued in the app).
        Several ticks (and several instances) may overlap: jobs are claimed with SKIP LOCKED and each periodic task
        takes a Postgres advisory lock, so nothing runs twice."""
        from app.core import storage
        from app.services import uptime

        started = datetime.now(UTC)
        if not getattr(self, "_ticked", False):
            uptime.WATCHDOG = self.watchdog
            self._ticked = True
            try:
                await self.watchdog.startup()
            except Exception:  # noqa: BLE001
                log.exception("watchdog start-up failed")
                self.watchdog.online = True
        try:
            await self.watchdog.tick()
        except Exception:  # noqa: BLE001
            log.exception("watchdog tick failed")
            self.watchdog.online = True
        try:
            await self._recover_stale()
        except Exception:  # noqa: BLE001
            log.exception("stale job recovery failed")
        ran: list[str] = []
        for name, seconds, fn in PERIODIC if periodic != "skip" else ():
            if name in cloud_skip() or (self.watchdog.paused and not getattr(fn, "_offline_ok", False)):
                continue
            if await _run_periodic_if_due(name, seconds, fn, started, slack=3600 if periodic == "daily" else 5):
                ran.append(name)
        until = started + timedelta(seconds=max(5.0, budget_seconds))
        before = len(self._done_ids)
        mine: set[asyncio.Task] = set()
        await asyncio.gather(self._lane(True, self._fast_sem, until, mine), self._lane(False, self._sem, until, mine))
        if mine:
            await asyncio.gather(*mine, return_exceptions=True)
        await asyncio.to_thread(storage.prune_cache)
        return {"periodic": ran, "jobs": len(self._done_ids) - before,
                "seconds": round((datetime.now(UTC) - started).total_seconds(), 1)}

    async def run(self) -> None:
        from app.services import uptime

        from app.core.config import get_settings

        if not get_settings().automation_enabled:
            log.warning("AUTOMATION_ENABLED=false: the worker isn't starting (another environment runs the jobs)")
            await self._stop.wait()
            return
        uptime.WATCHDOG = self.watchdog
        await self._recover_stale(startup=True)
        try:
            await self.watchdog.startup()
        except Exception:  # noqa: BLE001
            log.exception("watchdog start-up failed")
            self.watchdog.online = True
        self._tasks.add(asyncio.create_task(self._recovery_loop()))
        self._tasks.add(asyncio.create_task(self._watchdog_loop()))
        from app.services import keep_awake, speech_match

        self._tasks.add(asyncio.create_task(self._stuck_loop()))
        from app.services import ops_restart

        self._tasks.add(asyncio.create_task(ops_restart.loop(self._stop)))
        self._tasks.add(asyncio.create_task(keep_awake.loop(self._stop)))
        if speech_match.enabled():
            await speech_match.ready()  # starts loading the listener in the background (downloaded once)
        log.info("worker %s started with %d handlers, %d periodic tasks", self.name, len(HANDLERS), len(PERIODIC))
        for i, (name, seconds, fn) in enumerate(PERIODIC):
            self._tasks.add(asyncio.create_task(self._periodic_loop(name, seconds, fn, i)))
        # Two lanes, so a slow job (a site crawl, a video render) can never hold up publishing or metrics.
        await asyncio.gather(self._lane(True, self._fast_sem), self._lane(False, self._sem))
        for t in list(self._tasks):
            t.cancel()


async def _mark_product_analysis_failed(job: Job, err: str) -> None:
    """A products.analyse job has failed for good (timed out or out of attempts). Flip the product's visible
    state from queued/running/waiting to error, so the My Products card stops showing "Analysing…" and offers
    a Retry. Only touches a product that is still mid-analysis — never one already ready."""
    name = str((job.payload or {}).get("product") or "")
    if not name or not job.organization_id:
        return
    from sqlalchemy import select

    from app.models import BrandProfile
    from app.services import products

    async with SessionLocal() as s:
        set_tenant(s, job.organization_id)
        brand = await s.scalar(select(BrandProfile).limit(1))
        if brand is None:
            return
        st = products.settings_of(brand)["state"].get(products.key(name)) or {}
        if st.get("status") in {"queued", "running", "waiting", None}:
            products.set_state(brand, name, status="error",
                               error=(err[:600] or "The analysis didn't finish. Press Analyse to try again."))
            await s.commit()


async def _on_job_failed(job: Job, err: str) -> None:
    """Hook: notify admins about failed jobs that matter (publishing, generation)."""
    if job.kind == "products.analyse":
        try:
            await _mark_product_analysis_failed(job, err)
        except Exception:  # noqa: BLE001
            log.exception("failed to reconcile product state after analysis failure")
    try:
        from app.services.notify import notify_org

        if job.organization_id and job.kind in {"post.publish", "post.generate", "intel.crawl", "seo.write"}:
            from app.api.jobs import job_label

            await notify_org(
                job.organization_id, "job_failed", f"Background task failed: {job_label(job.kind)}", err[:500],
                link=f"/tasks?status=failed&job={job.id}", permission="content.view",
            )
    except Exception:  # noqa: BLE001
        log.exception("failed to notify about job failure")


async def run_inline(kind: str, org_id: uuid.UUID | None, payload: dict) -> dict | None:
    """Run a handler immediately (used by tests and 'run now' buttons that wait)."""
    fn = HANDLERS[kind]
    async with SessionLocal() as session:
        if org_id:
            set_tenant(session, org_id)
        else:
            session.info["bypass_rls"] = True
        ctx = JobContext(uuid.uuid4(), kind, org_id, payload, session, 1)
        token = mark_job_session(session)
        try:
            result = await fn(ctx)
        finally:
            unmark_job_session(token)
        await session.commit()
        return result
