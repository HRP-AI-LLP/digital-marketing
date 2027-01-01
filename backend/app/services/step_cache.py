"""Finished pieces of a video, kept for a few days so a build that is stopped can carry on where it left off.

On the cloud a job runs inside one request of at most ~28 minutes. A long video (a kids episode with 15 scenes, a full
lesson) may need more than that on the computer's GPU: every voice line, picture and animated clip it finishes is
kept here, so the next run skips them and only makes what is missing (no GPU time is ever spent twice on the same
piece). The same pieces are also reused by "Make again" when nothing in them changed.

Keys are hashes of everything that decides the result (the words, the voice and its recording, the prompt, the size,
the seed, the model). Files live under orgs/<org>/stepcache/ (in the bucket on the cloud) and are removed after
KEEP_DAYS by a daily clean-up; a voice's pieces also go when the voice is deleted.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import shutil
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.core import storage

log = logging.getLogger(__name__)

AREA = "stepcache"
KEEP_DAYS = 3


def key(*parts, tag: str | None = None) -> str:
    """A piece's key; `tag` groups pieces that must go together (e.g. everything spoken in one person's voice)."""
    h = hashlib.sha256(json.dumps(parts, default=str, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:40]
    return f"{tag}~{h}" if tag else h


def org_of(session) -> str | None:
    org = (getattr(session, "info", None) or {}).get("org_id")
    return str(org) if org else None


def _rel(org: str, k: str, ext: str) -> str:
    folder = k.split("~", 1)[0] if "~" in k else k[:2]
    return f"orgs/{org}/{AREA}/{folder}/{k}.{ext}"


def _get_sync(org: str, k: str, ext: str) -> tuple[Path, dict] | None:
    try:
        p = storage.abs_path(_rel(org, k, ext))
        if not p.exists() or p.stat().st_size == 0:
            return None
        m = storage.abs_path(_rel(org, k, "json"))
        meta = json.loads(m.read_text()) if m.exists() else {}
        return p, meta
    except Exception:  # noqa: BLE001 - a missing piece is simply made again
        log.debug("step cache read failed", exc_info=True)
        return None


def _put_sync(org: str, k: str, ext: str, src: Path, meta: dict | None) -> None:
    try:
        p = storage.root() / _rel(org, k, ext)
        p.parent.mkdir(parents=True, exist_ok=True)
        if Path(src).resolve() != p.resolve():
            shutil.copyfile(src, p)
        m = storage.root() / _rel(org, k, "json")
        m.write_text(json.dumps({**(meta or {}), "at": time.time()}, default=str))
        if storage.remote():
            storage._upload(p, _rel(org, k, ext))
            storage._upload(m, _rel(org, k, "json"))
    except Exception:  # noqa: BLE001 - keeping a piece is a bonus, never a failure
        log.info("step cache write failed", exc_info=True)


async def get(session, k: str, ext: str, dest: Path | None = None) -> tuple[Path, dict] | None:
    """(file, meta) of a kept piece, copied to dest when given; None when it isn't there."""
    org = org_of(session)
    if not org:
        return None
    got = await asyncio.to_thread(_get_sync, org, k, ext)
    if got and dest is not None:
        await asyncio.to_thread(shutil.copyfile, got[0], dest)
        return dest, got[1]
    return got


async def put(session, k: str, ext: str, src: Path, meta: dict | None = None) -> None:
    org = org_of(session)
    if org and Path(src).exists():
        await asyncio.to_thread(_put_sync, org, k, ext, Path(src), meta)


def prune(org: str, days: int = KEEP_DAYS) -> int:
    """Remove pieces older than `days` (locally and in the bucket)."""
    cutoff = time.time() - days * 86400
    removed = 0
    base = storage.root() / "orgs" / org / AREA
    if base.exists():
        for f in base.rglob("*"):
            if f.is_file() and f.stat().st_mtime < cutoff:
                f.unlink(missing_ok=True)
                removed += 1
    if storage.remote():
        try:
            s3 = storage._s3()
            old = datetime.now(UTC) - timedelta(days=days)
            for page in s3.get_paginator("list_objects_v2").paginate(Bucket=storage.bucket(), Prefix=f"orgs/{org}/{AREA}/"):
                keys = [{"Key": o["Key"]} for o in page.get("Contents", []) or [] if o["LastModified"] < old]
                for i in range(0, len(keys), 1000):
                    s3.delete_objects(Bucket=storage.bucket(), Delete={"Objects": keys[i:i + 1000]})
                    removed += len(keys[i:i + 1000])
        except Exception:  # noqa: BLE001
            log.warning("step cache clean-up in the bucket failed", exc_info=True)
    return removed


def drop_tag(org: str, tag: str) -> None:
    """Remove every piece of a tag now (a deleted voice: nothing spoken in it is kept)."""
    shutil.rmtree(storage.root() / "orgs" / org / AREA / tag, ignore_errors=True)
    if storage.remote():
        try:
            s3 = storage._s3()
            for page in s3.get_paginator("list_objects_v2").paginate(Bucket=storage.bucket(), Prefix=f"orgs/{org}/{AREA}/{tag}/"):
                keys = [{"Key": o["Key"]} for o in page.get("Contents", []) or []]
                if keys:
                    s3.delete_objects(Bucket=storage.bucket(), Delete={"Objects": keys})
        except Exception:  # noqa: BLE001
            log.warning("couldn't remove kept pieces for %s", tag, exc_info=True)
