"""DPDP housekeeping, once a day: personal data past its retention period is deleted (organizations that switched
the sweep on), and stored values are re-sealed with the current encryption key when it changed (and private data
written before field encryption is encrypted)."""

from __future__ import annotations

import logging

from sqlalchemy import select

from app.core import crypto
from app.core.db import platform_session
from app.models import SystemState
from app.services import privacy
from app.services.jobs import JobContext, enqueue_now, handler, org_ids_active, periodic

log = logging.getLogger(__name__)
FIELD_VERSION = 2  # bump when field_crypto.setup() gains columns: existing rows are encrypted at the next run


@handler("privacy.sweep")
async def sweep(ctx: JobContext) -> dict:
    counts = await privacy.sweep(ctx.session, ctx.org_id)
    await ctx.session.commit()
    return {"deleted": counts} if counts is not None else {"skipped": "retention sweep is off"}


@handler("privacy.rekey")
async def rekey(ctx: JobContext) -> dict:
    from app.core import rekey as rk

    want = {"kid": crypto.current_kid(), "fields": FIELD_VERSION}
    async with platform_session() as s:
        row = await s.get(SystemState, "crypto")
        if row is not None and row.value == want:
            return {"skipped": "already current"}
    counts = await rk.run()
    async with platform_session() as s:
        row = await s.get(SystemState, "crypto")
        if row is None:
            s.add(SystemState(key="crypto", value=want))
        else:
            row.value = want
        await s.commit()
    return counts


async def _needs_rekey() -> bool:
    async with platform_session() as s:
        row = await s.scalar(select(SystemState).where(SystemState.key == "crypto"))
        return row is None or row.value != {"kid": crypto.current_kid(), "fields": FIELD_VERSION}


@periodic(24 * 3600, name="privacy_daily")
async def schedule_privacy() -> None:
    if await _needs_rekey():
        await enqueue_now("privacy.rekey", None, {}, dedupe_key="privacy.rekey", max_attempts=2, priority=9)
    for org_id in await org_ids_active():
        await enqueue_now("privacy.sweep", org_id, {}, dedupe_key=f"privacy.sweep:{org_id}", max_attempts=1, priority=9)
