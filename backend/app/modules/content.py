"""Content worker: post generation, publishing, metrics, planning/dispatch, daily digest.

Job kinds: post.generate {post_id}, post.publish {post_id}, post.metrics {post_id}.
Periodic: content_plan_and_dispatch (60 s), content_metrics_refresh (6 h), content_daily_digest (10 min check,
sends at ~09:00 organization time once a day).
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select

from app.core.db import SessionLocal, set_tenant
from app.models import NotificationPref, Organization, Post, PostMetric, SocialAccount
from app.services import content as svc
from app.services import scheduler, uptime
from app.services.jobs import (
    JobContext,
    PermanentError,
    WaitForNetwork,
    ai_wait,
    enqueue,
    offline_now,
    handler,
    org_ids_active,
    periodic,
)
from app.services.llm.router import NoProviderError

log = logging.getLogger(__name__)
NOISY = "noises between the words"  # media_check's wording for a noisy voice-over

MAX_ATTEMPTS = 3
NO_MODEL_MSG = "Add an AI text model in Settings → Integrations"


async def _notify(org_id: uuid.UUID, event: str, title: str, body: str | None = None, *, link: str | None = None,
                  permission: str | None = "content.view", actions: list[dict] | None = None) -> None:
    try:
        from app.services.notify import notify_org

        await notify_org(org_id, event, title, body, link=link, permission=permission, actions=actions)
    except Exception:
        log.exception("notification %s failed", event)


async def _hook(event: str, post: Post, **extra) -> None:
    """Outgoing webhooks (never raises)."""
    from app.services import webhooks

    try:
        data = webhooks.post_data(post, **extra)
    except Exception:  # noqa: BLE001
        log.exception("webhook payload for %s failed", event)
        return
    await webhooks.emit(post.organization_id, event, data)


async def _load_post(ctx: JobContext) -> Post | None:
    pid = svc.as_uuid((ctx.payload or {}).get("post_id"))
    return await ctx.session.get(Post, pid) if pid else None


async def _tz(ctx: JobContext):
    org = await ctx.session.get(Organization, ctx.org_id) if ctx.org_id else None
    return svc.org_tz(org)


# ------------------------------------------------------------------ post.generate
def _plain_error(e: BaseException) -> str:
    """Database hiccups in words, not SQL."""
    t = str(e)
    if "connection is closed" in t or "connection was closed" in t or "InterfaceError" in t or "rolled back due to a previous exception" in t:
        return ("the connection to the database dropped while the post was being made (the database sleeps when idle "
                "and closed it).")
    return t


async def _fail_generation(ctx: JobContext, post_id: uuid.UUID, message: str) -> None:
    s = ctx.session
    await s.rollback()
    post = await s.get(Post, post_id)
    if post is None:
        return
    post.status = "failed"
    post.error = message[:2000]
    svc.add_activity(s, post, "generation_failed", message[:500])
    await s.commit()


async def _wait_generation(ctx: JobContext, post_id: uuid.UUID) -> None:
    s = ctx.session
    await s.rollback()
    post = await s.get(Post, post_id)
    if post is not None:
        post.status, post.error = "planned", None
        await s.commit()


@handler("post.generate")
async def generate(ctx: JobContext) -> dict | None:
    s = ctx.session
    post = await _load_post(ctx)
    if post is None:
        return {"skipped": "The post no longer exists."}
    if post.status not in ("planned", "generating"):
        return {"skipped": f"Post is {post.status}."}
    from app.services import duplicates

    twin = await duplicates.skip_if_published(s, post)
    if twin is not None:  # this lesson / episode / correction is already live and fine: no GPU time spent on it again
        await s.commit()
        return {"skipped": f"Already published: {twin.external_url}", "duplicate_of": str(twin.id)}
    post_id = post.id
    post.status = "generating"
    await s.commit()
    try:
        result = await svc.generate_post(s, post)
    except WaitForNetwork:
        if (post.meta or {}).get("media_pending"):
            # the text is written; only the video waits for the server: keep the text, come back for the media
            post.status, post.error = "planned", None
            await s.commit()
        else:
            await _wait_generation(ctx, post_id)
        raise
    except NoProviderError as e:
        if await offline_now():
            await _wait_generation(ctx, post_id)
            raise WaitForNetwork() from e
        await _fail_generation(ctx, post_id, NO_MODEL_MSG)
        raise PermanentError(NO_MODEL_MSG) from None
    except svc.GenerationError as e:
        await _fail_generation(ctx, post_id, str(e))
        raise PermanentError(str(e)) from None
    except Exception as e:
        if await offline_now(e):
            await _wait_generation(ctx, post_id)
            raise WaitForNetwork() from e
        msg = f"Couldn't write this post: {_plain_error(e)}"
        wait = ai_wait(e)
        if wait and ctx.attempt < MAX_ATTEMPTS:
            # only rate limits: the job runner tries again when a provider is free (doesn't use up an attempt)
            await s.rollback()
            post = await s.get(Post, post_id)
            if post is not None:
                post.status = "planned"
                post.error = (f"Waiting for the AI providers' rate limits to reset (about {max(1, round(wait / 60))} min). "
                              f"{e}")[:2000]
                await s.commit()
            raise
        if ctx.attempt >= MAX_ATTEMPTS:
            await _fail_generation(ctx, post_id, msg)
            raise PermanentError(msg) from e
        await s.rollback()
        post = await s.get(Post, post_id)
        if post is not None:
            post.status, post.error = "planned", msg[:2000]
            await s.commit()
        raise
    await s.commit()
    if result.notify_review:
        await svc.notify_review(post, await _tz(ctx))
    return {"post_id": str(post.id), "status": result.status, "warnings": result.warnings}


# ------------------------------------------------------------------ post.publish
@handler("post.publish")
async def publish(ctx: JobContext) -> dict | None:
    s = ctx.session
    post = await _load_post(ctx)
    if post is None:
        return {"skipped": "The post no longer exists."}
    if post.status == "published" or post.external_id:
        return {"skipped": "Already published."}
    if post.status not in ("scheduled", "approved", "publishing"):
        return {"skipped": f"Post is {post.status}."}
    if post.status != "publishing":
        from app.services import duplicates

        twin = await duplicates.skip_if_published(ctx.session, post)
        if twin is not None:  # a last check: the same video went out meanwhile
            await ctx.session.commit()
            return {"skipped": f"Already published: {twin.external_url}", "duplicate_of": str(twin.id)}
    org_id = post.organization_id
    label = svc.platform_of(post.platform).label
    account = await svc.account_for(s, post)
    if account is None or account.status == "removed":
        post.status, post.error = "failed", "The social account for this post was removed. Duplicate it to another account."
        svc.add_activity(s, post, "publish_failed", post.error)
        await s.commit()
        await _notify(org_id, "post_failed", f"A {label} post couldn't be published", post.error, link=f"/posts/{post.id}")
        await _hook("post.failed", post)
        return {"status": "failed"}

    until = (account.settings or {}).get("daily_limit_until")
    if until and post.status != "publishing":
        try:
            until_dt = datetime.fromisoformat(until)
        except ValueError:
            until_dt = None
        if until_dt and until_dt > datetime.now(UTC):  # today's limit on this account is used up: tomorrow, no retry
            waiting = await s.scalar(select(func.count()).select_from(Post).where(
                Post.social_account_id == account.id, Post.status == "scheduled", Post.id != post.id,
                Post.scheduled_at >= until_dt, Post.scheduled_at < until_dt + timedelta(hours=12)))
            post.status, post.scheduled_at = "scheduled", until_dt + timedelta(minutes=20 * (waiting or 0))
            svc.add_activity(s, post, "publish_waiting", f"{account.name}'s daily posting limit is used up: it goes out "
                                                         "after the limit resets.")
            await s.commit()
            return {"status": "scheduled", "daily_limit": True}

    from app.services import kids as _kids

    if (why := _kids.publish_guard(post, account)):  # kids posts only on kids channels, and only kids posts there
        post.status, post.error = "failed", why
        svc.add_activity(s, post, "publish_failed", why)
        await s.commit()
        await _notify(org_id, "post_failed", f"A {label} post couldn't be published", why, link=f"/posts/{post.id}")
        return {"status": "failed"}

    # Platforms without an API (or accounts set to manual): hand over to a person.
    if post.platform in svc.MANUAL_PLATFORMS or account.platform in svc.MANUAL_PLATFORMS or account.status == "manual":
        return await _to_manual(ctx, post, account, "This account is published by hand.")

    if account.status in ("expired", "error"):
        post.status = "failed"
        post.error = f"{account.name} needs reconnecting. Reconnect it in Social accounts, then press Publish now."
        svc.add_activity(s, post, "publish_failed", post.error)
        await s.commit()
        await _notify(org_id, "account_issue", f"Reconnect {account.name}", post.error, link="/settings/accounts",
                      permission="integration.manage")
        await _hook("post.failed", post, reconnect=True)
        return {"status": "failed"}

    try:
        from app.services import publishing
    except ImportError:
        return await _to_manual(ctx, post, account, "Automatic publishing isn't set up yet.")

    # The evaluator looks at the media files once more right before they go out (a silent or broken video is held),
    # and opens every link in the text (a dead link is held too).
    if not (post.meta or {}).get("media_check_ok_by"):
        from app.services import link_check, media_check

        problems = await media_check.check_post(s, post) if post.media_ids else []
        problems += await link_check.dead_links(post.text, post.first_comment)
        if problems and all(NOISY in p for p in problems) and not (post.meta or {}).get("noise_remakes"):
            # only a noisy voice-over: the video is made once more on its own (a new take usually comes out clean);
            # if that one is noisy too, it waits for a person as before
            from app.services import content_actions

            await content_actions.remake_media_by_id(s, post.id, None, via="media check", publish=True)
            post.meta = {**(post.meta or {}), "noise_remakes": 1}
            svc.add_activity(s, post, "held", "The voice-over had noises between the words: making the video once "
                                              "more on its own (it publishes when the new one is clean)")
            await s.commit()
            return {"status": "planned", "remade": problems}
        if problems:
            post.status = "in_review"
            post.error = "Held before publishing: " + "; ".join(problems) + "."
            post.meta = {**(post.meta or {}), "held_reason": "media_check", "media_problems": problems}
            svc.add_activity(s, post, "held", post.error)
            await s.commit()
            await _notify(org_id, "post_review", f"A {label} post was held before publishing",
                          f"{post.error}\n\nMake the media again (Regenerate), or approve it if it's fine.",
                          link=f"/posts/{post.id}")
            return {"status": "in_review", "media_problems": problems}

    # Claim the post under a row lock so two jobs can never publish it twice. A post already in
    # 'publishing' may only be resumed by the same job (a retry), never by a duplicate job.
    post_id, account_id, job_key = post.id, account.id, str(ctx.job_id)
    await s.commit()
    post = await s.scalar(select(Post).where(Post.id == post_id).with_for_update())
    owner = (post.meta or {}).get("publish_job") if post else None
    if post is None or post.external_id or not (
        post.status in ("scheduled", "approved") or (post.status == "publishing" and owner == job_key)
    ):
        await s.rollback()
        return {"skipped": "Another task is already publishing this post, or it was already published."}
    post.status = "publishing"
    post.meta = {**(post.meta or {}), "publish_job": job_key}
    post.attempts = (post.attempts or 0) + 1
    await s.commit()
    needs_link = _needs_public_link(post)
    if needs_link and await uptime.public_link_ok() is False:
        await _wait_public_link(s, post, label)
    try:
        external_id, external_url = await publishing.publish(s, post, account)
    except Exception as e:
        if needs_link and type(e).__name__ == "PublishError" and await uptime.public_link_ok(force=True) is False:
            await s.rollback()
            post = await s.get(Post, post_id)
            if post is None:
                return {"skipped": "The post no longer exists."}
            await _wait_public_link(s, post, label)
        is_pub_err = type(e).__name__ == "PublishError" or isinstance(e, getattr(publishing, "PublishError", ()))
        reconnect = bool(getattr(e, "reconnect", False)) if is_pub_err else False
        # Unexpected errors may happen after the platform accepted the post: don't retry blindly.
        retryable = bool(getattr(e, "retryable", False)) if is_pub_err else False
        msg = str(e)[:1500] or type(e).__name__
        if not is_pub_err:
            msg = (f"Unexpected error while publishing ({msg}). Check the platform before pressing Publish now: "
                   "the post may already be live.")
        await s.rollback()
        post = await s.get(Post, post_id)
        account = await s.get(SocialAccount, account_id)
        if post is None:
            return {"skipped": "The post no longer exists."}
        post.error = msg
        if getattr(e, "manual_fallback", False) and account is not None:
            # The platform won't take it automatically right now (e.g. Pinterest Trial access): a person posts it.
            account.status_message = msg[:500]
            account.settings = {**(account.settings or {}), "manual_fallback": True}
            post.meta = {**{k: v for k, v in (post.meta or {}).items() if k != "publish_job"}, "manual_reason": "platform_limit"}
            return await _to_manual(ctx, post, account, msg)
        if getattr(e, "hand_over", False) and account is not None:
            # The platform refused this one post (e.g. Pinterest flagged the linked site): a person posts it.
            post.meta = {**{k: v for k, v in (post.meta or {}).items() if k != "publish_job"}, "manual_reason": "platform_refused"}
            return await _to_manual(ctx, post, account, msg)
        from app.services.social.common import is_daily_limit

        if getattr(e, "daily_limit", False) or is_daily_limit(msg):
            # The account's daily limit is used up (YouTube: about midnight US Pacific; others: 24 hours): it goes
            # out the next day, on its own, instead of failing
            post.status = "scheduled"
            post.scheduled_at = svc.after_daily_reset(datetime.now(UTC), post.platform)
            if account is not None:  # the account's other posts today wait too, without trying
                account.settings = {**(account.settings or {}), "daily_limit_until": post.scheduled_at.isoformat()}
            post.meta = {k: v for k, v in (post.meta or {}).items() if k != "publish_job"}
            svc.add_activity(s, post, "publish_waiting", f"{msg} New time: after the reset.")
            await s.commit()
            return {"status": "scheduled", "daily_limit": True}
        if reconnect:
            if account is not None:
                account.status, account.status_message = "expired", msg[:500]
            post.status = "failed"
            svc.add_activity(s, post, "publish_failed", f"Account needs reconnecting: {msg}")
            await s.commit()
            name = account.name if account else label
            await _notify(org_id, "account_issue", f"Reconnect {name}",
                          f"Publishing failed because the connection expired: {msg}\nReconnect it in Social accounts, "
                          "then press Publish now on the post.", link="/settings/accounts", permission="integration.manage")
            await _hook("post.failed", post, reconnect=True)
            return {"status": "failed", "reconnect": True}
        if retryable and await offline_now(e if not is_pub_err else None):
            # No internet: wait (status stays 'publishing', owned by this job) and post once it's back.
            svc.add_activity(s, post, "publish_waiting", "No internet connection. It will post as soon as the "
                                                         "connection is back.")
            post.error = None
            await s.commit()
            raise WaitForNetwork() from e
        if retryable and ctx.attempt < MAX_ATTEMPTS:
            svc.add_activity(s, post, "publish_retry", f"Attempt {ctx.attempt} failed: {msg}")
            await s.commit()  # status stays 'publishing' while the job retries
            raise
        post.status = "failed"
        svc.add_activity(s, post, "publish_failed", msg)
        await s.commit()
        await _notify(org_id, "post_failed", f"A {label} post couldn't be published",
                      f"{msg}\n\nFix the problem, then press Publish now on the post.", link=f"/posts/{post.id}")
        await _hook("post.failed", post)
        return {"status": "failed", "error": msg}

    post.status = "published"
    post.meta = {k: v for k, v in (post.meta or {}).items() if k != "waiting_for"}
    resumed = await _resume_handed_over(s, account) if _was_handed_over(account) else 0
    post.published_at = datetime.now(UTC)
    post.external_id = str(external_id) if external_id is not None else None
    post.external_url = external_url
    post.error = None
    svc.add_activity(s, post, "published", external_url or None)
    from app.services import duplicates

    await duplicates.remove_failed_tasks(s, post.id)  # earlier failed tries of this post: no longer a failure
    await s.commit()
    await _notify(org_id, "post_published", f"Published on {account.name}",
                  (post.title or post.text or "")[:300], link=external_url or f"/posts/{post.id}")
    await _hook("post.published", post, account_name=account.name)
    if (post.meta or {}).get("course_format") == "lesson":  # a companion blog article for the lesson
        try:
            from app.services import academy

            if await academy.companion_article(s, post):
                await s.commit()
        except Exception:  # noqa: BLE001 - never a reason for the publish to fail
            log.exception("companion article for %s failed", post.id)
            await s.rollback()
    if (post.meta or {}).get("replaces_post_id"):  # a corrected version is live: the old one goes
        try:
            from app.services import post_audit

            await post_audit.after_replacement_published(s, post)
        except Exception:
            log.exception("couldn't retire the old version of post %s", post.id)
    return {"status": "published", "external_id": post.external_id, "external_url": external_url,
            **({"resumed": resumed} if resumed else {})}


RESUME_WITHIN = timedelta(days=7)


def _was_handed_over(account: SocialAccount) -> bool:
    return bool((account.settings or {}).get("manual_fallback")) or \
        (account.status_message or "").startswith("Pinterest only lets apps with Trial access")


async def _resume_handed_over(s, account: SocialAccount) -> int:
    """The platform takes posts automatically again (e.g. Pinterest approved Standard access): clear the old note and
    send the recent posts that were handed to a person for that reason, spaced out like any catch-up. Older ones stay
    with a person, since they may have been posted by hand without being marked."""
    account.status_message = None
    account.settings = {k: v for k, v in (account.settings or {}).items() if k != "manual_fallback"}
    now = datetime.now(UTC)
    waiting = (await s.scalars(select(Post).where(
        Post.social_account_id == account.id, Post.status == "manual_pending"))).all()
    n = 0
    for p in waiting:
        if (p.meta or {}).get("manual_reason") != "platform_limit":
            continue
        if p.scheduled_at is not None and now - p.scheduled_at > RESUME_WITHIN:
            continue
        p.status, p.error = "scheduled", None
        p.scheduled_at = now
        p.meta = {k: v for k, v in (p.meta or {}).items() if k != "manual_reason"}
        svc.add_activity(s, p, "resumed", f"{account.name} takes posts automatically again, so this is posted for you.")
        n += 1
    await s.commit()
    if n:
        await _notify(account.organization_id, "post_published", f"{account.name} posts automatically again",
                      f"{n} post{'s' if n != 1 else ''} waiting to be posted by hand will now go out automatically.",
                      link="/posts?status=scheduled")
    return n


def _needs_public_link(post: Post) -> bool:
    """Instagram, Threads, Google Business, Reddit images (and TikTok, when switched on) fetch media from our
    public address."""
    from app.services.platforms import PLATFORMS

    spec = PLATFORMS.get(post.platform)
    return bool(post.media_ids) and (bool(getattr(spec, "needs_public_media", False)) or post.platform in
                                     ("instagram", "threads", "gbp", "tiktok")) and bool(uptime.public_base())


async def _wait_public_link(s, post: Post, label: str) -> None:
    """The tunnel is down: keep the post waiting (no failure) and try again in 5 minutes."""
    msg = uptime.PUBLIC_LINK_DOWN.format(base=uptime.public_base(), platform=label)
    if (post.meta or {}).get("waiting_for") != "public_link":
        svc.add_activity(s, post, "publish_waiting", msg)
        post.meta = {**(post.meta or {}), "waiting_for": "public_link"}
    post.error = None
    await s.commit()
    raise WaitForNetwork(300, "Waiting for the public address (Cloudflare Tunnel)")


async def _to_manual(ctx: JobContext, post: Post, account: SocialAccount, why: str) -> dict:
    s = ctx.session
    post.status = "manual_pending"
    post.error = None
    svc.add_activity(s, post, "manual_pending", why)
    await s.commit()
    await _notify(post.organization_id, "manual_publish", f"Time to post on {account.name}",
                  f"{why} Copy the text and media from the app, post it, then press Mark as published.\n\n"
                  f"{svc.full_caption(post.text, post.hashtags)[:500]}",
                  link=f"/posts/{post.id}", permission="content.publish")
    return {"status": "manual_pending"}


# ------------------------------------------------------------------ post.metrics
METRIC_KEYS = ("impressions", "reach", "likes", "comments", "shares", "clicks", "saves", "video_views")


def _int(v) -> int:
    try:
        return max(0, int(float(v)))
    except (TypeError, ValueError):
        return 0


@handler("post.metrics")
async def metrics(ctx: JobContext) -> dict | None:
    s = ctx.session
    post = await _load_post(ctx)
    if post is None or post.status != "published":
        return {"skipped": "Not a published post."}
    account = await svc.account_for(s, post)
    if account is None or account.status != "connected":
        return {"skipped": "Account not connected."}
    try:
        from app.services import publishing
    except ImportError:
        return {"skipped": "Publishing module not available."}
    data = await publishing.fetch_metrics(s, post, account)
    if not data:
        return {"skipped": "No metrics available."}
    m = PostMetric(organization_id=post.organization_id, post_id=post.id, raw=dict(data),
                   **{k: _int(data.get(k)) for k in METRIC_KEYS})
    s.add(m)
    await s.commit()
    return {k: getattr(m, k) for k in METRIC_KEYS}


# ------------------------------------------------------------------ periodic tasks
@periodic(60, name="content_plan_and_dispatch")
async def plan_and_dispatch() -> None:
    for org_id in await org_ids_active():
        try:
            await scheduler.run_org(org_id)
        except Exception:
            log.exception("planning failed for org %s", org_id)


async def refresh_metrics_for(org_id: uuid.UUID, now: datetime | None = None) -> int:
    now = now or datetime.now(UTC)
    async with SessionLocal() as s:
        set_tenant(s, org_id)
        rows = (await s.scalars(select(Post.id).where(
            Post.status == "published", Post.published_at >= now - timedelta(days=30), Post.external_id.is_not(None),
            Post.platform.notin_(list(svc.MANUAL_PLATFORMS)),
        ))).all()
        for pid in rows:
            await enqueue(s, "post.metrics", org_id, {"post_id": str(pid)}, dedupe_key=f"met:{pid}", priority=8)
        await s.commit()
    return len(rows)


@periodic(6 * 3600, name="content_metrics_refresh")
async def metrics_refresh() -> None:
    for org_id in await org_ids_active():
        try:
            await refresh_metrics_for(org_id)
        except Exception:
            log.exception("metrics refresh failed for org %s", org_id)


DIGEST_HOUR = 9


async def daily_digest_for(org_id: uuid.UUID, now: datetime | None = None, *, force: bool = False) -> dict | None:
    """Send the daily summary once per local day at/after 09:00. Returns the counts when sent."""
    now = now or datetime.now(UTC)
    async with SessionLocal() as s:
        set_tenant(s, org_id)
        org = await s.get(Organization, org_id)
        if org is None:
            return None
        tz = svc.org_tz(org)
        local = now.astimezone(tz)
        today = local.date().isoformat()
        brand = await svc.get_brand(s, org_id)
        settings = dict(brand.settings or {})
        if not force and (local.hour < DIGEST_HOUR or settings.get("last_digest_date") == today):
            await s.rollback()
            return None
        start_today = local.replace(hour=0, minute=0, second=0, microsecond=0)
        start_yday, end_today = start_today - timedelta(days=1), start_today + timedelta(days=1)

        async def count(*where) -> int:
            return int(await s.scalar(select(func.count()).select_from(Post).where(*where)) or 0)

        counts = {
            "published_yesterday": await count(Post.status == "published", Post.published_at >= start_yday,
                                               Post.published_at < start_today),
            "waiting_for_approval": await count(Post.status == "in_review"),
            "failed": await count(Post.status == "failed", Post.updated_at >= now - timedelta(days=1)),
            "manual_pending": await count(Post.status == "manual_pending"),
            "upcoming_today": await count(Post.status.in_(["scheduled", "in_review", "approved"]),
                                          Post.scheduled_at >= now, Post.scheduled_at < end_today),
        }
        prefs = (await s.scalars(select(NotificationPref).where(NotificationPref.enabled.is_(True)))).all()
        users = list({p.user_id for p in prefs if "daily_digest" in (p.events or [])})
        settings["last_digest_date"] = today
        brand.settings = settings
        await s.commit()
    if users:
        from app.services.notify import notify_users

        body = (f"Published yesterday: {counts['published_yesterday']}\n"
                f"Waiting for approval: {counts['waiting_for_approval']}\n"
                f"Failed (last 24 h): {counts['failed']}\n"
                f"Ready to post by hand: {counts['manual_pending']}\n"
                f"Still to go out today: {counts['upcoming_today']}")
        try:
            await notify_users(org_id, users, "daily_digest", "Your daily content summary", body, link="/calendar")
        except Exception:
            log.exception("daily digest failed")
    return {**counts, "recipients": len(users)}


@periodic(600, name="content_daily_digest")
async def daily_digest() -> None:
    for org_id in await org_ids_active():
        try:
            await daily_digest_for(org_id)
        except Exception:
            log.exception("daily digest failed for org %s", org_id)


# ------------------------------------------------------------------ after-publish audit
async def post_audit_for(org_id: uuid.UUID, now: datetime | None = None, *, manual: bool = False) -> dict | None:
    """Look again at what this organisation published recently; replace anything with a gap (see post_audit)."""
    from app.services import post_audit

    async with SessionLocal() as s:
        set_tenant(s, org_id)
        org = await s.get(Organization, org_id)
        if org is None:
            return None
        return await post_audit.audit_org(s, org, now or datetime.now(UTC), manual=manual)


@handler("post.audit")
async def post_audit_job(ctx: JobContext) -> dict | None:
    """"Check published posts now": the same check, started by a person."""
    await ctx.session.commit()
    return await post_audit_for(ctx.org_id, manual=True)


@handler("post.voice_audit")
async def voice_audit_job(ctx: JobContext) -> dict | None:
    """Find published videos with noisy voice-overs (breaths, pops, hiss between the words), delete them and make them
    again with the default voice."""
    from app.services import post_audit

    org = await ctx.session.get(Organization, ctx.org_id)
    if org is None:
        return None
    await ctx.progress("Listening to the published videos…")
    return await post_audit.noisy_voice_sweep(ctx.session, org, replace_them=bool((ctx.payload or {}).get("replace", True)))


@periodic(3 * 3600, name="post_audit")
async def post_audit_run() -> None:
    """Every few hours, on the laptop only (on by default; an organisation can turn it off)."""
    from app.core.config import get_settings

    if get_settings().cloud:
        return
    for org_id in await org_ids_active():
        try:
            await post_audit_for(org_id)
        except Exception:
            log.exception("post audit failed for org %s", org_id)


@periodic(24 * 3600, "step_cache_prune")
async def step_cache_prune() -> None:
    """Remove kept video pieces (voice lines, pictures, clips) older than a few days: they only exist so a stopped
    build can carry on, or "make again" reuses them."""
    import asyncio

    from app.core.db import platform_session
    from app.services import step_cache

    async with platform_session() as s:
        orgs = [str(o) for o in (await s.scalars(select(Organization.id))).all()]
    for org in orgs:
        await asyncio.to_thread(step_cache.prune, org)


@periodic(120, "helper_watchdog")
async def helper_watchdog() -> dict:
    """Laptop: restart the voice server when it hangs; tell the admins when ComfyUI does."""
    from app.services import helper_watchdog as wd

    return await wd.check()


@periodic(600, "queue_by_deadline")
async def queue_by_deadline() -> int:
    """Videos due to go out soonest are made first: every video not placed by hand in the Video queue gets its place
    from its post's publish time (hours from now), so tomorrow's videos don't wait behind next week's."""
    from app.core.db import platform_session
    from app.models import Job

    now = datetime.now(UTC)
    changed = 0
    async with platform_session() as s:
        jobs = (await s.scalars(select(Job).where(Job.kind == "post.generate", Job.status == "queued"))).all()
        ids = {}
        for j in jobs:
            if (j.payload or {}).get("placed"):
                continue
            try:
                ids[j.id] = uuid.UUID(str((j.payload or {}).get("post_id")))
            except (TypeError, ValueError):
                continue
        posts = {p.id: p for p in (await s.scalars(select(Post).where(Post.id.in_(list(ids.values()))))).all()} if ids else {}
        for j in jobs:
            p = posts.get(ids.get(j.id))
            if p is None:
                continue
            when = p.scheduled_at
            hours = 900 if when is None else max(0, min(800, int((when - now).total_seconds() // 3600)))
            if j.priority != 100 + hours:
                j.priority = 100 + hours
                changed += 1
        await s.commit()
    return changed


@periodic(120, "voice_prefetch")
async def voice_prefetch() -> None:
    """Laptop: speak the next videos' custom voice-overs ahead, so each build starts with its voice ready."""
    from app.services import prefetch

    await prefetch.run()


@periodic(1800, "task_tidy")
async def task_tidy() -> dict:
    """Remove duplicate and stale background tasks (database only), so the task list shows only what needs attention."""
    from app.core.db import platform_session
    from app.services import task_tidy as tidy

    async with platform_session() as s:
        out = await tidy.tidy(s)
        await s.commit()
    return out


@periodic(60, name="laptop_heartbeat", offline_ok=True)
async def laptop_heartbeat() -> None:
    """The laptop says it's on, every minute: the cloud copy then leaves all tasks to it (uptime.laptop_is_on)."""
    await uptime.laptop_heartbeat()


@periodic(600, name="auto_approve_waiting")
async def auto_approve_waiting() -> None:
    """Auto-approval on: posts that ended up waiting anyway (a hold the settings now let through, a copy made before
    the setting was on, a corrected version) are approved, unless something real is wrong with them
    (svc.hold_reasons: failed checks, silent media, nothing to post)."""
    from app.core.db import platform_session
    from app.services import content_actions

    async with platform_session() as s:
        orgs = (await s.scalars(select(Organization).where(Organization.status == "active"))).all()
        todo = [(o.id, o) for o in orgs if svc.auto_approve_posts(o)]
    for org_id, org in todo:
        async with SessionLocal() as s:
            set_tenant(s, org_id)
            waiting = (await s.scalars(select(Post).where(Post.status == "in_review"))).all()
            n = 0
            for p in waiting:
                probs = (p.meta or {}).get("media_problems") or []
                if ((p.meta or {}).get("held_reason") == "media_check" and probs and all(NOISY in x for x in probs)
                        and not (p.meta or {}).get("noise_remakes")):
                    # held for a noisy voice-over before this was automatic: made once more on its own
                    await content_actions.remake_media_by_id(s, p.id, None, via="media check", publish=True)
                    p.meta = {**(p.meta or {}), "noise_remakes": 1}
                    continue
                if svc.hold_reasons(p, org):
                    continue
                try:
                    await content_actions.approve_by_id(s, p.id, None, via="auto-approval")
                    svc.add_activity(s, p, "auto_approved", "Auto-approval is on (Settings → Organization)")
                    n += 1
                except ValueError:
                    continue
            await s.commit()
            if n:
                log.info("auto-approved %d waiting post(s) for org %s", n, org_id)
