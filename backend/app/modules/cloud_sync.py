"""Daily copy laptop -> cloud (app/cloud_sync.py). Runs only on the laptop, and only once cloud-setup was done."""

import logging

from app.core.config import get_settings
from app.services.jobs import periodic

log = logging.getLogger(__name__)


@periodic(1800, name="cloud_daily_sync")
async def cloud_daily_sync() -> None:
    from app import cloud_sync

    if get_settings().cloud or get_settings().shared_data or not cloud_sync.load():
        return
    st = await cloud_sync._state()
    if not cloud_sync.due(st):
        return
    try:
        await cloud_sync.sync_to_cloud("daily")
        log.info("daily copy to the cloud done")
    except Exception:  # noqa: BLE001
        log.exception("daily copy to the cloud failed (tried again in 2 hours)")
