"""Never make (or publish) the same video twice.

Every lesson, kids episode and corrected post has a "slot": the same lesson / episode, in the same format and language,
on the same account. When a post's slot already holds a published post that is fine (its video has the voice-over and
the picture, its text is complete: the same checks as before publishing), the post is not made again: it is set aside
as "skipped" with a link to the published one, and any failed tasks about it are removed, so nobody is led to make it
again. A published post that is NOT fine (no sound, say) doesn't block its slot: that is what a corrected version is for.

Used by the writing job (before any GPU time is spent), by publishing (a last check), by "Make again" / "Re-create",
by the kids and Academy "make" buttons, and by the task list (failed tasks of posts that are live are hidden).
"""
from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Job, Post

log = logging.getLogger(__name__)

GONE = ("removed", "deleted")
RECHECK_AFTER = timedelta(days=7)  # a published post found fine isn't read again for a week


def slot(post: Post) -> tuple | None:
    """What makes two posts 'the same video', or None for ordinary posts (each is new content)."""
    m = post.meta or {}
    acc = str(post.social_account_id) if post.social_account_id else post.platform
    if m.get("kids_episode_id"):
        return ("kids", str(m["kids_episode_id"]), m.get("kids_format"), m.get("lang"), acc)
    if m.get("course_id") and m.get("lesson") is not None:
        return ("academy", str(m["course_id"]), str(m.get("lesson")), m.get("course_format"), m.get("lang"), acc,
                post.post_type)
    return None


async def _candidates(session: AsyncSession, post: Post) -> list[Post]:
    m = post.meta or {}
    q = select(Post).where(Post.status == "published", Post.id != post.id, Post.platform == post.platform)
    if post.social_account_id:
        q = q.where(Post.social_account_id == post.social_account_id)
    if m.get("kids_episode_id"):
        q = q.where(Post.meta["kids_episode_id"].as_string() == str(m["kids_episode_id"]))
    elif m.get("course_id"):
        q = q.where(Post.meta["course_id"].as_string() == str(m["course_id"]))
    else:
        return []
    key = slot(post)
    return [p for p in (await session.scalars(q)).all() if slot(p) == key]


async def is_fine(session: AsyncSession, post: Post, *, fresh: bool = False) -> bool:
    """A published post with its video (sound, picture) and text in order. The result is remembered for a week."""
    m = post.meta or {}
    if post.status != "published" or not post.external_id:
        return False
    seen = m.get("verified_fine_at")
    if seen and not fresh:
        try:
            if datetime.now(UTC) - datetime.fromisoformat(seen) < RECHECK_AFTER:
                return True
        except ValueError:
            pass
    from app.services import post_audit

    try:
        problems = await post_audit.check(session, post)
    except Exception as e:  # noqa: BLE001 - can't read it: don't count it as fine
        log.info("couldn't check %s: %s", post.id, e)
        return False
    if problems:
        return False
    post.meta = {**(post.meta or {}), "verified_fine_at": datetime.now(UTC).isoformat()}
    return True


async def published_twin(session: AsyncSession, post: Post) -> Post | None:
    """The published, fine post that already fills this post's slot (or that this correction was meant to replace,
    if it turns out to be fine after all)."""
    m = post.meta or {}
    old_id = m.get("replaces_post_id")
    if old_id:
        try:
            old = await session.get(Post, uuid.UUID(str(old_id)))
        except (ValueError, TypeError):
            old = None
        if old is not None and old.status == "published" and await is_fine(session, old, fresh=True):
            return old
    for p in sorted(await _candidates(session, post), key=lambda x: x.published_at or datetime.min.replace(tzinfo=UTC),
                    reverse=True):
        if await is_fine(session, p):
            return p
    return None


async def remove_failed_tasks(session: AsyncSession, post_id) -> int:
    """Failed tasks about a post that is live (or set aside as a duplicate): gone, so nobody acts on them."""
    ids = [j.id for j in (await session.scalars(select(Job).where(
        Job.status == "failed", Job.kind.in_(("post.generate", "post.publish", "media.generate")),
        Job.payload["post_id"].as_string() == str(post_id)))).all()]
    if ids:
        await session.execute(delete(Job).where(Job.id.in_(ids)))
    return len(ids)


async def skip_as_duplicate(session: AsyncSession, post: Post, twin: Post) -> None:
    from app.services.content import add_activity

    post.status, post.scheduled_at, post.error = "skipped", None, None
    post.meta = {**(post.meta or {}), "duplicate_of": {"post_id": str(twin.id), "url": twin.external_url}}
    if (twin.meta or {}).get("replaced_by") == str(post.id):  # a correction that wasn't needed: the original stays
        twin.meta = {k: v for k, v in (twin.meta or {}).items() if k != "replaced_by"}
        add_activity(session, twin, "checked", "Checked again: this published video is fine, so it isn't replaced.")
    add_activity(session, post, "skipped", f"Already published with its sound and picture in order: {twin.external_url}. "
                                           "Not made again.")
    await remove_failed_tasks(session, post.id)


async def skip_if_published(session: AsyncSession, post: Post) -> Post | None:
    """If the post's video is already out and fine, set this post aside (see skip_as_duplicate). Returns the twin."""
    if post.status in ("published", "publishing", "skipped") or (post.meta or {}).get("force_new_version"):
        return None
    if slot(post) is None and not (post.meta or {}).get("replaces_post_id"):
        return None
    twin = await published_twin(session, post)
    if twin is not None:
        await skip_as_duplicate(session, post, twin)
    return twin


async def hidden_failed_job_ids(session: AsyncSession, jobs: list[Job]) -> set:
    """Failed post tasks whose post is now live or set aside as a duplicate: not shown as failures."""
    want = {}
    for j in jobs:
        pid = (j.payload or {}).get("post_id")
        if j.status == "failed" and pid and j.kind in ("post.generate", "post.publish", "media.generate"):
            want.setdefault(str(pid), []).append(j.id)
    if not want:
        return set()
    ids = []
    for pid in want:
        try:
            ids.append(uuid.UUID(pid))
        except ValueError:
            continue
    rows = (await session.execute(select(Post.id, Post.status, Post.meta).where(Post.id.in_(ids)))).all()
    out = set()
    for pid, st, meta in rows:
        if st == "published" or (st == "skipped" and (meta or {}).get("duplicate_of")):
            out.update(want.get(str(pid), []))
    return out


async def already_out_message(session: AsyncSession, post: Post) -> str | None:
    """For "Make again" / "Re-create" on a post whose video is already live and fine: set it aside and say where."""
    twin = await skip_if_published(session, post)
    if twin is None:
        return None
    return (f"This one is already published, with its sound and picture in order: {twin.external_url}. It wasn't made "
            "again, and this copy was set aside so it doesn't show as failed.")
