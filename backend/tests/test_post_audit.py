"""After-publish audit: recent posts are checked once; a post with a gap gets a corrected version, and the old one is
deleted on the platform or listed for deleting by hand. Evaluator holds before publishing."""
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

import app.modules.content  # noqa: F401 - registers post.publish and post_audit
from app.core.db import SessionLocal, set_tenant
from app.models import Organization, Post
from app.services import media_check, post_audit
from tests.test_content import add, get_post, mk_account, new_org  # noqa: F401


async def _published(oid, acc, **kw) -> Post:
    return await add(oid, Post(id=uuid.uuid4(), organization_id=oid, social_account_id=acc.id, platform=acc.platform,
                               status="published", mode="full_auto", post_type="video", topic="Lesson 6",
                               title="Python #6", text="Lesson six.", hashtags=[], media_ids=[], qa={},
                               published_at=datetime.now(UTC) - timedelta(hours=kw.pop("hours_ago", 2)),
                               external_id=kw.pop("ext", "vid123"), external_url="https://www.youtube.com/watch?v=vid123",
                               meta={"course_id": "c1", "lesson": kw.pop("lesson", 6), "lesson_script": [{"kind": "title"}]},
                               **kw))


async def test_audit_replaces_and_lists_what_cant_be_deleted(client, monkeypatch):
    o = await new_org(client)
    yt = await mk_account(o["id"], "youtube", name="HRP AI YouTube")
    bad = await _published(o["id"], yt)
    old = await _published(o["id"], yt, hours_ago=80, ext="old1", lesson=5)  # outside the 48 h window
    good = await _published(o["id"], yt, ext="good1", lesson=7)  # another lesson (a copy of lesson 6 would be removed)

    async def fake_check(session, post):
        return ["the sound is silent (no voice-over can be heard)"] if post.id == bad.id else []
    monkeypatch.setattr(media_check, "check_post", fake_check)

    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        org = await s.get(Organization, o["id"])
        org.publishing = {**(org.publishing or {}), "post_audit_auto": False}
        assert await post_audit.audit_org(s, org, datetime.now(UTC)) == {"off": True}  # turned off
        from app.core.config import get_settings

        monkeypatch.setattr(get_settings(), "deploy_mode", "cloud")
        org.publishing = {**(org.publishing or {}), "post_audit_auto": True}
        assert await post_audit.audit_org(s, org, datetime.now(UTC)) == {"off": True}  # never in the cloud copy
        monkeypatch.setattr(get_settings(), "deploy_mode", "local")
        org.publishing = {k: v for k, v in org.publishing.items() if k != "post_audit_auto"}  # on by default
        out = await post_audit.audit_org(s, org, datetime.now(UTC))
        assert (out["checked"], out["replacing"]) == (2, 1) and out["problems"][0]["url"].endswith("vid123")
        again = await post_audit.audit_org(s, org, datetime.now(UTC))  # automatic: each post is checked once
        assert (again["checked"], again["replacing"]) == (0, 0)
        manual = await post_audit.audit_org(s, org, datetime.now(UTC), manual=True)  # a person: looks again
        assert manual["checked"] == 1 and manual["replacing"] == 0  # the replaced one isn't touched again
        new = (await s.scalars(select(Post).where(Post.status == "planned"))).one()
        assert new.meta["replaces_post_id"] == str(bad.id) and "lesson_script" not in new.meta
        assert new.meta["publish_when_ready"] and new.mode == "full_auto" and new.meta["lesson"] == 6

        # the corrected version went out; YouTube won't let the app delete the old one -> listed for a person
        new.status, new.external_url = "published", "https://www.youtube.com/watch?v=new1"
        await s.commit()
        await post_audit.after_replacement_published(s, new)
        items = await post_audit.delete_by_hand(s)
        assert len(items) == 1 and items[0]["old_url"].endswith("vid123") and items[0]["new_url"].endswith("new1")
    assert (await get_post(o["id"], old.id)).meta.get("post_audit") is None
    assert (await get_post(o["id"], good.id)).meta["post_audit"]["problems"] == []

    r = await client.get("/organization/publishing/delete-by-hand", headers=o["h"])
    assert r.status_code == 200 and len(r.json()["items"]) == 1
    r = await client.post(f"/organization/publishing/delete-by-hand/{bad.id}/done", headers=o["h"])
    assert r.status_code == 200 and (await get_post(o["id"], bad.id)).status == "removed"

    r = await client.patch("/organization/publishing", headers=o["h"], json={"post_audit_hours": 72, "post_audit_auto": False})
    assert r.status_code == 200 and r.json()["post_audit_hours"] == 72 and r.json()["post_audit_auto"] is False
    r = await client.post("/organization/publishing/audit", headers=o["h"])
    assert r.status_code == 200 and r.json()["job_id"]
    from app.services.jobs import run_inline
    res = await run_inline("post.audit", o["id"], {})
    assert res is None or "checked" in res


async def test_publish_holds_a_video_the_evaluator_rejects(client, monkeypatch):
    from app.services.jobs import run_inline

    o = await new_org(client)
    yt = await mk_account(o["id"], "youtube", name="HRP AI YouTube")
    p = await add(o["id"], Post(id=uuid.uuid4(), organization_id=o["id"], social_account_id=yt.id, platform="youtube",
                                status="scheduled", mode="full_auto", post_type="video", topic="x", title="x", text="x",
                                hashtags=[], media_ids=[str(uuid.uuid4())], qa={},
                                scheduled_at=datetime.now(UTC) - timedelta(minutes=1), meta={}))

    async def fake_check(session, post):
        return ["the sound is silent (no voice-over can be heard)"]
    monkeypatch.setattr(media_check, "check_post", fake_check)
    await run_inline("post.publish", o["id"], {"post_id": str(p.id)})
    p = await get_post(o["id"], p.id)
    assert p.status == "in_review" and "silent" in p.error and p.meta["held_reason"] == "media_check"


async def test_remake_media_keeps_text_and_clears_the_hold(client):
    o = await new_org(client)
    yt = await mk_account(o["id"], "youtube", name="HRP AI YouTube")
    p = await add(o["id"], Post(id=uuid.uuid4(), organization_id=o["id"], social_account_id=yt.id, platform="youtube",
                                status="in_review", mode="full_auto", post_type="video", topic="x", title="T", text="Keep me",
                                hashtags=[], media_ids=[str(uuid.uuid4())], qa={}, error="Held before publishing: silent",
                                meta={"held_reason": "media_check", "media_problems": ["silent"]}))
    r = await client.post(f"/content/posts/{p.id}/regenerate", headers=o["h"], json={"media_only": True, "publish": True})
    assert r.status_code == 200, r.text
    p = await get_post(o["id"], p.id)
    assert p.status == "planned" and p.text == "Keep me" and p.media_ids == [] and p.error is None
    assert "held_reason" not in p.meta and "media_problems" not in p.meta
    assert p.meta["media_pending"] == {"hold": None} and p.meta["publish_when_ready"] and p.mode == "full_auto"


async def test_noisy_voice_over_is_remade_once_then_held(client, monkeypatch):
    from app.services.jobs import run_inline

    o = await new_org(client)
    yt = await mk_account(o["id"], "youtube", name="HRP AI YouTube")
    p = await add(o["id"], Post(id=uuid.uuid4(), organization_id=o["id"], social_account_id=yt.id, platform="youtube",
                                status="scheduled", mode="full_auto", post_type="video", topic="x", title="x", text="x",
                                hashtags=[], media_ids=[str(uuid.uuid4())], qa={},
                                scheduled_at=datetime.now(UTC) - timedelta(minutes=1), meta={}))

    async def noisy(session, post):
        return ["the voice-over has noises between the words (breaths, air, pops or hiss: about 3 s)"]
    monkeypatch.setattr(media_check, "check_post", noisy)
    r = await run_inline("post.publish", o["id"], {"post_id": str(p.id)})
    assert r["status"] == "planned"
    q = await get_post(o["id"], p.id)
    assert q.status == "planned" and q.media_ids == [] and q.meta["noise_remakes"] == 1 and q.meta["publish_when_ready"]
    # the new take is noisy too: now a person decides
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        x = await s.get(Post, p.id)
        x.status, x.media_ids, x.scheduled_at = "scheduled", [str(uuid.uuid4())], datetime.now(UTC) - timedelta(minutes=1)
        await s.commit()
    await run_inline("post.publish", o["id"], {"post_id": str(p.id)})
    q = await get_post(o["id"], p.id)
    assert q.status == "in_review" and "noises" in q.error
