"""Efficient use of the computer's GPU and of cloud requests:
- only one model family on the GPU at a time (the one before is asked to unload when another is needed);
- finished video pieces are kept, so a build stopped at the end of a cloud request carries on without redoing them;
- a resumable job that reaches the end of its request is queued again (no attempt used) instead of being cut off."""
import asyncio
import time
import uuid
from datetime import UTC, datetime

from sqlalchemy import select

from app.core.db import SessionLocal, platform_session, set_tenant
from app.models import Job
from app.services import image_gen, jobs, local_gpu, step_cache
from tests.test_content import new_org


async def test_only_one_model_family_on_the_gpu(monkeypatch):
    calls = []

    async def post(url, headers, body=None):
        calls.append(url)
    monkeypatch.setattr(local_gpu, "_post", post)
    monkeypatch.setattr(local_gpu, "_current", None)
    local_gpu.remember("voice", "https://voice.example", {})
    local_gpu.remember("comfy", "https://comfy.example", {})
    await local_gpu.switch_to("voice")
    assert calls == ["https://comfy.example/free"]
    await local_gpu.switch_to("voice")  # still the voice: nothing to unload
    await local_gpu.switch_to("comfy")
    await local_gpu.switch_to("comfy")  # 20 pictures in a row: the picture model stays loaded
    assert calls == ["https://comfy.example/free", "https://voice.example/unload"]
    await local_gpu.switch_to("3d")
    assert calls[-2:] == ["https://voice.example/unload", "https://comfy.example/free"] or calls[-1] == "https://comfy.example/free"


async def test_kept_pieces_and_pictures_are_not_made_twice(client, monkeypatch, tmp_path):
    o = await new_org(client)
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        src = tmp_path / "a.mp3"
        src.write_bytes(b"ID3 voice")
        k = step_cache.key("tts", "hello", "voice-1", tag="voice-abc")
        assert await step_cache.get(s, k, "mp3") is None
        await step_cache.put(s, k, "mp3", src, {"duration": 1.5})
        got = await step_cache.get(s, k, "mp3", tmp_path / "b.mp3")
        assert got and got[0].read_bytes() == b"ID3 voice" and got[1]["duration"] == 1.5
        step_cache.drop_tag(str(o["id"]), "voice-abc")
        assert await step_cache.get(s, k, "mp3") is None

        drawn = []

        async def fake_comfy(cfg, model, prompt, negative, width, height, seed):
            drawn.append(seed)
            from PIL import Image
            import io
            b = io.BytesIO()
            Image.new("RGB", (width, height), (10, 20, 30)).save(b, "PNG")
            return b.getvalue()

        cfg = type("C", (), {"id": uuid.uuid4(), "provider": "comfyui", "name": "ComfyUI", "settings": {}, "organization_id": o["id"]})()

        async def chain(session):
            return [(cfg, "z_image")]

        async def order(session, c):
            return c, []

        async def free(*a, **k):
            return False

        async def noop(*a, **k):
            return None
        monkeypatch.setattr(image_gen, "image_chain", chain)
        monkeypatch.setattr("app.services.llm.health.order_chain", order)
        monkeypatch.setattr(image_gen, "_style", lambda c: "comfyui")
        monkeypatch.setitem(image_gen.STYLES, "comfyui", fake_comfy)
        monkeypatch.setattr("app.services.llm.router.over_budget", free)
        monkeypatch.setattr(image_gen, "_log_usage", noop)

        async def with_keys(cfg, fn):
            return await fn()
        monkeypatch.setattr("app.services.llm.keys.with_keys", with_keys)
        monkeypatch.setattr("app.services.llm.health.record_success", noop)
        a = await image_gen.generate(s, "a garden", 64, 64, seed=42, check_people=False)
        b = await image_gen.generate(s, "a garden", 64, 64, seed=42, check_people=False)
        assert drawn == [42] and a.data == b.data  # the second time it came from the kept pieces
        await image_gen.generate(s, "a garden", 64, 64, seed=43, check_people=False)
        assert drawn == [42, 43]


async def test_a_long_video_job_carries_on_in_the_next_request(client, monkeypatch):
    o = await new_org(client)
    runs = []

    async def slow(ctx):
        runs.append(ctx.payload.get("_runs"))
        await asyncio.sleep(5)
        return {"ok": True}
    monkeypatch.setitem(jobs.HANDLERS, "post.generate", slow)
    monkeypatch.setattr(jobs, "REQUEST_MARGIN_S", 0.0)
    monkeypatch.setattr(jobs, "MIN_WINDOW_S", 0.2)
    async with platform_session() as s:
        j = Job(id=uuid.uuid4(), organization_id=o["id"], kind="post.generate", status="running", payload={"post_id": "x"},
                attempts=1, locked_at=datetime.now(UTC), locked_by="test")
        s.add(j)
        await s.commit()
    token = jobs.REQUEST_ENDS.set(time.monotonic() + 0.3)
    try:
        await jobs.Worker().run_job(j)
    finally:
        jobs.REQUEST_ENDS.reset(token)
    async with platform_session() as s:
        j2 = (await s.scalars(select(Job).where(Job.id == j.id))).one()
    assert j2.status == "queued" and j2.attempts == 0 and j2.payload["_runs"] == 1 and j2.error is None
    assert "Carrying on in the next run" in j2.progress
