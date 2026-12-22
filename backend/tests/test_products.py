"""My Products: demo sign-in with a workspace code (kept encrypted), reading every screen, the AI profile, post ideas
in the planner (a share of posts, products taking turns), grounding, and the API."""

import functools
import http.server
import json
import random
import threading
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select

import app.modules.products  # noqa: F401 - registers the job handlers
from app.core.config import get_settings
from app.core.db import SessionLocal, platform_session, set_tenant
from app.models import BrandProfile, CompanyEntity, Job, KnowledgeDocument, KnowledgeSource, Opportunity
from app.services import knowledge, media_policy, media_render, products
from app.services.jobs import Worker
from tests.test_content import new_org

PW_DEMO = "Demo-123"


@pytest_asyncio.fixture(scope="module", loop_scope="session", autouse=True)
async def storage_env(tmp_path_factory):
    s = get_settings()
    old = s.storage_dir
    s.storage_dir = str(tmp_path_factory.mktemp("storage"))
    yield
    s.storage_dir = old
    await media_render.shutdown()


@pytest.fixture
def product_site(tmp_path):
    """A demo with a company-code box on its sign-in page and a menu of modules."""
    guard = "<script>if(localStorage.getItem('ok')!=='1')location.href='login.html'</script>"
    nav = ("<aside class='sidebar'><a href='app.html'>Dashboard</a> <a href='payroll.html'>Payroll</a> "
           "<a href='leave.html'>Leave</a> <a href='logout.html'>Log out</a> <a href='https://elsewhere.example/x'>Out</a></aside>")
    (tmp_path / "login.html").write_text(
        "<!doctype html><form id=f><label for=c>Company code</label><input id=c name=company type=text>"
        "<input name=email type=text placeholder='Email'><input name=pw type=password><button>Sign in</button></form>"
        "<script>document.getElementById('f').onsubmit=e=>{e.preventDefault();const d=new FormData(e.target);"
        "if(d.get('company')==='ACME01'&&d.get('email')==='demo@hrpai.in'&&d.get('pw')==='Demo-123')"
        "{localStorage.setItem('ok','1');location.href='app.html'}"
        "else{document.body.insertAdjacentHTML('beforeend','<p>Wrong details</p>')}}</script>")
    (tmp_path / "app.html").write_text(f"<!doctype html>{guard}{nav}<main><h1>Dashboard</h1><p>Headcount 120</p></main>")
    (tmp_path / "payroll.html").write_text(
        f"<!doctype html>{guard}{nav}<main><h1>Payroll run</h1><button>Run payroll</button>"
        "<table><tr><th>Employee</th><th>Gross</th><th>PF</th><th>ESI</th></tr></table>"
        "<a href='payslips.html'>Payslips</a></main>")
    (tmp_path / "payslips.html").write_text(f"<!doctype html>{guard}{nav}<main><h1>Payslips</h1></main>")
    (tmp_path / "leave.html").write_text(
        f"<!doctype html>{guard}{nav}<main><h2>Leave requests</h2><label for=t>Leave type</label><input id=t></main>")
    (tmp_path / "logout.html").write_text("<!doctype html><script>localStorage.clear()</script>bye")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp_path))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


PROFILE = {
    "tagline": "Payroll and HR for Indian factories",
    "summary": "HRP HRMS runs payroll with PF and ESI, leave and attendance for manufacturing companies.",
    "audience": ["HR heads", "plant managers"],
    "problems": ["Payroll errors with statutory deductions"],
    "modules": [{"name": "Payroll", "what_it_does": "Runs monthly payroll with PF and ESI.", "features": ["Payslips"]},
                {"name": "Leave", "what_it_does": "Leave requests and approvals.", "features": []}],
    "differentiators": ["Built for contract labour"],
    "integrations": [],
    "post_ideas": [{"title": f"Idea {i} about payroll", "angle": "a hook", "module": "Payroll", "format": "carousel"}
                   for i in range(12)],
}


@pytest.fixture
def ai(monkeypatch):
    calls = []

    async def fake(session, task, prompt, **kw):
        calls.append({"task": task, "prompt": prompt})
        if task == "plan":
            return {"post_ideas": [{"title": "HRP HRMS: a fresh idea", "angle": "new"},
                                   {"title": "Idea 0 about payroll", "angle": "repeat"}]}
        return PROFILE

    monkeypatch.setattr(products.llm_router, "complete_json", fake)
    return calls


async def run_job(job_id) -> Job:
    async with platform_session() as s:
        job = await s.get(Job, uuid.UUID(str(job_id)))
        job.attempts = 1
        await s.commit()
        s.expunge(job)
    await Worker().run_job(job)
    async with platform_session() as s:
        return await s.get(Job, uuid.UUID(str(job_id)))


def need_chromium():
    async def check():
        try:
            await media_render.render_png("<html><body>ok</body></html>", 32, 32)
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"Chromium unavailable: {e}")
    return check()


async def test_add_analyse_and_market_a_product(client, product_site, ai, monkeypatch):
    await need_chromium()
    o = await new_org(client)
    body = {"product": "HRP HRMS", "notes": "HRMS for factories", "keywords": ["payroll"],
            "login_url": f"{product_site}/login.html", "username": "demo@hrpai.in", "password": PW_DEMO,
            "workspace": "ACME01"}
    r = await client.post("/products", headers=o["h"], json=body)
    assert r.status_code == 201, r.text
    p = r.json()
    assert p["has_password"] and p["has_workspace"] and p["status"] == "queued"
    assert PW_DEMO not in r.text and "ACME01" not in r.text and "secret" not in p
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        b = await s.scalar(select(BrandProfile))
        raw = json.dumps(b.settings)
        assert PW_DEMO not in raw and "ACME01" not in raw
        d = (await media_policy.get(s)).demos[0]
        assert d.password == PW_DEMO and d.workspace == "ACME01"

    # the screenshot capture that follows the analysis isn't part of this test
    from app.services import demos

    async def no_capture(*a, **k):
        return []
    monkeypatch.setattr(demos, "capture", no_capture)
    job = await run_job(p["job_id"])
    assert job.status == "done", job.error
    prompt = ai[0]["prompt"]
    assert ai[0]["task"] == "extract"
    for word in ("Payroll run", "Run payroll", "PF", "Leave type", "Payslips", "HRMS for factories"):
        assert word in prompt, word
    assert "bye" not in prompt and "elsewhere" not in prompt  # never logs out, never leaves the site

    r = await client.get("/products", headers=o["h"])
    p = r.json()["products"][0]
    assert r.json()["share"] == products.DEFAULT_SHARE
    assert p["status"] == "ready" and p["screens_read"] >= 4 and p["profile"]["modules"][0]["name"] == "Payroll"
    assert len(p["ideas"]) == 12 and all(i["title"].startswith("HRP HRMS") for i in p["ideas"])
    assert {pg["url"].rsplit("/", 1)[-1] for pg in p["pages"]} >= {"app.html", "payroll.html", "leave.html", "payslips.html"}
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        src = await s.scalar(select(KnowledgeSource).where(KnowledgeSource.kind == "product"))
        doc = await s.scalar(select(KnowledgeDocument).where(KnowledgeDocument.source_id == src.id))
        assert "Runs monthly payroll with PF and ESI" in doc.text and doc.url is None  # never an in-app address
        assert "Headcount" not in doc.text  # screen data stays out of posts
        hits = await knowledge.retrieve(s, "payroll PF ESI", k=3)
        assert any("HRP HRMS" in h["text"] for h in hits)
        ent = await s.scalar(select(CompanyEntity).where(CompanyEntity.type == "product"))
        assert ent.name == "HRP HRMS" and ent.public_mention_ok and ent.data["demo_profile"]["tagline"]
        ctx_text = await knowledge.company_context(s)
        assert "HRP HRMS" in ctx_text

        # the planner: share 100 → the product idea, with its brief; share 0 → never
        b = await s.scalar(select(BrandProfile))
        b.settings = {**b.settings, "products": {**b.settings["products"], "share": 100}}
        await s.flush()
        opp = await knowledge.next_opportunity(s, None)
        assert opp.source == "product" and opp.title == "HRP HRMS: Idea 0 about payroll"
        assert "Runs monthly payroll" in opp.data["brief"]
        b.settings = {**b.settings, "products": {**b.settings["products"], "share": 0}}
        await s.flush()
        assert await knowledge.next_opportunity(s, None) is None  # product ideas aren't picked as ordinary topics
        await s.commit()

    # more ideas: from the saved profile, nothing repeated
    r = await client.post("/products/HRP HRMS/ideas", headers=o["h"])
    assert r.status_code == 202, r.text
    assert (await run_job(r.json()["job_id"])).status == "done"
    titles = [i["title"] for i in (await client.get("/products", headers=o["h"])).json()["products"][0]["ideas"]]
    assert "HRP HRMS: a fresh idea" in titles and titles.count("HRP HRMS: Idea 0 about payroll") == 1

    # edit without the password or code keeps both; clearing the code forgets it
    r = await client.put("/products/HRP HRMS", headers=o["h"], json={**body, "password": None, "workspace": None})
    assert r.status_code == 200, r.text and r.json()["has_workspace"]
    r = await client.put("/products/HRP HRMS", headers=o["h"], json={**body, "password": None, "workspace": None,
                                                                    "clear_workspace": True})
    assert r.json()["has_password"] and not r.json()["has_workspace"]
    # Brand → Visuals sees the same product and saving it there keeps the code
    r = await client.put("/products/HRP HRMS", headers=o["h"], json={**body, "password": None})
    v = (await client.get("/content/brand/visuals", headers=o["h"])).json()
    vd = v["demos"][0]
    assert vd["product"] == "HRP HRMS" and vd["has_workspace"]
    r = await client.put("/content/brand/visuals", headers=o["h"], json={"demos": [{
        "product": "HRP HRMS", "keywords": ["payroll"], "login_url": vd["login_url"], "username": vd["username"],
        "password": "New-456"}]})
    assert r.status_code == 200, r.text
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        d = (await media_policy.get(s)).demos[0]
        assert d.password == "New-456" and d.workspace == "ACME01" and d.notes == "HRMS for factories"

    # wrong workspace code: a clear message
    r = await client.put("/products/HRP HRMS", headers=o["h"], json={**body, "password": PW_DEMO, "workspace": "NOPE"})
    job = await run_job(r.json()["job_id"])
    assert job.status != "done" and "workspace code" in (job.error or "")
    p = (await client.get("/products", headers=o["h"])).json()["products"][0]
    assert p["status"] == "error" and "workspace code" in p["error"]

    # removing the product drops its unused ideas and its knowledge
    r = await client.delete("/products/HRP HRMS", headers=o["h"])
    assert r.status_code == 204
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        assert not (await s.scalars(select(Opportunity).where(Opportunity.source == "product",
                                                              Opportunity.status == "new"))).all()
        assert await s.scalar(select(KnowledgeSource).where(KnowledgeSource.kind == "product")) is None
    assert (await client.get("/products", headers=o["h"])).json()["products"] == []


async def test_products_take_turns_and_keep_to_their_share(client):
    o = await new_org(client)
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        b = await s.scalar(select(BrandProfile))
        if b is None:
            from app.services import content as svc
            b = await svc.get_brand(s, o["id"])
        b.settings = {**(b.settings or {}), "products": {"share": 40},
                      "media": {"demos": [{"product": "Alpha", "urls": ["https://a.example"]},
                                          {"product": "Beta", "urls": ["https://b.example"]}]}}
        for name in ("Alpha", "Beta"):
            await products.replace_ideas(s, o["id"], name, {"summary": name},
                                         [{"title": f"{name} {i}"} for i in range(5)])
        s.add(Opportunity(organization_id=o["id"], title="Ordinary topic", source="idea", score=0.5, status="new"))
        await s.flush()
        rnd = random.Random(7)
        picks = [await products.next_idea(s, rnd) for _ in range(40)]
        got = [p.title for p in picks if p is not None]
        assert 8 <= len(got) <= 10  # 40% of 40 (all 10 ideas available)
        assert got[:4] == ["Alpha 0", "Beta 0", "Alpha 1", "Beta 1"] or got[:4] == ["Beta 0", "Alpha 0", "Beta 1", "Alpha 1"]
        # a product removed from My Products isn't marketed any more
        b.settings = {**b.settings, "products": {"share": 100},
                      "media": {"demos": [{"product": "Beta", "urls": ["https://b.example"]}]}}
        await s.flush()
        left = await products.next_idea(s)
        assert left is None or left.data["product"] == "Beta"
        await s.rollback()


async def test_validation(client):
    o = await new_org(client)
    r = await client.post("/products", headers=o["h"], json={"product": "X", "login_url": "https://x.example/login",
                                                             "username": "demo"})
    assert r.status_code == 400 and "password" in r.text
    r = await client.post("/products", headers=o["h"], json={"product": "X"})
    assert r.status_code == 400
    r = await client.post("/products", headers=o["h"], json={"product": "X", "login_url": "x.example"})
    assert r.status_code == 422


async def test_replies_know_the_product_they_are_about(client, monkeypatch):
    """A comment on a post about a product: the reply prompt carries everything known about that product."""
    from app.models import Post
    from app.models.inbox import InboxItem
    from app.services.inbox import suggest

    o = await new_org(client)
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        from app.services import content as svc
        b = await svc.get_brand(s, o["id"])
        b.settings = {**(b.settings or {}), "media": {"demos": [
            {"product": "HRP HRMS", "keywords": ["payroll"], "urls": ["https://hrpai.in/products/hrms"]},
            {"product": "Vision AI", "keywords": ["camera", "machine utilisation"], "urls": ["https://hrpai.in/vision"]}]}}
        demo = media_policy.from_settings(b.settings).demos[0]
        await products.save_profile(s, o["id"], demo, products.normalize(PROFILE, "HRP HRMS"), [])
        await s.commit()

    prompts = []

    async def fake(session, task, prompt, **kw):
        prompts.append(prompt)
        return {"replies": ["Thank you."]}
    monkeypatch.setattr(suggest.llm_router, "complete_json", fake)
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        # 1. named in the post
        it = InboxItem(organization_id=uuid.UUID(str(o["id"])), platform="linkedin_org", kind="comment", source="account",
                       text="Does it handle ESI too?", author_name="Asha")
        await suggest.suggest_replies(s, it, [], "Close payroll in a day with HRP HRMS.")
        assert "about our product HRP HRMS (named in the post)" in prompts[-1]
        assert "Runs monthly payroll with PF and ESI" in prompts[-1] and "https://hrpai.in/products/hrms" in prompts[-1]
        assert "Vision AI" not in prompts[-1]
        assert it.raw["products"] == [{"product": "HRP HRMS", "why": "named in the post", "kind": "product"}]
        # 2. a post written from a product idea, comment naming nothing
        post = Post(organization_id=uuid.UUID(str(o["id"])), text="Plant downtime costs more than you think.",
                    meta={"product": "Vision AI"}, status="published", platform="linkedin_org")
        s.add(post)
        await s.flush()
        it2 = InboxItem(organization_id=uuid.UUID(str(o["id"])), platform="linkedin_org", kind="comment", source="account",
                        text="Interesting, how does it work?", author_name="Ravi", post_id=post.id)
        await suggest.suggest_replies(s, it2, [], None)
        assert "about our product Vision AI (the post was written about it)" in prompts[-1]
        assert "Not analysed yet" in prompts[-1]
        # 3. nothing to go on: no product facts
        it3 = InboxItem(organization_id=uuid.UUID(str(o["id"])), platform="linkedin_org", kind="comment", source="account",
                        text="Happy new year!", author_name="Meena")
        await suggest.suggest_replies(s, it3, [], "Wishing everyone a great year.")
        assert "about our product" not in prompts[-1] and it3.raw["products"] == []
        await s.rollback()


async def test_analysis_status_follows_the_task_and_a_retry_reuses_the_screens(client, monkeypatch):
    from datetime import UTC, datetime, timedelta

    o = await new_org(client)
    r = await client.post("/products", headers=o["h"], json={"product": "Gamma", "urls": ["https://gamma.example/"]})
    assert r.status_code == 201, r.text
    job_id = r.json()["job_id"]
    async with platform_session() as s:
        job = await s.get(Job, uuid.UUID(str(job_id)))
        job.run_after = datetime.now(UTC) + timedelta(minutes=20)
        job.progress = "Waiting for the AI providers' rate limits (again at 12:40 UTC)"
        await s.commit()
    p = (await client.get("/products", headers=o["h"])).json()["products"][0]
    assert p["status"] == "waiting" and "rate limits" in p["progress"] and p["retry_at"]
    # Analyse again: the waiting task runs now (no second task)
    r = await client.post("/products/Gamma/analyse", headers=o["h"])
    assert r.json()["job_id"] == job_id
    async with platform_session() as s:
        assert (await s.get(Job, uuid.UUID(str(job_id)))).run_after <= datetime.now(UTC)
        job = await s.get(Job, uuid.UUID(str(job_id)))
        job.status, job.error = "failed", "ProductError: Couldn't open any screen of Gamma."
        await s.commit()
    p = (await client.get("/products", headers=o["h"])).json()["products"][0]
    assert p["status"] == "error" and p["error"] == "Couldn't open any screen of Gamma."

    # screens read once are reused by a retry within a day
    reads = []

    async def fake_read(demo, progress=None):
        reads.append(demo.product)
        return [{"url": "https://gamma.example/", "title": "Gamma", "headings": ["Plans"], "text": "Gamma plans"}]

    async def fake_profile(session, demo, pages):
        return products.normalize(PROFILE, demo.product)
    monkeypatch.setattr(products, "read_product", fake_read)
    monkeypatch.setattr(products, "write_profile", fake_profile)
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        d = (await media_policy.get(s)).demos[0]
        await products.analyse(s, uuid.UUID(str(o["id"])), d)
        await products.analyse(s, uuid.UUID(str(o["id"])), d)
        await s.rollback()
    assert reads == ["Gamma"]


async def test_demo_link_and_clear_sign_in_errors(client, product_site, tmp_path, ai, monkeypatch):
    """A demo link signs in without the form; a CAPTCHA or the page's own error is named in the message."""
    await need_chromium()
    from app.services import demos

    root = product_site
    # the fixture serves tmp_path: add a demo link page and a sign-in page with a bot check
    import pathlib
    site_dir = None
    for p in pathlib.Path(tmp_path).iterdir():
        if p.name == "login.html":
            site_dir = p.parent
    assert site_dir is not None
    (site_dir / "go.html").write_text("<!doctype html><script>localStorage.setItem('ok','1');location.href='app.html'</script>")
    (site_dir / "bot.html").write_text(
        "<!doctype html><form><input name=email type=text><input name=pw type=password><div class='cf-turnstile'></div>"
        "<p role=alert>Please complete the verification</p></form>")
    (site_dir / "wrong.html").write_text(
        "<!doctype html><form onsubmit='event.preventDefault();document.getElementById(\"e\").textContent=\"Invalid email or password\"'>"
        "<input name=email type=text><input name=pw type=password><button>Go</button><div id=e class=text-danger></div></form>")
    o = await new_org(client)
    r = await client.post("/products", headers=o["h"], json={"product": "Linked", "demo_link": f"{root}/go.html"})
    assert r.status_code == 201, r.text
    assert r.json()["has_demo_link"] and not r.json()["has_password"] and "go.html" not in r.text
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        d = (await media_policy.get(s)).demos[0]
        assert d.has_login and d.demo_link.endswith("/go.html")
        pages = await products.read_product(d)
        assert {p["url"].rsplit("/", 1)[-1] for p in pages} >= {"app.html", "payroll.html"}

        bot = media_policy.Demo(product="Bot", login_url=f"{root}/bot.html", username="a@b.c",
                                secret=__import__("app.core.crypto", fromlist=["x"]).encrypt_json({"password": "x"}))
        with pytest.raises(products.ProductError, match="CAPTCHA.*Please complete the verification"):
            await products.read_product(bot)
        wrong = media_policy.Demo(product="Wrong", login_url=f"{root}/wrong.html", username="a@b.c", secret=bot.secret)
        with pytest.raises(products.ProductError, match="The sign-in page said: .Invalid email or password"):
            await products.read_product(wrong)
