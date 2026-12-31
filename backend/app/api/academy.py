"""Academy API (/academy): free IT courses made lesson by lesson, by hand.

GET  /academy/catalog                    course ideas by group, languages, formats, accounts that fit each format
GET  /academy/courses                    courses with progress
POST /academy/courses                    create (and plan its outline in the background)
GET/PATCH/DELETE /academy/courses/{id}
POST /academy/courses/{id}/outline       plan the outline again (AI)
POST /academy/courses/{id}/lessons/{n}   make lesson n: its posts are written as drafts to review and publish
GET  /academy/courses/{id}/lessons/{n}   the posts made for lesson n
POST /academy/courses/{id}/challenges    make this month's challenge (AI) and its draft posts
POST /academy/courses/{id}/challenges/{month}/solution   the draft posts with that challenge's solution
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.deps import Context, require
from app.models import Course, Post, SocialAccount
from app.models.identity import Organization
from app.services import academy, audit
from app.services.jobs import enqueue

router = APIRouter(prefix="/academy", tags=["academy"])

LEVELS = ("beginner", "intermediate", "advanced")


def _bad(msg: str, code: int = status.HTTP_400_BAD_REQUEST) -> HTTPException:
    return HTTPException(code, msg)


async def _course(ctx: Context, cid: uuid.UUID) -> Course:
    c = await ctx.session.get(Course, cid)
    if c is None:
        raise _bad("Course not found.", 404)
    return c


async def _post_counts(ctx: Context, cids: list[uuid.UUID]) -> dict[str, dict[str, dict[str, int]]]:
    """course id → lesson n → status → count."""
    if not cids:
        return {}
    ids = {str(c) for c in cids}
    rows = (await ctx.session.execute(select(Post.meta, Post.status).where(Post.meta["course_id"].as_string().in_(ids)))).all()
    out: dict[str, dict[str, dict[str, int]]] = {}
    for meta, st in rows:
        m = meta or {}
        d = out.setdefault(str(m.get("course_id")), {}).setdefault(str(m.get("lesson")), {})
        d[st] = d.get(st, 0) + 1
    return out


def _out(c: Course, counts: dict | None = None, full: bool = False, page_url: str | None = None) -> dict:
    items = academy.lessons(c)
    st = c.settings or {}
    made = st.get("made") or {}
    counts = counts or {}
    published = sum(1 for n in made if (counts.get(n) or {}).get("published"))
    d = {"id": str(c.id), "title": c.title, "catalog_id": c.catalog_id, "topic": c.topic, "audience": c.audience,
         "level": c.level, "status": c.status, "languages": c.languages or [], "formats": c.formats or {},
         "account_ids": c.account_ids or {}, "next_lesson": c.next_lesson, "lessons_total": len(items),
         "modules_total": len((c.outline or {}).get("modules") or []), "lessons_made": len(made),
         "lessons_published": published, "outline_status": st.get("outline_status"), "outline_error": st.get("outline_error"),
         "created_at": c.created_at.isoformat() if c.created_at else None}
    if full:
        d["outline"] = c.outline or {"modules": []}
        d["story"] = (c.outline or {}).get("story")
        d["public_page"] = academy.public_page_on(c)
        d["voice_profile"] = st.get("voice_profile") or "default"
        d["playlists_off"] = bool(st.get("playlists_off"))
        d["auto_publish"] = academy.auto_publish_on(c)
        d["playlist_error"] = st.get("playlist_error")
        d["playlists"] = [{"key": k, "url": v.get("url"), "count": len(v.get("items") or {}),
                           "lang": k.split(":")[1] if k.count(":") == 2 else "en",
                           "format": k.split(":")[2] if k.count(":") == 2 else "lesson"}
                          for k, v in (st.get("playlists") or {}).items() if v.get("id")]
        d["page_url"] = page_url
        d["challenges"] = [{k: ch.get(k) for k in ("month", "title", "task", "post_ids", "solution_post_ids")}
                           for _, ch in sorted((st.get("challenges") or {}).items(), reverse=True)]
        d["lessons"] = [{**x, "made_at": made.get(str(x["n"])), "posts": counts.get(str(x["n"])) or {}} for x in items]
    return d


@router.get("/catalog")
async def catalog(ctx: Context = Depends(require("content.view"))):
    accounts = (await ctx.session.scalars(select(SocialAccount).order_by(SocialAccount.platform, SocialAccount.name))).all()
    acc = [{"id": str(a.id), "platform": a.platform, "name": a.name or a.handle or a.platform, "status": a.status,
            "formats": [f for f in academy.FORMATS if academy.account_fits(f, a.platform)]} for a in accounts]
    return {"groups": [{"name": g, "items": [{"id": i, "title": t, "topic": s} for i, t, s in items]}
                       for g, items in academy.CATALOG.items()],
            "languages": [{"id": k, "name": v["name"], "voice": v["voice"]} for k, v in academy.LANGS.items()],
            "formats": [{"id": k, "label": v["label"], "youtube_only": academy.format_platforms(k) is not None}
                        for k, v in academy.FORMATS.items()],
            "levels": list(LEVELS), "accounts": acc}


class CourseIn(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    catalog_id: str | None = Field(None, max_length=60)
    topic: str = Field("", max_length=2000)
    audience: str = Field("", max_length=300)
    level: str = "beginner"
    languages: list[str] = Field(default_factory=lambda: ["en", "hi"])
    formats: dict[str, bool] = Field(default_factory=lambda: {"short": True, "lesson": True, "carousel": True})
    account_ids: dict[str, list[str]] = Field(default_factory=dict)


class CoursePatch(BaseModel):
    title: str | None = Field(None, min_length=2, max_length=200)
    topic: str | None = Field(None, max_length=2000)
    audience: str | None = Field(None, max_length=300)
    level: str | None = None
    languages: list[str] | None = None
    formats: dict[str, bool] | None = None
    account_ids: dict[str, list[str]] | None = None
    outline: dict | None = None
    next_lesson: int | None = Field(None, ge=1)
    status: str | None = None
    public_page: bool | None = None
    voice_profile: str | None = Field(None, max_length=40)  # a voice id | "standard" | "default"
    playlists_off: bool | None = None
    auto_publish: bool | None = None


async def _clean_accounts(ctx: Context, raw: dict[str, list[str]]) -> dict[str, list[str]]:
    accounts = {str(a.id): a for a in (await ctx.session.scalars(select(SocialAccount))).all()}
    out: dict[str, list[str]] = {}
    for fmt, ids in (raw or {}).items():
        if fmt not in academy.FORMATS:
            continue
        good = [i for i in dict.fromkeys(ids or []) if i in accounts and academy.account_fits(fmt, accounts[i].platform)]
        out[fmt] = good
    return out


def _check(level: str | None, languages: list[str] | None, formats: dict | None) -> None:
    if level is not None and level not in LEVELS:
        raise _bad("Level must be beginner, intermediate or advanced.")
    if languages is not None and (not languages or any(x not in academy.LANGS for x in languages)):
        raise _bad("Choose English, Hindi or both.")
    if formats is not None and (any(k not in academy.FORMATS for k in formats) or not any(formats.values())):
        raise _bad("Choose at least one format.")


@router.get("/courses")
async def list_courses(ctx: Context = Depends(require("content.view"))):
    courses = list((await ctx.session.scalars(select(Course).order_by(Course.created_at.desc()))).all())
    counts = await _post_counts(ctx, [c.id for c in courses])
    return {"items": [_out(c, counts.get(str(c.id))) for c in courses]}


@router.post("/courses", status_code=201)
async def create_course(body: CourseIn, ctx: Context = Depends(require("content.create"))):
    _check(body.level, body.languages, body.formats)
    topic = body.topic.strip()
    if not topic and body.catalog_id in academy.CATALOG_BY_ID:
        topic = academy.CATALOG_BY_ID[body.catalog_id][2]
    c = Course(id=uuid.uuid4(), organization_id=ctx.org_id, title=body.title.strip(), catalog_id=body.catalog_id,
               topic=topic, audience=body.audience.strip(), level=body.level, status="draft",
               languages=list(dict.fromkeys(body.languages)), formats={k: bool(v) for k, v in body.formats.items()},
               account_ids=await _clean_accounts(ctx, body.account_ids), outline={}, next_lesson=1,
               settings={"outline_status": "writing"})
    ctx.session.add(c)
    await ctx.session.flush()
    await enqueue(ctx.session, "academy.outline", ctx.org_id, {"course_id": str(c.id)}, dedupe_key=f"outline:{c.id}",
                  created_by=ctx.user.id)
    audit.record(ctx.session, action="academy.course_created", organization_id=ctx.org_id, actor=ctx.user,
                 entity_type="course", entity_id=c.id, summary=f"Created the course “{c.title}”", ip=ctx.ip)
    await ctx.session.commit()
    return _out(c, {}, full=True)


async def _page_url(ctx: Context, c: Course) -> str:
    """The public course page's address (gives the course its stable slug the first time)."""
    had = bool((c.settings or {}).get("slug"))
    org = await ctx.session.get(Organization, ctx.org_id)
    url = academy.course_url(org.slug if org else "org", c)
    if not had:
        await ctx.session.commit()
    return url


@router.get("/courses/{cid}")
async def get_course(cid: uuid.UUID, ctx: Context = Depends(require("content.view"))):
    c = await _course(ctx, cid)
    counts = await _post_counts(ctx, [c.id])
    return _out(c, counts.get(str(c.id)), full=True, page_url=await _page_url(ctx, c))


@router.patch("/courses/{cid}")
async def update_course(cid: uuid.UUID, body: CoursePatch, ctx: Context = Depends(require("content.create"))):
    c = await _course(ctx, cid)
    _check(body.level, body.languages, body.formats)
    for f in ("title", "topic", "audience", "level", "next_lesson"):
        v = getattr(body, f)
        if v is not None:
            setattr(c, f, v.strip() if isinstance(v, str) else v)
    if body.languages is not None:
        c.languages = list(dict.fromkeys(body.languages))
    if body.formats is not None:
        c.formats = {k: bool(v) for k, v in body.formats.items()}
    if body.account_ids is not None:
        c.account_ids = await _clean_accounts(ctx, body.account_ids)
    if body.outline is not None:
        outline = academy.clean_outline(body.outline)
        if not outline["modules"]:
            raise _bad("The outline needs at least one module with a lesson.")
        if "story" not in outline and (c.outline or {}).get("story") and "story" not in body.outline:
            outline["story"] = c.outline["story"]  # an edit of the lessons keeps the running example
        c.outline = outline
    if body.public_page is not None:
        c.settings = {**(c.settings or {}), "public_page": bool(body.public_page)}
    if body.voice_profile is not None:
        v = body.voice_profile
        if v not in ("standard", "default"):
            from app.models import VoiceProfile

            try:
                ok = await ctx.session.get(VoiceProfile, uuid.UUID(v)) is not None
            except ValueError:
                ok = False
            if not ok:
                raise _bad("That voice doesn't exist.")
        st = dict(c.settings or {})
        if v == "default":
            st.pop("voice_profile", None)
        else:
            st["voice_profile"] = v
        c.settings = st
    if body.playlists_off is not None:
        c.settings = {**(c.settings or {}), "playlists_off": bool(body.playlists_off)}
    if body.auto_publish is not None:
        if body.auto_publish and "content.approve" not in ctx.permissions:
            raise _bad("Publishing without review needs the permission to approve posts.", 403)
        c.settings = {**(c.settings or {}), "auto_publish": bool(body.auto_publish)}
    if body.status is not None:
        if body.status not in ("active", "done"):
            raise _bad("Status must be active or done.")
        c.status = body.status
    await ctx.session.commit()
    counts = await _post_counts(ctx, [c.id])
    return _out(c, counts.get(str(c.id)), full=True, page_url=await _page_url(ctx, c))


@router.delete("/courses/{cid}", status_code=204)
async def delete_course(cid: uuid.UUID, ctx: Context = Depends(require("content.create"))):
    c = await _course(ctx, cid)
    audit.record(ctx.session, action="academy.course_deleted", organization_id=ctx.org_id, actor=ctx.user,
                 entity_type="course", entity_id=c.id, summary=f"Deleted the course “{c.title}”", ip=ctx.ip)
    await ctx.session.delete(c)  # posts already made stay in Posts
    await ctx.session.commit()


@router.post("/courses/{cid}/outline")
async def replan_outline(cid: uuid.UUID, ctx: Context = Depends(require("content.create"))):
    c = await _course(ctx, cid)
    c.settings = {**(c.settings or {}), "outline_status": "writing", "outline_error": None}
    job = await enqueue(ctx.session, "academy.outline", ctx.org_id, {"course_id": str(c.id)},
                        dedupe_key=f"outline:{c.id}:{uuid.uuid4().hex[:8]}", created_by=ctx.user.id)
    await ctx.session.commit()
    return {"job_id": str(job.id), "outline_status": "writing"}


class MakeIn(BaseModel):
    formats: list[str] | None = None
    languages: list[str] | None = None


@router.post("/courses/{cid}/lessons/{n}")
async def make_lesson(cid: uuid.UUID, n: int, body: MakeIn | None = None, ctx: Context = Depends(require("content.create"))):
    c = await _course(ctx, cid)
    body = body or MakeIn()
    if body.formats is not None and any(f not in academy.FORMATS for f in body.formats):
        raise _bad("Unknown format.")
    if body.languages is not None and any(x not in academy.LANGS for x in body.languages):
        raise _bad("Unknown language.")
    try:
        posts = await academy.make_lesson(ctx.session, c, n, formats=body.formats, languages=body.languages)
    except academy.AcademyError as e:
        raise _bad(str(e)) from None
    audit.record(ctx.session, action="academy.lesson_made", organization_id=ctx.org_id, actor=ctx.user,
                 entity_type="course", entity_id=c.id, summary=f"Made lesson {n} of “{c.title}” ({len(posts)} posts)", ip=ctx.ip)
    await ctx.session.commit()
    return {"lesson": n, "post_ids": [str(p.id) for p in posts], "count": len(posts), "next_lesson": c.next_lesson}


@router.post("/courses/{cid}/finish")
async def finish_course(cid: uuid.UUID, ctx: Context = Depends(require("content.approve"))):
    """Finish and publish everything made for the course (once per lesson × format × account × language)."""
    c = await _course(ctx, cid)
    out = await academy.finish_course(ctx.session, c, ctx.user)
    audit.record(ctx.session, action="academy.course_finished", organization_id=ctx.org_id, actor=ctx.user,
                 entity_type="course", entity_id=c.id, ip=ctx.ip,
                 summary=f"Finish and publish “{c.title}”: {out['approved']} approved, {out['restarted']} restarted, "
                         f"{out['duplicates_removed']} duplicates set aside")
    await ctx.session.commit()
    return out


@router.get("/courses/{cid}/lessons/{n}")
async def lesson_posts(cid: uuid.UUID, n: int, ctx: Context = Depends(require("content.view"))):
    c = await _course(ctx, cid)
    info = academy.lesson(c, n)
    if info is None:
        raise _bad(f"This course has no lesson {n}.", 404)
    rows = (await ctx.session.scalars(select(Post).where(Post.meta["course_id"].as_string() == str(c.id))
                                      .order_by(Post.created_at))).all()
    posts = [p for p in rows if str((p.meta or {}).get("lesson")) == str(n)]
    return {"lesson": info, "posts": [{"id": str(p.id), "platform": p.platform, "status": p.status, "post_type": p.post_type,
                                       "format": (p.meta or {}).get("course_format"), "lang": (p.meta or {}).get("lang"),
                                       "title": p.title, "error": p.error, "scheduled_at": p.scheduled_at.isoformat() if p.scheduled_at else None,
                                       "published_at": p.published_at.isoformat() if getattr(p, "published_at", None) else None}
                                      for p in posts]}


# ============================================================================ monthly challenges (by hand)
async def _challenge_posts(ctx: Context, c: Course, ch: dict, *, solution: bool) -> list[Post]:
    """Draft text posts, one per account the course posts to that takes text (YouTube-only accounts are skipped)."""
    from app.services.platforms import supported_types

    ids = list(dict.fromkeys(i for v in (c.account_ids or {}).values() for i in (v or [])))
    accounts = [a for a in (await ctx.session.scalars(select(SocialAccount))).all() if str(a.id) in ids]
    org = await ctx.session.get(Organization, ctx.org_id)
    url = academy.course_url(org.slug, c) if org is not None and academy.public_page_on(c) else None
    text = academy.challenge_text(c, ch, solution=solution, url=url)
    title = ("Solution: " if solution else "Challenge: ") + ch["title"]
    out = []
    for a in accounts:
        if "text" not in supported_types(a.platform):
            continue
        p = Post(id=uuid.uuid4(), organization_id=ctx.org_id, social_account_id=a.id, platform=a.platform, status="draft",
                 mode="manual", post_type="text", topic=title, title=title, text=text, hashtags=["LearnWithHRPAI"],
                 media_ids=[], qa={}, created_by=ctx.user.id,
                 meta={"course_id": str(c.id), "course_title": c.title, "challenge_month": ch["month"],
                       "challenge_solution": solution, "post_type_fixed": True})
        ctx.session.add(p)
        out.append(p)
    if not out:
        raise _bad("None of this course's accounts takes text posts. Choose a LinkedIn, X, Facebook or similar "
                   "account for one of the formats first.")
    return out


class ChallengeIn(BaseModel):
    month: str | None = Field(None, pattern=r"^\d{4}-\d{2}$")


@router.post("/courses/{cid}/challenges")
async def make_challenge(cid: uuid.UUID, body: ChallengeIn | None = None, ctx: Context = Depends(require("content.create"))):
    c = await _course(ctx, cid)
    if not (c.outline or {}).get("modules"):
        raise _bad("The course needs its outline first.")
    month = (body.month if body and body.month else None) or datetime.now(UTC).strftime("%Y-%m")
    try:
        ch = await academy.make_challenge(ctx.session, c, month)
    except academy.AcademyError as e:
        raise _bad(str(e)) from None
    posts = await _challenge_posts(ctx, c, ch, solution=False)
    ch["post_ids"] = [str(p.id) for p in posts]
    st = dict(c.settings or {})
    st["challenges"] = {**(st.get("challenges") or {}), month: ch}
    c.settings = st
    audit.record(ctx.session, action="academy.challenge_made", organization_id=ctx.org_id, actor=ctx.user,
                 entity_type="course", entity_id=c.id, summary=f"Made the {month} challenge for “{c.title}”", ip=ctx.ip)
    await ctx.session.commit()
    return {"month": month, "title": ch["title"], "task": ch["task"], "post_ids": ch["post_ids"]}


@router.post("/courses/{cid}/challenges/{month}/solution")
async def post_challenge_solution(cid: uuid.UUID, month: str, ctx: Context = Depends(require("content.create"))):
    c = await _course(ctx, cid)
    ch = ((c.settings or {}).get("challenges") or {}).get(month)
    if not ch:
        raise _bad("No challenge for that month.", 404)
    if not ch.get("solution"):
        raise _bad("This challenge has no solution written.")
    posts = await _challenge_posts(ctx, c, ch, solution=True)
    ch = {**ch, "solution_post_ids": [str(p.id) for p in posts]}
    st = dict(c.settings or {})
    st["challenges"] = {**(st.get("challenges") or {}), month: ch}
    c.settings = st
    await ctx.session.commit()
    return {"month": month, "post_ids": ch["solution_post_ids"]}


@router.post("/courses/{cid}/link-in-bio")
async def add_to_link_in_bio(cid: uuid.UUID, ctx: Context = Depends(require("linkinbio.manage"))):
    """Put the public course page on the organization's link-in-bio page (once)."""
    from app.models.networks import LinkPage
    from app.services import linkinbio as lib

    c = await _course(ctx, cid)
    if not academy.public_page_on(c):
        raise _bad("Turn the public course page on first.")
    page = await ctx.session.scalar(select(LinkPage))
    if page is None:
        raise _bad("Set up your Link in bio page first (Link in bio in the menu).")
    url = await _page_url(ctx, c)
    links = list(page.links or [])
    if any((x or {}).get("url") == url for x in links):
        return {"added": False, "url": url}
    if len(links) >= lib.MAX_LINKS:
        raise _bad("Your Link in bio page is full. Remove a link first.")
    links.insert(0, {"id": str(uuid.uuid4()), "title": f"Free course: {c.title}"[:100], "url": url, "icon": "🎓",
                     "thumbnail_asset_id": None, "highlight": True, "enabled": True})
    page.links = links
    await ctx.session.commit()
    return {"added": True, "url": url}


@router.post("/courses/{cid}/playlists/sync")
async def sync_playlists(cid: uuid.UUID, ctx: Context = Depends(require("content.create"))):
    """Put every published lesson video into the course's YouTube playlists, in lesson order."""
    from app.services.social import google, youtube_playlists
    from app.services.social.common import PublishError

    c = await _course(ctx, cid)
    try:
        tok = await google._token(ctx.session)
    except PublishError as e:
        raise _bad(str(e)) from None
    out = await youtube_playlists.sync_course(ctx.session, tok, c)
    await ctx.session.commit()
    return out
