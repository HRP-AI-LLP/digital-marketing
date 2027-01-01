"""Background tasks stay tidy: duplicate and stale tasks are removed on their own; several failed tasks can be made
again and published at once; a used-up daily posting limit moves a post to the next day instead of failing it."""
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

import app.modules.content  # noqa: F401
from app.core.db import SessionLocal, platform_session, set_tenant
from app.models import Job, Post, SocialAccount
from app.services import task_tidy
from app.services.social.common import is_daily_limit
from tests.test_content import add, mk_account, new_org


def _job(org, kind, payload, status, **kw):
    return Job(id=uuid.uuid4(), organization_id=org, kind=kind, payload=payload, status=status,
               finished_at=kw.pop("finished_at", datetime.now(UTC) if status in ("failed", "done") else None), **kw)


async def test_duplicate_and_stale_tasks_are_removed(client):
    from sqlalchemy import text as _text

    async with platform_session() as s:  # tidy looks at every organisation: start from no leftovers of other tests
        await s.execute(_text("DELETE FROM jobs WHERE status IN ('queued', 'failed')"))
        await s.commit()
    o = await new_org(client)
    acc = await mk_account(o["id"], "linkedin_person")
    live = await add(o["id"], Post(id=uuid.uuid4(), organization_id=o["id"], social_account_id=acc.id, platform=acc.platform,
                                   status="published", post_type="text", text="x", hashtags=[], media_ids=[], qa={}, meta={}))
    todo = await add(o["id"], Post(id=uuid.uuid4(), organization_id=o["id"], social_account_id=acc.id, platform=acc.platform,
                                   status="failed", post_type="text", text="y", hashtags=[], media_ids=[], qa={}, meta={}))
    now = datetime.now(UTC)
    async with platform_session() as s:
        s.add_all([
            _job(o["id"], "research.run", {"day": "1"}, "queued"),
            _job(o["id"], "research.run", {"day": "1"}, "queued"),                     # duplicate waiting
            _job(o["id"], "post.generate", {"post_id": str(live.id)}, "queued"),       # nothing left to do
            _job(o["id"], "post.generate", {"post_id": str(live.id)}, "failed"),       # its post is live
            _job(o["id"], "post.generate", {"post_id": str(todo.id)}, "failed", finished_at=now - timedelta(hours=2)),
            _job(o["id"], "post.generate", {"post_id": str(todo.id)}, "failed", finished_at=now),  # the one kept
            _job(o["id"], "analytics.collect", {}, "failed", finished_at=now - timedelta(hours=3)),
            _job(o["id"], "analytics.collect", {}, "done", finished_at=now - timedelta(hours=1)),  # worked later
        ])
        await s.commit()
    async with platform_session() as s:
        out = await task_tidy.tidy(s)
        await s.commit()
    assert (out["duplicate_waiting"], out["nothing_to_do"], out["failed_post_is_live"], out["repeated_failures"],
            out["failed_then_worked"]) == (1, 1, 1, 1, 1)
    async with platform_session() as s:
        left = (await s.scalars(select(Job).where(Job.organization_id == o["id"]))).all()
    assert sorted((j.kind, j.status) for j in left) == [("analytics.collect", "done"), ("post.generate", "failed"),
                                                        ("research.run", "queued")]
    r = await client.post("/jobs/tidy", headers=o["h"])
    assert r.status_code == 200 and r.json()["removed"] == 0


async def test_failed_tasks_are_made_again_and_published_in_one_go(client):
    o = await new_org(client)
    acc = await mk_account(o["id"], "linkedin_person")
    posts = [await add(o["id"], Post(id=uuid.uuid4(), organization_id=o["id"], social_account_id=acc.id, platform=acc.platform,
                                     status="failed", post_type="image", text=f"post {i}", hashtags=[], media_ids=[], qa={},
                                     meta={})) for i in range(2)]
    async with platform_session() as s:
        s.add_all([_job(o["id"], "post.generate", {"post_id": str(p.id)}, "failed") for p in posts])
        await s.commit()
    r = await client.post("/jobs/bulk", headers=o["h"], json={"action": "recreate_publish", "all_failed": True})
    assert r.status_code == 200 and r.json()["done"] == 2, r.text
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        for p in posts:
            q = await s.get(Post, p.id)
            assert q.status == "planned" and q.meta["publish_when_ready"] and q.text == p.text
    async with platform_session() as s:
        jobs = (await s.scalars(select(Job).where(Job.organization_id == o["id"]))).all()
    assert sorted(j.status for j in jobs) == ["queued", "queued"]  # the failures were replaced by the new tasks


def test_daily_limits_are_recognised():
    assert is_daily_limit('{"error":{"errors":[{"reason":"quotaExceeded"}]}}')
    assert is_daily_limit("Application request limit reached (error_subcode 2207042)")
    assert is_daily_limit("You have reached the daily limit for posting")
    assert not is_daily_limit("The access token has expired")


async def test_a_used_up_daily_limit_moves_the_accounts_posts_to_the_next_day(client, monkeypatch):
    from app.services import publishing
    from app.services.jobs import run_inline
    from app.services.social.common import PublishError

    o = await new_org(client)
    acc = await mk_account(o["id"], "instagram")
    p1, p2 = [await add(o["id"], Post(id=uuid.uuid4(), organization_id=o["id"], social_account_id=acc.id, platform=acc.platform,
                                      status="approved", post_type="text", text=f"hi {i}", hashtags=[], media_ids=[], qa={},
                                      meta={})) for i in range(2)]
    calls = []

    async def refuse(session, post, account):
        calls.append(post.id)
        raise PublishError("Instagram: You have reached the daily limit for posting")
    monkeypatch.setattr(publishing, "publish", refuse, raising=False)
    r1 = await run_inline("post.publish", o["id"], {"post_id": str(p1.id)})
    r2 = await run_inline("post.publish", o["id"], {"post_id": str(p2.id)})
    assert r1.get("daily_limit") and r2.get("daily_limit") and calls == [p1.id]  # the second didn't even try
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        a, b = await s.get(Post, p1.id), await s.get(Post, p2.id)
        assert a.status == b.status == "scheduled" and a.scheduled_at > datetime.now(UTC) + timedelta(hours=23)
        assert b.scheduled_at > a.scheduled_at
        assert (await s.get(SocialAccount, acc.id)).settings["daily_limit_until"]
