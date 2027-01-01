"""Voice-overs made ahead (laptop): while one video renders, the custom voice-overs of the next videos in the queue are
spoken into the finished-pieces cache (step_cache), so each build finds its voice ready and goes straight to pictures
and rendering. The standard voices are quick, so only custom (cloned) voices are prepared. Kids episodes, whose
characters each have their own voice, are prepared by their own build."""

from __future__ import annotations

import asyncio
import logging
import shutil
import uuid

from sqlalchemy import select

from app.core.config import get_settings

log = logging.getLogger(__name__)
AHEAD = 2  # videos prepared ahead of the queue
_busy = asyncio.Lock()


def lines_for(post, meta: dict) -> list[str] | None:
    """The voice-over lines exactly as the build speaks them (same text = same cache entry), or None."""
    from app.services.media import _script

    if meta.get("kids_episode_id") or meta.get("voiceover", True) is False:
        return None
    if meta.get("course_format") == "lesson":
        script = [s for s in meta.get("lesson_script") or [] if isinstance(s, dict)]
        return [str(s.get("voiceover") or s.get("heading") or "") for s in script] or None
    script = _script(post, meta)
    if not script or not any(s["voiceover"] for s in script):
        return None
    return [s["voiceover"] or "" for s in script]


async def next_videos(limit: int = AHEAD) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """(organization, post) of the next videos waiting in the queue."""
    from app.core.db import platform_session
    from app.models import Job

    async with platform_session() as s:
        rows = (await s.scalars(select(Job).where(Job.kind == "post.generate", Job.status == "queued")
                                .order_by(Job.priority, Job.run_after).limit(limit * 4))).all()
    out = []
    for j in rows:
        try:
            out.append((j.organization_id, uuid.UUID(str((j.payload or {}).get("post_id")))))
        except (TypeError, ValueError):
            continue
    return out[:limit * 2]


async def prepare_one(org_id: uuid.UUID, post_id: uuid.UUID) -> bool:
    """Speak one post's custom voice-over into the cache. True when something was spoken or found ready."""
    from app.core.db import SessionLocal, set_tenant
    from app.models import Post
    from app.services import tts, voice_clone
    from app.services.media_render import tmp_dir

    async with SessionLocal() as s:
        set_tenant(s, org_id)
        post = await s.get(Post, post_id)
        if post is None or post.post_type != "video" or post.status in ("published", "skipped"):
            return False
        meta = post.meta or {}
        lines = lines_for(post, meta)
        if not lines:
            return False
        custom = await voice_clone.choice_for(s, post)
        if custom is None:
            custom = await voice_clone.default_profile(s)
        if custom is None or isinstance(custom, str) or meta.get("voice") == "standard":
            return False  # standard voices: quick enough to make during the build
        tmp = tmp_dir("ahead-")
        try:
            await tts.synthesize_lines(s, lines, tmp, voice=meta.get("voice") or None, custom=custom)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return True


async def run() -> int:
    """Prepare the next few videos; returns how many. Laptop only, one run at a time."""
    if get_settings().cloud or _busy.locked():
        return 0
    async with _busy:
        done = 0
        for org_id, post_id in await next_videos():
            if done >= AHEAD:
                break
            try:
                if await prepare_one(org_id, post_id):
                    done += 1
            except Exception as e:  # noqa: BLE001  (the build makes it itself if this fails)
                log.info("voice-over made ahead failed for %s: %s", post_id, str(e)[:200])
        return done
