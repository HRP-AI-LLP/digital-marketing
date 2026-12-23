"""My Offerings: found on the website, analysed into a profile and post ideas, planned at their share of posts,
known by Inbox replies, and managed through the API."""

import random
import uuid

import pytest
from app.services.llm import router as llm_router
from sqlalchemy import select

import app.modules.offerings  # noqa: F401 - registers the job handlers
from app.core.db import SessionLocal, set_tenant
from app.models import CompanyEntity, KnowledgeDocument, KnowledgeSource, Opportunity
from app.services import knowledge, offerings
from tests.test_content import new_org
from tests.test_products import run_job

PAGES = [
    {"url": "https://acme.example/", "title": "Acme AI", "text": "We help factories with AI. " * 20},
    {"url": "https://acme.example/services/ai-consulting", "title": "AI consulting",
     "text": "Our AI consulting finds the 3 processes worth automating in 2 weeks. Workshops with your plant team. " * 5},
    {"url": "https://acme.example/blog/hello", "title": "Hello", "text": "A blog post. " * 30},
]
FOUND = {"offerings": [
    {"name": "AI Consulting", "category": "consultancy", "summary": "Find what to automate first.",
     "urls": ["https://acme.example/services/ai-consulting", "https://made-up.example/x"], "keywords": ["AI strategy"]},
    {"name": "Custom Vision Systems", "category": "ai_solution", "summary": "Cameras that count.", "urls": []},
    {"name": "HRP HRMS", "category": "service", "summary": "Our product", "urls": []},
]}
PROFILE = {
    "tagline": "Know what to automate first", "summary": "A two-week AI consulting engagement for manufacturers.",
    "audience": ["Plant heads"], "problems": ["Unclear where AI pays off"], "deliverables": ["A ranked automation roadmap"],
    "approach": [{"step": "Discovery workshop", "what": "with your plant team"}, "Roadmap"],
    "outcomes": ["Three processes worth automating"], "industries": ["Manufacturing"], "differentiators": ["Plant-floor first"],
    "engagement": ["Two-week project"],
    "post_ideas": [{"title": f"Idea {i}", "angle": "hook", "format": "carousel"} for i in range(12)],
}


@pytest.fixture
def ai(monkeypatch):
    calls = []

    async def fake(session, task, prompt, **kw):
        calls.append({"task": task, "prompt": prompt, "system": kw.get("system")})
        if "List every offering" in prompt:
            return FOUND
        if task == "plan":
            return {"post_ideas": [{"title": "AI Consulting: a new one"}, {"title": "AI Consulting: Idea 0"}]}
        return PROFILE

    monkeypatch.setattr(offerings.llm_router, "complete_json", fake)

    async def no_sitemap(site):
        return []
    monkeypatch.setattr(offerings, "_sitemap_urls", no_sitemap)
    return calls


async def _site(org_id):
    async with SessionLocal() as s:
        set_tenant(s, org_id)
        src = KnowledgeSource(organization_id=uuid.UUID(str(org_id)), kind="website", title="Acme", url="https://acme.example/",
                              status="ready")
        s.add(src)
        await s.flush()
        for p in PAGES:
            await knowledge.add_document(s, src, url=p["url"], title=p["title"], text=p["text"])
        from app.services import content as svc
        b = await svc.get_brand(s, org_id)
        b.settings = {**(b.settings or {}), "media": {"demos": [{"product": "HRP HRMS", "urls": ["https://acme.example/hrms"]}]}}
        await s.commit()


async def test_find_analyse_plan_and_reply(client, ai, monkeypatch):
    o = await new_org(client)
    await _site(o["id"])
    r = await client.post("/offerings/discover", headers=o["h"])
    assert r.status_code == 202, r.text
    job = await run_job(r.json()["job_id"])
    assert job.status == "done", job.error
    found_prompt = ai[0]["prompt"]
    assert "services/ai-consulting" in found_prompt and "blog/hello" not in found_prompt  # blog posts aren't offerings
    assert "leave them out: HRP HRMS" in found_prompt
    d = (await client.get("/offerings", headers=o["h"])).json()
    names = [x["name"] for x in d["offerings"]]
    assert names == ["AI Consulting", "Custom Vision Systems"]  # the product is left out
    ac = d["offerings"][0]
    assert ac["urls"] == ["https://acme.example/services/ai-consulting"] and ac["origin"] == "website"
    assert ac["category_label"] == "Consultancy" and ac["status"] == "queued" and d["discovery"]["added"] == 2

    # analyse: its own page from company knowledge goes into the prompt
    from app.core.db import platform_session
    async with platform_session() as s:
        from app.models import Job
        jobs = (await s.scalars(select(Job).where(Job.kind == "offerings.analyse", Job.organization_id == uuid.UUID(str(o["id"]))))).all()
        ids = [j.id for j in jobs]
    for jid in ids:
        assert (await run_job(jid)).status == "done"
    prof_prompt = next(c["prompt"] for c in ai if c["prompt"].startswith("Offering: AI Consulting"))
    assert "finds the 3 processes worth automating" in prof_prompt
    d = (await client.get("/offerings", headers=o["h"])).json()
    ac = d["offerings"][0]
    assert ac["status"] == "ready" and ac["profile"]["deliverables"] == ["A ranked automation roadmap"]
    assert ac["profile"]["approach"][0] == {"step": "Discovery workshop", "what": "with your plant team"}
    assert len(ac["ideas"]) == 12 and all(i["title"].startswith("AI Consulting") for i in ac["ideas"])
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        ent = await s.scalar(select(CompanyEntity).where(CompanyEntity.type == "service", CompanyEntity.name == "AI Consulting"))
        assert ent.data["offering_profile"]["tagline"] == "Know what to automate first"
        hits = await knowledge.retrieve(s, "automation roadmap manufacturers", k=5)
        assert any("AI Consulting" in (h["title"] or "") for h in hits)

        # the planner: offerings get their share of what My Products leaves
        from app.services import content as svc
        b = await svc.get_brand(s, o["id"])
        b.settings = {**b.settings, "products": {"share": 0}, "offerings": {**b.settings["offerings"], "share": 100}}
        await s.flush()
        opp = await knowledge.next_opportunity(s, None)
        assert opp.source == "offering" and opp.data["offering"] in ("AI Consulting", "Custom Vision Systems")
        b.settings = {**b.settings, "offerings": {**b.settings["offerings"], "share": 0}}
        await s.flush()
        assert await knowledge.next_opportunity(s, None) is None
        # share is of all posts: with products at 50%, a 25% offering share is half of the rest
        b.settings = {**b.settings, "products": {"share": 50}, "offerings": {**b.settings["offerings"], "share": 25}}
        await s.flush()
        rnd = random.Random(3)
        hits = 0
        for _ in range(200):
            hits += 1 if await offerings.next_idea(s, rnd, of_remaining=50) else 0
        assert 12 <= hits <= 24  # 12 + 12 ideas exist; about half of the draws pick one until they run out
        await s.rollback()

    # replies about the offering carry its facts
    from app.models.inbox import InboxItem
    from app.services.inbox import suggest
    prompts = []
    earlier = suggest.llm_router.complete_json  # the offering fake (same router module)

    async def fake_reply(session, task, prompt, **kw):
        if task != "write":
            return await earlier(session, task, prompt, **kw)
        prompts.append(prompt)
        return {"replies": ["Thank you."]}
    monkeypatch.setattr(suggest.llm_router, "complete_json", fake_reply)
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        it = InboxItem(organization_id=uuid.UUID(str(o["id"])), platform="linkedin_org", kind="comment", source="account",
                       text="How long does your AI strategy work take?", author_name="Asha")
        await suggest.suggest_replies(s, it, [], "Where should a plant start with AI?")
        assert "about our offering AI Consulting (named in the comment)" in prompts[-1]
        assert "Two-week project" in prompts[-1]
        assert it.raw["products"][0] == {"product": "AI Consulting", "why": "named in the comment", "kind": "offering"}
        await s.rollback()

    # edit, more ideas, delete (and it isn't found again)
    r = await client.put("/offerings/AI Consulting", headers=o["h"], json={"name": "AI Consulting", "category": "consultancy",
                                                                           "urls": ["https://acme.example/services/ai-consulting"],
                                                                           "summary": "Find what to automate first.", "keywords": ["AI strategy"], "enabled": False})
    assert r.status_code == 200 and r.json()["enabled"] is False and r.json()["job_id"] is None
    r = await client.post("/offerings/AI Consulting/ideas", headers=o["h"])
    assert r.status_code == 202, r.text
    assert (await run_job(r.json()["job_id"])).status == "done"
    titles = [i["title"] for i in (await client.get("/offerings", headers=o["h"])).json()["offerings"][0]["ideas"]]
    assert "AI Consulting: a new one" in titles and titles.count("AI Consulting: Idea 0") == 1
    assert (await client.delete("/offerings/AI Consulting", headers=o["h"])).status_code == 204
    r = await client.post("/offerings/discover", headers=o["h"])
    await run_job(r.json()["job_id"])
    assert [x["name"] for x in (await client.get("/offerings", headers=o["h"])).json()["offerings"]] == ["Custom Vision Systems"]
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        assert await offerings._source(s, "AI Consulting") is None
        assert not [x for x in await offerings.offering_ideas(s, "AI Consulting") if x.status == "new"]


async def test_manual_offering_and_share_cap(client, ai):
    o = await new_org(client)
    r = await client.post("/offerings", headers=o["h"], json={"name": "Data labelling", "category": "service",
                                                              "notes": "We label factory images for model training."})
    assert r.status_code == 201, r.text
    assert (await run_job(r.json()["job_id"])).status == "done"
    assert "We label factory images" in ai[-1]["prompt"]
    r = await client.post("/offerings", headers=o["h"], json={"name": "data labelling"})
    assert r.status_code == 409
    r = await client.post("/offerings", headers=o["h"], json={"name": "X", "category": "nonsense"})
    assert r.status_code == 422
    await client.put("/products/settings", headers=o["h"], json={"share": 80})
    r = await client.put("/offerings/settings", headers=o["h"], json={"share": 50})
    assert r.json() == {"share": 20, "capped": True}


async def test_discover_needs_a_website(client, ai):
    o = await new_org(client)
    from app.models import Organization
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        org = await s.get(Organization, uuid.UUID(str(o["id"])))
        org.website = None
        await s.commit()
    r = await client.post("/offerings/discover", headers=o["h"])
    job = await run_job(r.json()["job_id"])
    assert job.status == "failed"
    d = (await client.get("/offerings", headers=o["h"])).json()
    assert "company website" in d["discovery"]["error"]


async def test_long_tasks_dont_undo_settings_written_meanwhile(client):
    """A background task that loaded the brand earlier must not wipe offerings added while it ran."""
    from app.services import products
    o = await new_org(client)
    async with SessionLocal() as s1:
        set_tenant(s1, o["id"])
        from app.services import content as svc
        stale = await svc.get_brand(s1, o["id"])  # loaded at the start of a long task
        await s1.commit()
        async with SessionLocal() as s2:  # meanwhile: offerings found
            set_tenant(s2, o["id"])
            b2 = await offerings.brand_of(s2, fresh=True)
            offerings.save(b2, items=[offerings.Offering(name="AI Consulting")])
            await s2.commit()
        assert "offerings" not in (stale.settings or {})  # the task's copy is out of date
        products.set_state(await products.fresh_brand(s1), "HRP HRMS", status="ready")
        await s1.commit()
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        b = await offerings.brand_of(s)
        assert [x.name for x in offerings.settings_of(b)["items"]] == ["AI Consulting"]
        assert products.settings_of(b)["state"]["hrp hrms"]["status"] == "ready"



async def test_a_catalog_is_read_in_full(client, monkeypatch):
    """Catalog pages that fill in inside the browser (same text at every ?domain= address) are read in a browser,
    kept in company knowledge, and sent to the AI in batches; the results are merged."""
    o = await new_org(client)
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        src = KnowledgeSource(organization_id=uuid.UUID(str(o["id"])), kind="website", title="Acme", url="https://acme.example/",
                              status="ready")
        s.add(src)
        await s.flush()
        same = "AI Studio. Pick an industry to see its demos. " * 10
        for d in ("bfsi", "health"):
            await knowledge.add_document(s, src, url=f"https://acme.example/ai-studio?domain={d}", title="AI Studio", text=same)
        await knowledge.add_document(s, src, url="https://acme.example/services", title="Services", text="AI consulting. " * 40)
        from app.services import content as svc
        await svc.get_brand(s, o["id"])
        await s.commit()

    async def sitemap(site):
        return ["https://acme.example/ai-studio?domain=bfsi", "https://acme.example/ai-studio?domain=health",
                "https://acme.example/ai-studio?domain=retail"]

    rendered = []

    async def render(urls, progress=None):
        rendered.extend(urls)
        demos = {"bfsi": ["Fraud Detection", "Credit Scoring"], "health": ["Triage Assistant"], "retail": ["Shelf Vision"]}
        return {u: {"url": u, "title": "AI Studio", "text": " ".join(f"{n}: demo for {u[-6:]}. " * 30 for n in demos[u.split("=")[1]])}
                for u in urls}

    calls = []

    async def fake(session, task, prompt, **kw):
        calls.append(prompt)
        names = [n for n in ("Fraud Detection", "Credit Scoring", "Triage Assistant", "Shelf Vision", "AI consulting") if n in prompt]
        return {"offerings": [{"name": n, "category": "ai_solution", "group": "AI Studio", "urls": [], "keywords": [n]} for n in names]}

    monkeypatch.setattr(offerings, "_sitemap_urls", sitemap)
    monkeypatch.setattr(offerings, "_render", render)
    monkeypatch.setattr(offerings, "BATCH_CHARS", 3000)
    monkeypatch.setattr(offerings.llm_router, "complete_json", fake)
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        out = await offerings.discover(s, uuid.UUID(str(o["id"])))
        await s.commit()
    assert sorted(rendered) == ["https://acme.example/ai-studio?domain=bfsi", "https://acme.example/ai-studio?domain=health",
                                "https://acme.example/ai-studio?domain=retail"]
    assert len(calls) > 1  # batches
    assert sorted(out["names"]) == ["AI consulting", "Credit Scoring", "Fraud Detection", "Shelf Vision", "Triage Assistant"]
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        doc = await s.scalar(select(KnowledgeDocument).where(KnowledgeDocument.url == "https://acme.example/ai-studio?domain=bfsi"))
        assert "Fraud Detection" in doc.text  # company knowledge now has what the page really shows
        items = offerings.settings_of(await offerings.brand_of(s))["items"]
        assert {x.group for x in items} == {"AI Studio"}


async def test_a_broken_ai_answer_doesnt_lose_the_run(client, monkeypatch):
    """A broken (cut-off) AI answer splits that part instead of failing the run; offerings found are kept as
    they're found; a run that stops resumes without sending the parts it already read to the AI again."""
    o = await new_org(client)
    oid = uuid.UUID(str(o["id"]))
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        src = KnowledgeSource(organization_id=oid, kind="website", title="Acme", url="https://acme.example/", status="ready")
        s.add(src)
        await s.flush()
        for n in ("Fraud Detection", "Credit Scoring", "Triage Assistant", "Shelf Vision"):
            slug = n.lower().replace(" ", "-")
            await knowledge.add_document(s, src, url=f"https://acme.example/{slug}", title=n, text=f"{n} demo. " * 60)
        from app.services import content as svc
        await svc.get_brand(s, o["id"])
        await s.commit()

    monkeypatch.setattr(offerings, "BATCH_CHARS", 2400)  # two pages per part
    calls: list[str] = []
    state = {"stop_at": None}

    async def fake(session, task, prompt, **kw):
        calls.append(prompt)
        names = [n for n in ("Fraud Detection", "Credit Scoring", "Triage Assistant", "Shelf Vision") if f"## {n}" in prompt]
        if len(names) > 1 and "Fraud Detection" in names:
            raise ValueError("Model did not return valid JSON")  # too long: cut off
        if state["stop_at"] and state["stop_at"] in names:
            raise llm_router.NoProviderError("stopped")
        return {"offerings": [{"name": n, "category": "ai_solution", "urls": [], "keywords": [n]} for n in names]}

    monkeypatch.setattr(offerings.llm_router, "complete_json", fake)

    async def run():
        async with SessionLocal() as s:
            set_tenant(s, o["id"])
            out = await offerings.discover(s, oid)
            await s.commit()
            return out

    state["stop_at"] = "Shelf Vision"
    with pytest.raises(llm_router.NoProviderError):
        await run()
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        names = {x.name for x in offerings.settings_of(await offerings.brand_of(s))["items"]}
    assert {"Fraud Detection", "Credit Scoring"} <= names  # kept although the run stopped

    state["stop_at"] = None
    before = len(calls)
    out = await run()
    resumed = calls[before:]
    assert not any("## Fraud Detection" in p for p in resumed)  # already read: not sent again
    assert "Shelf Vision" in out["names"] and out["skipped"] == 0
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        st = offerings.settings_of(await offerings.brand_of(s))
        assert {x.name for x in st["items"]} >= {"Fraud Detection", "Credit Scoring", "Triage Assistant", "Shelf Vision"}
        assert st["discovery"]["added"] == 4 and "done" not in st["discovery"]


async def test_grid_pages_and_detail(client, monkeypatch):
    """The grid loads offerings a page at a time (filtered on the server); a card's detail comes on its own."""
    o = await new_org(client)
    for i in range(30):
        r = await client.post("/offerings", headers=o["h"], json={
            "name": f"Demo {i:02d}", "category": "ai_solution" if i % 2 else "service", "summary": "x", "group": "AI Studio · Banking" if i < 5 else ""})
        assert r.status_code == 201, r.text
    hh = o["h"]
    p1 = (await client.get("/offerings?limit=24", headers=hh)).json()
    assert len(p1["items"]) == 24 and p1["next_offset"] == 24 and p1["total"] == 30 and p1["counts"] == {"service": 15, "ai_solution": 15}
    assert "ideas" not in p1["items"][0] and "ideas_planned" in p1["items"][0]
    p2 = (await client.get("/offerings?limit=24&offset=24", headers=hh)).json()
    assert len(p2["items"]) == 6 and p2["next_offset"] is None
    f = (await client.get("/offerings?limit=24&category=ai_solution&group=AI Studio · Banking", headers=hh)).json()
    assert f["matched"] == 2 and {x["name"] for x in f["items"]} == {"Demo 01", "Demo 03"}
    s = (await client.get("/offerings?limit=24&q=demo 07", headers=hh)).json()
    assert [x["name"] for x in s["items"]] == ["Demo 07"]
    d = (await client.get("/offerings/Demo 07", headers=hh)).json()
    assert d["name"] == "Demo 07" and "ideas" in d and "profile" in d
    assert (await client.get("/offerings/Nope", headers=hh)).status_code == 404
