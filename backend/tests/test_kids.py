"""Kids Social: series → planned episodes → scripts per language with the child-safety check → videos only on the kids
channels, YouTube marked made for kids; a second Google account for the kids channel next to the studio's own; the
Kids content manager role sees only Kids Social. The LLM is faked; the database is real (RLS enforced)."""
import uuid

import httpx
import pytest
from sqlalchemy import select

import app.modules.kids  # noqa: F401 - registers kids.plan / kids.write
from app.core.db import SessionLocal, set_tenant
from app.models import KidsEpisode, Post, SocialAccount
from app.services import kids
from app.services.jobs import run_inline
from app.services.llm import router as llm_router
from tests.test_content import add, fake, get_post, mk_account, new_org  # noqa: F401


def _scenes(n, lang):
    word = "मोटू हाथी मुस्कुराया।" if lang == "hi" else "Golu the elephant smiled."
    return [{"visual": f"Golu the little blue elephant in a sunny garden, scene {i}", "text": f"{word} {i}",
             "mood": "happy"} for i in range(n)]


@pytest.fixture
def kidsllm(fake, monkeypatch):  # noqa: F811
    base = fake.complete_json
    state = {"unsafe": False}

    async def complete_json(session, task, prompt, *, system=None, temperature=0.5, max_tokens=2500):
        if task == "plan" and "ORIGINAL recurring characters" in prompt:
            return {"characters": [{"name": "Golu", "look": "a little blue elephant with a red scarf",
                                    "personality": "kind and curious"}]}
        if task == "plan" and "Plan " in prompt and "kids video series" in prompt:
            return {"episodes": [{"title": "Golu shares his mangoes", "idea": "Golu learns sharing.", "value": "sharing"},
                                 {"title": "Golu and the ghost", "idea": "A scary ghost.", "value": "courage"},
                                 {"title": "Golu helps a bird", "idea": "Golu helps.", "value": "kindness"}]}
        if task == "write" and system and "children's videos" in system:
            lang = "hi" if "Hindi" in prompt else "en"
            title = "Golu shares" if lang == "en" else "गोलू बाँटता है"
            text = "Comment your name below!" if state["unsafe"] else "A gentle story about sharing."
            return {"title": title, "description": text, "hashtags": ["#KidsStories"], "moral": "Sharing is caring",
                    "scenes": _scenes(10, lang), "short_scenes": _scenes(5, lang)}
        if task == "qa" and system and "children's-media safety" in system:
            return {"ok": True, "problems": [], "score": 9}
        return await base(session, task, prompt, system=system, temperature=temperature, max_tokens=max_tokens)

    monkeypatch.setattr(llm_router, "complete_json", complete_json)
    fake.kids = state
    return fake


def test_rules_block_unsafe_and_borrowed():
    assert kids.rule_problems("Golu shares mangoes with friends.") == []
    assert kids.rule_problems("A scary ghost comes at night")
    assert kids.rule_problems("Peppa visits the park")
    assert kids.rule_problems("Comment your name below")
    assert kids.rule_problems("चंदा मामा दूर के")
    assert kids.rule_problems("भूत आया")


async def test_series_plan_write_make_only_on_kids_channels(client, kidsllm):
    o = await new_org(client)
    main_yt = await mk_account(o["id"], "youtube", name="HRP AI YouTube")
    kyt = await mk_account(o["id"], "youtube", name="HRP Kids")
    kig = await mk_account(o["id"], "instagram", name="hrp.kids")
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        for a in (await s.scalars(select(SocialAccount).where(SocialAccount.id.in_([kyt.id, kig.id])))).all():
            kids.mark_kids_accounts([a])
        await s.commit()

    ch = (await client.get("/kids/channels", headers=o["h"])).json()
    assert {a["name"] for a in ch["accounts"]} == {"HRP Kids", "hrp.kids"}

    r = await client.post("/kids/series", headers=o["h"], json={
        "title": "Golu's little lessons", "kind": "story", "age_band": "4-7", "languages": ["en", "hi"],
        "formats": {"video": True, "short": True},
        "account_ids": {"video": [str(kyt.id), str(main_yt.id)], "short": [str(kyt.id), str(kig.id)]}})
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    assert r.json()["account_ids"]["video"] == [str(kyt.id)]  # a non-kids account can't be picked
    await run_inline("kids.plan", o["id"], {"series_id": sid, "count": 6})
    ser = (await client.get(f"/kids/series/{sid}", headers=o["h"])).json()
    titles = [e["title"] for e in ser["episodes"]]
    assert "Golu and the ghost" not in titles and len(titles) == 2  # the unsafe idea never became an episode
    assert ser["characters"][0]["name"] == "Golu"
    eid = ser["episodes"][0]["id"]

    await run_inline("kids.write", o["id"], {"series_id": sid, "episode_id": eid})
    ep = (await client.get(f"/kids/series/{sid}/episodes/{eid}", headers=o["h"])).json()
    assert ep["status"] == "scripted" and set(ep["langs"]) == {"en", "hi"}
    assert ep["safety"]["hi"]["ok"] and len(ep["scripts"]["en"]["short_scenes"]) == 5

    r = await client.post(f"/kids/series/{sid}/episodes/{eid}/make", headers=o["h"])
    assert r.status_code == 200, r.text
    # video: kids YouTube × 2 langs; short: kids YouTube + Instagram × 2 langs
    assert r.json()["created"] == 6
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        posts = (await s.scalars(select(Post).where(Post.status != "skipped"))).all()
    assert {str(p.social_account_id) for p in posts} == {str(kyt.id), str(kig.id)}
    assert all(p.meta["made_for_kids"] and p.meta["kids_format"] in ("video", "short") for p in posts)

    # making it again replaces the unfinished ones (an episode never goes out twice)
    await client.post(f"/kids/series/{sid}/episodes/{eid}/make", headers=o["h"])
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        live = (await s.scalars(select(Post).where(Post.status != "skipped"))).all()
    assert len(live) == 6

    # the post's words come from the checked script; the short gets #Shorts on YouTube
    p = next(p for p in live if p.meta["kids_format"] == "short" and p.platform == "youtube" and p.meta["lang"] == "en")
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        draft = await kids.write_draft(s, await s.get(Post, p.id))
    assert draft["title"] == "Golu shares" and "Shorts" in [h.lstrip("#") for h in draft["hashtags"]]
    assert len(draft["kids_script"]["scenes"]) == 5 and "blue elephant" in draft["kids_script"]["characters"]


async def test_unsafe_script_is_blocked_and_edit_rechecks(client, kidsllm):
    o = await new_org(client)
    kyt = await mk_account(o["id"], "youtube", name="HRP Kids")
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        kids.mark_kids_accounts([await s.get(SocialAccount, kyt.id)])
        await s.commit()
    sid = (await client.post("/kids/series", headers=o["h"], json={"title": "Golu", "languages": ["en"],
                                                                    "account_ids": {"short": [str(kyt.id)]}})).json()["id"]
    eid = (await client.post(f"/kids/series/{sid}/episodes", headers=o["h"],
                             json={"title": "Golu plants a tree", "idea": "Golu and friends plant a tree."})).json()["id"]
    kidsllm.kids["unsafe"] = True
    await run_inline("kids.write", o["id"], {"series_id": sid, "episode_id": eid})
    ep = (await client.get(f"/kids/series/{sid}/episodes/{eid}", headers=o["h"])).json()
    assert ep["status"] == "blocked" and any("comment" in p.lower() for p in ep["safety"]["en"]["problems"])
    r = await client.post(f"/kids/series/{sid}/episodes/{eid}/make", headers=o["h"])
    assert r.status_code == 400  # nothing is made from a blocked script
    sc = ep["scripts"]["en"]
    r = await client.put(f"/kids/series/{sid}/episodes/{eid}/script", headers=o["h"],
                         json={"lang": "en", "script": {**sc, "description": "A gentle story about trees."}})
    assert r.status_code == 200 and r.json()["status"] == "scripted"


def test_publish_guard():
    kid = SocialAccount(platform="youtube", name="HRP Kids", settings={"module": "kids"})
    main = SocialAccount(platform="youtube", name="HRP AI", settings={})
    kp = Post(platform="youtube", meta={"kids_episode_id": "x"})
    op = Post(platform="youtube", meta={})
    assert kids.publish_guard(kp, kid) is None and kids.publish_guard(op, main) is None
    assert "Kids Social channel" in kids.publish_guard(op, kid)
    assert "only go to the kids channels" in kids.publish_guard(kp, main)


async def test_second_google_account_for_the_kids_channel(client):
    """The kids channel's own Google connection is used for it; the studio's main one stays the main one."""
    from app.services.social import common, google

    o = await new_org(client)
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        main = await common.upsert_account(s, o["id"], None, "google", "sub-main", name="admin@hrpai.in",
                                           tokens={"access_token": "MAIN", "refresh_token": "r1"},
                                           expires_at=None, settings={"primary": True})
        kidh = await common.upsert_account(s, o["id"], None, "google", "sub-kids", name="kids@gmail.com",
                                           tokens={"access_token": "KIDS", "refresh_token": "r2"}, expires_at=None)
        kch = await common.upsert_account(s, o["id"], None, "youtube", "UCkids", name="HRP Kids", tokens=None,
                                          settings={"google_holder_id": str(kidh.id), "module": "kids"})
        mch = await common.upsert_account(s, o["id"], None, "youtube", "UCmain", name="HRP AI", tokens=None)
        from datetime import UTC, datetime, timedelta
        for a in (main, kidh):
            a.token_expires_at = datetime.now(UTC) + timedelta(hours=1)
        await s.commit()
        assert (await google.google_account(s)).id == main.id
        assert await google.google_access_token(s, kch) == "KIDS"
        assert await google.google_access_token(s, mch) == "MAIN"
        assert await google.google_access_token(s) == "MAIN"


async def test_youtube_upload_marks_made_for_kids(monkeypatch):
    from app.services.social import google

    seen = {}

    class C:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, params=None, json=None, headers=None):
            seen["meta"] = json
            return httpx.Response(200, headers={"location": "https://up"}, request=httpx.Request("POST", url))

        async def put(self, url, content=None, headers=None):
            return httpx.Response(200, json={"id": "vid1"}, request=httpx.Request("PUT", url))

    async def tok(session, account=None):
        return "T"
    monkeypatch.setattr(google, "_token", tok)
    monkeypatch.setattr(google.net, "client", lambda *a, **k: C())
    monkeypatch.setattr(google.common, "read_bytes", lambda m: b"x")
    monkeypatch.setattr(google.common, "is_video", lambda m: True)
    post = Post(platform="youtube", title="Golu shares", text="A story", hashtags=[], post_type="video",
                meta={"kids_episode_id": "e", "kids_format": "video", "lang": "en"})
    acc = SocialAccount(platform="youtube", name="HRP Kids", settings={"module": "kids"})

    class M:
        mime = "video/mp4"
    vid, url = await google._publish_youtube(None, post, acc, [M()])
    assert seen["meta"]["status"]["selfDeclaredMadeForKids"] is True
    assert seen["meta"]["snippet"]["categoryId"] == "1" and url.endswith("watch?v=vid1")


async def test_kids_role_sees_only_kids(client):
    o = await new_org(client)
    async with SessionLocal() as s:
        from app.models import Role
        set_tenant(s, o["id"])
        names = set((await s.scalars(select(Role.name))).all())
    assert "Kids content manager" in names


async def test_kids_short_video_is_built_and_passes_the_media_check(client, monkeypatch, tmp_path):
    """A 9:16 kids short from a checked script: pictures from the (local) image model, narration, captions, end card;
    then the media evaluator finds the voice in it."""
    import subprocess

    from app.services import image_gen, kids_media, media_check, tts, voice_clone
    from app.services.media_render import ffmpeg_exe
    from app.services.media_templates.base import BrandStyle

    o = await new_org(client)
    png = tmp_path / "p.png"
    subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=0x66ccff:s=720x1280",
                    "-frames:v", "1", str(png)], check=True)

    async def gen(session, prompt, w, h, **kw):
        assert "3D animated cartoon" in prompt and kw.get("check_people") is False
        return image_gen.GeneratedImage(png.read_bytes(), "ComfyUI", uuid.uuid4(), "z_image", prompt, "")

    async def lines(session, texts, work, voice=None, custom=None):
        out = []
        for i, _t in enumerate(texts):
            p = work / f"v{i}.wav"
            subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=330:d=2.2", str(p)],
                           check=True)
            out.append(tts.TtsResult(p, 2.2, "edge_tts", voice or "en-US-AnaNeural"))
        return out

    async def nobody(session, post):
        return None
    monkeypatch.setattr(image_gen, "generate", gen)
    monkeypatch.setattr(tts, "synthesize_lines", lines)
    monkeypatch.setattr(voice_clone, "choice_for", nobody)
    post = Post(id=uuid.uuid4(), organization_id=o["id"], platform="youtube", post_type="video", title="Golu shares",
                topic="Golu shares", meta={})
    meta = {"kids_episode_id": "e", "kids_format": "short", "lang": "en", "series_title": "Golu",
            "kids_script": {"scenes": _scenes(4, "en"), "kind": "story", "characters": "Golu is a little blue elephant"}}
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        asset = await kids_media.make_kids_video(s, post, meta, BrandStyle())
        assert asset.kind == "video" and asset.height > asset.width and asset.meta["template"] == "kids"
        assert asset.meta["voice"] == "en-US-AnaNeural" and asset.meta["made_for_kids"]
        from app.services.media import asset_file
        path, _ = asset_file(asset)
        problems = await media_check.check_video(path, voice=True, voice_meta=asset.meta)
        assert problems == [], problems
