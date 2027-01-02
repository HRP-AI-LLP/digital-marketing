"""Kids characters' action packs (version 2): 10 angle stages, a 3D model, 15 categories of 15 clips (AI-written animal
actions among them), each made one at a time on the GPU (faked here) and cut out of its background afterwards; a
failing item doesn't stop the rest; single clips can be made again; lost items come back; the cloud never makes packs."""
import contextlib
import subprocess
import uuid

import pytest

import app.modules.kids  # noqa: F401 - registers kids.character_pack and kids.pack_cutout
from app.core.db import SessionLocal, set_tenant
from app.models import Job, KidsCharacter
from app.services import cutout, kids_anim, kids_cast, kids_media, kids_pack, model3d_gen
from app.services import kids_pack_catalog as cat
from app.services.jobs import run_inline
from app.services.llm import router as llm_router
from app.services.media_render import ffmpeg_exe
from tests.test_content import new_org


@pytest.fixture
def fakes(monkeypatch, tmp_path):
    png = tmp_path / "p.png"
    subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=0x66ccff:s=64x64",
                    "-frames:v", "1", str(png)], check=True)

    def clip(out, d=0.5):
        subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc=s=64x80:d={d}:r=8",
                        "-pix_fmt", "yuv420p", str(out)], check=True)
        return out

    did = {"compose": [], "move": [], "talk": 0, "fail": set(), "model": 0, "cut": 0}

    class FakeAn:
        kit = {"can_talk": True, "can_move": True, "can_compose": True, "ti2v": "ti2v", "umt5": "u", "wan22_vae": "v"}

        async def _compose(self, refs, prompt, w, h, out):
            did["compose"].append(prompt)
            out.write_bytes(png.read_bytes())
            return out

        async def upload(self, p):
            return p.name

        async def run(self, wf, out, **kw):
            prompt = wf["5"]["inputs"]["text"]
            did["move"].append(prompt)
            if any(f in prompt for f in did["fail"]):
                raise kids_anim.AnimError("out of memory")
            assert wf["8"]["inputs"]["width"] == 544 and wf["8"]["inputs"]["length"] == 81
            return clip(out)

        async def _talk(self, pic, wav, prompt, short, out, size=None):
            did["talk"] += 1
            assert size == kids_pack.TALK_SIZE and "mouth opens and closes" in prompt
            return clip(out)

    @contextlib.asynccontextmanager
    async def opened(session):
        yield FakeAn()

    async def speak(session, c, text, lang, out, **kw):
        subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=440:d=0.5", str(out)],
                       check=True)
        from app.services import tts

        return tts.TtsResult(out, 0.5, "edge_tts", "x")

    async def path_of(session, asset_id):
        return png

    async def actions(session, task, prompt, **kw):
        assert "REAL animal" in prompt and "Golu" in prompt
        acts = [{"label": f"Trunk trick {i}", "prompt": f"does trunk trick number {i}"} for i in range(1, 15)]
        return {"actions": [{"label": "Scary roar", "prompt": "attacks and bites a child"}] + acts}  # unsafe: dropped

    async def model(session, org_id, image, name, **kw):
        did["model"] += 1
        from app.services import media

        return await media.store_bytes(session, org_id, b"glTF-fake", "glb", source="triposr", kind="model3d",
                                       meta=kw.get("extra_meta"))

    monkeypatch.setattr(kids_anim.Animator, "open", staticmethod(lambda session: opened(session)))
    monkeypatch.setattr(kids_cast, "speak_as", speak)
    monkeypatch.setattr(kids_media, "_asset_path", path_of)
    monkeypatch.setattr(llm_router, "complete_json", actions)
    monkeypatch.setattr(model3d_gen, "model_from_image", model)
    monkeypatch.setattr(cutout, "available", lambda: False)  # cut-outs tested on their own below
    return did


async def _golu(org_id) -> uuid.UUID:
    async with SessionLocal() as s:
        set_tenant(s, org_id)
        c = KidsCharacter(id=uuid.uuid4(), organization_id=org_id, name="Golu", kind="animal",
                          look="a small round baby elephant, lavender-grey skin, yellow shirt", personality="kind",
                          voice_type="little_boy", settings={}, ref_asset_id=uuid.uuid4())
        s.add(c)
        await s.commit()
        return c.id


def test_catalogue_has_15_categories_of_15():
    cats = [c for c in cat.CATEGORIES]
    assert len(cats) + 1 >= 15  # + Talking
    for key, _label, _face, actions in cats:
        if key != "true_animal":
            assert len(actions) == 15, key
            assert len({a[0] for a in actions}) == 15, key
    assert len(cat.TALK_LINES) == 15 and len(cat.STAGES) == 10
    items = kids_pack.base_items([(f"a{i}", f"A{i}", "does a thing") for i in range(15)])
    assert len({it["key"] for it in items}) == len(items)
    assert len(items) == 10 + 1 + 15 * 14 + 15
    walk = next(it for it in items if it["key"] == "basics.walk")
    assert walk["stage"] == "side_right"
    assert {it["stage"] for it in items if it["group"] == "Feelings"} <= {"face", "face34", "front", "q_left", "q_right"}
    assert len({it["stage"] for it in items if it["group"] == "Play"}) >= 6  # many angles in one category


async def test_pack_is_planned_made_and_shown(client, fakes):
    o = await new_org(client)
    cid = await _golu(o["id"])
    r = await client.post(f"/kids/characters/{cid}/pack", headers=o["h"], json={})
    assert r.status_code == 200, r.text
    d = r.json()
    keys = [it["key"] for it in d["items"]]
    labels = [it["label"] for it in d["items"]]
    assert keys[:10] == [f"stage_{k}" for k in cat.STAGE_KEYS] and "model3d" in keys
    assert "Trunk trick 14" in labels and "Scary roar" not in labels
    assert sum(1 for it in d["items"] if it["kind"] == "talk") == 15
    assert d["state"] == "making" and d["done"] == 0 and d["job_id"] and d["version"] == 2

    fakes["fail"].add("does trunk trick number 2")
    res = await run_inline("kids.character_pack", o["id"], {})
    assert res["failed"] == 1 and res["made"] == len(keys) - 1
    assert len(fakes["compose"]) == 10 and fakes["talk"] == 15 and fakes["model"] == 1
    assert all("Plain pure white background" in p for p in fakes["move"])
    assert any("camera slowly moves closer" in p for p in fakes["move"])

    d = (await client.get(f"/kids/characters/{cid}/pack", headers=o["h"])).json()
    assert d["state"] == "done" and d["failed"] == 1 and d["done"] == len(keys) - 1 and not d["outdated"]
    tr = next(it for it in d["items"] if it["label"] == "Trunk trick 2")
    assert tr["status"] == "failed" and "out of memory" in tr["error"]
    talk = next(it for it in d["items"] if it["key"] == "talk.1")
    assert talk["media"]["kind"] == "video" and "Golu" in talk["line"]
    assert next(it for it in d["items"] if it["key"] == "model3d")["media"]["kind"] == "model3d"

    fakes["fail"].clear()
    before = len(fakes["move"])
    r = await client.post(f"/kids/characters/{cid}/pack", headers=o["h"], json={"keys": ["basics.walk", tr["key"]]})
    assert r.json()["state"] == "making"
    res = await run_inline("kids.character_pack", o["id"], {})
    assert res == {"made": 2, "failed": 0} and len(fakes["move"]) == before + 2

    r = await client.post(f"/kids/characters/{cid}/pack", headers=o["h"], json={"keys": ["stage_face"]})
    redo = [it["key"] for it in r.json()["items"] if it["status"] == "todo"]
    assert "stage_face" in redo and "talk.1" in redo and "feelings.happy" in redo and "basics.walk" not in redo


async def test_old_version_pack_is_replaced_by_a_new_one(client, fakes):
    o = await new_org(client)
    cid = await _golu(o["id"])
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        c = await s.get(KidsCharacter, cid)
        c.settings = {"pack": {"items": [{"key": "stage_body", "label": "x", "group": "Stages", "kind": "stage",
                                          "status": "done", "asset_id": str(uuid.uuid4())}], "look": c.look}}
        await s.commit()
    d = (await client.get(f"/kids/characters/{cid}/pack", headers=o["h"])).json()
    assert d["old_version"] and d["outdated"] and d["total"] == 1
    d = (await client.post(f"/kids/characters/{cid}/pack", headers=o["h"], json={"replan": True})).json()
    assert d["version"] == 2 and d["total"] > 200 and not d["old_version"]


async def test_cutouts_are_queued_and_made(client, fakes, monkeypatch, tmp_path):
    from PIL import Image

    o = await new_org(client)
    cid = await _golu(o["id"])
    monkeypatch.setattr(cutout, "available", lambda: True)

    def cut_png(data):
        import io

        im = Image.open(io.BytesIO(data)).convert("RGBA")
        buf = io.BytesIO()
        im.save(buf, "PNG")
        fakes["cut"] += 1
        return buf.getvalue()

    monkeypatch.setattr(cutout, "cut_png", cut_png)
    await client.post(f"/kids/characters/{cid}/pack", headers=o["h"], json={})
    async with SessionLocal() as s:  # a short pack: just the front stage and one clip
        set_tenant(s, o["id"])
        c = await s.get(KidsCharacter, cid)
        p = kids_pack.pack_of(c)
        for it in p["items"]:
            if it["key"] not in ("stage_front", "basics.idle"):
                it["status"] = "done"
        kids_pack._save(c, p)
        await s.commit()
    await run_inline("kids.character_pack", o["id"], {})
    async with SessionLocal() as s:
        s.info["bypass_rls"] = True
        from sqlalchemy import select

        jobs = (await s.scalars(select(Job).where(Job.kind == "kids.pack_cutout", Job.organization_id == o["id"]))).all()
        assert sorted(j.payload["key"] for j in jobs) == ["basics.idle", "stage_front"]
    for key in ("stage_front", "basics.idle"):
        await run_inline("kids.pack_cutout", o["id"], {"character_id": str(cid), "key": key})
    d = (await client.get(f"/kids/characters/{cid}/pack", headers=o["h"])).json()
    front = next(it for it in d["items"] if it["key"] == "stage_front")
    idle = next(it for it in d["items"] if it["key"] == "basics.idle")
    assert front["transparent"] and idle["transparent"] and front["plain"]["id"] != front["media"]["id"]
    assert idle["media"]["url"] and fakes["cut"] >= 2 and d["cut_out"] == 2


async def test_dropped_database_connection_retries_the_item(client, fakes, monkeypatch):
    from app.services import media

    o = await new_org(client)
    cid = await _golu(o["id"])
    await client.post(f"/kids/characters/{cid}/pack", headers=o["h"], json={})
    real, calls = media.store_file, {"n": 0}

    async def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("connection is closed")
        return await real(*a, **k)

    monkeypatch.setattr(media, "store_file", flaky)
    res = await run_inline("kids.character_pack", o["id"], {})
    d = (await client.get(f"/kids/characters/{cid}/pack", headers=o["h"])).json()
    assert res["failed"] == 0 and d["failed"] == 0 and d["done"] == d["total"]


async def test_comfyui_without_models_waits_instead_of_failing(client, fakes, monkeypatch):
    from app.services.jobs import WaitForNetwork

    o = await new_org(client)
    cid = await _golu(o["id"])
    await client.post(f"/kids/characters/{cid}/pack", headers=o["h"], json={})
    empty = {"can_talk": False, "can_move": False, "can_compose": False}

    @contextlib.asynccontextmanager
    async def bare(session):
        class An:
            kit, http, base = dict(empty), None, ""
        yield An()

    async def kit(http, base):
        return dict(empty)

    monkeypatch.setattr(kids_anim.Animator, "open", staticmethod(lambda session: bare(session)))
    monkeypatch.setattr(kids_anim, "fetch_kit", kit)
    with pytest.raises(WaitForNetwork):
        await run_inline("kids.character_pack", o["id"], {})
    d = (await client.get(f"/kids/characters/{cid}/pack", headers=o["h"])).json()
    assert d["failed"] == 0


def test_compose_prompt_keeps_every_body_part():
    c = KidsCharacter(name="Golu", kind="animal", look="a baby elephant with a long trunk")
    p = kids_pack.compose_prompt(c, "the same character, close-up of the head, mouth clearly visible")
    assert "mouth clearly visible" not in p and "trunk" in p and "a baby elephant with a long trunk" in p


def test_lost_item_comes_back_and_needs_failures_are_redone():
    p = {"version": 2, "items": [it for it in kids_pack.base_items() if it["key"] != "basics.walk"]}
    for it in p["items"]:
        it["status"] = "done"
    p["items"][12].update(status="failed", error="needs Wan 2.2 TI2V 5B in ComfyUI (see ...)")
    assert kids_pack.upgrade(p)
    keys = [it["key"] for it in p["items"]]
    assert "basics.walk" in keys and keys.index("basics.walk") == keys.index("basics.idle") + 1
    assert p["items"][12]["status"] == "todo" or p["items"][13]["status"] == "todo"
    assert not kids_pack.upgrade(p)


async def test_the_cloud_copy_never_makes_packs(client, fakes, monkeypatch):
    from app.core.config import get_settings
    from app.services.jobs import WaitForNetwork

    o = await new_org(client)
    cid = await _golu(o["id"])
    await client.post(f"/kids/characters/{cid}/pack", headers=o["h"], json={})
    monkeypatch.setattr(get_settings(), "deploy_mode", "cloud")
    with pytest.raises(WaitForNetwork):
        await run_inline("kids.character_pack", o["id"], {})
    assert fakes["compose"] == []


async def test_pack_sweep_restarts_a_lost_task(client, fakes):
    from sqlalchemy import delete, select

    o = await new_org(client)
    cid = await _golu(o["id"])
    await client.post(f"/kids/characters/{cid}/pack", headers=o["h"], json={})
    async with SessionLocal() as s:
        s.info["bypass_rls"] = True
        await s.execute(delete(Job).where(Job.kind == "kids.character_pack", Job.organization_id == o["id"]))
        await s.commit()
    await app.modules.kids.pack_sweep()
    async with SessionLocal() as s:
        s.info["bypass_rls"] = True
        jobs = (await s.scalars(select(Job).where(Job.kind == "kids.character_pack", Job.organization_id == o["id"]))).all()
        assert len(jobs) == 1 and jobs[0].status == "queued"
        await s.execute(delete(Job).where(Job.id == jobs[0].id))
        await s.commit()
