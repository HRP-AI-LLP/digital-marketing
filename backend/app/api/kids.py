"""Kids Social API: series, episodes, the child-safety check, the videos and the kids channels.

Everything here needs a kids.* permission, so a "Kids content manager" runs Kids Social without access to the rest of
the studio. Posts made here only go to the kids channels (see services/kids.publish_guard)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.deps import Context, require
from app.models import KidsEpisode, KidsSeries, Post, SocialAccount
from app.services import audit, kids
from app.services.jobs import enqueue

router = APIRouter(prefix="/kids", tags=["kids"])


def _bad(msg: str, code: int = status.HTTP_400_BAD_REQUEST) -> HTTPException:
    return HTTPException(code, msg)


async def _series(ctx: Context, sid: uuid.UUID) -> KidsSeries:
    s = await ctx.session.get(KidsSeries, sid)
    if s is None:
        raise _bad("Series not found.", status.HTTP_404_NOT_FOUND)
    return s


async def _episode(ctx: Context, sid: uuid.UUID, eid: uuid.UUID) -> tuple[KidsSeries, KidsEpisode]:
    s = await _series(ctx, sid)
    e = await ctx.session.get(KidsEpisode, eid)
    if e is None or e.series_id != s.id:
        raise _bad("Episode not found.", status.HTTP_404_NOT_FOUND)
    return s, e


def _account_out(a: SocialAccount) -> dict:
    return {"id": str(a.id), "platform": a.platform, "name": a.name, "handle": a.handle, "status": a.status,
            "avatar_url": a.avatar_url, "profile_url": a.profile_url}


def _series_out(s: KidsSeries, counts: dict | None = None) -> dict:
    st = s.settings or {}
    return {"id": str(s.id), "title": s.title, "kind": s.kind, "age_band": s.age_band, "description": s.description,
            "languages": s.languages, "formats": s.formats, "account_ids": s.account_ids, "characters": s.characters,
            "status": s.status, "auto_publish": bool(st.get("auto_publish")), "motion": st.get("motion") or "stills",
            "voice_profile": st.get("voice_profile"), "channel_name": st.get("channel_name"),
            "hindi_singing": bool(st.get("hindi_singing")), "music": st.get("music") or "on",
            "created_at": s.created_at, **({"episodes": counts} if counts is not None else {})}


# ------------------------------------------------------------------ catalog and channels
@router.get("/catalog")
async def catalog(ctx: Context = Depends(require("kids.view"))):
    return {"kinds": [{"id": k, **v} for k, v in kids.KINDS.items()],
            "age_bands": [{"id": k, "label": v} for k, v in kids.AGE_BANDS.items()],
            "languages": [{"id": k, **v} for k, v in kids.LANGS.items()],
            "platforms": list(kids.KID_PLATFORMS)}


@router.get("/channels")
async def channels(ctx: Context = Depends(require("kids.view"))):
    """The kids channels (connected from here) and the studio's voices, for the series settings."""
    from app.models import VoiceProfile

    accs = await kids.kids_accounts(ctx.session)
    voices = (await ctx.session.scalars(select(VoiceProfile))).all()
    return {"accounts": [_account_out(a) for a in accs],
            "voices": [{"id": str(v.id), "name": v.name} for v in voices if v.status == "ready"]}


class ConnectIn(BaseModel):
    provider: str = Field(pattern="^(google|meta)$")


@router.post("/channels/connect")
async def connect(body: ConnectIn, ctx: Context = Depends(require("kids.manage"))):
    """Sign in to the kids Google (YouTube) or Meta (Instagram, Facebook) account. What it connects belongs to Kids
    Social: a separate Google account is added next to the studio's own, never replacing it."""
    from app.api.social import start_oauth

    opts = {"kids": True}
    if body.provider == "google":
        opts["enable_replies"] = True  # the full YouTube permission: also lets the app replace or delete a video
    return await start_oauth(ctx, body.provider, opts, return_to="/kids")


@router.delete("/channels/{aid}", status_code=204)
async def remove_channel(aid: uuid.UUID, ctx: Context = Depends(require("kids.manage"))):
    a = await ctx.session.get(SocialAccount, aid)
    if a is None or not kids.is_kids_account(a):
        raise _bad("That isn't a Kids Social channel.", status.HTTP_404_NOT_FOUND)
    a.status = "removed"
    audit.record(ctx.session, action="kids.channel_removed", organization_id=ctx.org_id, actor=ctx.user,
                 entity_type="social_account", entity_id=a.id, ip=ctx.ip, summary=f"Removed kids channel {a.name}")
    await ctx.session.commit()


# ------------------------------------------------------------------ series
class SeriesIn(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    kind: str = Field("story", pattern="^(story|rhyme|song|lullaby|learning)$")
    age_band: str = Field("4-7", pattern="^(2-4|4-7|7-12)$")
    description: str = Field("", max_length=2000)
    languages: list[str] = ["en", "hi"]
    formats: dict = {"video": True, "short": True}
    account_ids: dict = {}
    characters: list[dict] = []


class SeriesPatch(BaseModel):
    title: str | None = Field(None, min_length=2, max_length=200)
    description: str | None = Field(None, max_length=2000)
    age_band: str | None = Field(None, pattern="^(2-4|4-7|7-12)$")
    languages: list[str] | None = None
    formats: dict | None = None
    account_ids: dict | None = None
    characters: list[dict] | None = None
    status: str | None = Field(None, pattern="^(active|paused)$")
    auto_publish: bool | None = None
    motion: str | None = Field(None, pattern="^(stills|ai_clips)$")
    voice_profile: str | None = Field(None, max_length=60)
    channel_name: str | None = Field(None, max_length=80)
    hindi_singing: bool | None = None
    music: str | None = Field(None, pattern="^(on|none)$")


async def _clean(ctx: Context, body) -> tuple[list[str], dict, dict, list[dict]]:
    langs = [x for x in (body.languages or []) if x in kids.LANGS] or ["en"]
    formats = {f: bool((body.formats or {}).get(f)) for f in kids.FORMATS}
    ok = {str(a.id) for a in await kids.kids_accounts(ctx.session)}
    accounts = {f: [str(x) for x in ((body.account_ids or {}).get(f) or []) if str(x) in ok] for f in kids.FORMATS}
    chars = []
    for c in (body.characters or [])[:6]:
        if not isinstance(c, dict) or not str(c.get("name") or "").strip():
            continue
        row = {k: str(c.get(k) or "")[:300] for k in ("name", "look", "personality")}
        if kids.rule_problems(" ".join(row.values())):
            raise _bad(f"The character “{row['name']}” isn't suitable (it looks borrowed or unsafe for children).")
        chars.append(row)
    return langs, formats, accounts, chars


@router.get("/series")
async def list_series(ctx: Context = Depends(require("kids.view"))):
    rows = (await ctx.session.scalars(select(KidsSeries).order_by(KidsSeries.created_at.desc()))).all()
    eps = (await ctx.session.scalars(select(KidsEpisode))).all()
    by: dict[str, dict] = {}
    for e in eps:
        c = by.setdefault(str(e.series_id), {})
        c[e.status] = c.get(e.status, 0) + 1
    return [_series_out(s, by.get(str(s.id), {})) for s in rows]


@router.post("/series", status_code=201)
async def create_series(body: SeriesIn, ctx: Context = Depends(require("kids.create"))):
    if kids.rule_problems(f"{body.title} {body.description}"):
        raise _bad("This series idea isn't suitable for children: " + "; ".join(kids.rule_problems(f"{body.title} {body.description}")))
    langs, formats, accounts, chars = await _clean(ctx, body)
    s = KidsSeries(id=uuid.uuid4(), organization_id=ctx.org_id, title=body.title.strip(), kind=body.kind,
                   age_band=body.age_band, description=body.description.strip(), languages=langs, formats=formats,
                   account_ids=accounts, characters=chars, status="active", settings={"motion": "stills"})
    ctx.session.add(s)
    await ctx.session.flush()
    job = await enqueue(ctx.session, "kids.plan", ctx.org_id, {"series_id": str(s.id), "count": 6},
                        dedupe_key=f"kids.plan:{s.id}:{uuid.uuid4().hex[:6]}", created_by=ctx.user.id)
    audit.record(ctx.session, action="kids.series_created", organization_id=ctx.org_id, actor=ctx.user,
                 entity_type="kids_series", entity_id=s.id, ip=ctx.ip, summary=f"Created kids series “{s.title}”")
    await ctx.session.commit()
    return {**_series_out(s, {}), "job_id": str(job.id)}


@router.get("/series/{sid}")
async def get_series(sid: uuid.UUID, ctx: Context = Depends(require("kids.view"))):
    s = await _series(ctx, sid)
    eps = (await ctx.session.scalars(select(KidsEpisode).where(KidsEpisode.series_id == s.id)
                                     .order_by(KidsEpisode.n))).all()
    return {**_series_out(s), "episodes": [await kids.episode_summary(ctx.session, e) for e in eps]}


@router.patch("/series/{sid}")
async def update_series(sid: uuid.UUID, body: SeriesPatch, ctx: Context = Depends(require("kids.create"))):
    s = await _series(ctx, sid)
    if body.title is not None:
        s.title = body.title.strip()
    if body.description is not None:
        if kids.rule_problems(body.description):
            raise _bad("This description isn't suitable for children.")
        s.description = body.description.strip()
    if body.age_band is not None:
        s.age_band = body.age_band
    if body.status is not None:
        s.status = body.status
    if any(v is not None for v in (body.languages, body.formats, body.account_ids, body.characters)):
        merged = SeriesIn(title=s.title, kind=s.kind, age_band=s.age_band, description=s.description,
                          languages=body.languages if body.languages is not None else s.languages,
                          formats=body.formats if body.formats is not None else s.formats,
                          account_ids=body.account_ids if body.account_ids is not None else s.account_ids,
                          characters=body.characters if body.characters is not None else s.characters)
        s.languages, s.formats, s.account_ids, s.characters = await _clean(ctx, merged)
    st = dict(s.settings or {})
    if body.auto_publish is not None:
        if body.auto_publish and "kids.publish" not in ctx.permissions:
            raise _bad("Publishing without review needs the permission to publish kids videos.", 403)
        st["auto_publish"] = bool(body.auto_publish)
    for k in ("motion", "voice_profile", "channel_name", "music"):
        v = getattr(body, k)
        if v is not None:
            st[k] = v or None
    if body.hindi_singing is not None:
        st["hindi_singing"] = bool(body.hindi_singing)
    s.settings = st
    await ctx.session.commit()
    return _series_out(s)


@router.delete("/series/{sid}", status_code=204)
async def delete_series(sid: uuid.UUID, ctx: Context = Depends(require("kids.manage"))):
    s = await _series(ctx, sid)
    for e in (await ctx.session.scalars(select(KidsEpisode).where(KidsEpisode.series_id == s.id))).all():
        for p in await kids.episode_posts(ctx.session, e):
            if p.status in kids.NOT_OUT:
                p.status = "skipped"
    audit.record(ctx.session, action="kids.series_deleted", organization_id=ctx.org_id, actor=ctx.user,
                 entity_type="kids_series", entity_id=s.id, ip=ctx.ip, summary=f"Deleted kids series “{s.title}”")
    await ctx.session.delete(s)
    await ctx.session.commit()


class PlanIn(BaseModel):
    count: int = Field(6, ge=1, le=20)


@router.post("/series/{sid}/plan")
async def plan(sid: uuid.UUID, body: PlanIn | None = None, ctx: Context = Depends(require("kids.create"))):
    s = await _series(ctx, sid)
    job = await enqueue(ctx.session, "kids.plan", ctx.org_id, {"series_id": str(s.id), "count": (body or PlanIn()).count},
                        dedupe_key=f"kids.plan:{s.id}:{uuid.uuid4().hex[:6]}", created_by=ctx.user.id)
    await ctx.session.commit()
    return {"job_id": str(job.id)}


@router.post("/series/{sid}/characters")
async def suggest_characters(sid: uuid.UUID, ctx: Context = Depends(require("kids.create"))):
    s = await _series(ctx, sid)
    try:
        return {"characters": await kids.suggest_characters(ctx.session, s)}
    except Exception as e:  # noqa: BLE001
        raise _bad(f"Couldn't suggest characters: {str(e)[:200]}") from None


# ------------------------------------------------------------------ episodes
class EpisodeIn(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    idea: str = Field("", max_length=2000)


@router.post("/series/{sid}/episodes", status_code=201)
async def add_episode(sid: uuid.UUID, body: EpisodeIn, ctx: Context = Depends(require("kids.create"))):
    s = await _series(ctx, sid)
    if kids.rule_problems(f"{body.title} {body.idea}"):
        raise _bad("This idea isn't suitable for children: " + "; ".join(kids.rule_problems(f"{body.title} {body.idea}")))
    n = max([e.n for e in (await ctx.session.scalars(select(KidsEpisode).where(KidsEpisode.series_id == s.id))).all()]
            or [0]) + 1
    e = KidsEpisode(id=uuid.uuid4(), organization_id=ctx.org_id, series_id=s.id, n=n, title=body.title.strip(),
                    idea=body.idea.strip(), status="idea", scripts={}, safety={}, settings={})
    ctx.session.add(e)
    await ctx.session.commit()
    return await kids.episode_summary(ctx.session, e)


@router.get("/series/{sid}/episodes/{eid}")
async def get_episode(sid: uuid.UUID, eid: uuid.UUID, ctx: Context = Depends(require("kids.view"))):
    from app.api.content import _lookups, _media_map, post_out

    _s, e = await _episode(ctx, sid, eid)
    posts = [p for p in await kids.episode_posts(ctx.session, e) if p.status != "skipped"]
    accounts, pillars = await _lookups(ctx, posts)
    media = await _media_map(ctx, posts)
    return {**await kids.episode_summary(ctx.session, e), "scripts": e.scripts or {},
            "posts": [{**post_out(p, accounts, pillars, media, compact=False),
                       "kids_format": (p.meta or {}).get("kids_format"), "lang": (p.meta or {}).get("lang")}
                      for p in posts]}


class ScriptIn(BaseModel):
    lang: str = Field(pattern="^(en|hi)$")
    script: dict


@router.put("/series/{sid}/episodes/{eid}/script")
async def save_script(sid: uuid.UUID, eid: uuid.UUID, body: ScriptIn, ctx: Context = Depends(require("kids.create"))):
    """A person edited a script: save it and run the child-safety check again."""
    s, e = await _episode(ctx, sid, eid)
    cur = dict((e.scripts or {}).get(body.lang) or {})
    for k in ("title", "description", "moral"):
        if k in body.script:
            cur[k] = str(body.script[k] or "")[:900]
    if "hashtags" in body.script:
        cur["hashtags"] = [("#" + str(h).lstrip("#"))[:40] for h in body.script["hashtags"] or []][:5]
    for k in ("scenes", "short_scenes"):
        if k in body.script:
            cur[k] = [{"visual": str(x.get("visual") or "")[:600], "text": str(x.get("text") or "")[:500],
                       "mood": str(x.get("mood") or "happy")[:12]}
                      for x in body.script[k] or [] if isinstance(x, dict) and str(x.get("text") or "").strip()][:20]
    if isinstance(body.script.get("song"), dict):
        cur["song"] = {"lyrics": [str(x)[:120] for x in body.script["song"].get("lyrics") or []][:40],
                       "tags": str(body.script["song"].get("tags") or "")[:200]}
    e.scripts = {**(e.scripts or {}), body.lang: {**cur, "lang": body.lang}}
    safety = dict(e.safety or {})
    safety[body.lang] = await kids.check_script(ctx.session, s, e.scripts[body.lang], body.lang)
    e.safety = safety
    e.status = "scripted" if all(v.get("ok") for v in safety.values()) else "blocked"
    await ctx.session.commit()
    return {**await kids.episode_summary(ctx.session, e), "scripts": e.scripts}


class WriteIn(BaseModel):
    make: bool = False  # make the videos straight after it passes the check


@router.post("/series/{sid}/episodes/{eid}/write")
async def write_episode(sid: uuid.UUID, eid: uuid.UUID, body: WriteIn | None = None,
                        ctx: Context = Depends(require("kids.create"))):
    s, e = await _episode(ctx, sid, eid)
    job = await enqueue(ctx.session, "kids.write", ctx.org_id,
                        {"series_id": str(s.id), "episode_id": str(e.id), "make": bool((body or WriteIn()).make)},
                        dedupe_key=f"kids.write:{e.id}:{uuid.uuid4().hex[:6]}", created_by=ctx.user.id)
    await ctx.session.commit()
    return {"job_id": str(job.id)}


@router.post("/series/{sid}/episodes/{eid}/make")
async def make_episode(sid: uuid.UUID, eid: uuid.UUID, ctx: Context = Depends(require("kids.create"))):
    s, e = await _episode(ctx, sid, eid)
    try:
        out = await kids.make_episode(ctx.session, s, e, ctx.user)
    except kids.KidsError as err:
        raise _bad(str(err)) from None
    audit.record(ctx.session, action="kids.episode_made", organization_id=ctx.org_id, actor=ctx.user,
                 entity_type="kids_episode", entity_id=e.id, ip=ctx.ip,
                 summary=f"Making “{e.title}” ({out['created']} videos)")
    await ctx.session.commit()
    return out


@router.delete("/series/{sid}/episodes/{eid}", status_code=204)
async def delete_episode(sid: uuid.UUID, eid: uuid.UUID, ctx: Context = Depends(require("kids.create"))):
    _s, e = await _episode(ctx, sid, eid)
    for p in await kids.episode_posts(ctx.session, e):
        if p.status in kids.NOT_OUT:
            p.status = "skipped"
    await ctx.session.delete(e)
    await ctx.session.commit()


# ------------------------------------------------------------------ the videos (posts) of an episode
class PostAction(BaseModel):
    action: str = Field(pattern="^(approve|reject|remake|publish_now)$")
    reason: str | None = Field(None, max_length=500)


@router.post("/posts/{pid}")
async def post_action(pid: uuid.UUID, body: PostAction, ctx: Context = Depends(require("kids.view"))):
    from datetime import UTC, datetime

    from app.services import content_actions

    p = await ctx.session.get(Post, pid)
    if p is None or not kids.is_kids_post(p):
        raise _bad("That isn't a Kids Social video.", status.HTTP_404_NOT_FOUND)
    need = "kids.create" if body.action == "remake" else "kids.publish"
    if need not in ctx.permissions:
        raise _bad(f"You need the '{need}' permission for this.", status.HTTP_403_FORBIDDEN)
    try:
        if body.action == "approve":
            msg = await content_actions.approve_by_id(ctx.session, p.id, ctx.user, "app")
        elif body.action == "publish_now":
            msg = await content_actions.approve_by_id(ctx.session, p.id, ctx.user, "app", scheduled_at=datetime.now(UTC))
        elif body.action == "reject":
            msg = await content_actions.reject_by_id(ctx.session, p.id, ctx.user, body.reason or "Not right for the kids channel")
        else:
            msg = await content_actions.remake_media_by_id(ctx.session, p.id, ctx.user, "app",
                                                            publish="kids.publish" in ctx.permissions)
    except ValueError as e:
        raise _bad(str(e)) from None
    await ctx.session.commit()
    return {"ok": True, "message": msg if isinstance(msg, str) else None}
