"""Background tasks tidy-up: removes duplicate and stale tasks so the task list only shows what needs attention.

Runs on its own every 30 minutes (database only: no AI, no GPU, no files) and from "Tidy up now" on the Background
tasks page. It removes:
- duplicates waiting in the queue: the same task for the same thing queued more than once (the earliest / most
  urgent one stays);
- waiting tasks with nothing left to do: writing or publishing a post that is already published, set aside, removed
  or deleted;
- failed tasks that no longer matter:
  * the same task for the same thing failed several times: only the latest failure stays;
  * it was tried again and worked, or is being tried again right now;
  * its post is live now, or was set aside as a copy of one that is (see duplicates.py).
Running tasks are never touched. Failures that still matter stay, so they can be opened and retried.
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select

from app.models import Job, Post

log = logging.getLogger(__name__)

POST_KINDS = ("post.generate", "post.publish", "media.generate")
POST_DONE = ("published", "skipped", "removed", "deleted")
IGNORED_KEYS = {"_runs", "attempt", "requested_at", "queued_at"}
LOOK_BACK = timedelta(days=14)  # later successes are looked for this far back


def same_work(job: Job) -> str:
    """What the task works on: its kind and its payload (without bookkeeping keys)."""
    p = {k: v for k, v in (job.payload or {}).items() if k not in IGNORED_KEYS}
    return f"{job.organization_id}|{job.kind}|{json.dumps(p, sort_keys=True, default=str)}"


async def tidy(session, org_id: uuid.UUID | None = None) -> dict:
    """Remove duplicate and stale tasks (one organisation, or all when org_id is None). Returns what was removed."""
    def scoped(q):
        return q.where(Job.organization_id == org_id) if org_id else q

    out = {"duplicate_waiting": 0, "nothing_to_do": 0, "repeated_failures": 0, "failed_then_worked": 0,
           "failed_post_is_live": 0}
    waiting = (await session.scalars(scoped(select(Job).where(Job.status.in_(("queued", "paused"))))
                                     .order_by(Job.priority, Job.run_after, Job.created_at))).all()
    running = (await session.scalars(scoped(select(Job).where(Job.status == "running")))).all()
    failed = (await session.scalars(scoped(select(Job).where(Job.status == "failed"))
                                    .order_by(Job.finished_at.desc().nulls_last(), Job.created_at.desc()))).all()
    remove: dict[uuid.UUID, str] = {}

    # posts the post tasks are about
    pids: set[uuid.UUID] = set()
    for j in [*waiting, *failed]:
        if j.kind in POST_KINDS and (j.payload or {}).get("post_id"):
            try:
                pids.add(uuid.UUID(str(j.payload["post_id"])))
            except ValueError:
                pass
    posts = {}
    if pids:
        for pid, st, meta in (await session.execute(select(Post.id, Post.status, Post.meta).where(Post.id.in_(pids)))).all():
            posts[str(pid)] = (st, meta or {})

    def post_finished(j: Job) -> bool:
        pid = str((j.payload or {}).get("post_id") or "")
        if j.kind not in POST_KINDS or not pid:
            return False
        if pid not in posts:
            return True  # the post was deleted
        st, _meta = posts[pid]
        return st in POST_DONE

    # 1. the queue: duplicates and tasks with nothing left to do
    active_work = {same_work(j) for j in running}
    seen: set[str] = set()
    for j in waiting:
        w = same_work(j)
        if post_finished(j):
            remove[j.id] = "nothing_to_do"
        elif w in seen or w in active_work:
            remove[j.id] = "duplicate_waiting"
        else:
            seen.add(w)

    # 2. failures that no longer matter
    queued_work = seen | active_work
    since = datetime.now(UTC) - LOOK_BACK
    kinds = {j.kind for j in failed}
    done_after: dict[str, datetime] = {}
    if kinds:
        rows = (await session.execute(scoped(select(Job.organization_id, Job.kind, Job.payload, Job.finished_at)
                                             .where(Job.status == "done", Job.kind.in_(kinds), Job.finished_at >= since))))
        for org, kind, payload, fin in rows.all():
            fake = Job(organization_id=org, kind=kind, payload=payload)
            w = same_work(fake)
            if fin and (w not in done_after or fin > done_after[w]):
                done_after[w] = fin
    latest_failure: set[str] = set()
    for j in failed:  # newest first
        w = same_work(j)
        when = j.finished_at or j.created_at
        if j.kind in POST_KINDS and post_finished(j):
            remove[j.id] = "failed_post_is_live"
        elif w in queued_work or (w in done_after and when and done_after[w] > when):
            remove[j.id] = "failed_then_worked"
        elif w in latest_failure:
            remove[j.id] = "repeated_failures"
        else:
            latest_failure.add(w)

    if remove:
        ids = list(remove)
        for i in range(0, len(ids), 500):
            await session.execute(delete(Job).where(Job.id.in_(ids[i:i + 500]), Job.status != "running"))
        for why in remove.values():
            out[why] += 1
        log.info("task tidy-up removed %d task(s): %s", len(remove), out)
    out["removed"] = len(remove)
    return out
