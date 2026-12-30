"""3D models from TripoSR on your computer: from an image or a description (drawn first, then reused), as a
background job, and as an Academy "model3d" slide."""

import uuid

import httpx
import pytest

import app.modules.model3d  # noqa: F401
from app.core.db import SessionLocal, set_tenant
from app.models import MediaAsset, ProviderConfig
from app.services import academy, image_gen, model3d_gen, voice_clone
from app.services.jobs import run_inline
from app.services.media_templates.three_d import demo_glb
from tests.test_content import new_org


async def _helper(org_id):
    async with SessionLocal() as s:
        set_tenant(s, org_id)
        s.add(ProviderConfig(organization_id=org_id, kind="tts", provider="voice_clone", name="Laptop",
                             base_url="http://helper.test", enabled=True, settings={}))
        await s.commit()


def _fake_helper(monkeypatch, seen, triposr=True, sf3d=False):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/health":
            return httpx.Response(200, json={"engines": {"chatterbox": True, "triposr": triposr, "sf3d": sf3d,
                                                         "hunyuan3d": False}})
        if req.url.path == "/3d":
            seen.append(req.url.params.get("engine"))
            if not triposr:
                return httpx.Response(501, json={"detail": "not running"})
            return httpx.Response(200, content=demo_glb(), headers={"content-type": "model/gltf-binary"})
        return httpx.Response(404)

    real = httpx.AsyncClient
    for mod in (model3d_gen.httpx, voice_clone.httpx):
        monkeypatch.setattr(mod, "AsyncClient", lambda *a, **kw: real(*a, transport=httpx.MockTransport(handler),
                                                                       **{k: v for k, v in kw.items() if k != "transport"}))


async def test_model_from_image_and_text(client, monkeypatch, tmp_path):
    o = await new_org(client)
    await _helper(o["id"])
    seen: list = []
    _fake_helper(monkeypatch, seen)
    drawn = []

    async def fake_generate(session, prompt, w, h, **kw):
        drawn.append(prompt)
        return image_gen.GeneratedImage(data=b"\x89PNG fake image", provider="x", provider_id=uuid.uuid4(), model="m",
                                        prompt=prompt, negative="")

    monkeypatch.setattr(image_gen, "generate", fake_generate)
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        assert await model3d_gen.available(s)
        a = await model3d_gen.model_from_text(s, o["id"], "a server rack")
        await s.commit()
        assert a.kind == "model3d" and a.source == "triposr" and a.meta["object"] == "a server rack"
        again = await model3d_gen.model_from_text(s, o["id"], "A  Server rack")
        assert again.id == a.id and len(drawn) == 1  # reused, not drawn again
    assert "a single a server rack" in drawn[0] and "plain white background" in drawn[0]
    # from an uploaded image, as a background job
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
    from app.services import media

    monkeypatch.setattr(media, "_image_info", lambda data: (512, 512))
    r = await client.post("/media/upload", headers=o["h"], files={"files": ("chair.png", png, "image/png")})
    img_id = r.json()["items"][0]["id"]
    r = await client.post("/media/model3d", headers=o["h"], json={"asset_id": img_id})
    assert r.status_code == 202
    res = await run_inline("media.model3d", o["id"], {"asset_id": img_id, "object": "", "remove_background": True})
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        m = await s.get(MediaAsset, uuid.UUID(res["asset_ids"][0]))
        assert m.kind == "model3d" and m.meta["from_image"] == img_id and m.meta["filename"] == "chair.glb"
    assert (await client.post("/media/model3d", headers=o["h"], json={})).status_code == 400


async def test_triposr_not_set_up_is_explained(client, monkeypatch):
    o = await new_org(client)
    await _helper(o["id"])
    _fake_helper(monkeypatch, [], triposr=False)
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        assert not await model3d_gen.available(s)
        with pytest.raises(model3d_gen.Model3DError, match="tripo3d"):
            await model3d_gen.glb_from_image(s, b"img", engine="triposr")
        with pytest.raises(model3d_gen.Model3DError, match="No 3D model is running"):
            await model3d_gen.model_from_text(s, o["id"], "a chair")


async def test_best_engine_first_and_choice(client, monkeypatch):
    o = await new_org(client)
    await _helper(o["id"])
    seen: list = []
    _fake_helper(monkeypatch, seen, triposr=True, sf3d=True)

    async def fake_generate(session, prompt, w, h, **kw):
        return image_gen.GeneratedImage(data=b"img", provider="x", provider_id=uuid.uuid4(), model="m", prompt=prompt,
                                        negative="")

    monkeypatch.setattr(image_gen, "generate", fake_generate)
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        assert await model3d_gen.running(s) == ["sf3d", "triposr"]
        a = await model3d_gen.model_from_text(s, o["id"], "a drone")
        b = await model3d_gen.model_from_text(s, o["id"], "a drone", engine="triposr")
        await s.commit()
        assert a.meta["engine"] == "sf3d" and b.meta["engine"] == "triposr" and a.id != b.id
    assert seen == ["sf3d", "triposr"]
    r = await client.get("/media/model3d/engines", headers=o["h"])
    assert {e["id"]: e["running"] for e in r.json()["engines"]} == {"sf3d": True, "triposr": True, "hunyuan3d": False}


def test_lesson_model3d_slide():
    script = academy.clean_lesson_script([
        {"kind": "model3d", "heading": "Inside a server rack", "object": "a server rack", "bullets": ["Switch", "Servers"],
         "voiceover": "Here is a rack."},
        {"kind": "model3d", "heading": "", "voiceover": "No object."}])
    assert script[0]["kind"] == "model3d" and script[0]["object"] == "a server rack"
    assert script[1]["kind"] == "explain"
    rules = academy.lesson_extras({"course_title": "Networking"}, "lesson")
    assert any("model3d" in r for r in rules)
    from app.services.media_templates import lesson

    assert lesson.label_of({"kind": "model3d"}) == "In 3D"
