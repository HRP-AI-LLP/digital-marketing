"""After-publish audit: looks again at what went out recently and replaces anything with a gap.

Runs when someone presses "Check published posts now" (Settings → Organization → Auto-approval), and on its own every
few hours only when the automatic check is turned on (it's off by default). It looks at posts published in the last
N hours (default 48): its media files (no sound or voice-over, black picture, broken or too-short video, missing file) and its
content (empty text, a missing title, placeholders left in). The checks are local (ffmpeg and rules): no AI cost.

A post with a gap gets a corrected version: written and built again from scratch, then published on its own. Once the
corrected version is live, the old one is deleted on the platform. When the platform won't let the app delete it
(no API, or the connection lacks the permission), the people who manage posts are told, with both links, so they
can delete the old one by hand.
"""
from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Organization, Post, SocialAccount

log = logging.getLogger(__name__)

DEFAULT_HOURS = 48
MAX_HOURS = 14 * 24
PER_RUN = 40  # posts looked at per organisation per run (the media checks read whole files)
PLACEHOLDERS = re.compile(r"\{\{|\}\}|\[(?:insert|link|todo|your )|\blorem ipsum\b|\bTODO\b|\bas an ai\b", re.I)
# what a corrected version doesn't inherit: it is written, built and published afresh
DROP_META = {"publish_job", "post_audit", "media_problems", "held_reason", "media_check_ok_by", "waiting_for",
             "voice_note", "keep_media", "media_pending", "lesson_script", "video_script", "slides", "visual",
             "catch_up_at", "overdue_reminded", "delete_by_hand", "replaced_by", "similar_post_id", "warnings"}


def hours(org: Organization | None) -> int:
    """How far back the check looks."""
    try:
        h = int(((org.publishing if org is not None else None) or {}).get("post_audit_hours", DEFAULT_HOURS))
    except (TypeError, ValueError):
        h = DEFAULT_HOURS
    return max(1, min(h or DEFAULT_HOURS, MAX_HOURS))


def auto_on(org: Organization | None) -> bool:
    """The automatic check every few hours: on unless turned off, and only on the laptop (the main copy that makes
    and publishes the videos); the cloud copy never runs it."""
    from app.core.config import get_settings

    if get_settings().cloud:
        return False
    return bool(((org.publishing if org is not None else None) or {}).get("post_audit_auto", True))


def content_problems(post: Post) -> list[str]:
    out = []
    if post.platform == "youtube" and not (post.title or "").strip():
        out.append("the video has no title")
    if not post.media_ids and not (post.text or "").strip():
        out.append("the post is empty")
    text = " ".join(filter(None, [post.title, post.text]))
    if PLACEHOLDERS.search(text or ""):
        out.append("placeholder text was left in")
    return out


async def check(session: AsyncSession, post: Post) -> list[str]:
    from app.services import media_check

    return (await media_check.check_post(session, post)) + content_problems(post)


async def replace(session: AsyncSession, old: Post, problems: list[str]) -> Post:
    """Start a corrected version of a published post (written and built again, then published on its own)."""
    from app.services.content import add_activity
    from app.services.jobs import enqueue

    meta = {k: v for k, v in (old.meta or {}).items() if k not in DROP_META}
    new = Post(id=uuid.uuid4(), organization_id=old.organization_id, social_account_id=old.social_account_id,
               platform=old.platform, status="planned", mode="full_auto", scheduled_at=None, post_type=old.post_type,
               topic=old.topic, pillar_id=old.pillar_id, campaign_id=old.campaign_id, hashtags=[], media_ids=[], qa={},
               meta={**meta, "replaces_post_id": str(old.id), "replace_reason": problems, "publish_when_ready": True})
    session.add(new)
    await session.flush()
    old.meta = {**(old.meta or {}), "replaced_by": str(new.id)}
    add_activity(session, old, "replacing", "Found after publishing: " + "; ".join(problems)
                 + ". A corrected version is being made; this one is deleted once it's live.")
    add_activity(session, new, "created", "Corrected version of a published post (" + "; ".join(problems) + ")")
    await enqueue(session, "post.generate", old.organization_id, {"post_id": str(new.id)}, dedupe_key=f"gen:{new.id}")
    return new


async def audit_org(session: AsyncSession, org: Organization, now: datetime, *, manual: bool = False) -> dict:
    """manual: started by a person (runs even with the automatic check off, and looks again at posts checked before)."""
    if not manual and not auto_on(org):
        return {"off": True}
    h = hours(org)
    since = now - timedelta(hours=h)
    rows = (await session.scalars(select(Post).where(
        Post.status == "published", Post.published_at >= since, Post.external_id.is_not(None))
        .order_by(Post.published_at))).all()
    todo = [p for p in rows if (manual or not (p.meta or {}).get("post_audit"))
            and not (p.meta or {}).get("replaced_by")][:PER_RUN * (3 if manual else 1)]
    out = {"checked": 0, "replacing": 0, "hours": h, "problems": []}
    for p in todo:
        if p.status != "published":  # removed earlier in this run as a duplicate
            continue
        try:
            problems = await check(session, p)
        except Exception as e:  # noqa: BLE001 - one unreadable post never stops the audit
            log.warning("post audit couldn't check %s: %s", p.id, e)
            continue
        p.meta = {**(p.meta or {}), "post_audit": {"at": now.isoformat(), "problems": problems}}
        out["checked"] += 1
        from app.services import duplicates

        keep = await duplicates.published_twin(session, p) if duplicates.slot(p) is not None else None
        if keep is not None and keep.status == "published":
            # the same lesson / episode is published twice: keep one, remove this copy (no new version is made)
            first = min((keep, p), key=lambda x: x.published_at or now)
            if problems or first is keep:
                await remove_old(session, p, keep, "the same video (published earlier)" if first is keep
                                 else "a version of this video without those problems")
                out.setdefault("duplicates_removed", 0)
                out["duplicates_removed"] += 1
                await session.commit()
                continue
        if problems:
            await replace(session, p, problems)
            out["replacing"] += 1
            out["problems"].append({"title": p.title or p.topic, "url": p.external_url, "problems": problems})
        await session.commit()
    return out


async def after_replacement_published(session: AsyncSession, new: Post) -> None:
    """The corrected version is live: delete the old one on the platform, or tell people to delete it by hand."""
    old_id = (new.meta or {}).get("replaces_post_id")
    old = await session.get(Post, old_id) if old_id else None
    if old is None or old.status != "published":
        return
    await remove_old(session, old, new, "the corrected version")


async def remove_old(session: AsyncSession, old: Post, new: Post, what: str) -> None:
    """Delete `old` on the platform because `new` (what) is live; if the platform won't, people are told."""
    from app.services import publishing
    from app.services.content import add_activity
    from app.services.notify import notify_org

    account = await session.get(SocialAccount, old.social_account_id) if old.social_account_id else None
    try:
        await publishing.delete_remote(session, old, account)
    except Exception as e:  # noqa: BLE001 - PublishError and anything else: a person deletes it
        why = str(e)[:300]
        old.meta = {**(old.meta or {}), "delete_by_hand": {"old_url": old.external_url, "new_url": new.external_url,
                                                           "why": why, "at": datetime.now().astimezone().isoformat()}}
        add_activity(session, old, "delete_by_hand", f"{what.capitalize()} is live ({new.external_url}). Delete this "
                                                     f"one by hand: {old.external_url} ({why})")
        await session.commit()
        try:
            await notify_org(old.organization_id, "post_failed", "Please delete an old version by hand",
                             f"{what.capitalize()} is published: {new.external_url}\n"
                             f"The old one couldn't be deleted by the app ({why}).\n"
                             f"Delete it here: {old.external_url}", link=f"/posts/{old.id}", permission="content.approve")
        except Exception:  # noqa: BLE001
            log.exception("delete-by-hand notification failed")
        return
    old.status = "removed"
    add_activity(session, old, "removed", f"Deleted on the platform: {what} is {new.external_url}")
    await session.commit()


async def delete_by_hand(session: AsyncSession) -> list[dict]:
    """Old versions people still need to delete by hand (their corrected versions are live)."""
    rows = (await session.scalars(select(Post).where(Post.status == "published",
                                                     Post.meta["delete_by_hand"].is_not(None)))).all()
    return [{"post_id": str(p.id), "title": p.title or p.topic, "platform": p.platform, **p.meta["delete_by_hand"]}
            for p in rows if (p.meta or {}).get("delete_by_hand")]


# ----------------------------------------------------------------------------- noisy voice-overs
NOISY = "noises between the words"


async def delete_now(session: AsyncSession, post: Post, why: str) -> bool:
    """Delete a published post on its platform now. False (and listed for deleting by hand) when the platform won't."""
    from app.services import publishing
    from app.services.content import add_activity

    account = await session.get(SocialAccount, post.social_account_id) if post.social_account_id else None
    try:
        await publishing.delete_remote(session, post, account)
    except Exception as e:  # noqa: BLE001 - a person deletes it
        post.meta = {**(post.meta or {}), "delete_by_hand": {"old_url": post.external_url, "new_url": None,
                                                             "why": f"{why}. The app couldn't delete it: {str(e)[:200]}",
                                                             "at": datetime.now().astimezone().isoformat()}}
        add_activity(session, post, "delete_by_hand", f"{why}. Delete it by hand: {post.external_url} ({str(e)[:200]})")
        return False
    post.status = "removed"
    add_activity(session, post, "removed", f"Deleted on the platform: {why}")
    return True


async def noisy_voice_sweep(session: AsyncSession, org: Organization, *, replace_them: bool = True,
                            limit: int = 300) -> dict:
    """Every published narrated video (all platforms, any age) whose voice-over has noises between the words
    (breaths, air, pops, hiss: media_check): deleted on its platform (or listed for deleting by hand) and, unless
    replace_them is off, made again with the current default voice and published on its own."""
    from app.models import MediaAsset
    from app.services import media_check, voice_clone
    from app.services.media import asset_file

    default = await voice_clone.default_profile(session)
    voice_pick = str(default.id) if default is not None else "standard"
    rows = (await session.scalars(select(Post).where(Post.status == "published", Post.external_id.is_not(None))
                                  .order_by(Post.published_at.desc()))).all()
    seen: dict[str, float | None] = {}
    out = {"checked": 0, "noisy": 0, "deleted": 0, "delete_by_hand": 0, "remade": 0, "items": []}
    for p in rows:
        if out["checked"] >= limit:
            break
        for mid in p.media_ids or []:
            asset = await session.get(MediaAsset, mid)
            if asset is None or not media_check.expects_voice(p, asset):
                continue
            key = str(asset.id)
            if key not in seen:
                path, _ = asset_file(asset)
                seen[key] = await media_check.noise_between_words(path) if path is not None and path.exists() else None
                out["checked"] += 1
            noisy = seen[key]
            if noisy is None or noisy <= media_check.ARTIFACT_LIMIT:
                continue
            why = f"its voice-over had {NOISY} (about {noisy:.0f} seconds per minute)"
            p.meta = {k: v for k, v in (p.meta or {}).items() if k != "verified_fine_at"}
            out["noisy"] += 1
            gone = await delete_now(session, p, why.capitalize())
            out["deleted" if gone else "delete_by_hand"] += 1
            item = {"title": p.title or p.topic, "platform": p.platform, "url": p.external_url,
                    "noise_s_per_min": round(noisy, 1), "deleted": gone}
            if replace_them and not (p.meta or {}).get("replaced_by"):
                new = await replace(session, p, [why])
                new.meta = {**(new.meta or {}), "voice_profile": voice_pick}  # not the voice that made the noise
                out["remade"] += 1
                item["remade"] = True
            out["items"].append(item)
            await session.commit()
            break
    out["items"] = out["items"][:100]
    return out
