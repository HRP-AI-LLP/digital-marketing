"""Launch jobs: write a listing for its site; once a day, remind people of launches due today and refresh the
numbers of live listings (services/launches.py)."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select

from app.core.db import SessionLocal, set_tenant
from app.models.launches import Launch
from app.services import launches
from app.services.jobs import JobContext, PermanentError, ai_wait, enqueue, handler, org_ids_active, periodic

log = logging.getLogger(__name__)


async def queue_write(session, org_id, launch_id: uuid.UUID, user_id=None, priority: int = 6):
    return await enqueue(session, "launches.write", org_id, {"launch_id": str(launch_id)},
                         dedupe_key=f"launch:{launch_id}", created_by=user_id, priority=priority)


@handler("launches.write")
async def write(ctx: JobContext) -> dict:
    s = ctx.session
    lr = await s.get(Launch, uuid.UUID(str(ctx.payload["launch_id"])))
    if lr is None:
        raise PermanentError("That launch was removed.")
    lr.status, lr.error = "writing", None
    await s.commit()
    try:
        copy = await launches.write(s, lr)
    except launches.LaunchError as e:
        await s.rollback()
        lr = await s.get(Launch, lr.id)
        lr.status, lr.error = "planned", str(e)
        await s.commit()
        raise PermanentError(str(e)) from e
    except Exception as e:
        await s.rollback()
        lr = await s.get(Launch, lr.id)
        lr.status = "planned"
        lr.error = ("The free AI providers are busy: the listing is written as soon as one is free." if ai_wait(e)
                    else str(e)[:600])
        await s.commit()
        raise
    lr = await s.get(Launch, lr.id)
    lr.copy, lr.status, lr.error = copy, "ready", None
    await s.commit()
    return {"platform": lr.platform, "fields": len(copy)}


@handler("launches.daily")
async def daily(ctx: JobContext) -> dict:
    """Remind of launches due today (once each) and refresh live listings' numbers (first 30 days)."""
    from app.services.notify import notify_org

    s = ctx.session
    today = date.today()
    due = (await s.scalars(select(Launch).where(Launch.planned_for <= today,
                                                Launch.status.in_(["planned", "ready", "writing"])))).all()
    remind = [lr for lr in due if not (lr.meta or {}).get("reminded")]
    for lr in remind:
        lr.meta = {**(lr.meta or {}), "reminded": datetime.now(UTC).isoformat()}
    live = (await s.scalars(select(Launch).where(
        Launch.status == "submitted", Launch.listing_url.is_not(None),
        Launch.submitted_at >= datetime.now(UTC) - timedelta(days=30)))).all()
    checked = 0
    for lr in live:
        try:
            if await launches.refresh_metrics(lr) is not None:
                checked += 1
        except Exception:  # noqa: BLE001 - one site's hiccup never stops the rest
            log.warning("couldn't refresh %s", lr.listing_url)
    await s.commit()
    if remind:
        names = ", ".join(sorted({launches.PLATFORMS[lr.platform].name for lr in remind if lr.platform in launches.PLATFORMS}))
        await notify_org(ctx.org_id, "launch_due", f"Launch day: {len(remind)} listing{'s' if len(remind) != 1 else ''} to submit",
                         f"Ready to submit today: {names}. Open Launches to copy the text and open each site.",
                         link="/launches", permission="content.create")
    return {"reminded": len(remind), "checked": checked}


@periodic(24 * 3600, name="launches_daily")
async def schedule_daily() -> None:
    from app.services.jobs import enqueue_now

    for org_id in await org_ids_active():
        async with SessionLocal() as s:
            set_tenant(s, org_id)
            has = await s.scalar(select(Launch.id).limit(1))
        if has:
            await enqueue_now("launches.daily", org_id, {}, dedupe_key=f"launches.daily:{org_id}", max_attempts=1, priority=8)
