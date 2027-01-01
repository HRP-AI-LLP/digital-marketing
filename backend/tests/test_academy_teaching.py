"""Academy teaching extras: the running story, practice tasks whose solutions open the next lesson, projects and a
capstone in the outline, the interview / exam corner at module ends, YouTube chapters and the code-and-notes link,
the public course page, and the monthly challenge made by a button. The LLM is faked; the database is real."""

import uuid

import pytest
from sqlalchemy import select

import app.modules.academy  # noqa: F401
from app.core.db import SessionLocal, set_tenant
from app.models import Course, Post
from app.models.networks import LinkPage
from app.services import academy
from app.services.jobs import run_inline
from app.services.llm import router as llm_router
from tests.test_content import add, fake, get_post, mk_account, new_org  # noqa: F401

ROOT = "http://test"
STORY = {"name": "Chai Point Express", "business": "A chain of tea stalls in Pune that wants to track daily sales",
         "characters": ["Asha (owner)", "Ravi (manager)"], "data": "daily sales sheets"}
OUTLINE = {"story": STORY, "modules": [
    {"title": "Basics", "lessons": [{"title": "Variables", "summary": "Store values"},
                                     {"title": "Build a sales counter", "summary": "Count chai sold", "kind": "project"}]},
    {"title": "Loops", "lessons": [{"title": "For loops", "summary": "Repeat"}, {"title": "While loops", "summary": "Repeat"}]},
    {"title": "Final project", "lessons": [{"title": "The sales dashboard", "summary": "All of it", "kind": "capstone"}]},
]}


def lesson_reply(n: int) -> dict:
    return {"title": f"Python #{n}", "text": f"Lesson {n}. Free course by HRP AI.", "hashtags": ["Python"],
            "lesson_script": [
                {"kind": "title", "heading": f"Lesson {n}", "voiceover": "Welcome."},
                {"kind": "explain", "heading": "Idea", "bullets": ["One", "Two"], "voiceover": "The idea."},
                {"kind": "live", "heading": "Code it", "voiceover": "Let's code.",
                 "live": {"language": "python", "steps": [{"say": "Type", "type": "print(42)", "run": True}],
                          "expected_output": "42"}},
                {"kind": "interview", "heading": "Interview corner", "voiceover": "Interview question.",
                 "quiz": {"question": "What is a variable?", "options": ["A name for a value", "A loop"], "answer": 0,
                          "explain": "It names a value."}},
                {"kind": "recap", "heading": "Recap", "bullets": ["Done"], "voiceover": "Recap."},
                {"kind": "practice", "heading": "Your turn", "bullets": [f"Task {n}", "Hint", "Prints 5"], "voiceover": "Try it."},
                {"kind": "outro", "heading": "Next", "voiceover": "Bye."}],
            "exercise": {"task": f"Count the cups in lesson {n}", "hint": "use +", "expected": "5",
                         "solution": f"Add them up (solution {n}).",
                         "solution_live": {"language": "python", "steps": [{"say": "Like this", "type": "print(2+3)", "run": True}]}}}


@pytest.fixture
def teach(fake, monkeypatch):  # noqa: F811
    base = fake.complete_json

    async def complete_json(session, task, prompt, *, system=None, temperature=0.5, max_tokens=2500):
        fake.calls.append((task, prompt, system))
        if task == "plan" and "complete free video course" in prompt:
            return OUTLINE
        if task == "plan" and "Invent one fictional Indian business" in prompt:
            return {"story": STORY}
        if task == "plan" and "community challenge" in prompt:
            return {"title": "Chai sales sprint", "task": "Total a week of chai sales.", "rules": ["No libraries"],
                    "levels": {"easy": "One day", "hard": "Per stall"}, "solution": "Loop and add.",
                    "solution_code": "print(sum([1,2]))", "language": "python"}
        if task == "write" and system and "free IT course" in system:
            n = int(prompt.split("lesson ")[1].split(":")[0])
            return lesson_reply(n)
        return await base(session, task, prompt, system=system, temperature=temperature, max_tokens=max_tokens)

    monkeypatch.setattr(llm_router, "complete_json", complete_json)
    return fake


async def _course(oid) -> Course:
    async with SessionLocal() as s:
        set_tenant(s, oid)
        return (await s.scalars(select(Course))).one()


def test_outline_keeps_story_and_kinds():
    out = academy.clean_outline(OUTLINE)
    assert out["story"]["name"] == "Chai Point Express"
    assert out["modules"][0]["lessons"][1]["kind"] == "project"
    items = academy.lessons(Course(title="P", outline=out))
    assert [i["kind"] for i in items] == ["lesson", "project", "lesson", "lesson", "capstone"]
    assert [i["module_end"] for i in items] == [False, True, False, True, True]
    assert "Chai Point Express" in academy.story_text(out["story"])


def test_prompt_extras():
    base = {"course_id": "x", "course_title": "Python programming", "lesson": 2, "lessons_total": 3, "lang": "en",
            "course_format": "lesson", "lesson_kind": "project", "module_end": True, "story": STORY,
            "solution": {"task": "Count the cups"}}
    sys_ = academy.system_prompt(Post(platform="youtube", topic="Counter", meta=base), "YouTube", 5000, 15, 100)
    assert "PROJECT lesson" in sys_ and "Interview corner" in sys_ and "Exam corner" not in sys_
    assert '"exercise"' in sys_ and "practice" in sys_ and "Chai Point Express" in sys_ and "Count the cups" in sys_
    cert = academy.system_prompt(Post(platform="youtube", topic="IAM", meta={**base, "course_title": "AWS Cloud Practitioner",
                                                                             "lesson_kind": "lesson"}), "YouTube", 5000, 15, 100)
    assert "Exam corner" in cert and "Never copy real exam questions" in cert
    short = academy.system_prompt(Post(platform="youtube", topic="x", meta={**base, "course_format": "short", "module_end": False}),
                                  "YouTube Shorts", 5000, 15, 100)
    assert "Your turn" in short and '"exercise"' not in short


def test_chapters_and_description():
    script = [{"kind": "title"}, {"kind": "explain", "heading": "Lists"}, {"kind": "live", "heading": "Code"},
              {"kind": "quiz"}, {"kind": "quiz"}, {"kind": "recap"}, {"kind": "outro"}]
    chs = academy.chapters(script, [0, 12, 40, 90, 100, 130, 150], 170)
    assert chs[0] == {"t": 0.0, "label": "Intro"} and [c["label"] for c in chs].count("Quick quiz") == 1
    assert all(b["t"] - a["t"] >= 10 for a, b in zip(chs, chs[1:]))
    assert academy.chapters(script[:2], [0, 12], 25) == []  # fewer than three: YouTube wouldn't show them
    text = academy.with_chapters("About this lesson.", chs, "https://x.in/learn/o/c#lesson-2")
    assert "0:00 Intro" in text and "1:30 Quick quiz" in text and text.count("Chapters") == 1
    assert academy.with_chapters(text, chs, "https://x.in/learn/o/c#lesson-2") == text  # idempotent
    assert academy.with_chapters("x" * 4990, chs, None, 5000) == "x" * 4990  # too long: left alone


async def test_story_practice_solution_and_public_page(client, teach):
    o = await new_org(client)
    yt = await mk_account(o["id"], "youtube", name="YT")
    li = await mk_account(o["id"], "linkedin_org", name="LI")
    r = await client.post("/academy/courses", headers=o["h"], json={
        "title": "Python programming", "topic": "Python from zero", "languages": ["en"],
        "formats": {"short": False, "lesson": True, "carousel": True},
        "account_ids": {"lesson": [str(yt.id)], "carousel": [str(li.id)]}})
    cid = r.json()["id"]
    await run_inline("academy.outline", o["id"], {"course_id": cid})
    c = (await client.get(f"/academy/courses/{cid}", headers=o["h"])).json()
    assert c["story"]["name"] == "Chai Point Express" and c["public_page"] is True
    assert "/learn/" in c["page_url"] and c["lessons"][1]["kind"] == "project"

    # lesson 1: its exercise is saved; lesson 2 opens with lesson 1's solution
    await client.post(f"/academy/courses/{cid}/lessons/1", headers=o["h"], json={"formats": ["lesson"]})
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        p1 = (await s.scalars(select(Post))).one()
    await run_inline("post.generate", o["id"], {"post_id": str(p1.id)})
    p1 = await get_post(o["id"], p1.id)
    assert p1.status == "draft", p1.error
    assert p1.meta["story"]["name"] == "Chai Point Express"
    assert not any(s.get("kind") == "solution" or s.get("solution") for s in p1.meta["lesson_script"])
    course = await _course(o["id"])
    assert course.settings["exercises"]["1"]["en"]["task"] == "Count the cups in lesson 1"

    await client.post(f"/academy/courses/{cid}/lessons/2", headers=o["h"], json={"formats": ["lesson"]})
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        p2 = next(p for p in (await s.scalars(select(Post))).all() if p.meta.get("lesson") == 2)
    await run_inline("post.generate", o["id"], {"post_id": str(p2.id)})
    p2 = await get_post(o["id"], p2.id)
    assert p2.meta["lesson_kind"] == "project" and p2.meta["module_end"] is True
    sol = p2.meta["lesson_script"][1]
    assert sol.get("solution") and sol["kind"] == "live" and "solution 1" not in sol["voiceover"]
    assert "print(2+3)" in sol["live"]["steps"][1]["type"]
    writer = [x for x in teach.calls if x[0] == "write" and "lesson 2" in x[1]]
    assert "Count the cups in lesson 1" in writer[-1][2] and "PROJECT lesson" in writer[-1][2]

    # the public page: nothing published yet → roadmap only; drafts never show
    org_slug = c["page_url"].split("/learn/")[1].split("/")[0]
    url = f"{ROOT}/learn/{org_slug}/{c['page_url'].rsplit('/', 1)[1]}"
    r = await client.get(url)
    assert r.status_code == 200 and "Roadmap" in r.text and "Coming soon" in r.text and "print(42)" not in r.text
    assert "Content-Security-Policy" in r.headers
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        for p in (await s.scalars(select(Post))).all():
            p.status, p.external_url = "published", f"https://youtu.be/{p.meta['lesson']}"
        await s.commit()
    r = await client.get(url)
    assert "print(42)" in r.text and "42" in r.text and "What is a variable?" in r.text
    assert "Count the cups in lesson 1" in r.text and "solution 1" in r.text  # lesson 2 is out: lesson 1's solution shows
    assert "Count the cups in lesson 2" in r.text and "solution 2" not in r.text  # lesson 3 isn't out yet
    assert "https://youtu.be/1" in r.text and "Chai Point Express" in r.text and "Project" in r.text
    # each published lesson offers its code as a file and its notes as a PDF
    assert "lesson-1.py" in r.text and "lesson-1.pdf" in r.text
    code = await client.get(url + "/lesson-1.py")
    assert code.status_code == 200 and "print(42)" in code.text and "attachment" in code.headers["content-disposition"]
    pdf = await client.get(url + "/lesson-1.pdf")
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    assert (await client.get(url + "/lesson-9.py")).status_code == 404  # not published
    assert (await client.get(url + "/lesson-1.exe")).status_code == 404

    # switch it off → 404; unknown course → 404; other tenants' slugs don't leak
    await client.patch(f"/academy/courses/{cid}", headers=o["h"], json={"public_page": False})
    assert (await client.get(url)).status_code == 404
    await client.patch(f"/academy/courses/{cid}", headers=o["h"], json={"public_page": True})
    assert (await client.get(f"{ROOT}/learn/{org_slug}/nope-123456")).status_code == 404
    assert (await client.get(f"{ROOT}/learn/NOPE/x")).status_code == 404

    # an outline edit keeps the story
    r = await client.patch(f"/academy/courses/{cid}", headers=o["h"], json={"outline": {"modules": [
        {"title": "Only", "lessons": [{"title": "One"}, {"title": "Two", "kind": "capstone"}]}]}})
    assert r.json()["story"]["name"] == "Chai Point Express" and r.json()["lessons"][1]["kind"] == "capstone"

    # link in bio
    r = await client.post(f"/academy/courses/{cid}/link-in-bio", headers=o["h"])
    assert r.status_code == 400 and "Link in bio" in r.json()["detail"]
    await add(o["id"], LinkPage(id=uuid.uuid4(), organization_id=o["id"], slug=f"p-{uuid.uuid4().hex[:6]}", links=[], theme={}))
    r = await client.post(f"/academy/courses/{cid}/link-in-bio", headers=o["h"])
    assert r.json()["added"] is True
    assert (await client.post(f"/academy/courses/{cid}/link-in-bio", headers=o["h"])).json()["added"] is False


async def test_lesson_video_description_gets_chapters(client):
    from app.services import media

    o = await new_org(client)
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        c = Course(id=uuid.uuid4(), organization_id=o["id"], title="Python", outline=academy.clean_outline(OUTLINE),
                   settings={}, languages=["en"], formats={"lesson": True}, account_ids={})
        s.add(c)
        p = Post(id=uuid.uuid4(), organization_id=o["id"], platform="youtube", text="About.", meta={"course_id": str(c.id),
                 "lesson": 1}, hashtags=[], media_ids=[], qa={})
        s.add(p)
        await s.flush()
        m: dict = {}
        script = [{"kind": "title"}, {"kind": "explain", "heading": "Idea"}, {"kind": "recap"}, {"kind": "outro"}]
        await media._lesson_description(s, p, p.meta, script, [0, 15, 40, 70], 90, "en", m)
        assert len(m["chapters"]) == 4 and "0:15 Idea" in p.text and "#lesson-1" in p.text
        p.platform = "instagram"
        before = p.text
        await media._lesson_description(s, p, p.meta, script, [0, 15, 40, 70], 90, "en", {})
        assert p.text == before


async def test_monthly_challenge_by_button(client, teach):
    o = await new_org(client)
    yt = await mk_account(o["id"], "youtube", name="YT")
    li = await mk_account(o["id"], "linkedin_org", name="LI")
    r = await client.post("/academy/courses", headers=o["h"], json={
        "title": "Python programming", "languages": ["en"], "formats": {"lesson": True, "carousel": True},
        "account_ids": {"lesson": [str(yt.id)], "carousel": [str(li.id)]}})
    cid = r.json()["id"]
    await run_inline("academy.outline", o["id"], {"course_id": cid})
    r = await client.post(f"/academy/courses/{cid}/challenges", headers=o["h"], json={"month": "2026-12"})
    assert r.status_code == 200, r.text
    assert r.json()["title"] == "Chai sales sprint" and len(r.json()["post_ids"]) == 1  # LinkedIn only; YouTube takes no text
    post = await get_post(o["id"], uuid.UUID(r.json()["post_ids"][0]))
    assert post.status == "draft" and post.platform == "linkedin_org" and "Total a week of chai sales" in post.text
    assert "/learn/" in post.text and "print(sum" not in post.text
    r = await client.post(f"/academy/courses/{cid}/challenges/2026-12/solution", headers=o["h"])
    sol = await get_post(o["id"], uuid.UUID(r.json()["post_ids"][0]))
    assert "Loop and add" in sol.text and "print(sum([1,2]))" in sol.text and sol.meta["challenge_solution"] is True
    c = (await client.get(f"/academy/courses/{cid}", headers=o["h"])).json()
    assert c["challenges"][0]["month"] == "2026-12" and c["challenges"][0]["solution_post_ids"]
    assert (await client.post(f"/academy/courses/{cid}/challenges/2020-01/solution", headers=o["h"])).status_code == 404
    assert (await client.post(f"/academy/courses/{cid}/challenges", headers=o["h"], json={"month": "bad"})).status_code == 422
    # the course page lists the challenge once its post is out, and the solution only after that's out too
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        ch = await s.get(Post, post.id)
        ch.status = "published"
        await s.commit()
    page = c["page_url"].split("/learn/")[1]
    r = await client.get(f"{ROOT}/learn/{page}")
    assert "Chai sales sprint" in r.text and "Loop and add" not in r.text


async def test_companion_article_per_published_lesson(client, teach):
    """A full lesson going live queues one companion blog article (once per lesson and language) that links to the
    video and the lesson page; shorts don't; the course can switch it off."""
    from app.models import SeoArticle

    o = await new_org(client)
    yt = await mk_account(o["id"], "youtube")
    r = await client.post("/academy/courses", headers=o["h"], json={
        "title": "Python programming", "topic": "Python from zero", "languages": ["en"],
        "formats": {"short": False, "lesson": True, "carousel": False}, "account_ids": {"lesson": [str(yt.id)]}})
    cid = r.json()["id"]
    await run_inline("academy.outline", o["id"], {"course_id": cid})
    await client.post(f"/academy/courses/{cid}/lessons/1", headers=o["h"], json={"formats": ["lesson"]})
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        p = (await s.scalars(select(Post))).one()
        p.status, p.external_url = "published", "https://youtu.be/abc"
        await s.commit()
        aid = await academy.companion_article(s, p)
        await s.commit()
        assert aid and await academy.companion_article(s, p) is None  # once per lesson
        a = await s.get(SeoArticle, aid)
        from app.services import seo

        notes = seo.article_meta(a).get("notes") or ""
        assert a.status == "queued" and "https://youtu.be/abc" in notes and "#lesson-1" in notes
        p.meta = {**p.meta, "course_format": "short", "lesson": 2}
        assert await academy.companion_article(s, p) is None  # shorts don't get one
