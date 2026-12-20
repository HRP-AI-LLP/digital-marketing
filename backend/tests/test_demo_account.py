"""Demo sign-in (demo@hrpai.in): password only (no authenticator code), every module, read-only, problems hidden."""

import uuid

from sqlalchemy import select, update

from app.core import demo
from app.core.db import SessionLocal, platform_session, set_tenant
from app.models import Notification, Post, SocialAccount, User
from tests.conftest import auth, login

ADMIN_PW = "Str0ngPassw0rd!"


async def _demo_user(client, admin_tokens) -> tuple[dict, str]:
    h = auth(admin_tokens)
    roles = {r["name"]: r["id"] for r in (await client.get("/roles", headers=h)).json()}
    viewer = next((rid for name, rid in roles.items() if "view" in name.lower()), next(iter(roles.values())))
    async with platform_session() as s:
        await s.execute(update(User).where(User.email == "demo@hrpai.in").values(email=f"old-{uuid.uuid4().hex[:6]}@x.in"))
        await s.commit()
    r = await client.post("/users", headers=h, json={"email": "demo@hrpai.in", "full_name": "Demo", "role_ids": [viewer]})
    assert r.status_code == 201, r.text
    return r.json(), r.json()["temporary_password"]


async def test_demo_sign_in_is_read_only_and_quiet(client, admin):
    a = await login(client, "admin@hrpai.in", ADMIN_PW)
    org = uuid.UUID(a["organization"]["id"])
    _, temp = await _demo_user(client, a)

    # first sign-in: set the password once (allowed only while it's required)
    t = await login(client, "demo@hrpai.in", temp)
    assert t["demo"] is True and t["two_factor_setup_required"] is False
    assert "content.create" in t["permissions"] and "integration.manage" in t["permissions"]  # every module
    r = await client.post("/auth/change-password", headers=auth(t),
                          json={"current_password": temp, "new_password": "DemoPassw0rd!x"})
    assert r.status_code == 200, r.text

    # an authenticator on the account is skipped for the demo
    async with platform_session() as s:
        u = await s.scalar(select(User).where(User.email == "demo@hrpai.in"))
        u.totp_enabled, u.totp_secret = True, "JBSWY3DPEHPK3PXP"
        await s.commit()
    r = await client.post("/auth/login", json={"email": "demo@hrpai.in", "password": "DemoPassw0rd!x"})
    assert r.status_code == 200 and "access_token" in r.json() and r.json()["demo"] is True
    t = r.json()
    h = auth(t)

    # read-only: changes are refused with a plain message, reads work, theme/language and sign-out still work
    r = await client.post("/auth/change-password", headers=h, json={"current_password": "DemoPassw0rd!x",
                                                                     "new_password": "Other0ne!pass"})
    assert r.status_code == 403 and r.json()["detail"] == demo.VIEW_ONLY
    r = await client.post("/content/posts", headers=h, json={"platform": "x", "text": "hi"})
    assert r.status_code == 403 and r.json()["detail"] == demo.VIEW_ONLY
    r = await client.post("/users", headers=h, json={"email": "x@y.in", "full_name": "X", "role_ids": []})
    assert r.status_code == 403
    assert (await client.get("/social/accounts", headers=h)).status_code == 200

    # problems hidden: a lost connection looks connected, failed posts and failure counts disappear, no warnings
    async with SessionLocal() as s:
        set_tenant(s, org)
        acc = SocialAccount(organization_id=org, platform="linkedin_person", external_id=f"demo-{uuid.uuid4().hex[:6]}",
                            name="Broken", status="expired", status_message="Access ended. Reconnect.", settings={},
                            handle="x")
        s.add(acc)
        await s.flush()
        bad = Post(organization_id=org, social_account_id=acc.id, platform="linkedin_person", status="failed",
                   post_type="text", text="oops", error="Couldn't publish: 401", hashtags=[], media_ids=[], qa={}, meta={})
        good = Post(organization_id=org, social_account_id=acc.id, platform="linkedin_person", status="draft",
                    post_type="text", text="fine", hashtags=[], media_ids=[], qa={}, meta={})
        s.add_all([bad, good])
        await s.commit()
    try:
        accs = (await client.get("/social/accounts", headers=h)).json()
        accs = accs if isinstance(accs, list) else accs.get("items", accs)
        mine = next(x for x in accs if x["id"] == str(acc.id))
        assert mine["status"] == "connected" and mine["status_message"] is None and mine["token_expires_at"] is None
        posts = (await client.get("/content/posts", headers=h)).json()
        items = posts if isinstance(posts, list) else posts["items"]
        ids = {p["id"] for p in items}
        assert str(bad.id) not in ids and str(good.id) in ids
        assert all(not p.get("error") for p in items)
        dash = (await client.get("/dashboard", headers=h))
        if dash.status_code == 200:
            assert '"failed": 0' in dash.text.replace(" ", "").replace(":", ": ") or "failed" not in dash.text
        n = (await client.get("/notifications", headers=h)).json()
        assert n == {"unread": 0, "items": []}

        # the administrator still sees the truth
        accs = (await client.get("/social/accounts", headers=auth(a))).json()
        accs = accs if isinstance(accs, list) else accs.get("items", accs)
        assert next(x for x in accs if x["id"] == str(acc.id))["status"] == "expired"
    finally:
        async with SessionLocal() as s:
            set_tenant(s, org)
            for p in (bad, good):
                await s.delete(await s.get(Post, p.id))
            (await s.get(SocialAccount, acc.id)).status = "removed"
            await s.commit()
        async with platform_session() as s:
            await s.execute(update(User).where(User.email == "demo@hrpai.in").values(email=f"old-{uuid.uuid4().hex[:6]}@x.in"))
            await s.commit()


def test_scrub_rules():
    data = {"items": [{"id": 1, "status": "failed"}, {"id": 2, "status": "published", "error": "x"}],
            "counts": {"failed": 3, "published": 5}, "account": {"status": "expired", "status_message": "Reconnect"},
            "models": [{"model": "m", "state": "cooldown", "until": "2026", "reason": "Rate limit reached"}],
            "activity": [{"action": "publish_failed"}, {"action": "download_report"}]}
    out = demo.scrub(data)
    assert out["items"] == [{"id": 2, "status": "published", "error": None}]
    assert out["counts"] == {"failed": 0, "published": 5}
    assert out["account"] == {"status": "connected", "status_message": None}
    assert out["models"][0]["state"] == "ok" and out["models"][0]["until"] is None
    assert out["activity"] == [{"action": "download_report"}]
    assert not demo.write_allowed("POST", "/api/v1/content/posts")
    assert demo.write_allowed("POST", "/api/v1/auth/logout") and demo.write_allowed("GET", "/api/v1/anything")
    assert demo.write_allowed("POST", "/api/v1/auth/change-password", must_change_password=True)
    assert not demo.write_allowed("POST", "/api/v1/auth/change-password")
