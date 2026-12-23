"""Inbox background module: comment/mention sync every 10 minutes, listening every hour."""

import logging
import uuid

from sqlalchemy import select

from app.core.db import platform_session
from app.models import ProviderConfig, SocialAccount
from app.models.inbox import InboxSettings
from app.services.inbox import autoreply, listening, mail_alerts, sentiment
from app.services.inbox.base import SYNC_PLATFORMS
from app.services.inbox.sync import get_settings, notify_new, sync_accounts
from app.services.jobs import JobContext, enqueue_now, handler, org_ids_active, periodic

log = logging.getLogger("inbox")

SYNC_EVERY_SECONDS = 600
LISTEN_EVERY_SECONDS = 3600


@handler("inbox.sync")
async def inbox_sync(ctx: JobContext) -> dict:
    """payload: {"account_id": "..."} to sync one account only."""
    aid = ctx.payload.get("account_id")
    r = await sync_accounts(ctx.session, ctx.org_id, uuid.UUID(str(aid)) if aid else None)
    mailed: list = []
    if not aid:  # LinkedIn messages from LinkedIn's email alerts (Email inbox integrations)
        try:
            settings = await get_settings(ctx.session, ctx.org_id)
            mailed = await mail_alerts.collect(ctx.session, ctx.org_id, settings, force=bool(ctx.payload.get("force")))
            await ctx.session.commit()
            if mailed:
                await sentiment.classify(ctx.session, mailed)
                await ctx.session.commit()
        except Exception:  # noqa: BLE001 - never fail the sync over the mailbox
            log.exception("LinkedIn email alerts failed for org %s", ctx.org_id)
            await ctx.session.rollback()
    sent = await notify_new(ctx.session, ctx.org_id, [*r["notify"], *mailed])
    accounts = r["accounts"]
    try:
        auto = await autoreply.process(ctx.session, ctx.org_id)
    except Exception:  # noqa: BLE001 - replies are extra; never fail the sync over them
        log.exception("auto-replies failed for org %s", ctx.org_id)
        auto = {"error": True}
    return {"new": len([c for c in r["created"] if not c.is_own]), "linkedin_emails": len(mailed), "notified": sent, "auto_replies": auto,
            "problems": [v.get("message") for v in accounts.values() if not v.get("ok", True) and v.get("message")][:5]}


@handler("inbox.listen")
async def inbox_listen(ctx: JobContext) -> dict:
    """payload: {"force": true} for an on-demand refresh (still at most every 10 minutes per source)."""
    settings = await get_settings(ctx.session, ctx.org_id)
    r = await listening.run(ctx.session, ctx.org_id, settings, force=bool(ctx.payload.get("force")),
                            only=ctx.payload.get("sources"))
    await ctx.session.commit()
    created = r["created"]
    if created:
        await sentiment.classify(ctx.session, created)
        await ctx.session.commit()
        await notify_new(ctx.session, ctx.org_id, created)
    return {"new": len(created), "sources": {k: {"ok": v.get("ok"), "found": v.get("found"), "message": v.get("message")}
                                             for k, v in r["sources"].items()}}


async def _orgs_with_accounts() -> set[uuid.UUID]:
    async with platform_session() as s:
        orgs = set((await s.scalars(select(SocialAccount.organization_id).where(
            SocialAccount.platform.in_(SYNC_PLATFORMS), SocialAccount.status == "connected").distinct())).all())
        orgs |= set((await s.scalars(select(ProviderConfig.organization_id).where(
            ProviderConfig.kind == mail_alerts.KIND, ProviderConfig.enabled.is_(True)).distinct())).all())
        return orgs


async def _orgs_listening() -> set[uuid.UUID]:
    async with platform_session() as s:
        rows = (await s.execute(select(InboxSettings.organization_id, InboxSettings.keywords).where(
            InboxSettings.listening_enabled.is_(True)))).all()
    return {org for org, kws in rows if kws}


@periodic(SYNC_EVERY_SECONDS, name="inbox_sync")
async def schedule_inbox_sync() -> None:
    wanted = await _orgs_with_accounts()
    for org_id in await org_ids_active():
        if org_id in wanted:
            await enqueue_now("inbox.sync", org_id, {}, dedupe_key=f"inbox.sync:{org_id}", max_attempts=1, priority=7)


@periodic(LISTEN_EVERY_SECONDS, name="inbox_listen")
async def schedule_inbox_listen() -> None:
    wanted = await _orgs_listening()
    for org_id in await org_ids_active():
        if org_id in wanted:
            await enqueue_now("inbox.listen", org_id, {}, dedupe_key=f"inbox.listen:{org_id}", max_attempts=1, priority=8)


from app.api.integrations import tester  # noqa: E402


@tester("imap")
async def _test_imap(cfg: ProviderConfig) -> str:
    import asyncio

    return await asyncio.wait_for(asyncio.to_thread(mail_alerts.check, mail_alerts._sec(cfg)), timeout=120)
