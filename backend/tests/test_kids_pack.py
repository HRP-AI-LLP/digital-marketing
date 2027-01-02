"""Kids characters' action packs: planned (with AI-written animal actions), made one item at a time on the GPU (faked
here), each item kept as media; a failing item doesn't stop the rest; single clips can be made again."""
import contextlib
import subprocess
import uuid

import pytest

import app.modules.kids  # noqa: F401 - registers kids.character_pack
from app.core.db import SessionLocal, set_tenant
from app.models import Job, KidsCharacter
from app.services import kids_anim, kids_cast, kids_media, kids_pack
from app.services.jobs import run_inline
from app.services.llm import router as llm_router
from app.services.media_render import ffmpeg_exe
from tests.test_content import new_org


@pytest.fixture
def fakes(monkeypatch, tmp_path):
    png = tmp_path / "p.png"
    subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=0x66ccff:s=512x512",
                    "-frames:v", "1", str(png)], check=True)

    def clip(out, d=2.0):
        subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc=s=320x416:d={d}",
                        "-pix_fmt", "yuv420p", str(out)], check=True)
        return out

    did = {"compose": [], "move": [], "talk": 0, "fail": set()}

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
            assert size == kids_pack.TALK_SIZE and "talks" in prompt
            return clip(out, 1.5)

    @contextlib.asynccontextmanager
    async def opened(session):
        yield FakeAn()

    async def speak(session, c, text, lang, out, **kw):
        subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=440:d=1.5", str(out)],
                       check=True)
        from app.services import tts

        return tts.TtsResult(out, 1.5, "edge_tts", "x")

    async def path_of(session, asset_id):
        return png

    async def actions(session, task, prompt, **kw):
        assert "REAL animal" in prompt and "Golu" in prompt
        return {"actions": [{"label": "Water spray", "prompt": "sprays water from its trunk like a fountain"},
                            {"label": "Ear flap", "prompt": "flaps its big ears to cool down"},
                            {"label": "Scary roar", "prompt": "attacks and bites a child"}]}  # unsafe: dropped

    monkeypatch.setattr(kids_anim.Animator, "open", staticmethod(lambda session: opened(session)))
    monkeypatch.setattr(kids_cast, "speak_as", speak)
    monkeypatch.setattr(kids_media, "_asset_path", path_of)
    monkeypatch.setattr(llm_router, "complete_json", actions)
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


async def test_pack_is_planned_made_and_shown(client, fakes):
    o = await new_org(client)
    cid = await _golu(o["id"])
    r = await client.post(f"/kids/characters/{cid}/pack", headers=o["h"], json={})
    assert r.status_code == 200, r.text
    d = r.json()
    keys = [it["key"] for it in d["items"]]
    assert keys[:3] == ["stage_body", "stage_side", "stage_face"] and "view_back" in keys and "talk_hi" in keys and "sing" in keys
    labels = [it["label"] for it in d["items"]]
    assert "Water spray" in labels and "Ear flap" in labels and "Scary roar" not in labels  # the unsafe one is dropped
    assert {"idle", "walk", "run", "happy", "wave", "eat", "dance", "surprised", "sad", "laugh", "sleepy"} <= set(keys)
    assert d["state"] == "making" and d["done"] == 0 and d["job_id"]

    fakes["fail"].add("flaps its big ears")
    res = await run_inline("kids.character_pack", o["id"], {})
    assert res["failed"] == 1 and res["made"] == len(keys) - 1
    assert len(fakes["compose"]) == 6 and fakes["talk"] == 3  # 3 stages + 3 views; hello EN, HI and the song
    assert any("sprays water from its trunk" in p and "like a real animal" in p for p in fakes["move"])

    d = (await client.get(f"/kids/characters/{cid}/pack", headers=o["h"])).json()
    assert d["state"] == "done" and d["failed"] == 1 and d["done"] == len(keys) - 1
    flap = next(it for it in d["items"] if it["label"] == "Ear flap")
    assert flap["status"] == "failed" and "out of memory" in flap["error"]
    talk = next(it for it in d["items"] if it["key"] == "talk_en")
    assert talk["media"]["kind"] == "video" and "Golu" in talk["line"]
    lib = (await client.get("/kids/characters", headers=o["h"])).json()
    assert lib[0]["pack"]["done"] == len(keys) - 1

    # the failed clip and the walk again, on their own
    fakes["fail"].clear()
    before = len(fakes["move"])
    r = await client.post(f"/kids/characters/{cid}/pack", headers=o["h"], json={"keys": ["walk", "animal_2"]})
    assert r.json()["state"] == "making"
    res = await run_inline("kids.character_pack", o["id"], {})
    assert res == {"made": 2, "failed": 0} and len(fakes["move"]) == before + 2
    d = (await client.get(f"/kids/characters/{cid}/pack", headers=o["h"])).json()
    assert d["failed"] == 0 and d["done"] == len(keys)

    # a new close-up: the clips made from it are made again too
    r = await client.post(f"/kids/characters/{cid}/pack", headers=o["h"], json={"keys": ["stage_face"]})
    redo = [it["key"] for it in r.json()["items"] if it["status"] == "todo"]
    assert "stage_face" in redo and "talk_en" in redo and "sad" in redo and "walk" not in redo


async def test_pack_sweep_restarts_a_lost_task(client, fakes):
    from sqlalchemy import delete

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
        from sqlalchemy import select

        jobs = (await s.scalars(select(Job).where(Job.kind == "kids.character_pack", Job.organization_id == o["id"]))).all()
        assert len(jobs) == 1 and jobs[0].status == "queued"
        await s.execute(delete(Job).where(Job.id == jobs[0].id))
        await s.commit()


async def test_dropped_database_connection_retries_the_item(client, fakes, monkeypatch):
    """The database closing the connection while a clip was made: the item is simply made again."""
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


def test_compose_prompt_keeps_every_body_part():
    c = KidsCharacter(name="Golu", kind="animal", look="a baby elephant with a long trunk")
    p = kids_pack.compose_prompt(c, "the same character, close-up of the head, mouth clearly visible")
    assert "mouth clearly visible" not in p and "trunk" in p and "a baby elephant with a long trunk" in p
    assert "Nothing is added or taken away" in p


def test_old_packs_get_the_side_stage():
    p = {"items": [it for it in kids_pack.base_items() if it["key"] != "stage_side"]}
    for it in p["items"]:
        it["status"] = "done"
        if it["key"] == "walk":
            it["stage"] = "body"
    assert kids_pack.upgrade(p)
    keys = [it["key"] for it in p["items"]]
    assert keys.index("stage_side") == 1
    todo = [it["key"] for it in p["items"] if it["status"] == "todo"]
    assert todo == ["stage_side", "walk", "run"]
    assert next(it for it in p["items"] if it["key"] == "walk")["stage"] == "side"
    assert not kids_pack.upgrade(p)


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


def test_items_failed_for_missing_models_are_made_again():
    p = {"items": kids_pack.base_items()}
    for it in p["items"]:
        it["status"] = "done"
    p["items"][8].update(status="failed", error="needs Wan 2.2 TI2V 5B in ComfyUI (see ...)")
    p["items"][9].update(status="failed", error="out of memory")
    assert kids_pack.upgrade(p)
    assert p["items"][8]["status"] == "todo" and p["items"][9]["status"] == "failed"


def test_lost_item_comes_back():
    p = {"items": [it for it in kids_pack.base_items() if it["key"] != "walk"]}
    for it in p["items"]:
        it["status"] = "done"
    assert kids_pack.upgrade(p)
    keys = [it["key"] for it in p["items"]]
    assert "walk" in keys and keys.index("walk") == keys.index("idle") + 1
    assert next(it for it in p["items"] if it["key"] == "walk")["status"] == "todo"


async def test_work_puts_back_a_lost_item_and_keeps_it(client, fakes):
    from sqlalchemy.orm.attributes import flag_modified

    o = await new_org(client)
    cid = await _golu(o["id"])
    await client.post(f"/kids/characters/{cid}/pack", headers=o["h"], json={})
    await run_inline("kids.character_pack", o["id"], {})
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        c = await s.get(KidsCharacter, cid)
        pack = kids_pack.pack_of(c)
        pack["items"] = [it for it in pack["items"] if it["key"] != "walk"]
        c.settings = {**c.settings, "pack": pack}
        flag_modified(c, "settings")
        await s.commit()
    await run_inline("kids.character_pack", o["id"], {})
    d = (await client.get(f"/kids/characters/{cid}/pack", headers=o["h"])).json()
    walk = next((it for it in d["items"] if it["key"] == "walk"), None)
    assert walk is not None and walk["status"] == "done", [it["key"] for it in d["items"]]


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
