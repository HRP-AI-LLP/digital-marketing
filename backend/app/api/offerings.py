"""My Offerings API (/offerings): consultancy, services, custom and AI solutions, read from the website and marketed.

GET    /offerings                     offerings with their analysis, profile and post ideas; the share of posts
PUT    /offerings/settings            {share}: per cent of planned posts about your offerings
POST   /offerings/discover            find offerings on the company website (background), then analyse the new ones
POST   /offerings                     add one by hand
PUT    /offerings/{name}              change it (analysed again when its pages or words change)
DELETE /offerings/{name}              remove it (its unused post ideas and its profile in company knowledge go too)
POST   /offerings/{name}/analyse      read its pages and write the profile and post ideas
POST   /offerings/{name}/ideas        more post ideas from the saved profile
DELETE /offerings/ideas/{id}          drop one post idea
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, select

from app.core.deps import Context, require
from app.models import BrandProfile, Job, KnowledgeDocument, KnowledgeSource, Opportunity
from app.modules.offerings import queue_analysis
from app.services import audit, offerings, products
from app.services import content as content_svc
from app.services.jobs import enqueue

router = APIRouter(prefix="/offerings", tags=["offerings"])
URL_RX = re.compile(r"^https?://[^\s/]+\.[^\s]+")


def _bad(msg: str, code: int = status.HTTP_400_BAD_REQUEST) -> HTTPException:
    return HTTPException(code, msg)


class OfferingIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    category: str = "service"
    summary: str = Field("", max_length=300)
    notes: str = Field("", max_length=2000)
    keywords: list[str] = Field(default_factory=list, max_length=12)
    urls: list[str] = Field(default_factory=list, max_length=8)
    enabled: bool = True
    group: str = Field("", max_length=80)

    @field_validator("category")
    @classmethod
    def _cat(cls, v: str) -> str:
        if v not in offerings.CATEGORIES:
            raise ValueError(f"Use one of: {', '.join(offerings.CATEGORIES)}")
        return v

    @field_validator("urls")
    @classmethod
    def _urls(cls, v: list[str]) -> list[str]:
        out = []
        for u in v:
            u = u.strip()
            if u and not URL_RX.match(u):
                raise ValueError(f"{u} isn't a full web address (start with https://).")
            if u:
                out.append(u[:500])
        return out


class SettingsIn(BaseModel):
    share: int = Field(ge=0, le=100)


async def _brand(ctx: Context) -> BrandProfile:
    return await content_svc.get_brand(ctx.session, ctx.org_id)


async def _latest_job(ctx: Context, kind: str, dedupe: str) -> Job | None:
    return await ctx.session.scalar(select(Job).where(Job.kind == kind, Job.dedupe_key == dedupe)
                                    .order_by(Job.created_at.desc()).limit(1))


def _err(text: str | None) -> str | None:
    if not text:
        return None
    head, _, rest = text.partition(": ")
    return (rest if rest and head.endswith(("Error", "Failed", "Timeout")) else text)[:600]


async def _out(ctx: Context, b: BrandProfile, o: offerings.Offering, full: bool = True) -> dict:
    st = dict(offerings.settings_of(b)["state"].get(offerings.key(o.name)) or {})
    job = await _latest_job(ctx, "offerings.analyse", f"offering:{offerings.key(o.name)}")
    retry_at = None
    if job is not None and st.get("status") in ("queued", "running", "waiting", None, "new"):
        waiting = job.status == "queued" and job.run_after and job.run_after > datetime.now(UTC) + timedelta(seconds=30)
        if job.status == "failed":
            st.update(status="error", error=_err(job.error) or "The analysis stopped.")
        elif job.status == "done":
            st.setdefault("status", "ready")
        elif job.status in ("queued", "running"):
            st["status"] = "waiting" if waiting else job.status
            st["progress"] = job.progress or (_err(job.error) if waiting else None)
            retry_at = job.run_after.isoformat() if waiting else None
    ideas = await offerings.offering_ideas(ctx.session, o.name)
    profile = await offerings.profile_of(ctx.session, o.name)
    if not full:  # a card in the grid: the detail comes from GET /offerings/{name}
        return {
            **o.to_dict(), "category_label": offerings.CATEGORIES.get(o.category, "Service"),
            "status": st.get("status") or "new", "error": st.get("error"), "progress": st.get("progress"),
            "retry_at": retry_at, "analysed_at": st.get("analysed_at"), "pages_read": st.get("pages") or 0,
            "tagline": (profile or {}).get("tagline") or "", "has_profile": bool(profile),
            "ideas_planned": sum(1 for x in ideas if x.status == "new"), "ideas_used": sum(1 for x in ideas if x.status == "used"),
        }
    return {
        **o.to_dict(), "category_label": offerings.CATEGORIES.get(o.category, "Service"),
        "status": st.get("status") or "new", "error": st.get("error"), "progress": st.get("progress"),
        "retry_at": retry_at, "analysed_at": st.get("analysed_at"), "pages_read": st.get("pages") or 0,
        "profile": profile,
        "ideas": [{"id": str(x.id), "title": x.title, "angle": x.angle, "status": x.status, "format": (x.data or {}).get("format")}
                  for x in sorted(ideas, key=lambda x: (x.status != "new", int((x.data or {}).get("idx") or 0)))
                  if x.status != "dismissed"],
    }


@router.get("")
async def list_offerings(
    ctx: Context = Depends(require("content.view")),
    limit: int | None = Query(None, ge=1, le=100), offset: int = Query(0, ge=0),
    category: str = Query("", max_length=40), group: str = Query("", max_length=80), q: str = Query("", max_length=200),
):
    """Without `limit`: every offering in full. With it: one page of cards (filtered by category, section and words),
    for a grid that loads more as you scroll."""
    b = await _brand(ctx)
    st = offerings.settings_of(b)
    disc = dict(st["discovery"])
    job = await _latest_job(ctx, "offerings.discover", "offerings:discover")
    if job is not None and job.status in ("queued", "running"):
        disc.update(running=True, progress=job.progress)
    elif job is not None and job.status == "failed" and not disc.get("error"):
        disc["error"] = _err(job.error)
    out = {"share": st["share"], "products_share": products.settings_of(b)["share"],
           "categories": [{"id": k, "label": v} for k, v in offerings.CATEGORIES.items()], "discovery": disc}
    items = st["items"]
    if limit is None:
        out["offerings"] = [await _out(ctx, b, o) for o in items]
    else:
        words = q.strip().lower().split()

        def hit(o: offerings.Offering) -> bool:
            hay = f"{o.name} {o.summary} {o.group} {' '.join(o.keywords)}".lower()
            return ((not category or o.category == category) and (not group or o.group == group)
                    and all(w in hay for w in words))

        matched = [o for o in items if hit(o)]
        page = matched[offset:offset + limit]
        counts: dict[str, int] = {}
        groups: dict[str, int] = {}
        for o in items:
            counts[o.category] = counts.get(o.category, 0) + 1
            if o.group:
                groups[o.group] = groups.get(o.group, 0) + 1
        out.update(
            total=len(items), matched=len(matched), counts=counts,
            groups=[{"name": g, "count": n} for g, n in sorted(groups.items())],
            analysed=sum(1 for s in st["state"].values() if (s or {}).get("status") == "ready"),
            busy=any((st["state"].get(offerings.key(o.name)) or {}).get("status") in ("queued", "running", "waiting") for o in page),
            items=[await _out(ctx, b, o, full=False) for o in page],
            next_offset=offset + limit if offset + limit < len(matched) else None,
        )
    await ctx.session.commit()
    return out


@router.put("/settings")
async def put_settings(body: SettingsIn, ctx: Context = Depends(require("content.create"))):
    b = await _brand(ctx)
    room = 100 - products.settings_of(b)["share"]
    share = min(body.share, room)
    offerings.save(b, share=share)
    audit.record(ctx.session, action="offerings.settings", organization_id=ctx.org_id, actor=ctx.user, entity_type="brand",
                 entity_id=b.id, summary=f"My Offerings: {share}% of posts about our offerings", ip=ctx.ip)
    await ctx.session.commit()
    return {"share": share, "capped": share < body.share}


@router.post("/discover", status_code=202)
async def discover(ctx: Context = Depends(require("content.create"))):
    job = await enqueue(ctx.session, "offerings.discover", ctx.org_id, {}, dedupe_key="offerings:discover",
                        created_by=ctx.user.id)
    b = await _brand(ctx)
    offerings.save(b, discovery={**offerings.settings_of(b)["discovery"], "error": None})
    await ctx.session.commit()
    return {"job_id": job.id, "message": "Reading your website for offerings: new ones appear here and are analysed."}


def _from(body: OfferingIn, prev: offerings.Offering | None) -> offerings.Offering:
    return offerings.Offering(name=body.name.strip(), category=body.category, summary=body.summary.strip(),
                              notes=body.notes.strip(), keywords=[k.strip()[:60] for k in body.keywords if k.strip()],
                              urls=body.urls, origin=prev.origin if prev else "manual", enabled=body.enabled,
                              group=body.group.strip())


@router.post("", status_code=201)
async def add_offering(body: OfferingIn, ctx: Context = Depends(require("content.create"))):
    b = await _brand(ctx)
    items = offerings.settings_of(b)["items"]
    if offerings.find(items, body.name):
        raise _bad(f"{body.name} is already in My Offerings.", 409)
    if len(items) >= offerings.MAX_OFFERINGS:
        raise _bad(f"Up to {offerings.MAX_OFFERINGS} offerings.")
    o = _from(body, None)
    offerings.save(b, items=[*items, o])
    audit.record(ctx.session, action="offerings.add", organization_id=ctx.org_id, actor=ctx.user, entity_type="brand",
                 entity_id=b.id, summary=f"My Offerings: added {o.name}", ip=ctx.ip)
    job = await queue_analysis(ctx.session, ctx.org_id, o.name, ctx.user.id)
    await ctx.session.commit()
    return {**await _out(ctx, b, o), "job_id": job.id}


async def _rename(ctx: Context, b: BrandProfile, old: str, new: str) -> None:
    for x in await offerings.offering_ideas(ctx.session, old):
        x.data = {**(x.data or {}), "offering": new}
    raw = dict((b.settings or {}).get("offerings") or {})
    state = dict(raw.get("state") or {})
    if offerings.key(old) in state:
        state[offerings.key(new)] = state.pop(offerings.key(old))
    b.settings = {**(b.settings or {}), "offerings": {**raw, "state": state}}
    src = await offerings._source(ctx.session, old)
    if src is not None:
        src.title, src.meta = new[:300], {**(src.meta or {}), "offering": new}
    ent = await offerings._entity(ctx.session, old)
    if ent is not None and ent.source == "offering":
        ent.name = new[:300]


@router.get("/{name}")
async def get_offering(name: str, ctx: Context = Depends(require("content.view"))):
    """One offering in full (profile and post ideas), for its card's detail view."""
    b = await _brand(ctx)
    o = offerings.find(offerings.settings_of(b)["items"], name)
    if o is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"{name} isn't in My Offerings.")
    out = await _out(ctx, b, o)
    await ctx.session.commit()
    return out


@router.put("/{name}")
async def update_offering(name: str, body: OfferingIn, ctx: Context = Depends(require("content.create"))):
    b = await _brand(ctx)
    items = offerings.settings_of(b)["items"]
    prev = offerings.find(items, name)
    if prev is None:
        raise _bad("Offering not found.", 404)
    other = offerings.find(items, body.name)
    if other is not None and other is not prev:
        raise _bad(f"{body.name} is already in My Offerings.", 409)
    o = _from(body, prev)
    if offerings.key(o.name) != offerings.key(prev.name):
        await _rename(ctx, b, prev.name, o.name)
    offerings.save(b, items=[o if x is prev else x for x in items])
    audit.record(ctx.session, action="offerings.update", organization_id=ctx.org_id, actor=ctx.user, entity_type="brand",
                 entity_id=b.id, summary=f"My Offerings: changed {o.name}", ip=ctx.ip)
    changed = (prev.urls, prev.notes, prev.summary, prev.category, prev.name) != (o.urls, o.notes, o.summary, o.category, o.name)
    job = await queue_analysis(ctx.session, ctx.org_id, o.name, ctx.user.id) if changed else None
    await ctx.session.commit()
    return {**await _out(ctx, b, o), "job_id": job.id if job else None}


@router.delete("/{name}", status_code=204)
async def delete_offering(name: str, ctx: Context = Depends(require("content.create"))):
    b = await _brand(ctx)
    st = offerings.settings_of(b)
    o = offerings.find(st["items"], name)
    if o is None:
        raise _bad("Offering not found.", 404)
    for x in await offerings.offering_ideas(ctx.session, o.name):
        if x.status == "new":
            await ctx.session.delete(x)
    src = await offerings._source(ctx.session, o.name)
    if src is not None:
        await ctx.session.execute(delete(KnowledgeDocument).where(KnowledgeDocument.source_id == src.id))
        await ctx.session.delete(src)
    offerings.save(b, items=[x for x in st["items"] if x is not o],
                   state={k: v for k, v in st["state"].items() if k != offerings.key(o.name)},
                   # a removed offering found on the website isn't added back by the next "Find on my website"
                   ignored=sorted({*((b.settings or {}).get("offerings") or {}).get("ignored", []), offerings.key(o.name)}))
    audit.record(ctx.session, action="offerings.delete", organization_id=ctx.org_id, actor=ctx.user, entity_type="brand",
                 entity_id=b.id, summary=f"My Offerings: removed {o.name}", ip=ctx.ip)
    await ctx.session.commit()


@router.post("/{name}/analyse", status_code=202)
async def analyse(name: str, ctx: Context = Depends(require("content.create"))):
    b = await _brand(ctx)
    o = offerings.find(offerings.settings_of(b)["items"], name)
    if o is None:
        raise _bad("Offering not found.", 404)
    job = await queue_analysis(ctx.session, ctx.org_id, o.name, ctx.user.id)
    if job.status == "queued" and job.run_after and job.run_after > datetime.now(UTC):
        job.run_after = datetime.now(UTC)  # a task waiting to retry runs now
    await ctx.session.commit()
    return {"job_id": job.id, "message": f"Analysing {o.name}…"}


@router.post("/{name}/ideas", status_code=202)
async def more_ideas(name: str, ctx: Context = Depends(require("content.create"))):
    b = await _brand(ctx)
    o = offerings.find(offerings.settings_of(b)["items"], name)
    if o is None:
        raise _bad("Offering not found.", 404)
    if not await offerings.profile_of(ctx.session, o.name):
        raise _bad(f"Analyse {o.name} first.")
    job = await enqueue(ctx.session, "offerings.ideas", ctx.org_id, {"offering": o.name},
                        dedupe_key=f"offering-ideas:{offerings.key(o.name)}", created_by=ctx.user.id)
    await ctx.session.commit()
    return {"job_id": job.id, "message": f"Writing new post ideas for {o.name}…"}


@router.delete("/ideas/{oid}", status_code=204)
async def drop_idea(oid: uuid.UUID, ctx: Context = Depends(require("content.create"))):
    x = await ctx.session.scalar(select(Opportunity).where(Opportunity.id == oid, Opportunity.source == offerings.SOURCE))
    if x is None:
        raise _bad("Idea not found.", 404)
    x.status = "dismissed"
    await ctx.session.commit()
