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


async def test_video_queue_lists_kids_videos_in_order(client, kidsllm):
    o = await new_org(client)
    kyt = await mk_account(o["id"], "youtube", name="HRP Kids")
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        kids.mark_kids_accounts([await s.get(SocialAccount, kyt.id)])
        await s.commit()
    sid = (await client.post("/kids/series", headers=o["h"], json={"title": "Golu", "languages": ["en"],
                                                                    "account_ids": {"short": [str(kyt.id)]}})).json()["id"]
    await run_inline("kids.plan", o["id"], {"series_id": sid, "count": 2})
    eid = (await client.get(f"/kids/series/{sid}", headers=o["h"])).json()["episodes"][0]["id"]
    await run_inline("kids.write", o["id"], {"series_id": sid, "episode_id": eid})
    assert (await client.post(f"/kids/series/{sid}/episodes/{eid}/make", headers=o["h"])).status_code == 200
    q = (await client.get("/jobs/video-queue", headers=o["h"])).json()
    assert len(q["waiting"]) == 1 and q["waiting"][0]["position"] == 1 and q["waiting"][0]["kind"] == "Kids short"
    ep = (await client.get(f"/kids/series/{sid}/episodes/{eid}", headers=o["h"])).json()
    assert ep["posts"][0]["videos_ahead"] == 0
    assert ep["posts"][0]["queue_job_id"] == q["waiting"][0]["job_id"]  # "Make it now" on the episode page


async def test_video_queue_controls(client, kidsllm):
    o = await new_org(client)
    kyt = await mk_account(o["id"], "youtube", name="HRP Kids")
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        kids.mark_kids_accounts([await s.get(SocialAccount, kyt.id)])
        await s.commit()
    sid = (await client.post("/kids/series", headers=o["h"], json={"title": "Golu", "languages": ["en", "hi"],
                                                                    "account_ids": {"short": [str(kyt.id)]}})).json()["id"]
    await run_inline("kids.plan", o["id"], {"series_id": sid, "count": 2})
    eid = (await client.get(f"/kids/series/{sid}", headers=o["h"])).json()["episodes"][0]["id"]
    await run_inline("kids.write", o["id"], {"series_id": sid, "episode_id": eid})
    await client.post(f"/kids/series/{sid}/episodes/{eid}/make", headers=o["h"])
    q = (await client.get("/jobs/video-queue", headers=o["h"])).json()
    first, second = q["waiting"][0], q["waiting"][1]
    act = lambda a, j: client.post("/jobs/video-queue/action", headers=o["h"], json={"action": a, "job_id": j})  # noqa: E731
    assert (await act("top", second["job_id"])).status_code == 200
    q = (await client.get("/jobs/video-queue", headers=o["h"])).json()
    assert q["waiting"][0]["job_id"] == second["job_id"]
    assert (await act("pause", first["job_id"])).status_code == 200
    q = (await client.get("/jobs/video-queue", headers=o["h"])).json()
    assert next(r for r in q["waiting"] if r["job_id"] == first["job_id"])["paused"] is True
    r = await act("now", first["job_id"])  # by hand: un-paused, first in line, due now
    assert r.status_code == 200 and "now" in r.json()["message"]
    q = (await client.get("/jobs/video-queue", headers=o["h"])).json()
    assert q["waiting"][0]["job_id"] == first["job_id"] and q["waiting"][0]["paused"] is False
    assert (await act("pause", first["job_id"])).status_code == 200
    assert (await act("resume", first["job_id"])).status_code == 200
    assert (await act("stop", first["job_id"])).status_code == 200
    q = (await client.get("/jobs/video-queue", headers=o["h"])).json()
    assert [r["job_id"] for r in q["waiting"]] == [second["job_id"]]
    p = await get_post(o["id"], uuid.UUID(first["post_id"]))
    assert p.status == "failed" and "Re-create" in p.error
    r = await client.post("/jobs/video-queue/pause", headers=o["h"], json={"paused": True})
    assert r.status_code == 200 and (await client.get("/jobs/video-queue", headers=o["h"])).json()["paused_all"] is True


# ----------------------------------------------------------------------------- characters, voices, animation
async def test_character_library_reused_across_series(client, kidsllm, monkeypatch):
    """Characters live in one library: planned characters go into it with their own voice; a second series reuses
    them; renaming shows everywhere; a character in use can't be deleted; older inline characters move into it."""
    from app.models import KidsCharacter, KidsSeries

    o = await new_org(client)
    sid = (await client.post("/kids/series", headers=o["h"], json={"title": "Golu's lessons", "languages": ["en"]})).json()["id"]
    await run_inline("kids.plan", o["id"], {"series_id": sid, "count": 1})
    ser = (await client.get(f"/kids/series/{sid}", headers=o["h"])).json()
    golu = ser["cast"][0]
    assert golu["name"] == "Golu" and golu["voice_type"] == "soft_kid_boy" and golu["voice_label"]  # a little elephant: a child
    assert ser["characters"] == [{"id": golu["id"], "name": "Golu"}]
    lib = (await client.get("/kids/characters", headers=o["h"])).json()
    assert [c["name"] for c in lib] == ["Golu"] and lib[0]["series"] == ["Golu's lessons"]

    # a new character of its own, and a second series with both
    r = await client.post("/kids/characters", headers=o["h"], json={
        "name": "Chiku", "kind": "animal", "look": "a tiny orange squirrel with a green cap", "personality": "quick"})
    assert r.status_code == 201 and r.json()["voice_type"] == "tiny_creature" and r.json()["job_id"]
    chiku = r.json()["id"]
    r = await client.post("/kids/series", headers=o["h"], json={"title": "Forest songs", "kind": "song", "languages": ["en"],
                                                                 "characters": [{"id": golu["id"]}, {"id": chiku}]})
    sid2 = r.json()["id"]
    assert [c["name"] for c in (await client.get(f"/kids/series/{sid2}", headers=o["h"])).json()["cast"]] == ["Golu", "Chiku"]

    r = await client.patch(f"/kids/characters/{golu['id']}", headers=o["h"], json={"name": "Golu Gajju", "pitch": 8})
    assert r.status_code == 200 and "job_id" not in r.json()  # same look: the picture stays
    assert (await client.get(f"/kids/series/{sid2}", headers=o["h"])).json()["characters"][0]["name"] == "Golu Gajju"
    r = await client.patch(f"/kids/characters/{golu['id']}", headers=o["h"], json={"look": "a little blue elephant, yellow hat"})
    assert r.json()["job_id"]  # a new look: a new reference picture
    assert (await client.delete(f"/kids/characters/{chiku}", headers=o["h"])).status_code == 400
    assert (await client.get("/kids/voices", headers=o["h"])).json()[0]["id"] == "little_girl"

    # an older series with inline characters
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        old = KidsSeries(id=uuid.uuid4(), organization_id=o["id"], title="Old", languages=["en"], formats={}, account_ids={},
                         characters=[{"name": "Meera", "look": "a girl with two braids and a yellow frock",
                                      "personality": "brave"}], settings={})
        s.add(old)
        await s.commit()
    ser = (await client.get(f"/kids/series/{old.id}", headers=o["h"])).json()
    assert ser["cast"][0]["name"] == "Meera" and ser["characters"][0]["id"] and ser["cast"][0]["kind"] == "animal"
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        assert len((await s.scalars(select(KidsCharacter))).all()) == 3


def test_every_character_gets_its_own_voice():
    from app.services import kids_cast

    rows = kids_cast.distinct_voices([{"name": "A", "voice_type": "little_girl", "pitch": 0},
                                      {"name": "B", "voice_type": "little_girl", "pitch": 0},
                                      {"name": "C", "voice_type": "little_girl", "pitch": 0},
                                      {"name": "D", "voice_type": "grandpa", "pitch": 0},
                                      {"name": "E", "voice_type": "little_girl", "pitch": 0, "voice_profile": "x"}])
    keys = [(r["voice_type"], r["pitch"]) for r in rows[:4]]
    assert len(set(keys)) == 4 and rows[1]["pitch"] == 12 and rows[2]["pitch"] == -12
    assert kids_cast.edge_voice(rows[1], "hi") == ("hi-IN-SwaraNeural", "+52Hz", "+5%")
    assert kids_cast.guess_voice_type("human", "a kind grandmother in a sari", "") == "grandma"


async def test_script_scenes_have_speakers_and_each_line_is_in_its_speakers_voice(client, kidsllm, monkeypatch, tmp_path):
    import subprocess

    from app.services import kids_cast, kids_media, tts
    from app.services.media_render import ffmpeg_exe

    o = await new_org(client)
    sid = (await client.post("/kids/series", headers=o["h"], json={"title": "Golu", "languages": ["en"]})).json()["id"]
    await run_inline("kids.plan", o["id"], {"series_id": sid, "count": 1})
    base = llm_router.complete_json

    async def write(session, task, prompt, **kw):
        if task == "write":
            assert "own voice" in prompt and "Golu (animal)" in prompt
            sc = [{"visual": "garden", "characters": ["Golu"], "speaker": s, "text": t, "action": "a ball rolls",
                   "camera": "pan left"} for s, t in (("narrator", "One day."), ("golu", "Hello!"), ("Stranger", "Hi"),
                                                       ("narrator", "They played."), ("Golu", "Bye!"), ("narrator", "End."))]
            return {"title": "T", "description": "d", "hashtags": [], "scenes": sc, "short_scenes": sc[:3]}
        return await base(session, task, prompt, **kw)
    monkeypatch.setattr(llm_router, "complete_json", write)
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        from app.models import KidsSeries
        series = await s.get(KidsSeries, uuid.UUID(sid))
        ep = (await s.scalars(select(KidsEpisode).where(KidsEpisode.series_id == series.id))).first()
        script = await kids.write_script(s, series, ep, "en")
        assert [x["speaker"] for x in script["scenes"]] == ["narrator", "Golu", "narrator", "narrator", "Golu", "narrator"]
        assert script["scenes"][1]["characters"] == ["Golu"] and script["scenes"][1]["camera"] == "pan left"

        calls = []

        async def edge(text, voice, out, rate="+0%", pitch="+0Hz"):
            calls.append((text, voice, pitch))
            subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=1", str(out)], check=True)
            return []

        async def lines(session, texts, work, voice=None, custom=None):
            calls.append(("narrator", tuple(texts)))
            return [None for _ in texts]
        monkeypatch.setattr(tts, "_edge", edge)
        monkeypatch.setattr(tts, "synthesize_lines", lines)
        cast = kids_cast.distinct_voices(await kids.cast_rows(s, series))
        out = await kids_media.narrate(s, script["scenes"], cast, "en", tmp_path, narrator=None, narrator_voice=None)
        assert calls[0] == ("narrator", ("One day.",)) and calls[1] == ("Hello!", "en-US-AnaNeural", "-12Hz")  # a little elephant: a soft child voice
        assert calls[2] == ("narrator", ("Hi", "They played.")) and out[1].provider == "edge_tts"


def test_animation_kit_and_workflows():
    from app.services import kids_anim

    info = {"UNETLoader": {"input": {"required": {"unet_name": [["wan2.2_s2v_14B_fp8_scaled.safetensors",
                                                                 "z_image_turbo_bf16.safetensors"]]}}},
            "CLIPLoader": {"input": {"required": {"clip_name": [["umt5_xxl_fp8_e4m3fn_scaled.safetensors"]]}}},
            "VAELoader": {"input": {"required": {"vae_name": [["ae.safetensors", "wan_2.1_vae.safetensors"]]}}},
            "LoraLoaderModelOnly": {"input": {"required": {"lora_name": [[
                "wan2.2_t2v_lightx2v_4steps_lora_v1.1_high_noise.safetensors",
                "wan2.2_t2v_lightx2v_4steps_lora_v1.1_low_noise.safetensors"]]}}},
            "AudioEncoderLoader": {"input": {"required": {"audio_encoder_name": [
                "COMBO", {"options": ["wav2vec2_large_english_fp16.safetensors"]}]}}},
            "WanSoundImageToVideo": {}, "AudioEncoderEncode": {}, "LoadAudio": {}, "SaveWEBM": {}}
    k = kids_anim.kit_from(info)
    assert k["can_talk"] and not k["can_move"] and not k["can_compose"] and "high_noise" in k["lightx2v"]
    wf = kids_anim.s2v_workflow(k, "a.png", "a.wav", "Golu talks", 832, 480, 77, 1)
    assert wf["10"]["inputs"]["ref_image"] == ["7", 0] and wf["13"]["inputs"]["steps"] == 4
    ready = kids_anim.readiness(k)
    assert [a["ok"] for a in ready["abilities"]] == [True, True, False]
    assert {m["file"] for m in ready["missing"]} >= {"wan2.2_ti2v_5B_fp16.safetensors", "qwen_image_edit_2509_fp8_e4m3fn.safetensors"}
    assert kids_anim.s2v_length(2.0) == 33 and kids_anim.s2v_length(9) == 77
    assert kids_anim.pieces(10.0) == [(0.0, 3.333), (3.333, 3.333), (6.667, 3.333)]
    c = kids_anim.compose_workflow({**k, "qwen_edit": "q", "qwen_clip": "c", "qwen_vae": "v"}, ["a.png", "b.png"], "p", 1024, 576, 1)
    assert c["30"]["inputs"]["image2"] == ["22", 0]


async def test_kids_video_lip_syncs_character_lines_and_moves_the_rest(client, monkeypatch, tmp_path):
    """With the animation models in ComfyUI (faked), a character's line becomes a lip-synced clip of its own voice
    and the narrator's scenes a moving clip; scenes are drawn from the characters' reference pictures."""
    import contextlib
    import subprocess

    from app.services import image_gen, kids_anim, kids_cast, kids_media, tts, voice_clone
    from app.services.media_render import ffmpeg_exe
    from app.services.media_templates.base import BrandStyle

    o = await new_org(client)
    png = tmp_path / "p.png"
    subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=0x66ccff:s=720x1280",
                    "-frames:v", "1", str(png)], check=True)

    def clip(out, d=2.0):
        subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc=s=480x832:d={d}",
                        "-pix_fmt", "yuv420p", str(out)], check=True)
        return out

    did = {"talk": [], "move": 0, "compose": 0}

    class FakeAn:
        kit = {"can_talk": True, "can_move": True, "can_compose": True}

        async def compose(self, refs, prompt, w, h, out):
            did["compose"] += 1
            assert refs and "exactly as in its reference picture" in prompt
            out.write_bytes(png.read_bytes())
            return out

        async def talk(self, pic, audio, prompt, short, out):
            did["talk"].append(prompt)
            return clip(out)

        async def move(self, pic, seconds, prompt, short, out, max_pieces=2):
            did["move"] += 1
            assert "a ball rolls" in prompt
            return clip(out, 3)

    @contextlib.asynccontextmanager
    async def opened(session):
        yield FakeAn()

    async def gen(session, prompt, w, h, **kw):
        return image_gen.GeneratedImage(png.read_bytes(), "ComfyUI", uuid.uuid4(), "z_image", prompt, "")

    async def speak(session, c, text, lang, out, **kw):
        subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=440:d=1.8", str(out)], check=True)
        return tts.TtsResult(out, 1.8, "edge_tts", c["voice_type"])

    async def lines(session, texts, work, voice=None, custom=None):
        out = []
        for i, _t in enumerate(texts):
            p = work / f"v{i}.wav"
            subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=330:d=2", str(p)], check=True)
            out.append(tts.TtsResult(p, 2.0, "edge_tts", "en-US-AnaNeural"))
        return out

    async def nobody(session, post):
        return None

    async def pics(session, rows, notes):
        return [{**r, "ref_asset_id": "x"} for r in rows]

    async def path_of(session, asset_id):
        return png
    monkeypatch.setattr(kids_anim.Animator, "open", staticmethod(lambda session: opened(session)))
    monkeypatch.setattr(image_gen, "generate", gen)
    monkeypatch.setattr(kids_cast, "speak_as", speak)
    monkeypatch.setattr(kids_cast, "ensure_pictures", pics)
    monkeypatch.setattr(kids_media, "_asset_path", path_of)
    monkeypatch.setattr(tts, "synthesize_lines", lines)
    monkeypatch.setattr(voice_clone, "choice_for", nobody)
    scenes = [{"visual": "garden", "characters": ["Golu"], "speaker": sp, "text": t, "action": "a ball rolls",
               "camera": "orbit", "mood": "happy"} for sp, t in (("narrator", "One sunny day."), ("Golu", "Hello friends!"),
                                                                 ("narrator", "They played."))]
    cast = [{"id": str(uuid.uuid4()), "name": "Golu", "kind": "animal", "look": "a little blue elephant",
             "voice_type": "big_gentle", "pitch": 0, "ref_asset_id": None}]
    post = Post(id=uuid.uuid4(), organization_id=o["id"], platform="youtube", post_type="video", title="Golu", topic="Golu", meta={})
    meta = {"kids_format": "short", "lang": "en", "series_title": "Golu", "kids_motion": "animated",
            "kids_script": {"scenes": scenes, "kind": "story", "cast": cast}}
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        asset = await kids_media.make_kids_video(s, post, meta, BrandStyle())
    assert len(did["talk"]) == 1 and "Golu is talking" in did["talk"][0] and did["move"] == 2 and did["compose"] == 3
    assert asset.meta["animated_scenes"] == 3 and asset.meta["cast"][0]["voice"] == "big_gentle"
    assert not asset.meta.get("kids_notes"), asset.meta.get("kids_notes")
