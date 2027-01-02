"""Kids Social API: series, episodes, the child-safety check, the videos and the kids channels.

Everything here needs a kids.* permission, so a "Kids content manager" runs Kids Social without access to the rest of
the studio. Posts made here only go to the kids channels (see services/kids.publish_guard)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.deps import Context, require
from app.models import KidsCharacter, KidsEpisode, KidsSeries, MediaAsset, Post, SocialAccount
from app.services import audit, kids, kids_cast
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
            "status": s.status, "auto_publish": bool(st.get("auto_publish")), "motion": kids.motion_of(s),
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
    motion: str | None = Field(None, pattern="^(stills|animated|ai_clips)$")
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
    for c in (body.characters or [])[:8]:
        if not isinstance(c, dict) or not (c.get("id") or str(c.get("name") or "").strip()):
            continue
        _check_character(c)
        chars.append(c)
    return langs, formats, accounts, chars


def _check_character(c: dict) -> None:
    text = " ".join(str(c.get(k) or "") for k in ("name", "look", "personality"))
    if text.strip() and kids.rule_problems(text):
        raise _bad(f"The character “{c.get('name')}” isn't suitable (it looks borrowed or unsafe for children).")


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
                   account_ids=accounts, characters=[], status="active", settings={"motion": "animated"})
    ctx.session.add(s)
    await ctx.session.flush()
    if chars:
        await kids_cast.set_cast(ctx.session, s, chars)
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
    cast = await kids.cast_rows(ctx.session, s)
    await ctx.session.commit()
    return {**_series_out(s), "cast": [await _char_out(ctx, c) for c in cast],
            "episodes": [await kids.episode_summary(ctx.session, e) for e in eps]}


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
        s.languages, s.formats, s.account_ids, chars = await _clean(ctx, merged)
        if body.characters is not None:
            await kids_cast.set_cast(ctx.session, s, chars)
    st = dict(s.settings or {})
    if body.auto_publish is not None:
        if body.auto_publish and "kids.publish" not in ctx.permissions:
            raise _bad("Publishing without review needs the permission to publish kids videos.", 403)
        st["auto_publish"] = bool(body.auto_publish)
    for k in ("motion", "voice_profile", "channel_name", "music"):
        v = getattr(body, k)
        if v is not None:
            st[k] = v or None
    if body.motion is not None:
        st["motion_chosen"] = True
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


# ------------------------------------------------------------------ the character library (reusable in any series)
async def _char_out(ctx: Context, c: dict) -> dict:
    from app.services import media

    pic = None
    if c.get("ref_asset_id"):
        try:
            a = await ctx.session.get(MediaAsset, uuid.UUID(str(c["ref_asset_id"])))
        except (ValueError, TypeError):
            a = None
        if a is not None:
            pic = media.asset_out(a)
    vt = kids_cast.VOICE_TYPES.get(c.get("voice_type") or "")
    return {**c, "picture": pic, "voice_label": "Custom voice" if c.get("voice_profile") else (vt or {}).get("label"),
            "pack": c.get("pack_summary")}


async def _pack_out(ctx: Context, c: KidsCharacter) -> dict:
    """The action pack with each made item's picture or clip (transparent version first when it's cut out)."""
    from app.services import kids_pack, media
    from app.services import kids_pack_catalog as cat

    async def out(aid):
        if not aid:
            return None
        try:
            a = await ctx.session.get(MediaAsset, uuid.UUID(str(aid)))
        except (ValueError, TypeError):
            return None
        return media.asset_out(a) if a is not None else None

    pack = kids_pack.pack_of(c)
    items = []
    for it in pack.get("items") or []:
        plain, cut = await out(it.get("asset_id")), await out(it.get("cutout_id"))
        items.append({k: it.get(k) for k in ("key", "label", "group", "kind", "status", "error", "seconds", "line",
                                              "stage", "camera", "lang")}
                     | {"media": cut or plain, "plain": plain, "transparent": cut is not None})
    old = bool(pack.get("items")) and (pack.get("version") or 1) < cat.PACK_VERSION
    return {**kids_pack.summary(pack), "items": items, "old_version": old,
            "outdated": bool(pack.get("items")) and (old or pack.get("look") != c.look)}


async def _character(ctx: Context, cid: uuid.UUID) -> KidsCharacter:
    c = await ctx.session.get(KidsCharacter, cid)
    if c is None:
        raise _bad("Character not found.", status.HTTP_404_NOT_FOUND)
    return c


@router.get("/voices")
async def voice_types(ctx: Context = Depends(require("kids.view"))):
    return [{"id": k, "label": v["label"]} for k, v in kids_cast.VOICE_TYPES.items()]


@router.get("/characters")
async def list_characters(ctx: Context = Depends(require("kids.view"))):
    rows = await kids_cast.library(ctx.session, include_retired=True)
    used: dict[str, list[str]] = {}
    for s in (await ctx.session.scalars(select(KidsSeries))).all():
        for r in s.characters or []:
            if isinstance(r, dict) and r.get("id"):
                used.setdefault(str(r["id"]), []).append(s.title)
    from app.services import kids_pack

    return [{**(await _char_out(ctx, {**kids_cast.row(c), "pack_summary": kids_pack.summary(kids_pack.pack_of(c))})),
             "series": used.get(str(c.id), [])} for c in rows]


class CharacterIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    kind: str = Field("animal", pattern="^(animal|human|toy|creature)$")
    look: str = Field("", max_length=600)
    personality: str = Field("", max_length=300)
    voice_type: str = Field("", max_length=30)
    pitch: int = Field(0, ge=-40, le=40)
    voice_profile: str | None = Field(None, max_length=60)


class CharacterPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=60)
    kind: str | None = Field(None, pattern="^(animal|human|toy|creature)$")
    look: str | None = Field(None, max_length=600)
    personality: str | None = Field(None, max_length=300)
    voice_type: str | None = Field(None, max_length=30)
    pitch: int | None = Field(None, ge=-40, le=40)
    voice_profile: str | None = Field(None, max_length=60)
    status: str | None = Field(None, pattern="^(active|retired)$")


async def _picture_job(ctx: Context, c: KidsCharacter, again: bool = False):
    return await enqueue(ctx.session, "kids.character_picture", ctx.org_id, {"character_id": str(c.id), "again": again},
                         dedupe_key=f"kids.character_picture:{c.id}:{uuid.uuid4().hex[:6]}", created_by=ctx.user.id,
                         priority=3)


@router.post("/characters", status_code=201)
async def create_character(body: CharacterIn, ctx: Context = Depends(require("kids.create"))):
    d = body.model_dump()
    _check_character(d)
    c = kids_cast.new_character(ctx.org_id, d)
    ctx.session.add(c)
    await ctx.session.flush()
    job = await _picture_job(ctx, c)
    await ctx.session.commit()
    return {**(await _char_out(ctx, kids_cast.row(c))), "job_id": str(job.id)}


@router.patch("/characters/{cid}")
async def update_character(cid: uuid.UUID, body: CharacterPatch, ctx: Context = Depends(require("kids.create"))):
    c = await _character(ctx, cid)
    d = body.model_dump(exclude_unset=True)
    _check_character({**kids_cast.row(c), **d})
    if "status" in d:
        c.status = d.pop("status")
    if "voice_profile" in d and not d["voice_profile"]:
        c.voice_profile = None
        d.pop("voice_profile")
    job = None
    if kids_cast.apply(c, d):
        job = await _picture_job(ctx, c)
    # every series listing it shows the new name
    for s in await kids_cast.series_using(ctx.session, c.id):
        s.characters = [{**r, "name": c.name} if isinstance(r, dict) and str(r.get("id")) == str(c.id) else r
                        for r in s.characters or []]
    await ctx.session.commit()
    return {**(await _char_out(ctx, kids_cast.row(c))), **({"job_id": str(job.id)} if job else {})}


@router.delete("/characters/{cid}", status_code=204)
async def delete_character(cid: uuid.UUID, ctx: Context = Depends(require("kids.manage"))):
    c = await _character(ctx, cid)
    using = await kids_cast.series_using(ctx.session, c.id)
    if using:
        raise _bad(f"{c.name} is in {', '.join(s.title for s in using[:3])}. Take it out of those series first, or "
                   "retire it (it stays in published videos either way).")
    await ctx.session.delete(c)
    await ctx.session.commit()


@router.post("/characters/{cid}/picture")
async def character_picture(cid: uuid.UUID, ctx: Context = Depends(require("kids.create"))):
    c = await _character(ctx, cid)
    job = await _picture_job(ctx, c, again=True)
    await ctx.session.commit()
    return {"job_id": str(job.id)}


class VoicePreviewIn(BaseModel):
    lang: str = Field("en", pattern="^(en|hi)$")
    text: str | None = Field(None, max_length=300)
    voice_type: str | None = Field(None, max_length=30)
    pitch: int | None = Field(None, ge=-40, le=40)


@router.post("/characters/{cid}/voice")
async def character_voice(cid: uuid.UUID, body: VoicePreviewIn, ctx: Context = Depends(require("kids.view"))):
    """Hear the character's own voice (unsaved voice type / pitch can be tried first)."""
    import tempfile
    from pathlib import Path

    from fastapi import Response

    from app.services import tts

    c = await _character(ctx, cid)
    r = kids_cast.row(c)
    if body.voice_type is not None and body.voice_type in kids_cast.VOICE_TYPES:
        r["voice_type"] = body.voice_type
    if body.pitch is not None:
        r["pitch"] = body.pitch
    text = (body.text or kids_cast.SAMPLE_LINES[body.lang]).replace("{name}", c.name)
    if kids.rule_problems(text):
        raise _bad("That line isn't suitable for children.")
    with tempfile.TemporaryDirectory() as d:
        try:
            res = await kids_cast.speak_as(ctx.session, r, text, body.lang, Path(d) / "voice.mp3")
        except (tts.TtsError, Exception) as e:  # noqa: BLE001
            raise _bad(f"The voice couldn't be made: {str(e)[:200]}") from None
        data = res.path.read_bytes()
        mime = "audio/wav" if data[:4] == b"RIFF" else "audio/mpeg"
    return Response(content=data, media_type=mime)


class PackIn(BaseModel):
    keys: list[str] | None = Field(None, max_length=300)  # only these (made again); none = start or finish the pack
    replan: bool = False  # a whole new pack (the AI writes new animal actions)


@router.get("/characters/{cid}/pack")
async def character_pack(cid: uuid.UUID, ctx: Context = Depends(require("kids.view"))):
    from app.services import kids_pack

    c = await _character(ctx, cid)
    pack = kids_pack.pack_of(c)
    if kids_pack.upgrade(pack) and "kids.create" in ctx.permissions:  # an older or damaged pack is put right
        kids_pack._save(c, pack)
        await ctx.session.commit()
    return await _pack_out(ctx, c)


@router.post("/characters/{cid}/pack")
async def make_character_pack(cid: uuid.UUID, body: PackIn, ctx: Context = Depends(require("kids.create"))):
    """Make the character's action pack (or the clips named in keys again) on the computer's GPU."""
    from app.services import kids_pack

    c = await _character(ctx, cid)
    if c.status == "retired":
        raise _bad(f"{c.name} is retired. Bring it back first.")
    await kids_pack.plan(ctx.session, c, keys=body.keys, replan=body.replan)
    job = await enqueue(ctx.session, "kids.character_pack", ctx.org_id, {}, dedupe_key=f"kids.character_pack:{ctx.org_id}",
                        created_by=ctx.user.id, priority=6, max_attempts=5)
    await ctx.session.commit()
    return {**(await _pack_out(ctx, c)), "job_id": str(job.id)}


@router.get("/animation")
async def animation(ctx: Context = Depends(require("kids.view"))):
    """What the computer can animate now (lip-sync, moving scenes, characters from their pictures) and what to add."""
    from app.services import kids_anim

    return await kids_anim.check(ctx.session)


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
    # where each unmade video is in the line of videos (one is built at a time)
    from app.models import Job

    line = (await ctx.session.execute(select(Job.dedupe_key, Job.status, Job.id).where(
        Job.kind == "post.generate", Job.status.in_(["queued", "running"])).order_by(Job.priority, Job.run_after))).all()
    running = {k for k, st, _ in line if st == "running"}
    order = [k for k, st, _ in line if st == "queued"]
    job_of = {k: str(i) for k, st, i in line if st == "queued"}  # for "Make now"
    pos = {k: i + 1 for i, k in enumerate(order)}
    media = await _media_map(ctx, posts)
    return {**await kids.episode_summary(ctx.session, e), "scripts": e.scripts or {},
            "posts": [{**post_out(p, accounts, pillars, media, compact=False),
                       "kids_format": (p.meta or {}).get("kids_format"), "lang": (p.meta or {}).get("lang"),
                       "in_line": pos.get(f"gen:{p.id}"), "being_made": f"gen:{p.id}" in running,
                       "queue_job_id": job_of.get(f"gen:{p.id}"),
                       "videos_ahead": (pos.get(f"gen:{p.id}", 1) - 1 + len(running))
                       if f"gen:{p.id}" in pos else None}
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
            names = {c["name"].lower(): c["name"] for c in await kids.cast_rows(ctx.session, s)}
            cur[k] = [{"visual": str(x.get("visual") or "")[:600], "text": str(x.get("text") or "")[:500],
                       "mood": str(x.get("mood") or "happy")[:12],
                       "speaker": names.get(str(x.get("speaker") or "").lower(), "narrator"),
                       "characters": [names[str(n).lower()] for n in x.get("characters") or [] if str(n).lower() in names][:4],
                       "action": str(x.get("action") or "")[:300], "camera": str(x.get("camera") or "")[:80]}
                      for x in body.script[k] or [] if isinstance(x, dict) and str(x.get("text") or "").strip()][:20]
            for sc in cur[k]:
                if sc["speaker"] != "narrator" and sc["speaker"] not in sc["characters"]:
                    sc["characters"].append(sc["speaker"])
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


class MakeIn(BaseModel):
    new_version: bool = False  # make again even the videos already published and fine


@router.post("/series/{sid}/episodes/{eid}/make")
async def make_episode(sid: uuid.UUID, eid: uuid.UUID, body: MakeIn | None = None,
                       ctx: Context = Depends(require("kids.create"))):
    s, e = await _episode(ctx, sid, eid)
    try:
        out = await kids.make_episode(ctx.session, s, e, ctx.user, new_version=bool(body and body.new_version))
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
