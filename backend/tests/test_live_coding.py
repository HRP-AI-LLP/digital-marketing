"""Academy live coding: the AI's live blocks are cleaned, the code really runs on the helper (fixed once if it
fails), results are cached, and the IDE scene renders."""
import json
import uuid

import httpx
import pytest

from app.core.db import SessionLocal, set_tenant
from app.models import Post, ProviderConfig
from app.services import academy, code_runner, voice_clone
from app.services import media_render as render
from app.services.media_templates import ide
from tests.test_content import mk_account, new_org

LIVE = {"language": "Python", "file": "chai.py", "steps": [
    {"say": "First the price of one cup.", "type": "price = 15"},
    {"say": "Then the cups sold and the total.", "type": "cups = 120\nprint(price * cups)\n"},
    {"say": "Line three prints it.", "highlight": [3], "note": "print shows the result"},
    {"say": "Let's run it.", "run": True}], "expected_output": "1800"}


def test_live_blocks_are_cleaned_into_slides():
    script = academy.clean_lesson_script([
        {"kind": "live", "heading": "Your first program", "voiceover": "ignored", "live": LIVE},
        {"kind": "explain", "heading": "Why", "voiceover": "Because.", "live": {"steps": [{"say": "no code"}]}},
    ])
    s = script[0]
    assert s["kind"] == "live" and s["live"]["language"] == "python" and s["live"]["ide"] == "vscode"
    assert s["live"]["steps"][0]["type"] == "price = 15\n"  # every typed piece ends its line
    assert s["voiceover"].startswith("First the price") and "Let's run it." in s["voiceover"]
    assert script[1]["kind"] == "explain" and "live" not in script[1]  # a live block with no code is dropped
    assert academy.clean_live({"language": "spark", "steps": [{"say": "x", "type": "df.show()"}]})["ide"] == "databricks"
    assert ide.code_of(s["live"]) == "price = 15\ncups = 120\nprint(price * cups)\n"
    t = ide.timeline(s["live"], 20)
    assert t[0]["t0"] == pytest.approx(0.4) and t[-1]["t1"] <= 20 and all(a["t1"] <= b["t0"] + 1e-6 for a, b in zip(t, t[1:]))


async def _setup(org_id):
    async with SessionLocal() as s:
        set_tenant(s, org_id)
        s.add(ProviderConfig(organization_id=org_id, kind="tts", provider="voice_clone", name="Laptop",
                             base_url="http://helper.test", enabled=True, settings={}))
        await s.commit()


async def test_code_really_runs_is_fixed_once_and_cached(client, monkeypatch):
    o = await new_org(client)
    await _setup(o["id"])
    acc = await mk_account(o["id"])
    runs = []

    def handler(req):
        body = json.loads(req.content)
        runs.append(body["code"])
        if "price * cupz" in body["code"]:
            return httpx.Response(200, json={"ok": False, "stdout": "", "stderr": "NameError: name 'cupz' is not defined"})
        return httpx.Response(200, json={"ok": True, "stdout": "1800\n", "stderr": "", "images": []})

    real = httpx.AsyncClient
    monkeypatch.setattr(code_runner.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    from app.services.llm import router as llm_router

    async def fix(session, task, prompt, **kw):
        assert "NameError" in prompt
        return {"steps": [{"say": "First the price.", "type": "price = 15\ncups = 120\n"},
                          {"say": "Total.", "type": "print(price * cups)\n"}, {"say": "Run.", "run": True}]}
    monkeypatch.setattr(llm_router, "complete_json", fix)
    broken = {**academy.clean_live(LIVE)}
    broken["steps"] = [{"say": "x", "type": "price = 15\ncups = 120\nprint(price * cupz)\n"}, {"say": "Run", "run": True}]
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        post = Post(organization_id=o["id"], social_account_id=acc.id, platform="youtube", status="planned", meta={})
        s.add(post)
        await s.flush()
        notes: list[str] = []
        out = await code_runner.run_live(s, post, broken, notes)
        assert out["result"]["ok"] and out["result"]["stdout"] == "1800\n" and len(runs) == 2 and not notes
        assert "cupz" not in ide.code_of(out)
        # the second time it comes from the cache
        again = await code_runner.run_live(s, post, out, notes)
        assert again["result"]["stdout"] == "1800\n" and len(runs) == 2
        # an error shown on purpose isn't fixed
        on_purpose = {**broken, "expect_error": True}
        res = await code_runner.run_live(s, post, on_purpose, notes)
        assert res["result"]["ok"] is False and "NameError" in res["result"]["stderr"]


async def test_without_a_helper_the_expected_output_is_shown(client):
    o = await new_org(client)
    acc = await mk_account(o["id"])
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        post = Post(organization_id=o["id"], social_account_id=acc.id, platform="youtube", status="planned", meta={})
        s.add(post)
        await s.flush()
        notes: list[str] = []
        out = await code_runner.run_live(s, post, academy.clean_live(LIVE), notes)
        assert out["result"] == {"ok": True, "stdout": "1800", "simulated": True}
        assert "not a real run" in notes[0]


async def test_the_ide_scene_renders(tmp_path):
    live = {**academy.clean_live(LIVE), "result": {"ok": True, "stdout": "1800\n"}}
    for ide_name in ("vscode", "jupyter", "vba"):
        html = ide.scene_html({**live, "ide": ide_name}, 4, width=640, height=360, heading="Variables")
        out = await render.render_video(html, 640, 360, 4, tmp_path / f"{ide_name}.mp4", fps=6, require_ok=True)
        info = await render.probe(out)
        assert info["duration"] == pytest.approx(4, abs=0.4)
    xl = academy.clean_live({"language": "excel", "steps": [{"say": "Sales", "type": "A1: Jan\nB1: 1200\nB2: =B1*2"},
                                                            {"say": "Enter", "run": True}]})
    html = ide.scene_html({**xl, "result": {"ok": True, "grid": [["Jan", "1200"], ["", "2400"]]}}, 3, width=640, height=360)
    assert "data-after='2400'" in html
    out = await render.render_video(html, 360, 640, 3, tmp_path / "xl.mp4", fps=6, require_ok=True)  # portrait (Shorts)
    assert (await render.probe(out))["width"] == 360


async def test_files_and_cloud_commands_are_shown_not_run(client):
    """Dockerfiles, Terraform and cloud CLIs aren't run: their terminal shows the command and labelled example output."""
    o = await new_org(client)
    await _setup(o["id"])
    acc = await mk_account(o["id"])
    lv = academy.clean_live({"language": "aws", "steps": [{"say": "Make a bucket", "type": "aws s3 mb s3://demo"},
                                                          {"say": "Run", "run": True}],
                             "expected_output": "make_bucket: demo"})
    assert lv["language"] == "awscli" and lv["ide"] == "terminal"
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        post = Post(organization_id=o["id"], social_account_id=acc.id, platform="youtube", status="planned", meta={})
        s.add(post)
        await s.flush()
        notes: list[str] = []
        out = await code_runner.run_live(s, post, lv, notes)  # no helper call (it would fail: http://helper.test)
        assert out["result"] == {"ok": True, "stdout": "make_bucket: demo", "simulated": True} and notes == []
    html = ide.scene_html(out, 5, width=640, height=360)
    assert "Example output" in html and "class='win tty'" in html
    dk = academy.clean_live({"language": "docker", "command": "docker build -t shop .",
                             "steps": [{"say": "Base", "type": "FROM python:3.12-slim"}, {"say": "Build", "run": True}]})
    assert dk["language"] == "dockerfile" and "docker build -t shop ." in ide.scene_html(
        {**dk, "result": {"ok": True, "stdout": "done", "simulated": True}}, 4, width=640, height=360)


def test_certification_quiz_explains_the_answer():
    from app.services.media_templates.base import BrandStyle
    from app.services.media_templates.kit import Kit
    from app.services.media_templates import lesson

    s = academy.clean_lesson_script([{"kind": "quiz", "heading": "Exam check", "voiceover": "Which service?",
                                      "quiz": {"question": "Which service stores objects?", "answer": 1,
                                               "options": ["EBS", "S3", "EFS", "RDS"],
                                               "explain": "S3 is object storage; EBS is a disk for one instance."}}])
    q = s[0]["quiz"]
    assert q["answer"] == 1 and len(q["options"]) == 4 and q["explain"].startswith("S3 is")
    k = Kit(1280, 720, BrandStyle(), theme="dark")
    assert "S3 is object storage" not in lesson.slide_html(k, s[0], 1, {"lang": "en"})  # hidden until the answer
    assert "S3 is object storage" in lesson.slide_html(k, s[0], 2, {"lang": "en"})
