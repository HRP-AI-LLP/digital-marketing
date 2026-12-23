"""LinkedIn messages answered by hand: pasted messages, LinkedIn's email alerts read over IMAP (mocked), threading,
de-duplication, Mark as sent."""

import uuid
from email.message import EmailMessage

import pytest
from sqlalchemy import select

from app.core.db import SessionLocal, set_tenant
from app.models.inbox import InboxItem
from app.services.inbox import mail_alerts
from app.services.inbox.sync import get_settings
from app.services.llm import router as llm_router
from tests.conftest import auth, login

ADMIN_PW = "Str0ngPassw0rd!"


def alert(name="Arailym Amirtay", text="Hi Harsha, thanks for connecting. In your post about the city tax portal "
          "migration, what kind of anomaly did the risk scorecard flag first?", mid="<a1@linkedin.com>",
          sender="messages-noreply@linkedin.com") -> bytes:
    m = EmailMessage()
    m["From"] = f'"{name} via LinkedIn" <{sender}>'
    m["To"] = "harsha@example.com"
    m["Subject"] = f"{name.split()[0]} just messaged you"
    m["Date"] = "Mon, 21 Dec 2026 14:24:00 +0530"
    m["Message-ID"] = mid
    m.set_content(
        f"{name}\nBusiness Development Manager at INXY Hosting\n\n{text}\n\n"
        "Reply: https://www.linkedin.com/comm/messaging/thread/2-ZTk3abc==/?lipi=urn%3Ali&midToken=SECRET\n\n"
        "----------------------------------------\n\n"
        "This email was intended for Harsha Rani (Co-Founder @ HRP AI LLP)\n"
        "Learn why we included this: https://www.linkedin.com/help/linkedin/answer/4788\n"
        "Unsubscribe: https://www.linkedin.com/comm/psettings/email-unsubscribe?x=y\n"
        "© 2026 LinkedIn Corporation, 1000 West Maude Avenue, Sunnyvale, CA 94085.")
    m.add_alternative(f"<html><body><p>{name}</p><p>{text}</p></body></html>", subtype="html")
    return bytes(m)


@pytest.fixture(autouse=True)
def no_ai(monkeypatch):
    async def none(*a, **kw):
        raise llm_router.NoProviderError("No AI text provider is set up.")

    monkeypatch.setattr(llm_router, "complete_json", none)


@pytest.fixture(scope="module")
async def org(client, admin):
    hrp = await login(client, "admin@hrpai.in", ADMIN_PW)
    r = await client.post("/platform/organizations", headers=auth(hrp),
                          json={"name": "Hand Inbox", "admin_email": "owner@hand-inbox.in", "admin_name": "Hand Owner"})
    assert r.status_code == 201, r.text
    return await login(client, "owner@hand-inbox.in", r.json()["temporary_password"])


def org_id(t) -> uuid.UUID:
    return uuid.UUID(t["organization"]["id"])


def test_parse_linkedin_alert():
    m = mail_alerts.parse(alert())
    assert m["name"] == "Arailym Amirtay"
    assert m["headline"] == "Business Development Manager at INXY Hosting"
    assert m["text"].startswith("Hi Harsha, thanks for connecting.") and m["text"].endswith("flag first?")
    assert "unsubscribe" not in m["text"].lower() and "http" not in m["text"]
    assert m["url"] == "https://www.linkedin.com/messaging/thread/2-ZTk3abc==/"  # no tracking tokens kept
    assert m["sent_at"].year == 2026
    # other LinkedIn mail (invitations, digests from other senders) is ignored
    assert mail_alerts.parse(alert(sender="invitations@linkedin.com")) is None
    # a sender shown only in the subject
    raw = alert().replace(b'"Arailym Amirtay via LinkedIn"', b'"LinkedIn"')
    assert mail_alerts.parse(raw)["name"] == "Arailym"


async def test_paste_a_message_and_mark_it_sent(client, org):
    r = await client.post("/inbox/messages", headers=auth(org), json={
        "author_name": "Arailym Amirtay", "headline": "BDM at INXY Hosting", "text": "What did the scorecard flag first?",
        "conversation_url": "https://www.linkedin.com/messaging/thread/2-abc/?trk=x"})
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["created"] and d["by_hand"] and not d["can_reply"] and d["reply_limit"] == 8000
    assert "Mark as sent" in d["reply_blocked_reason"] and "Suggest replies" in (d["warning"] or "")
    it = d["item"]
    assert it["kind"] == "message" and it["platform"] == "linkedin_person" and it["via"] == "paste"
    assert it["url"] == "https://www.linkedin.com/messaging/thread/2-abc/" and it["headline"] == "BDM at INXY Hosting"
    assert it["sentiment"] == "question"
    lst = (await client.get("/inbox/items?tab=messages", headers=auth(org))).json()
    assert [x["id"] for x in lst["items"]] == [it["id"]]
    # the same message again is not added twice
    r = await client.post("/inbox/messages", headers=auth(org), json={
        "author_name": "arailym  amirtay", "text": "What did the scorecard flag first?", "suggest": False})
    assert r.status_code == 201 and r.json()["created"] is False and r.json()["item"]["id"] == it["id"]
    # a second message joins the conversation
    r = await client.post("/inbox/messages", headers=auth(org), json={
        "author_name": "Arailym Amirtay", "text": "Also, is there a demo?", "suggest": False})
    second = r.json()["item"]
    assert len(r.json()["thread"]) == 2
    # Send reply isn't possible; Mark as sent records the answer for the whole conversation
    r = await client.post(f"/inbox/items/{second['id']}/reply", headers=auth(org), json={"text": "Hi"})
    assert r.status_code >= 400
    r = await client.post(f"/inbox/items/{second['id']}/sent-by-hand", headers=auth(org), json={"text": "Thanks! Here's the demo."})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["item"]["status"] == "replied" and d["item"]["reply_text"] == "Thanks! Here's the demo."
    assert [m["is_own"] for m in d["thread"]] == [False, False, True]
    first = (await client.get(f"/inbox/items/{it['id']}", headers=auth(org))).json()
    assert first["item"]["status"] == "replied"
    # validation
    r = await client.post("/inbox/messages", headers=auth(org), json={"author_name": "X", "text": "hi", "platform": "x"})
    assert r.status_code == 422
    r = await client.post("/inbox/messages", headers=auth(org), json={"author_name": "X", "text": "hi",
                                                                       "conversation_url": "javascript:alert(1)"})
    assert r.status_code == 400


async def test_email_alerts_become_messages(client, org, monkeypatch):
    r = await client.post("/integrations/providers", headers=auth(org), json={
        "provider": "imap", "name": "Harsha's mailbox",
        "secrets": {"host": "imap.example.com", "port": "993", "security": "ssl", "username": "harsha@example.com",
                    "password": "pw", "folder": "INBOX"}})
    assert r.status_code == 201, r.text
    from app.api.integrations import TESTERS
    from app.modules import load_all

    load_all()
    assert "imap" in TESTERS

    calls = []

    def fake_read(sec, state):
        calls.append(dict(state))
        assert sec["host"] == "imap.example.com"
        return {"uidvalidity": 7, "last_uid": 12, "emails": [
            alert(), alert(name="Rohit Sharma", text="Can we talk pricing?", mid="<a2@linkedin.com>"),
            alert(sender="invitations@linkedin.com", mid="<a3@linkedin.com>")]}

    monkeypatch.setattr(mail_alerts, "read_new", fake_read)
    oid = org_id(org)

    async def run(force=True):
        async with SessionLocal() as s:
            set_tenant(s, oid)
            st = await get_settings(s, oid)
            out = await mail_alerts.collect(s, oid, st, force=force)
            await s.commit()
            return [i.author_name for i in out]

    assert sorted(await run()) == ["Arailym Amirtay", "Rohit Sharma"]
    assert await run() == []  # the same emails again: nothing new
    assert calls[1]["last_uid"] == 12 and calls[1]["uidvalidity"] == 7
    assert await run(force=False) == [] and len(calls) == 2  # not again within minutes

    async with SessionLocal() as s:
        set_tenant(s, oid)
        rows = (await s.scalars(select(InboxItem).where(InboxItem.author_name == "Rohit Sharma"))).all()
        assert len(rows) == 1 and rows[0].raw["via"] == "email" and rows[0].raw["by_hand"]
        assert rows[0].url == "https://www.linkedin.com/messaging/thread/2-ZTk3abc==/"

    st = (await client.get("/inbox/status", headers=auth(org))).json()["mail_alerts"]
    assert st[0]["name"] == "Harsha's mailbox" and st[0]["ok"] is True and st[0]["added"] == 0
    assert "password" not in str(st)

    def broken(sec, state):
        raise mail_alerts.MailAlertError("The mail server refused the sign-in.")

    monkeypatch.setattr(mail_alerts, "read_new", broken)
    await run()
    st = (await client.get("/inbox/status", headers=auth(org))).json()["mail_alerts"]
    assert st[0]["ok"] is False and "refused" in st[0]["message"]
