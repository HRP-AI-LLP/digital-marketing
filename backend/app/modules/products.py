"""My Products jobs: reading a product from its demo and writing its profile; topping up post ideas in the daily run."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import select

from app.core.db import SessionLocal, set_tenant
from app.models import BrandProfile
from app.services import media_policy, products
from app.services.jobs import JobContext, PermanentError, ai_wait, enqueue, handler, org_ids_active, periodic

log = logging.getLogger("products")


@handler("products.analyse")
async def analyse(ctx: JobContext) -> dict:
    s = ctx.session
    name = str((ctx.payload or {}).get("product") or "")
    brand = await s.scalar(select(BrandProfile).limit(1))
    pol = media_policy.from_settings(brand.settings if brand else None)
    demo = next((d for d in pol.demos if products.key(d.product) == products.key(name)), None)
    if demo is None or brand is None:
        raise PermanentError(f"{name or 'That product'} isn't in My Products any more.")
    products.set_state(brand, demo.product, status="running", error=None, started_at=datetime.now(UTC).isoformat())
    await s.commit()
    await ctx.progress(f"Signing in to the {demo.product} demo…")
    try:
        out = await products.analyse(s, ctx.org_id, demo, progress=ctx.progress)
    except products.ProductError as e:
        await s.rollback()
        brand = await s.scalar(select(BrandProfile).limit(1))
        products.set_state(brand, demo.product, status="error", error=str(e)[:600])
        await s.commit()
        raise PermanentError(str(e)) from None
    except Exception as e:
        await s.rollback()
        if ai_wait(e):  # rate limits only: the job runner tries again once a provider is free (screens are kept)
            brand = await s.scalar(select(BrandProfile).limit(1))
            products.set_state(brand, demo.product, status="waiting",
                               error="Screens read; the free AI providers are busy, so the profile is written as soon "
                                     "as one is free.")
            await s.commit()
            raise
        brand = await s.scalar(select(BrandProfile).limit(1))
        products.set_state(brand, demo.product, status="error", error=str(e)[:600])
        await s.commit()
        raise
    products.set_state(brand, demo.product, status="ready", error=None, analysed_at=datetime.now(UTC).isoformat(),
                       screens=out["screens"], pages=out["pages"][:40], topped_up_at=datetime.now(UTC).isoformat())
    # fresh screenshots and recordings for the posts about it
    await enqueue(s, "demos.capture", ctx.org_id, {"product": demo.product}, dedupe_key=f"demo:{demo.product.lower()}")
    await s.commit()
    return {k: v for k, v in out.items() if k != "pages"}


@handler("products.ideas")
async def ideas(ctx: JobContext) -> dict:
    name = str((ctx.payload or {}).get("product") or "")
    try:
        n = await products.more_ideas(ctx.session, ctx.org_id, name)
    except products.ProductError as e:
        raise PermanentError(str(e)) from None
    await ctx.session.commit()
    return {"ideas": n}


@periodic(6 * 3600, name="products_ideas_top_up")
async def top_up() -> None:
    """Runs with the daily run: new post ideas for products that are running out (an AI call only when needed)."""
    for org_id in await org_ids_active():
        try:
            async with SessionLocal() as s:
                set_tenant(s, org_id)
                if await products.top_up(s, org_id):
                    log.info("product ideas topped up for org %s", org_id)
                await s.commit()
        except Exception:
            log.exception("product ideas top-up failed for org %s", org_id)
