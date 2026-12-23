"""My Offerings jobs: finding offerings on the company website, analysing each one, topping up post ideas."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from app.core.db import SessionLocal, set_tenant
from app.services import offerings
from app.services.jobs import JobContext, PermanentError, ai_wait, enqueue, handler, org_ids_active, periodic

log = logging.getLogger("offerings")


async def queue_analysis(session, org_id, name: str, user_id=None, priority: int = 5):
    brand = await offerings.brand_of(session, fresh=True)
    if brand is not None:
        offerings.set_state(brand, name, status="queued", error=None)
    return await enqueue(session, "offerings.analyse", org_id, {"offering": name},
                         dedupe_key=f"offering:{offerings.key(name)}", created_by=user_id, priority=priority)


@handler("offerings.discover")
async def discover(ctx: JobContext) -> dict:
    s = ctx.session
    try:
        out = await offerings.discover(s, ctx.org_id, progress=ctx.progress)
    except offerings.OfferingError as e:
        brand = await offerings.brand_of(s, fresh=True)
        if brand is not None:
            offerings.save(brand, discovery={"at": datetime.now(UTC).isoformat(), "error": str(e)[:600]})
            await s.commit()
        raise PermanentError(str(e)) from None
    brand = await offerings.brand_of(s, fresh=True)
    st = offerings.settings_of(brand) if brand else {"items": [], "state": {}}
    # This run's new ones, and any found by an earlier run that stopped before it could queue them.
    todo = list(dict.fromkeys([*out["names"], *[o.name for o in st["items"] if o.origin == "website" and o.enabled
                                                   and not (st["state"].get(offerings.key(o.name)) or {}).get("status")]]))
    await s.commit()
    for name in todo:  # many at once (a whole catalog): after everything you start yourself
        await queue_analysis(s, ctx.org_id, name, priority=8 if len(todo) > 10 else 5)
    await s.commit()
    return {k: v for k, v in out.items() if k != "names"}


@handler("offerings.analyse")
async def analyse(ctx: JobContext) -> dict:
    s = ctx.session
    name = str((ctx.payload or {}).get("offering") or "")
    brand = await offerings.brand_of(s, fresh=True)
    o = offerings.find(offerings.settings_of(brand)["items"], name) if brand else None
    if o is None:
        raise PermanentError(f"{name or 'That offering'} isn't in My Offerings any more.")
    offerings.set_state(brand, o.name, status="running", error=None, started_at=datetime.now(UTC).isoformat())
    await s.commit()
    try:
        out = await offerings.analyse(s, ctx.org_id, o, progress=ctx.progress)
    except offerings.OfferingError as e:
        await s.rollback()
        offerings.set_state(await offerings.brand_of(s, fresh=True), o.name, status="error", error=str(e)[:600])
        await s.commit()
        raise PermanentError(str(e)) from None
    except Exception as e:
        await s.rollback()
        msg = ("The free AI providers are busy: the profile is written as soon as one is free." if ai_wait(e)
               else str(e)[:600])
        offerings.set_state(await offerings.brand_of(s, fresh=True), o.name, status="waiting" if ai_wait(e) else "error", error=msg)
        await s.commit()
        raise
    brand = await offerings.brand_of(s, fresh=True)
    offerings.set_state(brand, o.name, status="ready", error=None, analysed_at=datetime.now(UTC).isoformat(),
                        pages=out["pages"], topped_up_at=datetime.now(UTC).isoformat())
    await s.commit()
    return out


@handler("offerings.ideas")
async def ideas(ctx: JobContext) -> dict:
    name = str((ctx.payload or {}).get("offering") or "")
    try:
        n = await offerings.more_ideas(ctx.session, ctx.org_id, name)
    except offerings.OfferingError as e:
        raise PermanentError(str(e)) from None
    await ctx.session.commit()
    return {"ideas": n}


@periodic(6 * 3600, name="offerings_ideas_top_up")
async def top_up() -> None:
    """Runs with the daily run: new post ideas for offerings that are running out (an AI call only when needed)."""
    for org_id in await org_ids_active():
        try:
            async with SessionLocal() as s:
                set_tenant(s, org_id)
                await offerings.top_up(s, org_id)
                await s.commit()
        except Exception:
            log.exception("offering ideas top-up failed for org %s", org_id)
