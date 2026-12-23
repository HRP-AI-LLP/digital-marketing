"""DPDP: AES-256-GCM encryption with key rotation, transparent field encryption of private data, masking (AI prompts,
logs, IP addresses), privacy settings, data requests (find, export, erase, not collected again), the breach register,
the retention sweep, each user's own data and re-encryption of older rows."""

import base64
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select, text

from app.core import crypto, logsafe, pii
from app.core.config import get_settings
from app.core.db import SessionLocal, platform_session, set_tenant
from app.models import AuditLog
from app.models.inbox import InboxItem
from app.services import audit
from app.services.inbox import by_hand
from app.services.inbox.base import Incoming
from app.services.inbox.store import store
from app.services.llm import router as llm_router
from tests.conftest import auth, login

ADMIN_PW = "Str0ngPassw0rd!"


@pytest.fixture(scope="module")
async def org(client, admin):
    hrp = await login(client, "admin@hrpai.in", ADMIN_PW)
    r = await client.post("/platform/organizations", headers=auth(hrp),
                          json={"name": "Privacy Co", "admin_email": "owner@privacy-co.in", "admin_name": "Priya Owner"})
    assert r.status_code == 201, r.text
    return await login(client, "owner@privacy-co.in", r.json()["temporary_password"])


def oid(t) -> uuid.UUID:
    return uuid.UUID(t["organization"]["id"])


@pytest.fixture(autouse=True)
def no_ai(monkeypatch):
    async def none(*a, **kw):
        raise llm_router.NoProviderError("No AI text provider is set up.")

    monkeypatch.setattr(llm_router, "complete_json", none)


# ----------------------------------------------------------------------------- crypto
def test_aes_gcm_reads_old_values_and_rotates(monkeypatch):
    tok = crypto.encrypt_json({"a": 1})
    assert tok.startswith("v2." + crypto.current_kid() + ".") and crypto.decrypt_json(tok) == {"a": 1}
    # a value written before (Fernet) is still read, and reencrypt moves it to v2
    old = crypto._keys()[0].fernet.encrypt(b'{"b": 2}').decode()
    assert crypto.decrypt_json(old) == {"b": 2}
    assert crypto.reencrypt(old).startswith("v2.") and crypto.decrypt_json(crypto.reencrypt(old)) == {"b": 2}
    # tampering is detected (authenticated encryption)
    bad = tok[:-4] + ("AAAA" if not tok.endswith("AAAA") else "BBBB")
    assert crypto.decrypt_json(bad) == {}
    # rotation: a new key, the old one kept to read
    import hashlib

    st = get_settings()
    current = st.encryption_key or base64.urlsafe_b64encode(
        hashlib.sha256(("dm-secrets:" + st.secret_key).encode()).digest()).decode()
    monkeypatch.setattr(st, "encryption_key", Fernet.generate_key().decode())
    monkeypatch.setattr(st, "encryption_keys_old", current)
    crypto.reset_keys()
    try:
        assert crypto.decrypt_json(tok) == {"a": 1}  # read with the old key
        assert not crypto.is_current(tok) and crypto.is_current(crypto.reencrypt(tok))
        assert crypto.decrypt_json(old) == {"b": 2}
    finally:
        monkeypatch.undo()
        crypto.reset_keys()
    assert crypto.decrypt_json(tok) == {"a": 1}


def test_masking():
    t = ("Call +91 98765 43210, mail ravi.k@acme.in, PAN ABCDE1234F, Aadhaar 2345 6789 0123, "
         "card 4111 1111 1111 1111, a/c no 123456789012, upi ravi@okhdfc. Order 2026-12-23 12345.")
    r = pii.redact(t)
    for leak in ("98765", "ravi.k@", "ABCDE1234F", "2345 6789", "4111", "123456789012", "ravi@okhdfc"):
        assert leak not in r
    assert "2026-12-23 12345" in r
    assert pii.mask_ip("203.0.113.45") == "203.0.113.x" and pii.mask_email("admin@hrpai.in").endswith("@hrpai.in")
    assert "prashant@" not in logsafe.redact("signed in prashant@hrpai.in")


# ----------------------------------------------------------------------------- field encryption
async def test_private_data_is_encrypted_at_rest(client, org):
    o = oid(org)
    async with SessionLocal() as s:
        set_tenant(s, o)
        dm, _ = await by_hand.add(s, o, author_name="Asha Verma", text="My number is 9876543210, call me")
        s.add(InboxItem(organization_id=o, source="account", platform="bluesky", kind="comment", dedupe_key=f"c:{uuid.uuid4()}",
                        text="Love this post", author_name="Public Person", is_own=False, status="new", ai_suggestions=[], raw={}))
        dm.ai_suggestions = ["Thanks Asha!"]
        audit.record(s, action="test.ip", organization_id=o, summary="ip test", ip="203.0.113.45")
        await s.commit()
        dm_id = dm.id
        assert dm.text.startswith("My number")  # the object keeps plain text after saving
    async with platform_session() as s:
        raw_dm = (await s.execute(text("SELECT text, ai_suggestions::text FROM inbox_items WHERE id = :i"), {"i": dm_id})).one()
        assert raw_dm[0].startswith("v2.") and "9876543210" not in raw_dm[0] and "_enc" in raw_dm[1]
        raw_c = (await s.execute(text("SELECT text FROM inbox_items WHERE author_name = 'Public Person'"))).scalar()
        assert raw_c == "Love this post"  # public comments stay searchable
        ip = (await s.execute(text("SELECT ip_address FROM audit_logs WHERE action = 'test.ip'"))).scalar()
        assert ip.startswith("v2.")
    async with SessionLocal() as s:
        set_tenant(s, o)
        it = await s.get(InboxItem, dm_id)
        assert it.text == "My number is 9876543210, call me" and it.ai_suggestions == ["Thanks Asha!"]
        a = await s.scalar(select(AuditLog).where(AuditLog.action == "test.ip"))
        assert a.ip_address == "203.0.113.45"
    r = await client.get("/audit?q=ip test", headers=auth(org))
    assert r.json()["items"][0]["ip_address"] == "203.0.113.x"  # masked on screen
    # the detail page still reads it
    r = await client.get(f"/inbox/items/{dm_id}", headers=auth(org))
    assert r.json()["item"]["text"].startswith("My number")


async def test_ai_never_sees_identifiers(client, org, monkeypatch):
    seen = []

    async def fake(session, task, prompt, **kw):
        seen.append(prompt)
        return {"replies": ["Thanks for reaching out!", "Happy to help.", "We'll get back to you."]}

    monkeypatch.setattr(llm_router, "complete_json", fake)
    r = await client.post("/inbox/messages", headers=auth(org), json={
        "author_name": "Rohit Kumar", "text": "Email me at rohit@corp.in or call +91 99887 76655 about pricing"})
    assert r.status_code == 201, r.text
    joined = "\n".join(seen)
    assert seen and "rohit@corp.in" not in joined and "99887" not in joined and "[email]" in joined


# ----------------------------------------------------------------------------- privacy module
async def test_settings_requests_erasure_and_breaches(client, org):
    h = auth(org)
    r = await client.get("/privacy", headers=h)
    assert r.status_code == 200, r.text
    d = r.json()
    assert {c["key"] for c in d["checklist"]} >= {"encryption", "mask_ai", "retention", "notice", "breaches"}
    r = await client.put("/privacy/settings", headers=h, json={"retention": {"private_messages_days": 30}, "sweep": True})
    assert r.status_code == 400 and "365" in r.json()["detail"]
    r = await client.put("/privacy/settings", headers=h, json={
        "grievance": {"name": "Priya Owner", "email": "privacy@privacy-co.in", "phone": ""},
        "retention": {"private_messages_days": 400}, "sweep": False})
    assert r.status_code == 200, r.text
    assert next(c for c in r.json()["checklist"] if c["key"] == "notice")["ok"]
    n = (await client.get("/privacy/notice", headers=h)).json()
    assert "Privacy Co" in n["notice"] and n["grievance"]["email"] == "privacy@privacy-co.in"

    # a person asks for their data, then for erasure
    await client.post("/inbox/messages", headers=h, json={"author_name": "Meena Iyer", "text": "Please delete my data", "suggest": False})
    r = await client.post("/privacy/requests", headers=h, json={"kind": "erasure", "subject": "Meena Iyer", "contact": "meena@x.in"})
    assert r.status_code == 201, r.text
    req = r.json()
    assert req["days_left"] in (89, 90) and req["contact"] == "meena@x.in"
    async with platform_session() as s:
        raw = (await s.execute(text("SELECT subject FROM privacy_requests WHERE id = :i"), {"i": req["id"]})).scalar()
        assert raw.startswith("v2.")  # the requester's identity is encrypted too
    f = (await client.post(f"/privacy/requests/{req['id']}/find", headers=h, json={"query": "Meena"})).json()
    assert f["private_messages"] == 1 and "Meena Iyer" in f["names"]
    ex = await client.post(f"/privacy/requests/{req['id']}/export", headers=h, json={"query": "Meena"})
    assert ex.json()["messages_and_comments"][0]["text"] == "Please delete my data"
    r = await client.post(f"/privacy/requests/{req['id']}/erase", headers=h, json={"query": "Meena"})
    assert r.status_code == 400  # needs confirming
    r = await client.post(f"/privacy/requests/{req['id']}/erase", headers=h, json={"query": "Meena", "confirm": True})
    assert r.json()["erased"]["private_messages"] == 1
    assert (await client.post(f"/privacy/requests/{req['id']}/find", headers=h, json={"query": "Meena"})).json()["private_messages"] == 0
    # an erased person isn't collected again
    async with SessionLocal() as s:
        set_tenant(s, oid(org))
        made = await store(s, oid(org), [Incoming(external_id="x1", url="https://example.com/x1", text="hi again",
                                                  author_name="Meena Iyer", kind="message")], account=None,
                           source="listening", platform="linkedin_person")
        assert made == []
    r = await client.put(f"/privacy/requests/{req['id']}", headers=h, json={"status": "done", "outcome": "Erased on request"})
    assert r.json()["status"] == "done" and r.json()["closed_at"]

    # breach register: 72-hour clock
    aware = (datetime.now(UTC) - timedelta(hours=80)).isoformat()
    b = (await client.post("/privacy/breaches", headers=h, json={"title": "Laptop lost", "aware_at": aware,
                                                                 "data_types": ["Private messages"]})).json()
    assert b["board_report_overdue"] and b["cert_in_overdue"]
    b = (await client.put(f"/privacy/breaches/{b['id']}", headers=h, json={"step": "board_report"})).json()
    assert not b["board_report_overdue"] and b["steps"]["board_report"]
    d = (await client.get("/privacy", headers=h)).json()
    assert d["counts"]["breaches_open"] == 1

    # my own data
    r = await client.get("/privacy/my-data", headers=h)
    assert r.status_code == 200 and r.json()["profile"]["email"] == "owner@privacy-co.in"
    assert "password" not in str(r.json()["profile"]).lower()


async def test_retention_sweep_and_reencrypt(client, org):
    from app.core import rekey
    from app.services import privacy

    o = oid(org)
    old = datetime.now(UTC) - timedelta(days=900)
    async with SessionLocal() as s:
        set_tenant(s, o)
        await by_hand.add(s, o, author_name="Old Sender", text="an old message", sent_at=old)
        await s.commit()
    # a private message written before field encryption existed (plain text in the table)
    legacy = uuid.uuid4()
    async with platform_session() as s:
        await s.execute(text(
            "INSERT INTO inbox_items (id, organization_id, source, platform, kind, dedupe_key, text, is_own, status, "
            "ai_suggestions, raw, created_at, updated_at) VALUES (:i, :o, 'account', 'bluesky', 'message', :k, "
            "'legacy secret', false, 'new', '[]', '{}', now(), now())"), {"i": legacy, "o": o, "k": f"legacy:{legacy}"})
        await s.commit()
    await rekey.run()
    async with platform_session() as s:
        raw = (await s.execute(text("SELECT text FROM inbox_items WHERE id = :i"), {"i": legacy})).scalar()
        assert raw.startswith("v2.")
    async with SessionLocal() as s:
        set_tenant(s, o)
        assert await privacy.sweep(s, o) is None  # off
        row = await privacy.settings_row(s, o)
        row.settings = {**row.settings, "sweep": True}
        await s.commit()
        counts = await privacy.sweep(s, o)
        await s.commit()
        assert counts["private_messages"] >= 1
        assert await s.scalar(select(InboxItem).where(InboxItem.author_name == "Old Sender")) is None
