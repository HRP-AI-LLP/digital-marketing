import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from fastapi import status as http_status
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.core.deps import Context, get_context, require
from app.core.config import get_settings

# Permission needed to see or retry each family of background task.
AREA_PERMS = {"post.": "content.view", "media.": "media.manage", "intel.": "intel.view", "seo.": "seo.view",
              "account.": "integration.view", "keywords.": "keywords.view", "kids.": "kids.view"}
RETRY_PERMS = {"post.": "content.publish", "media.": "media.manage", "intel.": "intel.manage", "seo.": "seo.manage",
               "account.": "integration.manage", "keywords.": "keywords.manage", "kids.": "kids.create"}


def _allowed(ctx: Context, kind: str, table: dict) -> bool:
    for prefix, perm in table.items():
        if kind.startswith(prefix):
            return perm in ctx.permissions
    return "integration.manage" in ctx.permissions
from app.models import Job

router = APIRouter(prefix="/jobs", tags=["jobs"])


# What each task does, in words people use (unknown kinds fall back to the technical name)
LABELS = {
    "post.generate": "Write a post (text and media)", "post.publish": "Publish a post", "post.metrics": "Refresh post results",
    "media.generate": "Create an image or video", "demos.capture": "Capture product demo screens", "academy.outline": "Plan a course's lessons", "voice.preview": "Speak a voice preview", "media.model3d": "Make a 3D model", "kids.plan": "Plan kids episodes", "kids.write": "Write a kids episode", "kids.character_picture": "Draw a kids character", "kids.character_pack": "Make kids characters' action packs", "kids.pack_cutout": "Cut a kids character out of its background", "post.audit": "Check published posts", "post.voice_audit": "Find noisy voice-overs", "products.analyse": "Analyse a product from its demo", "products.ideas": "Write post ideas for a product", "offerings.discover": "Find offerings on the website", "offerings.analyse": "Analyse an offering", "offerings.ideas": "Write post ideas for an offering", "launches.write": "Write a launch listing", "launches.daily": "Launch reminders and numbers", "privacy.sweep": "Delete personal data past its retention", "privacy.rekey": "Re-encrypt stored data", "account.refresh": "Refresh a connected account",
    "inbox.sync": "Fetch new comments and messages", "inbox.listen": "Listen for mentions",
    "intel.crawl": "Read the company website", "intel.competitor_crawl": "Read a competitor's website",
    "intel.competitors": "Find competitors", "intel.extract": "Build the company profile", "intel.ideas": "Suggest topics",
    "intel.analytics": "Analyse company data", "intel.audit": "Website audit (company profile)", "intel.run_all": "Company intelligence",
    "seo.write": "Write an SEO article", "seo.keywords": "Find keywords for an article", "seo.export": "Export an article",
    "seo.site_publish": "Publish an article to the website", "keywords.research": "Keyword research",
    "keywords.cluster": "Group keywords", "keywords.gap": "Keyword gap analysis", "keywords.rank_check": "Check keyword rankings",
    "research.run": "Daily research", "siteaudit.run": "Site audit", "presence.audit": "Social presence check",
    "aivis.run": "AI visibility check", "aivis.llms": "Write llms.txt", "aivis.recommend": "AI visibility advice",
    "aivis.suggest": "AI visibility suggestions", "analytics.collect": "Collect analytics", "analytics.report": "Send a report",
    "analytics.advisor": "Analytics advice", "listening.run": "Social listening", "listening.digest": "Listening summary",
    "listening.summary": "Listening summary", "brand.suggest": "Suggest brand settings", "canva.import": "Import a Canva design",
    "webhook.deliver": "Send a webhook", "security.signin_notice": "Sign-in notice email",
}


def job_label(kind: str) -> str:
    return LABELS.get(kind) or kind.replace(".", ": ").replace("_", " ").capitalize()


def job_link(j: Job) -> str | None:
    """Where to look at (or fix) what the task was about."""
    p = j.payload or {}
    if p.get("post_id"):
        return f"/posts/{p['post_id']}"
    if p.get("article_id") and j.kind.startswith("seo."):
        return f"/seo/{p['article_id']}"
    if j.kind.startswith("account.") or j.kind.startswith("inbox."):
        return "/settings/accounts" if j.kind.startswith("account.") else "/inbox"
    if j.kind.startswith("intel."):
        return "/intelligence"
    if j.kind.startswith("siteaudit."):
        return "/site-audit"
    return None


def timing(j: Job, estimate: float | None = None) -> dict:
    """How long a task ran: this attempt, all attempts together, when it last ran, and (from how long this kind of
    task usually takes) about how long is left."""
    now = datetime.now(UTC)
    hist = [h for h in (j.history or []) if isinstance(h, dict)]
    done_secs = sum(float(h.get("seconds") or 0) for h in hist)
    running = j.status == "running" and j.locked_at is not None
    current = (now - j.locked_at).total_seconds() if running else None
    if not hist and not running and j.locked_at and j.finished_at:  # tasks from before the history was kept
        done_secs = max(0.0, (j.finished_at - j.locked_at).total_seconds())
        last = done_secs
    else:
        last = float(hist[-1].get("seconds") or 0) if hist else None
    total = done_secs + (current or 0)
    last_ran = j.locked_at if running else (hist[-1].get("ended") if hist else (j.finished_at or j.locked_at))
    remaining = None
    if estimate:
        if running:
            remaining = max(0.0, estimate - (current or 0))
        elif j.status in ("queued", "paused"):
            remaining = estimate
    starts_in = max(0.0, (j.run_after - now).total_seconds()) if j.status == "queued" and j.run_after else None
    return {"started_at": j.locked_at, "elapsed_seconds": round(current, 1) if current is not None else last,
            "total_seconds": round(total, 1) if (total or hist or running) else None, "last_ran": last_ran,
            "estimate_seconds": round(estimate, 1) if estimate else None,
            "remaining_seconds": round(remaining, 1) if remaining is not None else None,
            "starts_in_seconds": round(starts_in, 1) if starts_in is not None else None,
            "history": hist, "max_attempts": j.max_attempts}


async def estimates(session, kinds: set[str]) -> dict[str, float]:
    """How long each kind of task usually takes (the median of its successful runs in the last two weeks)."""
    if not kinds:
        return {}
    from sqlalchemy import text

    rows = (await session.execute(text(
        "SELECT kind, percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM finished_at - locked_at)) "
        "FROM jobs WHERE status = 'done' AND kind = ANY(:k) AND locked_at IS NOT NULL AND finished_at > locked_at "
        "AND finished_at > now() - interval '14 days' GROUP BY kind"), {"k": list(kinds)})).all()
    return {k: float(v) for k, v in rows if v}


def job_out(j: Job, estimate: float | None = None) -> dict:
    return {"id": j.id, "kind": j.kind, "label": job_label(j.kind), "link": job_link(j), "status": j.status,
            "progress": j.progress, "error": j.error, "result": j.result, "attempts": j.attempts, "payload": j.payload,
            "created_at": j.created_at, "finished_at": j.finished_at, "run_after": j.run_after, **timing(j, estimate)}


@router.get("")
async def list_jobs(kind: str | None = None, status_: str | None = None, status: str | None = None,
                    since: datetime | None = None, limit: int = 50, ctx: Context = Depends(require("content.view"))):
    """Background tasks, newest first. status=failed&since=… is what the dashboard warning links to."""
    q = select(Job).where(Job.organization_id == ctx.org_id)
    if kind:
        q = q.where(Job.kind.startswith(kind))
    st = status or status_
    if st:
        q = q.where(Job.status == st)
    if since:
        q = q.where(Job.finished_at >= since)
    order = Job.finished_at.desc().nulls_last() if st == "failed" else Job.created_at.desc()
    rows = (await ctx.session.scalars(q.order_by(order).limit(min(limit, 200)))).all()
    from app.services import duplicates

    hide = await duplicates.hidden_failed_job_ids(ctx.session, rows)  # failed, but the post is live now
    est = await estimates(ctx.session, {j.kind for j in rows if j.status in ("running", "queued", "paused")})
    return [job_out(j, est.get(j.kind)) for j in rows if _allowed(ctx, j.kind, AREA_PERMS) and j.id not in hide]


@router.post("/tidy")
async def tidy_tasks(ctx: Context = Depends(require("content.approve"))):
    """Tidy up now: remove duplicate and stale tasks of this organisation (see services/task_tidy.py)."""
    from app.services import task_tidy

    out = await task_tidy.tidy(ctx.session, ctx.org_id)
    await ctx.session.commit()
    return out


@router.get("/counts")
async def job_counts(kind: str | None = None, status: str | None = None, since: datetime | None = None,
                     ctx: Context = Depends(require("content.view"))):
    """For the summary row under the task list: how many tasks there are in each state (all of them, not just the
    shown page), and, for the chosen state, how many of each kind."""
    from sqlalchemy import func

    q = select(Job.kind, Job.status, func.count()).where(Job.organization_id == ctx.org_id)
    if kind:
        q = q.where(Job.kind.startswith(kind))
    if since:
        q = q.where(Job.finished_at >= since)
    by_status: dict[str, int] = {}
    by_kind: dict[str, int] = {}
    from app.services import duplicates

    failed_posts = (await ctx.session.scalars(select(Job).where(
        Job.organization_id == ctx.org_id, Job.status == "failed",
        Job.kind.in_(("post.generate", "post.publish", "media.generate"))))).all()
    hidden = await duplicates.hidden_failed_job_ids(ctx.session, list(failed_posts))
    hidden_kinds: dict[str, int] = {}
    for j in failed_posts:
        if j.id in hidden:
            hidden_kinds[j.kind] = hidden_kinds.get(j.kind, 0) + 1
    for k, st, n in (await ctx.session.execute(q.group_by(Job.kind, Job.status))).all():
        if st == "failed":
            n -= hidden_kinds.pop(k, 0)
            if n <= 0:
                continue
        if not _allowed(ctx, k, AREA_PERMS):
            continue
        by_status[st] = by_status.get(st, 0) + n
        if not status or st == status:
            label = job_label(k)
            by_kind[label] = by_kind.get(label, 0) + n
    return {"by_status": by_status, "total": sum(by_status.values()),
            "shown_total": by_status.get(status, 0) if status else sum(by_status.values()),
            "by_kind": dict(sorted(by_kind.items(), key=lambda x: -x[1]))}


@router.get("/video-queue")
async def video_queue(ctx: Context = Depends(get_context)):
    """Every video waiting to be made, in the order they'll be made, the one(s) being made now, and the videos that
    failed recently (a failed video never stops the line: the next one starts). Someone who only runs Kids Social
    sees the kids videos."""
    from datetime import timedelta

    from app.models import Post, SocialAccount

    everything = "content.view" in ctx.permissions
    if not everything and "kids.view" not in ctx.permissions:
        raise HTTPException(http_status.HTTP_403_FORBIDDEN, "You don't have access to the video queue.")
    s = ctx.session
    since = datetime.now(UTC) - timedelta(hours=24)
    jobs = (await s.scalars(select(Job).where(
        Job.kind == "post.generate",
        (Job.status.in_(["queued", "running", "paused"])) | ((Job.status == "failed") & (Job.finished_at >= since)))
        .order_by(Job.priority, Job.run_after))).all()
    ids = []
    for j in jobs:
        try:
            ids.append(uuid.UUID(str((j.payload or {}).get("post_id"))))
        except (ValueError, TypeError):
            pass
    posts = {p.id: p for p in (await s.scalars(select(Post).where(Post.id.in_(ids)))).all()} if ids else {}
    accs = {a.id: a for a in (await s.scalars(select(SocialAccount))).all()}
    making, waiting, failed = [], [], []
    for j in jobs:
        try:
            p = posts.get(uuid.UUID(str((j.payload or {}).get("post_id"))))
        except (ValueError, TypeError):
            p = None
        if p is None or p.post_type != "video" or p.status == "skipped":
            continue
        if j.status == "failed" and p.status == "published":  # failed once, but it's live now: not a failure
            continue
        m = p.meta or {}
        if not everything and not m.get("kids_episode_id"):
            continue
        a = accs.get(p.social_account_id)
        kind = ("Kids " + ("episode" if m.get("kids_format") == "video" else "short")) if m.get("kids_episode_id") else \
            ("Academy lesson" if m.get("course_format") == "lesson" else
             ("Academy short" if m.get("course_id") else "Video"))
        link = (f"/kids/{m.get('kids_series_id')}/{m.get('kids_episode_id')}" if m.get("kids_episode_id")
                and "content.view" not in ctx.permissions else f"/posts/{p.id}")
        row = {"job_id": str(j.id), "post_id": str(p.id), "title": p.title or p.topic, "platform": p.platform,
               "account": a.name if a else None, "lang": m.get("lang"), "kind": kind, "link": link,
               "progress": j.progress, "queued_at": j.created_at, "run_after": j.run_after,
               "attempts": j.attempts, "error": j.error, "finished_at": j.finished_at, "paused": j.status == "paused",
               "post_status": p.status}
        if j.status == "running" and j.progress and "Waiting" in j.progress:
            waiting.append(row)  # its turn came but it's waiting for the render slot
        elif j.status == "running":
            making.append(row)
        elif j.status in ("queued", "paused"):
            waiting.append(row)
        else:
            failed.append(row)
    for i, r in enumerate(waiting):
        r["position"] = i + 1
    failed.sort(key=lambda r: r["finished_at"] or since, reverse=True)
    from app.models import Organization

    org = await s.get(Organization, ctx.org_id)
    return {"making": making, "waiting": waiting, "failed": failed[:30],
            "paused_all": bool((org.publishing or {}).get("video_queue_paused")) if org else False,
            "can_control": "content.approve" in ctx.permissions or "kids.publish" in ctx.permissions,
            "note": "One video is rendered at a time on the server and one GPU job at a time on your computer, so "
                    "nothing runs out of memory. While one renders, the next videos' voice-overs and pictures are made."}


class QueueAction(BaseModel):
    action: str = Field(pattern="^(top|up|down|bottom|pause|resume|stop|retry|now)$")
    job_id: uuid.UUID


async def _queue_rights(ctx: Context) -> bool:
    """True: every video; False: only Kids Social videos. Raises without either right."""
    if "content.approve" in ctx.permissions:
        return True
    if "kids.publish" in ctx.permissions:
        return False
    raise HTTPException(http_status.HTTP_403_FORBIDDEN, "You need the permission to approve posts to change the queue.")


@router.post("/video-queue/action")
async def video_queue_action(body: QueueAction, ctx: Context = Depends(get_context)):
    """Reorder (top, up, down, bottom), pause or resume one waiting video, stop it (it's taken out of the line and
    can be made later with Re-create), or retry a failed one."""
    from app.models import Post
    from app.services import content_actions
    from app.services.content import add_activity

    everything = await _queue_rights(ctx)
    s = ctx.session
    job = await s.get(Job, body.job_id)
    if job is None or job.kind != "post.generate":
        raise HTTPException(http_status.HTTP_404_NOT_FOUND, "That video isn't in the queue.")
    post = await s.get(Post, uuid.UUID(str((job.payload or {}).get("post_id"))))
    if post is None or (not everything and not (post.meta or {}).get("kids_episode_id")):
        raise HTTPException(http_status.HTTP_404_NOT_FOUND, "That video isn't in the queue.")
    a = body.action
    if a == "retry":
        if job.status != "failed" and post.status not in ("failed", "in_review"):
            raise HTTPException(http_status.HTTP_400_BAD_REQUEST, "Only a failed video can be retried.")
        try:
            msg = await content_actions.remake_media_by_id(s, post.id, ctx.user, "app", publish=post.mode == "full_auto")
        except ValueError as e:
            raise HTTPException(http_status.HTTP_400_BAD_REQUEST, str(e)) from None
        await s.commit()
        return {"ok": True, "message": msg}
    stuck_waiting = job.status == "running" and (job.progress or "").startswith("Waiting") and \
        (job.locked_at is None or job.locked_at < datetime.now(UTC) - timedelta(minutes=10))
    if a == "now" and stuck_waiting:
        job.status, job.locked_at, job.locked_by = "queued", None, None  # stuck in line: take it out of the wait
    if job.status == "running":
        raise HTTPException(http_status.HTTP_400_BAD_REQUEST,
                            "This video is being made right now: it can't be moved or stopped midway. It finishes in a "
                            "few minutes (or fails, and the next one starts).")
    if job.status not in ("queued", "paused"):
        raise HTTPException(http_status.HTTP_400_BAD_REQUEST, "That video isn't waiting in the queue any more.")
    if a == "now":
        # Make it next, right away: first in line, due now, un-paused; the laptop's worker picks it up within seconds.
        rows = (await s.scalars(select(Job).where(Job.kind == "post.generate", Job.status.in_(["queued", "paused"]),
                                                  Job.id != job.id).order_by(Job.priority, Job.run_after))).all()
        for k, j in enumerate(rows):
            j.priority = -999 + k
        job.priority, job.status, job.run_after = -1000, "queued", datetime.now(UTC)
        job.payload = {**(job.payload or {}), "by_hand": True, "placed": True}
        add_activity(s, post, "queue_now", "Started by hand from the video queue", user=ctx.user)
        from app.services import wake

        wake.note_queued()  # cloud: run it in a wake-up right after this request
        await s.commit()
        return {"ok": True, "message": "Starting it now: it's first in line."}
    if a == "pause":
        job.status = "paused"
        add_activity(s, post, "queue_paused", "Paused in the video queue", user=ctx.user)
    elif a == "resume":
        job.status = "queued"
        add_activity(s, post, "queue_resumed", "Back in the video queue", user=ctx.user)
    elif a == "stop":
        job.status, job.finished_at, job.error = "cancelled", datetime.now(UTC), "Stopped from the video queue"
        post.status, post.error = "failed", "Stopped from the video queue. Press Re-create to make it later."
        add_activity(s, post, "queue_stopped", "Taken out of the video queue", user=ctx.user)
    else:  # reorder: the waiting videos get explicit places (ahead of videos added later)
        rows = (await s.scalars(select(Job).where(Job.kind == "post.generate", Job.status.in_(["queued", "paused"]))
                                .order_by(Job.priority, Job.run_after))).all()
        order = [j for j in rows]
        i = next(k for k, j in enumerate(order) if j.id == job.id)
        order.pop(i)
        to = {"top": 0, "bottom": len(order), "up": max(0, i - 1), "down": min(len(order), i + 1)}[a]
        order.insert(to, job)
        for k, j in enumerate(order):
            j.priority = -1000 + k
        job.payload = {**(job.payload or {}), "placed": True}  # placed by hand: the deadline ordering leaves it
        if a == "top":
            job.run_after = min(job.run_after or datetime.now(UTC), datetime.now(UTC))
    await s.commit()
    return {"ok": True}


class QueuePause(BaseModel):
    paused: bool


@router.post("/video-queue/pause")
async def video_queue_pause(body: QueuePause, ctx: Context = Depends(get_context)):
    """Pause or resume the whole video queue (the video being made now still finishes)."""
    from app.models import Organization

    if "content.approve" not in ctx.permissions:
        raise HTTPException(http_status.HTTP_403_FORBIDDEN, "You need the permission to approve posts to pause the queue.")
    org = await ctx.session.get(Organization, ctx.org_id)
    org.publishing = {**(org.publishing or {}), "video_queue_paused": bool(body.paused)}
    await ctx.session.commit()
    return {"ok": True, "paused_all": bool(body.paused)}


@router.get("/{job_id}")
async def get_job(job_id: uuid.UUID, ctx: Context = Depends(get_context)):
    j = await ctx.session.scalar(select(Job).where(Job.id == job_id))
    if j is None or not (_allowed(ctx, j.kind, AREA_PERMS) or j.created_by == ctx.user.id):
        raise HTTPException(http_status.HTTP_404_NOT_FOUND, "Task not found.")
    return job_out(j)


class BulkIn(BaseModel):
    action: str = Field(pattern="^(recreate_publish|retry|delete)$")
    job_ids: list[uuid.UUID] = Field(default_factory=list, max_length=500)
    all_failed: bool = False  # every failed task of this organisation instead of job_ids


@router.post("/bulk")
async def bulk(body: BulkIn, ctx: Context = Depends(get_context)):
    """Several failed tasks at once:
    recreate_publish: a failed post task makes its post again (video / image, or the whole post if it has no text) and
    publishes it on its own once it's ready and passes the checks; if the account's daily limit is used up it goes out
    after the limit resets; a post already live is skipped (never made twice). Other tasks are run again.
    retry: run the tasks again as they were. delete: remove them from the list."""
    from app.models import Post
    from app.services import content_actions

    q = select(Job).where(Job.status.in_(("failed", "cancelled")))
    q = q if body.all_failed else q.where(Job.id.in_(body.job_ids or [uuid.uuid4()]))
    jobs = (await ctx.session.scalars(q.order_by(Job.created_at))).all()
    out = {"done": 0, "skipped": 0, "messages": []}
    seen_posts: set[str] = set()
    for j in jobs:
        if not _allowed(ctx, j.kind, RETRY_PERMS):
            out["skipped"] += 1
            continue
        if body.action == "delete":
            await ctx.session.delete(j)
            out["done"] += 1
            continue
        pid = (j.payload or {}).get("post_id")
        if body.action == "recreate_publish" and pid and j.kind in ("post.generate", "post.publish", "media.generate"):
            if pid in seen_posts:  # several failed tasks of one post: it's made once
                await ctx.session.delete(j)
                continue
            seen_posts.add(pid)
            if "content.create" not in ctx.permissions:
                out["skipped"] += 1
                continue
            post = await ctx.session.get(Post, uuid.UUID(str(pid)))
            if post is None:
                await ctx.session.delete(j)
                out["skipped"] += 1
                continue
            try:
                if (post.text or "").strip():
                    msg = await content_actions.remake_media_by_id(ctx.session, post.id, ctx.user, "app",
                                                                   publish="content.approve" in ctx.permissions)
                else:
                    msg = await content_actions.regenerate_by_id(ctx.session, post.id, ctx.user, "app",
                                                                 note="Made again from Background tasks.")
                    if post.status != "skipped" and "content.approve" in ctx.permissions:
                        post.meta = {**(post.meta or {}), "publish_when_ready": True}
                        post.mode = "full_auto"
            except ValueError as e:
                out["skipped"] += 1
                out["messages"].append(f"{post.title or post.topic or 'A post'}: {e}")
                continue
            if "already published" in (msg or ""):
                out["messages"].append(f"{post.title or post.topic or 'A post'}: already published, not made again")
            await ctx.session.delete(j)  # the new task replaces this failure
            out["done"] += 1
            continue
        j.status, j.run_after, j.attempts, j.error = "queued", datetime.now(UTC), 0, None
        out["done"] += 1
    await ctx.session.commit()
    out["messages"] = out["messages"][:20]
    return out


@router.post("/{job_id}/retry")
async def retry_job(job_id: uuid.UUID, ctx: Context = Depends(get_context)):
    j = await ctx.session.scalar(select(Job).where(Job.id == job_id))
    if j is None:
        raise HTTPException(http_status.HTTP_404_NOT_FOUND, "Task not found.")
    if not _allowed(ctx, j.kind, RETRY_PERMS):
        raise HTTPException(http_status.HTTP_403_FORBIDDEN, "You don't have permission to retry this task.")
    if j.status not in ("failed", "cancelled"):
        raise HTTPException(http_status.HTTP_400_BAD_REQUEST, "Only failed tasks can be retried.")
    j.status, j.run_after, j.attempts, j.error = "queued", datetime.now(UTC), 0, None
    await ctx.session.commit()
    return job_out(j)



async def _fire_tick(s) -> bool:
    """Kick the cloud job runner now: POST our own /internal/tick on a fresh instance with the cron secret we hold,
    so queued work runs without waiting for the scheduled wake. We don't block on the crawl finishing."""
    import httpx

    url = f"{s.api_base_url}/api/v1/internal/tick"
    headers = {"X-Cron-Secret": s.cron_secret, "X-Origin-Verify": s.origin_verify_secret, "X-Wake": "user"}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, read=90.0)) as c:
            r = await c.post(url, headers=headers)
            return r.status_code < 400
    except httpx.ReadTimeout:
        return True  # the runner is still working through the queue on the server; we don't wait for it to finish
    except Exception:  # noqa: BLE001
        return False


@router.post("/run-now")
async def run_now(ctx: Context = Depends(require("org.settings.manage"))):
    """Admin: run queued background tasks now, instead of waiting for the next scheduled run. On the laptop a worker
    runs all the time, so there's nothing to do; in the cloud this fires the job runner straight away."""
    s = get_settings()
    queued = await ctx.session.scalar(
        select(func.count()).select_from(Job).where(Job.organization_id == ctx.org_id, Job.status == "queued")
    ) or 0
    if not s.cloud:
        return {"mode": "local", "queued": queued, "started": True,
                "message": "A worker runs continuously here, so queued tasks are already being processed."}
    if not s.cron_secret or s.cron_secret == "none":
        raise HTTPException(http_status.HTTP_503_SERVICE_UNAVAILABLE,
                            "The job runner isn't configured on this server yet.")
    if not s.automation_enabled:
        raise HTTPException(http_status.HTTP_409_CONFLICT, "Automation is switched off on this server.")
    started = await _fire_tick(s)
    return {"mode": "cloud", "queued": queued, "started": started,
            "message": (f"Started the job runner for {queued} queued task(s)." if started
                        else "Couldn't reach the job runner; queued tasks will run at the next scheduled time.")}
