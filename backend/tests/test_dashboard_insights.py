"""Dashboard insights (filters, KPIs vs previous period, breakdowns) and the system map."""

import uuid
from datetime import UTC, datetime, timedelta

from app.models import Job, PostMetric
from app.models.analytics_ext import AccountMetric
from app.services.jobs import record_periodic
from tests.test_content import add, mk_account, mk_post, new_org


async def _seed(oid):
    now = datetime.now(UTC)
    li = await mk_account(oid, platform="linkedin_org", name="HRP page")
    pin = await mk_account(oid, platform="pinterest", name="HRP pins")
    posts = []
    for i, (acc, typ, eng) in enumerate([(li, "text", 10), (li, "image", 30), (pin, "image", 5), (pin, "video", 0)]):
        p = await mk_post(oid, acc, status="published", post_type=typ, text=f"Post {i}", scheduled_at=now - timedelta(days=i + 1),
                          published_at=now - timedelta(days=i + 1))
        await add(oid, PostMetric(organization_id=oid, post_id=p.id, impressions=100 * (i + 1), likes=eng, clicks=2))
        posts.append(p)
    old = await mk_post(oid, li, status="published", text="Older", scheduled_at=now - timedelta(days=40),
                        published_at=now - timedelta(days=40))
    await add(oid, PostMetric(organization_id=oid, post_id=old.id, impressions=50, likes=4))
    for d, f in ((45, 900), (20, 1000), (1, 1100)):
        await add(oid, AccountMetric(organization_id=oid, social_account_id=li.id, platform="linkedin_org",
                                     day=(now - timedelta(days=d)).date(), followers=f))
    await mk_post(oid, pin, status="scheduled", text="Soon", scheduled_at=now + timedelta(days=2))
    return li, pin, posts


async def test_insights_kpis_breakdowns_and_filters(client):
    o = await new_org(client)
    li, pin, _ = await _seed(o["id"])
    r = await client.get("/dashboard/insights?days=30", headers=o["h"])
    assert r.status_code == 200, r.text
    d = r.json()
    k = {x["key"]: x for x in d["kpis"]}
    assert k["published"]["value"] == 4 and k["published"]["previous"] == 1 and k["published"]["delta"] == 300.0
    assert k["impressions"]["value"] == 1000 and k["engagements"]["value"] == 45 + 8  # likes + clicks
    assert k["followers"]["value"] == 1100 and k["followers"]["previous"] == 900
    assert len(d["daily"]) == 30 and len(k["published"]["spark"]) == 30
    assert {p["key"] for p in d["by_platform"]} == {"linkedin_org", "pinterest"}
    assert {t["key"] for t in d["by_post_type"]} == {"text", "image", "video"}
    assert [f["key"] for f in d["funnel"]][:4] == ["planned", "written", "approved", "published"]
    assert sum(u["total"] for u in d["upcoming"]) == 1
    assert d["top_posts"][0]["engagements"] == 32 and len(d["heatmap"]) >= 1
    assert {c["name"] for c in d["channels"]} == {"HRP page", "HRP pins"}
    assert "pinterest" in d["filters"]["platforms"]
    cube = d["heat_cube"]
    assert len(cube["weeks"]) == 5 and sum(c["posts"] for c in cube["cells"]) == 4
    assert all(0 <= c["w"] < 5 and 0 <= c["d"] < 7 and 0 <= c["h"] < 24 for c in cube["cells"])
    assert sum(sum(c["platforms"].values()) for c in cube["cells"]) == 4

    f = (await client.get("/dashboard/insights?days=30&platforms=pinterest", headers=o["h"])).json()
    assert {x["key"]: x for x in f["kpis"]}["published"]["value"] == 2 and [c["name"] for c in f["channels"]] == ["HRP pins"]
    f = (await client.get(f"/dashboard/insights?days=30&account_id={li.id}&post_type=image", headers=o["h"])).json()
    assert {x["key"]: x for x in f["kpis"]}["published"]["value"] == 1
    today = datetime.now(UTC).date()
    f = (await client.get(f"/dashboard/insights?start={today - timedelta(days=2)}&end={today}", headers=o["h"])).json()
    assert f["period"]["days"] == 3 and len(f["daily"]) == 3


async def test_system_map_states(client):
    o = await new_org(client)
    oid = o["id"]
    await _seed(oid)
    await add(oid, Job(organization_id=oid, kind="post.generate", status="done", finished_at=datetime.now(UTC)),
              Job(organization_id=oid, kind="post.publish", status="failed", error="Boom", finished_at=datetime.now(UTC)))
    await record_periodic("content_plan_and_dispatch", 60, True, None)
    d = (await client.get("/system/map", headers=o["h"])).json()
    agents = {a["id"]: a for a in d["agents"]}
    assert set(agents) >= {"planner", "writer", "publisher", "blog", "tracker"}
    # the worker isn't running in tests, so everything shows as stopped with a reason
    assert agents["writer"]["state"] == "stopped" and agents["writer"]["done_24h"] == 1
    assert agents["publisher"]["failed_24h"] == 1
    assert {a["platform"] for a in d["accounts"]} == {"linkedin_org", "pinterest"}
    assert any(s["id"] == "ai" for s in d["services"]) and d["flows"]
    assert uuid.UUID(d["accounts"][0]["id"])


async def test_dismiss_hides_past_failures_only(client):
    o = await new_org(client)
    oid = o["id"]
    await add(oid, Job(organization_id=oid, kind="post.generate", status="failed", error="Boom", finished_at=datetime.now(UTC)))
    d = (await client.get("/dashboard", headers=o["h"])).json()
    assert d["failing_jobs"] == 1
    assert (await client.post("/dashboard/alerts/dismiss", headers=o["h"])).status_code == 200
    assert (await client.get("/dashboard", headers=o["h"])).json()["failing_jobs"] == 0
    await add(oid, Job(organization_id=oid, kind="post.publish", status="failed", error="New",
                       finished_at=datetime.now(UTC) + timedelta(seconds=2)))
    assert (await client.get("/dashboard", headers=o["h"])).json()["failing_jobs"] == 1  # a new failure shows again


async def test_failed_tasks_list_matches_the_dashboard_warning(client):
    o = await new_org(client)
    oid = o["id"]
    old = datetime.now(UTC) - timedelta(hours=5)
    pid = uuid.uuid4()
    await add(oid, Job(organization_id=oid, kind="post.generate", status="failed", error="PermanentError: Boom",
                       payload={"post_id": str(pid)}, finished_at=datetime.now(UTC)),
              Job(organization_id=oid, kind="inbox.sync", status="failed", error="old", finished_at=old),
              Job(organization_id=oid, kind="post.publish", status="done", finished_at=datetime.now(UTC)))
    d = (await client.get("/dashboard", headers=o["h"])).json()
    assert d["failing_jobs"] == 2 and d["failing_since"]
    rows = (await client.get("/jobs", params={"status": "failed", "since": d["failing_since"]}, headers=o["h"])).json()
    assert {r["kind"] for r in rows} == {"post.generate", "inbox.sync"}
    gen = next(r for r in rows if r["kind"] == "post.generate")
    assert gen["label"] == "Write a post (text and media)" and gen["link"] == f"/posts/{pid}"
    recent = (await client.get("/jobs", params={"status": "failed", "since": (datetime.now(UTC) - timedelta(hours=1)).isoformat()},
                               headers=o["h"])).json()
    assert [r["kind"] for r in recent] == ["post.generate"]


async def test_falling_kpis_get_a_diagnosis_and_an_ai_plan(client, monkeypatch):
    """Last period did well on LinkedIn with links and images; this period posted less, plain text, no links."""
    o = await new_org(client)
    oid = o["id"]
    now = datetime.now(UTC)
    li = await mk_account(oid, platform="linkedin_org", name="HRP page")
    for i in range(6):  # previous period: 6 strong image posts with links and a question
        p = await mk_post(oid, li, status="published", post_type="image", text="Which report do you read first?",
                          link_url="https://hrpai.in", hashtags=["hr", "ai", "payroll"],
                          scheduled_at=now - timedelta(days=35 + i), published_at=now - timedelta(days=35 + i))
        await add(oid, PostMetric(organization_id=oid, post_id=p.id, impressions=500, likes=40, comments=5, clicks=10))
    for i in range(3):  # this period: 3 weak text posts
        p = await mk_post(oid, li, status="published", post_type="text", text="We ship things.",
                          scheduled_at=now - timedelta(days=5 + i), published_at=now - timedelta(days=5 + i))
        await add(oid, PostMetric(organization_id=oid, post_id=p.id, impressions=100, likes=1))
    d = (await client.get("/dashboard/insights?days=30", headers=o["h"])).json()
    diag = d["diagnosis"]
    assert {"published", "impressions", "engagements", "engagement_rate", "clicks"} <= set(diag)
    imp = diag["impressions"]
    assert "fell from 3,000 to 300" in imp["summary"]
    text = " ".join(imp["findings"])
    assert "Fewer posts: 3 against 6" in text and "100 impressions on average" in text
    assert "fewer hashtags" in text and "image or video" in text
    assert any("hashtags" in a["text"] for a in imp["actions"])
    clicks = " ".join(diag["clicks"]["findings"])
    assert "Fewer posts carry a link: 0 against 6" in clicks
    assert any("first comment" in a["text"] for a in diag["clicks"]["actions"])
    assert "ask the reader" in " ".join(diag["engagement_rate"]["findings"])
    assert all(a["link"].startswith("/") for k in diag.values() for a in k["actions"])

    from app.services.llm import router as llm_router
    seen = {}

    async def fake(session, task, prompt, **kw):
        seen["task"], seen["prompt"] = task, prompt
        return {"diagnosis": "Fewer, plainer posts.", "plan": [{"title": "Bring back images", "why": "500 vs 100", "how": "Two a week"}],
                "post_ideas": ["A payroll myth"]}
    monkeypatch.setattr(llm_router, "complete_json", fake)
    r = await client.post("/dashboard/insights/advice?metric=impressions&days=30", headers=o["h"])
    assert r.status_code == 200, r.text
    a = r.json()
    assert a["plan"][0]["title"] == "Bring back images" and a["post_ideas"] == ["A payroll myth"]
    assert seen["task"] == "plan" and "Fewer posts: 3 against 6" in seen["prompt"]
    r = await client.post("/dashboard/insights/advice?metric=nope&days=30", headers=o["h"])
    assert r.status_code == 400
