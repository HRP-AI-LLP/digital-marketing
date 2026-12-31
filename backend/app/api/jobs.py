import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from fastapi import status as http_status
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
    "media.generate": "Create an image or video", "demos.capture": "Capture product demo screens", "academy.outline": "Plan a course's lessons", "voice.preview": "Speak a voice preview", "media.model3d": "Make a 3D model", "kids.plan": "Plan kids episodes", "kids.write": "Write a kids episode", "post.audit": "Check published posts", "products.analyse": "Analyse a product from its demo", "products.ideas": "Write post ideas for a product", "offerings.discover": "Find offerings on the website", "offerings.analyse": "Analyse an offering", "offerings.ideas": "Write post ideas for an offering", "launches.write": "Write a launch listing", "launches.daily": "Launch reminders and numbers", "privacy.sweep": "Delete personal data past its retention", "privacy.rekey": "Re-encrypt stored data", "account.refresh": "Refresh a connected account",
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


def job_out(j: Job) -> dict:
    return {"id": j.id, "kind": j.kind, "label": job_label(j.kind), "link": job_link(j), "status": j.status,
            "progress": j.progress, "error": j.error, "result": j.result, "attempts": j.attempts, "payload": j.payload,
            "created_at": j.created_at, "finished_at": j.finished_at, "run_after": j.run_after}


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
    return [job_out(j) for j in rows if _allowed(ctx, j.kind, AREA_PERMS)]


@router.get("/{job_id}")
async def get_job(job_id: uuid.UUID, ctx: Context = Depends(get_context)):
    j = await ctx.session.scalar(select(Job).where(Job.id == job_id))
    if j is None or not (_allowed(ctx, j.kind, AREA_PERMS) or j.created_by == ctx.user.id):
        raise HTTPException(http_status.HTTP_404_NOT_FOUND, "Task not found.")
    return job_out(j)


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
