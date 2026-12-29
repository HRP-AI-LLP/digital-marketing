"""Editing a published YouTube video's title / description / hashtags sends them to YouTube (videos.update)."""

import uuid

from app.models import Post
from app.services.social import google
from app.services.social.common import PublishError
from tests.test_content import add, get_post, mk_account, new_org


async def test_published_youtube_edit(client, monkeypatch):
    o = await new_org(client)
    yt = await mk_account(o["id"], "youtube", name="YT")
    li = await mk_account(o["id"], "linkedin_org", name="LI")
    p = await add(o["id"], Post(id=uuid.uuid4(), organization_id=o["id"], social_account_id=yt.id, platform="youtube",
                                status="published", mode="manual", post_type="video", title="T", text="Old",
                                hashtags=["a"], media_ids=[], qa={}, meta={}, external_id="vid123",
                                external_url="https://youtu.be/vid123"))
    sent = []

    async def fake_update(session, post):
        sent.append((post.title, post.text, list(post.hashtags)))

    monkeypatch.setattr(google, "update_youtube_details", fake_update)
    r = await client.patch(f"/content/posts/{p.id}", headers=o["h"],
                           json={"text": "New description\n\nChapters\n0:00 Intro", "title": "New", "hashtags": ["#Python"]})
    assert r.status_code == 200, r.text
    assert sent == [("New", "New description\n\nChapters\n0:00 Intro", ["Python"])]
    assert (await get_post(o["id"], p.id)).text.startswith("New description")
    r = await client.patch(f"/content/posts/{p.id}", headers=o["h"], json={"link_url": "https://x.in"})
    assert r.status_code == 409

    async def broken(session, post):
        raise PublishError("Updating a published video needs one more YouTube permission.", reconnect=True)

    monkeypatch.setattr(google, "update_youtube_details", broken)
    r = await client.patch(f"/content/posts/{p.id}", headers=o["h"], json={"text": "Other"})
    assert r.status_code == 400 and "permission" in r.json()["detail"]
    assert (await get_post(o["id"], p.id)).text.startswith("New description")  # nothing saved

    other = await add(o["id"], Post(id=uuid.uuid4(), organization_id=o["id"], social_account_id=li.id,
                                    platform="linkedin_org", status="published", mode="manual", post_type="text",
                                    text="x", hashtags=[], media_ids=[], qa={}, meta={}, external_id="urn:1"))
    assert (await client.patch(f"/content/posts/{other.id}", headers=o["h"], json={"text": "y"})).status_code == 409


async def test_failed_email_is_explained_and_shown(client, monkeypatch):
    import aiosmtplib

    from app.core.crypto import encrypt_json
    from app.core.db import SessionLocal, set_tenant
    from app.models import ProviderConfig
    from app.services import notify

    o = await new_org(client)
    cfg = await add(o["id"], ProviderConfig(id=uuid.uuid4(), organization_id=o["id"], kind="smtp", provider="smtp",
                                            name="Mailbox", settings={}, enabled=True,
                                            secrets_enc=encrypt_json({"host": "smtpout.secureserver.net", "port": 465,
                                                                      "username": "a@b.in", "password": "x"})))

    async def refuse(*a, **k):
        raise aiosmtplib.SMTPAuthenticationError(535, "Authentication failed")

    monkeypatch.setattr(aiosmtplib, "send", refuse)
    try:
        await notify.send_email(cfg, "x@y.in", "Hi", "Body")
        raise AssertionError("should fail")
    except notify.SMTPSendError as e:
        assert "username or password" in str(e)
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        row = await s.get(ProviderConfig, cfg.id)
        assert row.last_test_ok is False and row.last_test_message.startswith("The last email failed")

    async def ok(*a, **k):
        return None

    monkeypatch.setattr(aiosmtplib, "send", ok)
    cfg.last_test_ok, cfg.last_test_message = False, "The last email failed: x"
    await notify.send_email(cfg, "x@y.in", "Hi", "Body")
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        assert (await s.get(ProviderConfig, cfg.id)).last_test_ok is True
    assert "465 with SSL" in notify.explain_smtp_error(Exception("[SSL: WRONG_VERSION_NUMBER] wrong version number"),
                                                       "h", 587, "ssl")
