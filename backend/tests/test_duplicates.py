"""The same video is never made or published twice: a lesson / episode / corrected post whose video is already live
and fine is set aside (with a link), its failed tasks disappear, and "Make again" says where it is."""
import uuid
from datetime import UTC, datetime

from sqlalchemy import select

from app.core.db import SessionLocal, platform_session, set_tenant
from app.models import Job, Post, SocialAccount
from app.services import kids
from app.services.jobs import run_inline
from tests.test_content import fake, mk_account, new_org  # noqa: F401
from tests.test_kids import kidsllm  # noqa: F401 - fixture


async def _episode(client, o, kidsllm):  # noqa: F811
    kyt = await mk_account(o["id"], "youtube", name="HRP Kids")
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        kids.mark_kids_accounts([await s.get(SocialAccount, kyt.id)])
        await s.commit()
    sid = (await client.post("/kids/series", headers=o["h"], json={
        "title": "Golu", "languages": ["en"], "formats": {"video": True, "short": False},
        "account_ids": {"video": [str(kyt.id)]}})).json()["id"]
    await run_inline("kids.plan", o["id"], {"series_id": sid, "count": 1})
    eid = (await client.get(f"/kids/series/{sid}", headers=o["h"])).json()["episodes"][0]["id"]
    await run_inline("kids.write", o["id"], {"series_id": sid, "episode_id": eid})
    return sid, eid, kyt


async def _publish(o, pid, url="https://youtu.be/abc"):
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        p = await s.get(Post, pid)
        p.status, p.external_id, p.external_url, p.published_at = "published", "abc", url, datetime.now(UTC)
        p.text = p.text or "A story"
        await s.commit()


async def test_a_published_episode_is_not_made_again(client, kidsllm):  # noqa: F811
    o = await new_org(client)
    sid, eid, kyt = await _episode(client, o, kidsllm)
    r = (await client.post(f"/kids/series/{sid}/episodes/{eid}/make", headers=o["h"])).json()
    assert r["created"] == 1
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        first = (await s.scalars(select(Post))).one()
    await _publish(o, first.id)
    r = (await client.post(f"/kids/series/{sid}/episodes/{eid}/make", headers=o["h"])).json()
    assert r["created"] == 0 and "already published" in r["message"]
    # asked for explicitly: a new version is made
    r = (await client.post(f"/kids/series/{sid}/episodes/{eid}/make", headers=o["h"], json={"new_version": True})).json()
    assert r["created"] == 1


async def test_a_copy_of_a_live_video_is_set_aside_and_its_failed_tasks_go(client, kidsllm):  # noqa: F811
    o = await new_org(client)
    sid, eid, kyt = await _episode(client, o, kidsllm)
    await client.post(f"/kids/series/{sid}/episodes/{eid}/make", headers=o["h"])
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        first = (await s.scalars(select(Post))).one()
        copy = Post(id=uuid.uuid4(), organization_id=o["id"], social_account_id=kyt.id, platform="youtube",
                    post_type="video", status="failed", error="render failed", meta=dict(first.meta))
        s.add(copy)
        await s.commit()
    async with platform_session() as s:
        s.add(Job(id=uuid.uuid4(), organization_id=o["id"], kind="post.generate", status="failed", error="render failed",
                  payload={"post_id": str(copy.id)}, finished_at=datetime.now(UTC)))
        await s.commit()
    await _publish(o, first.id)
    # the task list doesn't show the failure of a video that's live in another copy ... once it's set aside
    r = (await client.post(f"/content/posts/{copy.id}/regenerate", headers=o["h"], json={"media_only": True})).json()
    assert "already published" in r["message"] and "https://youtu.be/abc" in r["message"]
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        c = await s.get(Post, copy.id)
        assert c.status == "skipped" and c.meta["duplicate_of"]["post_id"] == str(first.id)
    async with platform_session() as s:
        assert not (await s.scalars(select(Job).where(Job.status == "failed", Job.organization_id == o["id"]))).all()
    counts = (await client.get("/jobs/counts", headers=o["h"])).json()
    assert counts["by_status"].get("failed", 0) == 0


async def test_the_writing_job_skips_a_planned_copy_and_a_needless_correction(client, kidsllm):  # noqa: F811
    o = await new_org(client)
    sid, eid, kyt = await _episode(client, o, kidsllm)
    await client.post(f"/kids/series/{sid}/episodes/{eid}/make", headers=o["h"])
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        first = (await s.scalars(select(Post))).one()
        meta = dict(first.meta)
    await _publish(o, first.id)
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        copy = Post(id=uuid.uuid4(), organization_id=o["id"], social_account_id=kyt.id, platform="youtube",
                    post_type="video", status="planned", meta=meta)
        fix = Post(id=uuid.uuid4(), organization_id=o["id"], social_account_id=kyt.id, platform="youtube",
                   post_type="video", status="planned", meta={"replaces_post_id": str(first.id)})
        s.add_all([copy, fix])
        orig = await s.get(Post, first.id)
        orig.meta = {**orig.meta, "replaced_by": str(fix.id)}
        await s.commit()
    r1 = await run_inline("post.generate", o["id"], {"post_id": str(copy.id)})
    r2 = await run_inline("post.generate", o["id"], {"post_id": str(fix.id)})
    assert r1["duplicate_of"] == str(first.id) and r2["duplicate_of"] == str(first.id)
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        assert (await s.get(Post, copy.id)).status == "skipped" and (await s.get(Post, fix.id)).status == "skipped"
        assert "replaced_by" not in (await s.get(Post, first.id)).meta  # checked again: fine, so it stays


async def test_the_audit_removes_a_second_copy_of_a_published_video(client, kidsllm, monkeypatch):  # noqa: F811
    from app.models import Organization
    from app.services import post_audit, publishing

    o = await new_org(client)
    sid, eid, kyt = await _episode(client, o, kidsllm)
    await client.post(f"/kids/series/{sid}/episodes/{eid}/make", headers=o["h"])
    r = (await client.post(f"/kids/series/{sid}/episodes/{eid}/make", headers=o["h"], json={"new_version": True})).json()
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        a, b = (await s.scalars(select(Post).order_by(Post.created_at))).all()[:2]
    await _publish(o, a.id, "https://youtu.be/first")
    async with SessionLocal() as s:  # the "new version" published too: two copies of one episode are live
        set_tenant(s, o["id"])
        b = (await s.scalars(select(Post).where(Post.status != "published", Post.status != "skipped"))).first()
    await _publish(o, b.id, "https://youtu.be/second")
    deleted = []

    async def delete_remote(session, post, account):
        deleted.append(post.external_url)
    monkeypatch.setattr(publishing, "delete_remote", delete_remote, raising=False)
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        out = await post_audit.audit_org(s, await s.get(Organization, o["id"]), datetime.now(UTC), manual=True)
    assert out.get("duplicates_removed") == 1 and deleted == ["https://youtu.be/second"] and out["replacing"] == 0
    assert r["created"] == 1
