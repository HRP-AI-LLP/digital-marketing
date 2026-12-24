"""Launches API (/launches): launch sites, communities, directories and review sites. See services/launches.py."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from html import escape
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select

from app.core.deps import Context, require
from app.models.launches import Launch, ReviewInvite
from app.services import audit, launches, offerings

router = APIRouter(prefix="/launches", tags=["launches"])


def _bad(e: Exception) -> HTTPException:
    return HTTPException(status.HTTP_400_BAD_REQUEST, str(e))


async def _get(ctx: Context, lid: uuid.UUID) -> Launch:
    lr = await ctx.session.get(Launch, lid)
    if lr is None or lr.organization_id != ctx.org_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Launch not found")
    return lr


async def _settings(ctx: Context) -> dict:
    brand = await offerings.brand_of(ctx.session)
    return dict(((brand.settings or {}) if brand else {}).get("launches") or {})


@router.get("")
async def overview(ctx: Context = Depends(require("content.view"))):
    rows = (await ctx.session.scalars(select(Launch).order_by(Launch.planned_for.asc().nulls_last(), Launch.created_at)
                                      .limit(1000))).all()
    st = await _settings(ctx)
    custom = st.get("submit_urls") or {}
    return {
        "platforms": [{**launches.public(p), "submit_url": custom.get(p.id) or p.submit_url} for p in launches.PLATFORMS.values()],
        "kinds": launches.KINDS,
        "subjects": await launches.subjects(ctx.session),
        "launches": [launches.out(lr) for lr in rows],
        "reviews": {**(st.get("reviews") or {}),
                    "g2_link": launches.review_link("g2", st), "trustpilot_link": launches.review_link("trustpilot", st)},
    }


class PlanIn(BaseModel):
    subject_kind: Literal["product", "offering"]
    subject: str = Field(..., min_length=1, max_length=300)
    platforms: list[str] = Field(..., min_length=1, max_length=40)
    start: date | None = None
    write_now: bool = True


@router.post("/plan", status_code=201)
async def plan(body: PlanIn, ctx: Context = Depends(require("content.create"))):
    from app.modules.launches import queue_write

    try:
        made = await launches.plan(ctx.session, ctx.org_id, kind=body.subject_kind, name=body.subject,
                                   platform_ids=body.platforms, start=body.start or date.today(), user_id=ctx.user.id)
    except launches.LaunchError as e:
        raise _bad(e)
    if body.write_now:
        for lr in made:
            await queue_write(ctx.session, ctx.org_id, lr.id, ctx.user.id, priority=7 if len(made) > 6 else 6)
    audit.record(ctx.session, action="launches.plan", organization_id=ctx.org_id, actor=ctx.user, entity_type="launch",
                 summary=f"Planned {len(made)} launch listing{'s' if len(made) != 1 else ''} for {body.subject}",
                 details={"platforms": [lr.platform for lr in made]}, ip=ctx.ip)
    await ctx.session.commit()
    skipped = len(body.platforms) - len(made)
    return {"created": [launches.out(lr) for lr in made],
            "skipped": skipped, "message": f"{skipped} already planned or listed, left as they were." if skipped else None}


class LaunchUpdate(BaseModel):
    model_config = {"populate_by_name": True}

    texts: dict[str, str] | None = Field(None, alias="copy")
    planned_for: date | None = None
    notes: str | None = Field(None, max_length=2000)
    status: Literal["planned", "ready", "submitted", "skipped"] | None = None
    listing_url: str | None = Field(None, max_length=1000)
    submit_url: str | None = Field(None, max_length=1000)
    score: int | None = Field(None, ge=0)
    comments: int | None = Field(None, ge=0)


@router.put("/{lid}")
async def update(lid: uuid.UUID, body: LaunchUpdate, ctx: Context = Depends(require("content.create"))):
    lr = await _get(ctx, lid)
    p = launches.PLATFORMS.get(lr.platform)
    if body.texts is not None and p:
        limits = {k: n for k, _l, n in p.fields}
        lr.copy = {k: str(v)[: limits.get(k, 5000)] for k, v in body.texts.items() if k in limits}
        if lr.status == "planned":
            lr.status = "ready"
    if body.planned_for is not None:
        lr.planned_for = body.planned_for
        lr.meta = {k: v for k, v in (lr.meta or {}).items() if k != "reminded"}
    if body.notes is not None:
        lr.notes = body.notes.strip() or None
    if body.submit_url is not None:
        u = body.submit_url.strip()
        if u and not u.startswith(("https://", "http://")):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "The link must start with https://")
        lr.meta = {**(lr.meta or {}), "submit_url": u or None}
    if body.listing_url is not None:
        u = body.listing_url.strip()
        if u and not u.startswith(("https://", "http://")):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "The listing link must start with https://")
        lr.listing_url = u or None
    if body.status:
        if body.status == "submitted" and lr.status != "submitted":
            lr.submitted_at = datetime.now(UTC)
            audit.record(ctx.session, action="launches.submitted", organization_id=ctx.org_id, actor=ctx.user,
                         entity_type="launch", entity_id=lr.id,
                         summary=f"Submitted {lr.subject} to {p.name if p else lr.platform}", ip=ctx.ip)
        lr.status = body.status
    if body.score is not None or body.comments is not None:
        m = dict(lr.metrics or {})
        if body.score is not None:
            m["score"] = body.score
        if body.comments is not None:
            m["comments"] = body.comments
        m["checked_at"] = datetime.now(UTC).isoformat()
        m["by_hand"] = True
        lr.metrics = m
    if lr.status == "submitted" and lr.listing_url:
        try:
            await launches.refresh_metrics(lr)
        except Exception:  # noqa: BLE001 - numbers are a bonus
            pass
    await ctx.session.commit()
    return launches.out(lr)


@router.post("/{lid}/write")
async def rewrite(lid: uuid.UUID, ctx: Context = Depends(require("content.create"))):
    from app.modules.launches import queue_write

    lr = await _get(ctx, lid)
    lr.status, lr.error = "writing", None
    await queue_write(ctx.session, ctx.org_id, lr.id, ctx.user.id, priority=4)
    await ctx.session.commit()
    return launches.out(lr)


@router.post("/{lid}/refresh")
async def refresh(lid: uuid.UUID, ctx: Context = Depends(require("content.view"))):
    lr = await _get(ctx, lid)
    if not lr.listing_url:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Add the listing's link first.")
    got = await launches.refresh_metrics(lr)
    await ctx.session.commit()
    if got is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This site doesn't share votes and comments publicly: "
                                                         "enter them by hand.")
    return launches.out(lr)


@router.delete("/{lid}", status_code=204)
async def remove(lid: uuid.UUID, ctx: Context = Depends(require("content.create"))):
    lr = await _get(ctx, lid)
    await ctx.session.delete(lr)
    await ctx.session.commit()


# ----------------------------------------------------------------------------- reviews
class ReviewSettings(BaseModel):
    g2_url: str = Field("", max_length=500)
    trustpilot_url: str = Field("", max_length=500)
    domain: str = Field("", max_length=200)


@router.put("/reviews/settings")
async def save_review_settings(body: ReviewSettings, ctx: Context = Depends(require("content.create"))):
    for u in (body.g2_url, body.trustpilot_url):
        if u and not u.startswith("https://"):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Review links must start with https://")
    brand = await offerings.brand_of(ctx.session, fresh=True)
    if brand is None:
        from app.services import content as content_svc

        brand = await content_svc.get_brand(ctx.session, ctx.org_id)
    st = dict(brand.settings or {})
    lsets = dict(st.get("launches") or {})
    lsets["reviews"] = {"g2_url": body.g2_url.strip(), "trustpilot_url": body.trustpilot_url.strip(),
                        "domain": body.domain.strip().removeprefix("https://").removeprefix("www.").strip("/")}
    brand.settings = {**st, "launches": lsets}
    await ctx.session.commit()
    return {**lsets["reviews"], "g2_link": launches.review_link("g2", lsets),
            "trustpilot_link": launches.review_link("trustpilot", lsets)}


@router.get("/reviews/invites")
async def invites(ctx: Context = Depends(require("content.view"))):
    rows = (await ctx.session.scalars(select(ReviewInvite).order_by(ReviewInvite.created_at.desc()).limit(500))).all()
    counts = dict((await ctx.session.execute(select(ReviewInvite.status, func.count()).group_by(ReviewInvite.status))).all())
    return {"items": [{"id": str(r.id), "platform": r.platform, "name": r.name, "email": r.email, "subject": r.subject,
                       "status": r.status, "sent_at": r.sent_at.isoformat() if r.sent_at else None, "error": r.error}
                      for r in rows], "counts": counts}


class Recipient(BaseModel):
    name: str = Field("", max_length=200)
    email: EmailStr


class InviteIn(BaseModel):
    platform: Literal["g2", "trustpilot"]
    recipients: list[Recipient] = Field(..., min_length=1, max_length=50)
    subject: str = Field("", max_length=300)  # which product or offering they use
    message: str = Field(..., min_length=10, max_length=3000)
    email_subject: str = Field("Would you share your experience?", min_length=3, max_length=200)
    sender_id: str | None = None


@router.post("/reviews/invite")
async def invite(body: InviteIn, ctx: Context = Depends(require("content.create"))):
    """Ask real customers for a review (one e-mail each, never the same person twice in 90 days)."""
    import asyncio

    from app.services import mailer
    from app.services.notify import send_email

    st = await _settings(ctx)
    link = launches.review_link(body.platform, st)
    if not link:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Add your review link first (Reviews → Review links).")
    try:
        cfg = await mailer.pick_sender(ctx.session, ctx.org, body.sender_id)
    except mailer.MailError as e:
        raise _bad(e)
    seen = await launches.recently_invited(ctx.session, body.platform, [r.email for r in body.recipients])
    sent = failed = skipped = 0
    for r in body.recipients:
        h = launches.email_hash(r.email)
        if h in seen:
            skipped += 1
            continue
        seen.add(h)
        first = (r.name or "").split(" ")[0] or "there"
        text = body.message.replace("{name}", first).replace("{link}", link)
        if link not in text:
            text += f"\n\n{link}"
        html = f'<p style="white-space:pre-line;color:#334155">{escape(text)}</p>'
        inv = ReviewInvite(organization_id=ctx.org_id, platform=body.platform, name=r.name.strip() or None,
                           email=str(r.email), email_hash=h, subject=body.subject.strip() or None,
                           sent_by=ctx.user.id)
        try:
            await asyncio.wait_for(send_email(cfg, str(r.email), body.email_subject, text, html=html), timeout=30)
            inv.status, inv.sent_at = "sent", datetime.now(UTC)
            sent += 1
        except Exception as e:  # noqa: BLE001 - one bad address never stops the rest
            inv.status, inv.error = "failed", mailer.explain(e)[:500]
            failed += 1
        ctx.session.add(inv)
    audit.record(ctx.session, action="launches.review_invite", organization_id=ctx.org_id, actor=ctx.user,
                 entity_type="review_invite", summary=f"Asked {sent} customer{'s' if sent != 1 else ''} for a "
                 f"{'G2' if body.platform == 'g2' else 'Trustpilot'} review", details={"sent": sent, "failed": failed}, ip=ctx.ip)
    await ctx.session.commit()
    return {"sent": sent, "failed": failed, "skipped": skipped}


class InviteUpdate(BaseModel):
    status: Literal["sent", "reviewed"]


@router.put("/reviews/invites/{iid}")
async def update_invite(iid: uuid.UUID, body: InviteUpdate, ctx: Context = Depends(require("content.create"))):
    r = await ctx.session.get(ReviewInvite, iid)
    if r is None or r.organization_id != ctx.org_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    r.status = body.status
    await ctx.session.commit()
    return {"id": str(r.id), "status": r.status}


@router.post("/reviews/draft")
async def draft_invite(platform: Literal["g2", "trustpilot"], subject: str = "", ctx: Context = Depends(require("content.create"))):
    """A short, honest review request to adapt (no incentives: G2 and Trustpilot forbid paying for reviews)."""
    from app.services.llm import router as llm_router

    site = "G2" if platform == "g2" else "Trustpilot"
    about = subject.strip() or (ctx.org.name if ctx.org else "our work")
    prompt = (f"Write a short, warm, honest e-mail asking an existing customer to review {about} on {site}. "
              "Use {name} for their first name and {link} for the review link. No incentives, no pressure, no "
              "suggestion of what to write or of a rating; say both good and critical feedback help. 70–110 words. "
              'Return JSON: {"subject": "...", "message": "..."}')
    try:
        data = await llm_router.complete_json(ctx.session, "write", prompt, temperature=0.5, max_tokens=500)
    except Exception as e:  # noqa: BLE001
        raise _bad(ValueError(f"The AI couldn't write it now ({str(e)[:150]}). Write your own message."))
    return {"subject": str(data.get("subject") or f"Would you review {about} on {site}?")[:200],
            "message": str(data.get("message") or "")[:3000]}
