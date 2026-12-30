"""AI video clips from ComfyUI on your computer (Wan), and the voice-over model picked in Task routing."""

import json
import subprocess
import uuid

import httpx
import pytest

from app.core.db import SessionLocal, set_tenant
from app.models import ProviderConfig, TaskRoute, VoiceProfile
from app.services import video, voice_clone
from app.services.media_render import ffmpeg_exe
from tests.test_content import new_org

OPTS = {"UNETLoader": ["z_image_turbo_bf16.safetensors", "wan2.1_t2v_1.3B_fp16.safetensors", "wan2.2_ti2v_5B_fp16.safetensors"],
        "CLIPLoader": ["qwen_3_4b.safetensors", "umt5_xxl_fp8_e4m3fn_scaled.safetensors"],
        "VAELoader": ["ae.safetensors", "wan_2.1_vae.safetensors", "wan2.2_vae.safetensors"]}


def test_built_in_wan_workflows():
    assert video.comfy_video_models(OPTS["UNETLoader"])[0].startswith("wan2.1_t2v")
    wf = video.comfy_video_workflow(OPTS, None, "a cat coding", "", True, 7)
    assert wf["1"]["inputs"]["unet_name"] == "wan2.1_t2v_1.3B_fp16.safetensors"
    assert wf["3"]["inputs"]["vae_name"] == "wan_2.1_vae.safetensors" and wf["2"]["inputs"]["type"] == "wan"
    assert (wf["7"]["inputs"]["width"], wf["7"]["inputs"]["height"]) == (480, 832)  # portrait for Shorts
    wf2 = video.comfy_video_workflow(OPTS, "wan2.2_ti2v_5B_fp16.safetensors", "x", "", False, 7)
    assert wf2["7"]["class_type"] == "Wan22ImageToVideoLatent" and wf2["3"]["inputs"]["vae_name"] == "wan2.2_vae.safetensors"
    with pytest.raises(video.VideoError, match="no Wan video model"):
        video.comfy_video_workflow({**OPTS, "UNETLoader": ["z_image_turbo_bf16.safetensors"]}, None, "x", "", True, 1)


async def test_clip_from_comfyui(client, tmp_path, monkeypatch):
    o = await new_org(client)
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        s.add(ProviderConfig(organization_id=o["id"], kind="video", provider="comfyui_video", name="ComfyUI video",
                             base_url="http://comfy.test", enabled=True, settings={}))
        await s.commit()
    webm = tmp_path / "c.webm"
    subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=d=2:s=240x416:r=16",
                    "-c:v", "libvpx-vp9", str(webm)], check=True)
    sent = {}

    def handler(req: httpx.Request) -> httpx.Response:
        p = req.url.path
        if p.startswith("/object_info/"):
            node = p.rsplit("/", 1)[-1]
            field = {"UNETLoader": "unet_name", "CLIPLoader": "clip_name", "VAELoader": "vae_name",
                     "CheckpointLoaderSimple": "ckpt_name"}[node]
            return httpx.Response(200, json={node: {"input": {"required": {field: [OPTS.get(node, [])]}}}})
        if p == "/prompt":
            sent["wf"] = json.loads(req.content)["prompt"]
            return httpx.Response(200, json={"prompt_id": "p1"})
        if p == "/history/p1":
            return httpx.Response(200, json={"p1": {"status": {"completed": True}, "outputs": {
                "10": {"images": [{"filename": "hrp-studio-video_00001_.webm", "subfolder": "", "type": "output"}]}}}})
        if p == "/view":
            return httpx.Response(200, content=webm.read_bytes())
        return httpx.Response(404)

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **kw: real(*a, transport=httpx.MockTransport(handler),
                                                                     **{k: v for k, v in kw.items() if k != "transport"}))
    real_sleep = video.asyncio.sleep
    monkeypatch.setattr(video.asyncio, "sleep", lambda s: real_sleep(0))
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        assert await video.video_provider(s) is not None  # a local integration needs no key
        out = await video.replicate_generate(s, "a laptop on a desk", tmp_path / "ai.mp4", aspect_ratio="9:16")
        await s.commit()
    assert out.exists() and out.stat().st_size > 1000
    assert sent["wf"]["1"]["inputs"]["unet_name"].startswith("wan2.1") and sent["wf"]["5"]["inputs"]["text"] == "a laptop on a desk"


async def test_voice_model_from_task_routing(client):
    o = await new_org(client)
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        vc = ProviderConfig(id=uuid.uuid4(), organization_id=o["id"], kind="tts", provider="voice_clone", name="Laptop",
                            base_url="http://voice.test", enabled=True, settings={})
        s.add(vc)
        s.add(TaskRoute(organization_id=o["id"], task="tts", chain=[{"provider_id": str(vc.id), "model": "indicf5"}]))
        await s.commit()
        assert await voice_clone.route_engine(s) == ("indicf5", None)


def test_cloudflare_error_pages_are_explained():
    from app.services.llm.discovery import readable_error

    page = '<!DOCTYPE html> <!--[if lt IE 7]> <html class="no-js ie6 oldie" lang="en-US"> ... cloudflare ... '
    msg = readable_error(502, page, "https://comfy.hrpai.in/object_info/UNETLoader")
    assert "couldn't reach your computer at comfy.hrpai.in" in msg and "<" not in msg
    assert "Access" in readable_error(403, "<html>Cloudflare Access</html>", "https://comfy.hrpai.in")
    assert readable_error(500, '{"error": "x"}', "https://a.b") is None  # JSON errors keep their own message
