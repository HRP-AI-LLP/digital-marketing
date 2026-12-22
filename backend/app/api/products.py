"""My Products API (/products): your products, learned from their demos and marketed by the daily run.

GET    /products                     products with their analysis, profile and post ideas; the share of posts
PUT    /products/settings            {share}: per cent of planned posts about your products
POST   /products                     add a product (the demo password and workspace code are stored encrypted)
PUT    /products/{name}              change it (leave password / workspace empty to keep the saved ones)
DELETE /products/{name}              remove it (its unused post ideas and its profile in company knowledge go too)
POST   /products/{name}/analyse      sign in to the demo, read every screen, write the profile and post ideas
POST   /products/{name}/ideas        more post ideas from the saved profile
DELETE /products/ideas/{id}          drop one post idea

The products are the same list as Brand → Visuals → Product demos (one place for a product's demo).
Passwords and workspace codes are write-only: the API only ever says whether one is saved.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, select

from app.core.crypto import encrypt_json
from app.core.deps import Context, require
from app.models import BrandProfile, KnowledgeDocument, KnowledgeSource, Opportunity
from app.services import audit, demos, media_policy, products
from app.services import content as content_svc
from app.services.jobs import enqueue
from app.services import sanchalan
from app.core.config import get_settings

router = APIRouter(prefix="/products", tags=["products"])

MAX_PRODUCTS = 12
URL_RX = re.compile(r"^https?://[^\s/]+\.[^\s]+")


def _bad(msg: str, code: int = status.HTTP_400_BAD_REQUEST) -> HTTPException:
    return HTTPException(code, msg)


def _url(v: str) -> str:
    v = (v or "").strip()
    if v and not URL_RX.match(v):
        raise ValueError(f"{v} isn't a full web address (start with https://).")
    return v[:500]


class ProductIn(BaseModel):
    product: str = Field(min_length=1, max_length=80)
    notes: str = Field("", max_length=2000)  # what it is, in your words (helps the analysis)
    keywords: list[str] = Field(default_factory=list, max_length=12)
    login_url: str | None = Field(None, max_length=500)  # the demo's sign-in page
    username: str | None = Field(None, max_length=200)
    password: str | None = Field(None, max_length=200)  # write-only; empty keeps the saved one
    workspace: str | None = Field(None, max_length=200)  # organisation / workspace code; write-only
    clear_workspace: bool = False
    # a pre-signed demo link (opening it signs in), instead of or as well as the sign-in form; write-only
    demo_link: str | None = Field(None, max_length=1000)
    clear_demo_link: bool = False
    urls: list[str] = Field(default_factory=list, max_length=6)  # public pages (product page, pricing …)
    explore: bool = True

    @field_validator("login_url")
    @classmethod
    def _login(cls, v: str | None) -> str | None:
        return _url(v or "") or None

    @field_validator("urls")
    @classmethod
    def _urls(cls, v: list[str]) -> list[str]:
        return [u for u in (_url(x) for x in v) if u]


class SettingsIn(BaseModel):
    share: int = Field(ge=0, le=100)


async def _brand(ctx: Context) -> BrandProfile:
    return await content_svc.get_brand(ctx.session, ctx.org_id)


def _find(pol: media_policy.Policy, name: str) -> media_policy.Demo | None:
    return next((d for d in pol.demos if products.key(d.product) == products.key(name)), None)


def _save(b: BrandProfile, pol: media_policy.Policy) -> None:
    b.settings = {**(b.settings or {}), "media": media_policy.to_settings(pol)}


async def _profile(ctx: Context, name: str) -> dict | None:
    from app.models import CompanyEntity

    for e in (await ctx.session.scalars(select(CompanyEntity).where(CompanyEntity.type == "product"))).all():
        if products.key(e.name) == products.key(name) and (e.data or {}).get("demo_profile"):
            return e.data["demo_profile"]
    return None


def _job_error(text: str | None) -> str | None:
    if not text:
        return None
    t = text.split(": ", 1)[1] if text.split(": ", 1)[0].endswith(("Error", "Failed", "Timeout")) else text
    return t[:600]


async def _job_state(ctx: Context, name: str) -> dict | None:
    """What the analysis is really doing: its latest background task (queued, running, waiting to retry, failed)."""
    from app.models import Job

    job = await ctx.session.scalar(select(Job).where(Job.kind == "products.analyse",
                                                      Job.dedupe_key == f"product:{products.key(name)}")
                                   .order_by(Job.created_at.desc()).limit(1))
    if job is None:
        return None
    now = datetime.now(UTC)
    out = {"id": str(job.id), "status": job.status, "progress": job.progress, "attempts": job.attempts,
           "run_after": job.run_after.isoformat() if job.run_after else None, "error": _job_error(job.error)}
    if job.status == "queued" and job.run_after and job.run_after > now + timedelta(seconds=30):
        out["status"] = "waiting"  # retrying later (the AI was busy, or the last try failed)
    return out


async def _out(ctx: Context, b: BrandProfile, d: media_policy.Demo) -> dict:
    st = dict(products.settings_of(b)["state"].get(products.key(d.product)) or {})
    job = await _job_state(ctx, d.product)
    if job is not None and st.get("status") in ("queued", "running", "waiting", None, "new"):
        # the saved state only says an analysis was started: the task itself says how it is going
        if job["status"] == "failed":
            st.update(status="error", error=job["error"] or "The analysis stopped.")
        elif job["status"] == "done":
            st.setdefault("status", "ready")
        elif job["status"] in ("queued", "running", "waiting"):
            st["status"] = job["status"]
            st["progress"] = job["progress"] or (job["error"] if job["status"] == "waiting" else None)
    ideas = await products.product_ideas(ctx.session, d.product)
    items = await demos.assets(ctx.session, d)
    return {
        **d.public(),
        "status": st.get("status") or "new", "error": st.get("error"), "analysed_at": st.get("analysed_at"),
        "progress": st.get("progress"), "retry_at": job["run_after"] if job and job["status"] == "waiting" else None,
        "screens_read": st.get("screens") or 0, "pages": st.get("pages") or [],
        "profile": await _profile(ctx, d.product),
        "ideas": [{"id": str(o.id), "title": o.title, "angle": o.angle, "status": o.status,
                   "module": (o.data or {}).get("module"), "format": (o.data or {}).get("format")}
                  for o in sorted(ideas, key=lambda o: (o.status != "new", int((o.data or {}).get("idx") or 0)))
                  if o.status != "dismissed"],
        "screenshots": sum(1 for a in items if a.kind == "image"),
        "recordings": sum(1 for a in items if a.kind == "video"),
    }


@router.get("")
async def list_products(ctx: Context = Depends(require("content.view"))):
    b = await _brand(ctx)
    pol = media_policy.from_settings(b.settings)
    out = {"share": products.settings_of(b)["share"], "products": [await _out(ctx, b, d) for d in pol.demos]}
    await ctx.session.commit()
    return out


@router.put("/settings")
async def put_settings(body: SettingsIn, ctx: Context = Depends(require("content.create"))):
    b = await _brand(ctx)
    st = dict((b.settings or {}).get("products") or {})
    st["share"] = body.share
    b.settings = {**(b.settings or {}), "products": st}
    audit.record(ctx.session, action="products.settings", organization_id=ctx.org_id, actor=ctx.user, entity_type="brand",
                 entity_id=b.id, summary=f"My Products: {body.share}% of posts about our products", ip=ctx.ip)
    await ctx.session.commit()
    return {"share": body.share}


def _apply(body: ProductIn, prev: media_policy.Demo | None) -> media_policy.Demo:
    """The product with its sign-in; the password and workspace code are encrypted together."""
    login_url, username, secret = (body.login_url or ""), (body.username or "").strip(), ""
    old = prev._secret() if prev is not None and prev.secret else {}
    link = "" if body.clear_demo_link else ((body.demo_link or "").strip() or old.get("link") or "")
    if link and not URL_RX.match(link):
        raise _bad(f"{body.product}: the demo link must be a full web address (https://…).")
    password = workspace = ""
    if login_url:
        password = body.password or old.get("password") or ""
        workspace = "" if body.clear_workspace else ((body.workspace or "").strip() or old.get("workspace") or "")
        if not link and (not username or not password):
            raise _bad(f"{body.product}: enter the demo account's username and password (or a demo link), or leave the "
                       "sign-in page empty.")
    elif not body.urls and not link:
        raise _bad(f"{body.product}: add the demo's sign-in page, a demo link, or at least one web page about it.")
    data = {k: v for k, v in (("password", password), ("workspace", workspace), ("link", link)) if v}
    secret = (encrypt_json(data) or "") if data else ""
    return media_policy.Demo(
        product=body.product.strip(), keywords=[k.strip()[:60] for k in body.keywords if k.strip()],
        urls=body.urls, asset_ids=prev.asset_ids if prev else [], login_url=login_url, username=username, secret=secret,
        explore=body.explore, notes=body.notes.strip())


async def _queue_analysis(ctx: Context, name: str):
    b = await _brand(ctx)
    products.set_state(b, name, status="queued", error=None)
    job = await enqueue(ctx.session, "products.analyse", ctx.org_id, {"product": name},
                        dedupe_key=f"product:{products.key(name)}", created_by=ctx.user.id)
    if job.status == "queued" and job.run_after and job.run_after > datetime.now(UTC):
        job.run_after = datetime.now(UTC)  # "Analyse" again: a task waiting to retry runs now
    return job


@router.post("", status_code=201)
async def add_product(body: ProductIn, ctx: Context = Depends(require("content.create"))):
    b = await _brand(ctx)
    pol = media_policy.from_settings(b.settings)
    if _find(pol, body.product):
        raise _bad(f"{body.product} is already in My Products.", 409)
    if len(pol.demos) >= MAX_PRODUCTS:
        raise _bad(f"Up to {MAX_PRODUCTS} products.")
    d = _apply(body, None)
    pol.demos.append(d)
    _save(b, pol)
    audit.record(ctx.session, action="products.add", organization_id=ctx.org_id, actor=ctx.user, entity_type="brand",
                 entity_id=b.id, summary=f"My Products: added {d.product}", ip=ctx.ip)
    job = await _queue_analysis(ctx, d.product)
    await ctx.session.commit()
    return {**await _out(ctx, b, d), "job_id": job.id}


class ImportIn(BaseModel):
    workspace: str = Field(min_length=2, max_length=40)  # SanchalanOS workspace slug (x-tenant)
    base_url: str | None = Field(None, max_length=300)   # optional override of the default SanchalanOS URL


@router.post("/import/sanchalan")
async def import_from_sanchalan(body: ImportIn, ctx: Context = Depends(require("content.create"))):
    """Import published products from a SanchalanOS workspace's showcase into My Products (upsert),
    then queue the usual analysis so content ideas are generated. No manual re-entry."""
    base = (body.base_url or get_settings().sanchalan_base_url)
    items = await sanchalan.fetch_showcase_products(base, body.workspace)
    if not items:
        return {"imported": 0, "updated": 0, "found": 0}
    b = await _brand(ctx)
    pol = media_policy.from_settings(b.settings)
    imported = updated = 0
    touched: list[str] = []
    for it in items:
        name = str(it.get("name") or "").strip()[:80]
        if not name:
            continue
        urls = [u for u in [it.get("prod_url"), it.get("demo_url")] if isinstance(u, str) and u.strip()][:6]
        if not urls:
            continue  # a product needs at least one public page; demo logins are not imported
        notes = str(it.get("summary") or it.get("tagline") or "")[:2000]
        kws = [str(k).strip()[:60] for k in (it.get("tech_stack") or []) if str(k).strip()][:12]
        existing = _find(pol, name)
        demo = media_policy.Demo(  # an existing product keeps its demo sign-in, keywords and notes it already has
            product=existing.product if existing else name, keywords=(existing.keywords if existing and existing.keywords else kws),
            urls=urls, asset_ids=existing.asset_ids if existing else [],
            login_url=existing.login_url if existing else "", username=existing.username if existing else "",
            secret=existing.secret if existing else "", explore=existing.explore if existing else True,
            notes=(existing.notes if existing and existing.notes else notes))
        if existing:
            pol.demos = [demo if products.key(d.product) == products.key(name) else d for d in pol.demos]
            updated += 1
        else:
            if len(pol.demos) >= MAX_PRODUCTS:
                break
            pol.demos.append(demo)
            imported += 1
        touched.append(name)
    _save(b, pol)
    audit.record(ctx.session, action="products.import", organization_id=ctx.org_id, actor=ctx.user,
                 entity_type="brand", entity_id=b.id,
                 summary=f"My Products: imported {imported}, updated {updated} from SanchalanOS showcase", ip=ctx.ip)
    for name in touched:
        await _queue_analysis(ctx, name)
    await ctx.session.commit()
    return {"imported": imported, "updated": updated, "found": len(items)}


@router.put("/{name}")
async def update_product(name: str, body: ProductIn, ctx: Context = Depends(require("content.create"))):
    b = await _brand(ctx)
    pol = media_policy.from_settings(b.settings)
    prev = _find(pol, name)
    if prev is None:
        raise _bad("Product not found.", 404)
    other = _find(pol, body.product)
    if other is not None and other is not prev:
        raise _bad(f"{body.product} is already in My Products.", 409)
    d = _apply(body, prev)
    pol.demos[pol.demos.index(prev)] = d
    if products.key(d.product) != products.key(prev.product):  # renamed: its ideas and state follow
        for o in await products.product_ideas(ctx.session, prev.product):
            o.data = {**(o.data or {}), "product": d.product}
        st = dict((b.settings or {}).get("products") or {})
        state = dict(st.get("state") or {})
        if products.key(prev.product) in state:
            state[products.key(d.product)] = state.pop(products.key(prev.product))
        st["state"] = state
        b.settings = {**(b.settings or {}), "products": st}
    _save(b, pol)
    audit.record(ctx.session, action="products.update", organization_id=ctx.org_id, actor=ctx.user, entity_type="brand",
                 entity_id=b.id, summary=f"My Products: changed {d.product}", ip=ctx.ip)
    changed = (prev.login_url, prev.username, prev.secret, prev.urls, prev.notes, prev.explore) != \
              (d.login_url, d.username, d.secret, d.urls, d.notes, d.explore)
    job = await _queue_analysis(ctx, d.product) if changed else None
    await ctx.session.commit()
    return {**await _out(ctx, b, d), "job_id": job.id if job else None}


@router.delete("/{name}", status_code=204)
async def delete_product(name: str, ctx: Context = Depends(require("content.create"))):
    b = await _brand(ctx)
    pol = media_policy.from_settings(b.settings)
    d = _find(pol, name)
    if d is None:
        raise _bad("Product not found.", 404)
    pol.demos.remove(d)
    _save(b, pol)
    for o in await products.product_ideas(ctx.session, d.product):
        if o.status == "new":
            await ctx.session.delete(o)
    for s in (await ctx.session.scalars(select(KnowledgeSource).where(KnowledgeSource.kind == products.SOURCE))).all():
        if products.key((s.meta or {}).get("product") or s.title) == products.key(d.product):
            await ctx.session.execute(delete(KnowledgeDocument).where(KnowledgeDocument.source_id == s.id))
            await ctx.session.delete(s)
    st = dict((b.settings or {}).get("products") or {})
    st["state"] = {k: v for k, v in (st.get("state") or {}).items() if k != products.key(d.product)}
    b.settings = {**(b.settings or {}), "products": st}
    audit.record(ctx.session, action="products.delete", organization_id=ctx.org_id, actor=ctx.user, entity_type="brand",
                 entity_id=b.id, summary=f"My Products: removed {d.product}", ip=ctx.ip)
    await ctx.session.commit()


@router.post("/{name}/analyse", status_code=202)
async def analyse(name: str, ctx: Context = Depends(require("content.create"))):
    b = await _brand(ctx)
    d = _find(media_policy.from_settings(b.settings), name)
    if d is None:
        raise _bad("Product not found.", 404)
    job = await _queue_analysis(ctx, d.product)
    await ctx.session.commit()
    return {"job_id": job.id, "message": f"Analysing {d.product}: signing in and reading every screen takes a few minutes."}


@router.post("/{name}/ideas", status_code=202)
async def more_ideas(name: str, ctx: Context = Depends(require("content.create"))):
    b = await _brand(ctx)
    d = _find(media_policy.from_settings(b.settings), name)
    if d is None:
        raise _bad("Product not found.", 404)
    if not await _profile(ctx, d.product):
        raise _bad(f"Analyse {d.product} first.")
    job = await enqueue(ctx.session, "products.ideas", ctx.org_id, {"product": d.product},
                        dedupe_key=f"product-ideas:{products.key(d.product)}", created_by=ctx.user.id)
    await ctx.session.commit()
    return {"job_id": job.id, "message": f"Writing new post ideas for {d.product}…"}


@router.delete("/ideas/{oid}", status_code=204)
async def drop_idea(oid: uuid.UUID, ctx: Context = Depends(require("content.create"))):
    o = await ctx.session.scalar(select(Opportunity).where(Opportunity.id == oid, Opportunity.source == products.SOURCE))
    if o is None:
        raise _bad("Idea not found.", 404)
    o.status = "dismissed"
    await ctx.session.commit()
