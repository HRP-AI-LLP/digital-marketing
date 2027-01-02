"""Kids Social jobs: plan episodes and write them (with the child-safety check) in the background: each takes one or
more AI calls, longer than a web request may run. The videos themselves are post.generate jobs (see kids_media)."""

from __future__ import annotations

import uuid

from app.models import KidsEpisode, KidsSeries
from app.services import kids
from app.services.jobs import JobContext, PermanentError, handler, periodic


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
        from app.services import kids_cast

        await kids_cast.set_cast(ctx.session, series, await kids.suggest_characters(ctx.session, series))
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


@handler("kids.character_picture")
async def character_picture(ctx: JobContext) -> dict:
    """A character's reference picture (ComfyUI on the computer): the one every scene draws it from."""
    from app.models import KidsCharacter
    from app.services import kids_cast

    c = await ctx.session.get(KidsCharacter, uuid.UUID(str((ctx.payload or {}).get("character_id"))))
    if c is None:
        raise PermanentError("The character no longer exists.")
    await ctx.progress(f"Drawing {c.name}…")
    asset = await kids_cast.make_picture(ctx.session, c, again=bool((ctx.payload or {}).get("again")))
    await ctx.session.commit()
    return {"asset_id": str(asset.id)}


@handler("kids.character_pack")
async def character_pack(ctx: JobContext) -> dict:
    """Characters' action packs (moving and talking clips on the computer's GPU), one item at a time until none wait."""
    from app.services import kids_pack

    return await kids_pack.work(ctx.session, ctx.org_id, ctx.progress)


@periodic(600, name="kids_pack_sweep")
async def pack_sweep() -> None:
    """A character pack asked for just as the pack task was finishing would wait for ever: start the task again for
    any organisation with waiting pack items and no pack task."""
    from sqlalchemy import select

    from app.core.db import platform_session
    from app.models import Job, KidsCharacter
    from app.services import kids_pack
    from app.services.jobs import enqueue

    async with platform_session() as s:
        chars = (await s.scalars(select(KidsCharacter).where(KidsCharacter.status != "retired"))).all()
        orgs = {c.organization_id for c in chars if kids_pack.next_item(kids_pack.pack_of(c)) is not None}
        for org in orgs:
            busy = await s.scalar(select(Job.id).where(Job.kind == "kids.character_pack", Job.organization_id == org,
                                                       Job.status.in_(["queued", "running"])).limit(1))
            if busy is None:
                await enqueue(s, "kids.character_pack", org, {}, dedupe_key=f"kids.character_pack:{org}", priority=6,
                              max_attempts=5)
        await s.commit()


@handler("kids.pack_cutout")
async def pack_cutout(ctx: JobContext) -> dict:
    """Cut a character pack's picture or clip out of its plain background (processor; the GPU goes on meanwhile)."""
    from app.core.config import get_settings
    from app.services import kids_pack
    from app.services.jobs import WaitForNetwork

    if get_settings().cloud:
        raise WaitForNetwork(900, "Waiting for the studio's laptop: cut-outs are made there")
    p = ctx.payload or {}
    await ctx.progress(f"Cutting out {p.get('key')}…")
    got = await kids_pack.cut_item(ctx.session, uuid.UUID(str(p.get("character_id"))), str(p.get("key")))
    return {"cutout_id": got}
