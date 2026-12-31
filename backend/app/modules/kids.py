"""Kids Social jobs: plan episodes and write them (with the child-safety check) in the background: each takes one or
more AI calls, longer than a web request may run. The videos themselves are post.generate jobs (see kids_media)."""

from __future__ import annotations

import uuid

from app.models import KidsEpisode, KidsSeries
from app.services import kids
from app.services.jobs import JobContext, PermanentError, handler


async def _series(ctx: JobContext) -> KidsSeries:
    s = await ctx.session.get(KidsSeries, uuid.UUID(str((ctx.payload or {}).get("series_id"))))
    if s is None:
        raise PermanentError("The kids series no longer exists.")
    return s


@handler("kids.plan")
async def plan(ctx: JobContext) -> dict:
    series = await _series(ctx)
    await ctx.progress("Planning new episodes…")
    if not series.characters:
        series.characters = await kids.suggest_characters(ctx.session, series)
    eps = await kids.plan_episodes(ctx.session, series, int((ctx.payload or {}).get("count") or 6))
    await ctx.session.commit()
    return {"planned": len(eps), "titles": [e.title for e in eps]}


@handler("kids.write")
async def write(ctx: JobContext) -> dict:
    series = await _series(ctx)
    ep = await ctx.session.get(KidsEpisode, uuid.UUID(str((ctx.payload or {}).get("episode_id"))))
    if ep is None:
        raise PermanentError("The episode no longer exists.")
    ep.status = "writing"
    await ctx.session.commit()
    await ctx.progress(f"Writing “{ep.title}” and checking it for children…")
    try:
        await kids.write_episode(ctx.session, series, ep)
    except kids.KidsError as e:
        ep.status = "idea"
        await ctx.session.commit()
        raise PermanentError(str(e)) from None
    made = None
    if ep.status == "scripted" and (ctx.payload or {}).get("make"):
        try:
            made = await kids.make_episode(ctx.session, series, ep)
        except kids.KidsError as e:
            made = {"error": str(e)}
    await ctx.session.commit()
    return {"status": ep.status, "safety": ep.safety, "made": made}
