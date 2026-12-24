"""Launches: catalog, campaign dates, AI-written listings within each site's limits (Show HN rules), tracking
(Hacker News public API), reminders, and review requests to real customers (never twice in 90 days)."""

import uuid
from datetime import date

import pytest
from sqlalchemy import select, text

import app.modules.launches  # noqa: F401 - registers the job handlers
from app.core.db import SessionLocal, platform_session, set_tenant
from app.models.launches import Launch
from app.services import launches
from app.services.jobs import run_inline
from app.services.llm import router as llm_router
from tests.test_content import new_org


async def _product(org_id):
    async with SessionLocal() as s:
        set_tenant(s, org_id)
        from app.services import content as svc
        b = await svc.get_brand(s, org_id)
        b.settings = {**(b.settings or {}), "media": {"demos": [
            {"product": "HRP HRMS", "urls": ["https://hrpai.in/products/hrms"], "notes": "Payroll and attendance for Indian SMEs"}]}}
        await s.commit()


def test_campaign_dates_follow_each_sites_rhythm():
    d = launches.schedule(["producthunt", "hackernews", "peerlist", "uneed", "crunchbase", "reddit"], date(2026, 12, 28))
    assert d["crunchbase"] == date(2026, 12, 28)  # profiles on day one
    assert d["peerlist"].weekday() == 0  # Peerlist launches on Mondays
    assert d["producthunt"].weekday() in (1, 2, 3) and (d["producthunt"] - date(2026, 12, 28)).days >= 7
    assert d["hackernews"] > d["producthunt"] and d["reddit"] > d["hackernews"]


async def test_plan_write_submit_track_and_remind(client, monkeypatch):
    o = await new_org(client)
    await _product(o["id"])
    h = o["h"]
    r = await client.get("/launches", headers=h)
    assert r.status_code == 200, r.text
    d = r.json()
    assert {p["id"] for p in d["platforms"]} >= {"producthunt", "hackernews", "reddit", "g2", "trustpilot", "crunchbase",
                                                 "saashub", "devto", "capterra", "clutch", "googlebusiness"}
    assert len(d["platforms"]) == 30
    assert any(s["name"] == "HRP HRMS" and s["kind"] == "product" for s in d["subjects"])

    calls = []

    async def fake(session, task, prompt, **kw):
        calls.append(prompt)
        if "Hacker News" in prompt:
            return {"title": "Show HN: HRP HRMS – the BEST payroll app ever!!! 🚀", "url": "x", "text": "We built it because…"}
        return {"name": "HRP HRMS", "tagline": "Payroll and attendance for Indian SMEs, without spreadsheets or pain",
                "description": "x" * 400, "first_comment": "Hi, I'm Prashant…", "topics": ["HR", "SaaS", "India"]}

    monkeypatch.setattr(llm_router, "complete_json", fake)
    r = await client.post("/launches/plan", headers=h, json={"subject_kind": "product", "subject": "HRP HRMS",
                                                            "platforms": ["producthunt", "hackernews", "trustpilot"],
                                                            "start": "2026-12-28", "write_now": False})
    assert r.status_code == 201, r.text
    made = {x["platform"]: x for x in r.json()["created"]}
    assert made["trustpilot"]["subject_kind"] == "company"  # one company profile, not per product
    assert "utm_source=producthunt" in made["producthunt"]["link"]
    # planning again skips what's already planned
    r = await client.post("/launches/plan", headers=h, json={"subject_kind": "product", "subject": "HRP HRMS",
                                                            "platforms": ["producthunt"], "write_now": False})
    assert r.json()["skipped"] == 1

    for pid in ("producthunt", "hackernews"):
        await run_inline("launches.write", o["id"], {"launch_id": made[pid]["id"]})
    d = {x["platform"]: x for x in (await client.get("/launches", headers=h)).json()["launches"]}
    ph, hn = d["producthunt"], d["hackernews"]
    assert ph["status"] == "ready" and len(ph["copy"]["tagline"]) <= 60 and len(ph["copy"]["description"]) <= 260
    assert ph["copy"]["topics"] == "HR, SaaS, India"
    assert hn["copy"]["title"].startswith("Show HN: ") and "!" not in hn["copy"]["title"] and "🚀" not in hn["copy"]["title"]
    assert "utm_source=hackernews" in hn["copy"]["url"]
    assert any("Payroll and attendance for Indian SMEs" in c for c in calls)  # the product's facts are used

    # submitted: the Hacker News public API gives score and comments
    import httpx

    real = httpx.AsyncClient

    def handler(req):
        assert "hacker-news.firebaseio.com/v0/item/4242.json" in str(req.url)
        return httpx.Response(200, json={"score": 57, "descendants": 23})

    monkeypatch.setattr(launches.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    r = await client.put(f"/launches/{hn['id']}", headers=h, json={
        "status": "submitted", "listing_url": "https://news.ycombinator.com/item?id=4242"})
    assert r.status_code == 200, r.text
    assert r.json()["metrics"]["score"] == 57 and r.json()["metrics"]["comments"] == 23 and r.json()["submitted_at"]
    # editing the text keeps each site's limits
    r = await client.put(f"/launches/{ph['id']}", headers=h, json={"copy": {"tagline": "y" * 100, "nope": "z"}})
    assert len(r.json()["copy"]["tagline"]) == 60 and "nope" not in r.json()["copy"]

    # reminders on the day, once
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        lr = await s.get(Launch, uuid.UUID(ph["id"]))
        lr.planned_for = date.today()
        await s.commit()
    sent = []

    async def notify(org_id, event, title, body=None, **kw):
        sent.append((event, title))

    monkeypatch.setattr("app.services.notify.notify_org", notify)
    out = await run_inline("launches.daily", o["id"], {})
    assert out["reminded"] >= 1 and sent and sent[0][0] == "launch_due"
    out = await run_inline("launches.daily", o["id"], {})
    assert out["reminded"] == 0


async def test_review_requests_go_to_real_customers_once(client, monkeypatch):
    o = await new_org(client)
    h = o["h"]
    r = await client.post("/launches/reviews/invite", headers=h, json={
        "platform": "trustpilot", "recipients": [{"name": "Asha", "email": "asha@example.com"}], "message": "Hi {name}, {link}"})
    assert r.status_code == 400 and "review link" in r.json()["detail"]
    r = await client.put("/launches/reviews/settings", headers=h, json={"domain": "https://www.hrpai.in/"})
    assert r.json()["trustpilot_link"] == "https://www.trustpilot.com/evaluate/hrpai.in"

    from app.services import mailer

    async def sender(session, org, sid):
        return object()

    mails = []

    async def send(cfg, to, subject, body, **kw):
        if "bad" in to:
            raise OSError("mailbox unavailable")
        mails.append((to, body))

    monkeypatch.setattr(mailer, "pick_sender", sender)
    monkeypatch.setattr("app.services.notify.send_email", send)
    r = await client.post("/launches/reviews/invite", headers=h, json={
        "platform": "trustpilot", "message": "Hi {name}, would you share your honest experience? {link}",
        "recipients": [{"name": "Asha Verma", "email": "asha@example.com"}, {"name": "", "email": "bad@example.com"}]})
    assert r.status_code == 200, r.text
    assert r.json() == {"sent": 1, "failed": 1, "skipped": 0}
    assert mails[0][0] == "asha@example.com" and "Hi Asha," in mails[0][1] and "trustpilot.com/evaluate/hrpai.in" in mails[0][1]
    r = await client.post("/launches/reviews/invite", headers=h, json={
        "platform": "trustpilot", "message": "Hi {name} {link}", "recipients": [{"name": "Asha", "email": "ASHA@example.com"}]})
    assert r.json()["skipped"] == 1  # not asked twice
    inv = (await client.get("/launches/reviews/invites", headers=h)).json()
    assert inv["counts"] == {"sent": 1, "failed": 1}
    async with platform_session() as s:
        raw = (await s.execute(text("SELECT email FROM review_invites LIMIT 1"))).scalar()
        assert raw.startswith("v2.")  # customers' addresses are encrypted
    r = await client.put(f"/launches/reviews/invites/{inv['items'][-1]['id']}", headers=h, json={"status": "reviewed"})
    assert r.json()["status"] == "reviewed"
