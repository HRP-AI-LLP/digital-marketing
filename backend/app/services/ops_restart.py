"""Laptop: restart the whole studio on request, so fixes can be applied without someone at the keyboard.

Create storage/_ops/restart.request (any content) and within about 30 seconds the worker starts a detached,
hidden PowerShell that runs stop.ps1 and then start.ps1 from the project folder (the same as doing it by hand).
Each restart is written to storage/_ops/restart.log. At most one restart every 5 minutes.

storage/_ops/retry_failed.request does what "Retry" does for every video task that failed in the last two days and
whose post isn't live: it goes back in the queue with its attempts reset (same log)."""

from __future__ import annotations

import asyncio
import logging
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from app.core.config import ROOT_DIR, get_settings

log = logging.getLogger(__name__)
CHECK_S = 30
MIN_GAP_S = 300


def ops_dir() -> Path:
    return Path(get_settings().storage_dir) / "_ops"


def restart_now() -> bool:
    """Start stop.ps1 + start.ps1 in a detached hidden PowerShell (it outlives this process). Windows only."""
    if sys.platform != "win32":
        return False
    root = Path(ROOT_DIR)
    cmd = ("Start-Sleep -Seconds 3; Set-Location -LiteralPath '" + str(root).replace("'", "''") + "'; "
           "& .\\stop.ps1 *> storage\\_ops\\restart-stop.txt; & .\\start.ps1 *> storage\\_ops\\restart-start.txt")
    # stop.ps1 ends the worker with `taskkill /T`, which also ends every process the worker started. So the
    # helper is started through `cmd /c start`: cmd exits at once, the PowerShell that remains has no living
    # parent in the worker's tree and survives the stop to run start.ps1.
    flags = 0x00000200 | 0x08000000  # CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    subprocess.Popen(["cmd", "/c", "start", "", "/min", "powershell", "-NoProfile", "-WindowStyle", "Hidden",
                      "-ExecutionPolicy", "Bypass", "-Command", cmd], cwd=str(root), creationflags=flags,
                     close_fds=True)
    return True


async def retry_failed(days: int = 2) -> int:
    """Failed post.generate tasks of the last `days` days whose post isn't published: queued again from scratch."""
    import uuid
    from datetime import UTC, timedelta

    from sqlalchemy import select

    from app.core.db import platform_session
    from app.models import Job, Post

    since = datetime.now(UTC) - timedelta(days=days)
    n = 0
    async with platform_session() as s:
        jobs = (await s.scalars(select(Job).where(Job.kind == "post.generate", Job.status == "failed",
                                                  Job.finished_at >= since))).all()
        for j in jobs:
            try:
                post = await s.get(Post, uuid.UUID(str((j.payload or {}).get("post_id"))))
            except (TypeError, ValueError):
                continue
            if post is None or post.status in ("published", "skipped") or post.external_id:
                continue
            j.status, j.attempts, j.error, j.finished_at = "queued", 0, None, None
            j.run_after, j.locked_at, j.locked_by, j.progress = datetime.now(UTC), None, None, None
            if post.status == "failed":
                post.status, post.error = "planned", None
            n += 1
        await s.commit()
    return n


async def loop(stop: asyncio.Event) -> None:
    st = get_settings()
    if st.cloud or sys.platform != "win32":
        return
    last = 0.0
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=CHECK_S)
        except TimeoutError:
            pass
        retry = ops_dir() / "retry_failed.request"
        try:
            if retry.exists():
                retry.unlink(missing_ok=True)
                n = await retry_failed()
                with (ops_dir() / "restart.log").open("a", encoding="utf-8") as f:
                    f.write(f"{datetime.now().isoformat(timespec='seconds')} retried {n} failed video task(s)\n")
                log.warning("retried %d failed video task(s) on request", n)
        except Exception:  # noqa: BLE001
            log.exception("retry request failed")
        req = ops_dir() / "restart.request"
        try:
            if not req.exists() or time.time() - last < MIN_GAP_S:
                continue
            reason = req.read_text(errors="replace").strip()[:300]
            req.unlink(missing_ok=True)
            last = time.time()
            with (ops_dir() / "restart.log").open("a", encoding="utf-8") as f:
                f.write(f"{datetime.now().isoformat(timespec='seconds')} restart requested: {reason}\n")
            log.warning("restart requested (%s): running stop.ps1 and start.ps1", reason)
            restart_now()
        except Exception:  # noqa: BLE001
            log.exception("restart request failed")
