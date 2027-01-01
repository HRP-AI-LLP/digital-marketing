"""AI image generation through the configured image providers (Settings → Integrations → Images).

Provider order: a TaskRoute for task "image" when one exists, otherwise every enabled image provider
(cloud first, local last — same convention as text routing). Each provider is tried in turn; failures
are logged to LlmUsage and the next one is tried. Local GPU providers (a1111, comfyui) share
`LOCAL_GPU_LOCK` with local text models (8 GB VRAM: one GPU job at a time).

Text never goes inside AI images: prompts ask for no text and the negative prompt rejects it; headlines
are added afterwards by the branded templates.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import random
import time
import uuid
from pathlib import Path
from dataclasses import dataclass

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import decrypt_json
from app.models import LlmUsage, ProviderConfig, TaskRoute
from app.services.llm.catalog import BY_ID
from app.services.llm.client import LOCAL_GPU_LOCK
from app.services.step_timing import timed

log = logging.getLogger("media.image")

# Tests replace this with httpx.MockTransport; every outbound call in the media services uses http_client().
HTTP_TRANSPORT: httpx.AsyncBaseTransport | None = None

NEGATIVE = ("text, words, letters, typography, caption, watermark, logo, signature, label, blurry, low quality, "
            "distorted hands, extra fingers, deformed, nsfw")
STYLE_SUFFIX = ("high quality, professional, clean composition, natural light, brand-safe, "
                "no text, no words, no logos, no watermark")


def http_client(timeout: float = 120.0, **kw) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=HTTP_TRANSPORT, timeout=httpx.Timeout(timeout, connect=15.0),
                             follow_redirects=True, **kw)


class ImageGenError(Exception):
    pass


@dataclass
class GeneratedImage:
    data: bytes  # PNG, already cover-fitted to the requested size
    provider: str
    provider_id: uuid.UUID
    model: str
    prompt: str
    negative: str


# ----------------------------------------------------------------------------- provider resolution
def _secrets(cfg: ProviderConfig) -> dict:
    from app.services.llm import keys

    return keys.secrets_of(cfg)


def _base(cfg: ProviderConfig) -> str:
    spec = BY_ID.get(cfg.provider)
    return (cfg.base_url or (spec.base_url if spec else "")).rstrip("/")


def _style(cfg: ProviderConfig) -> str:
    spec = BY_ID.get(cfg.provider)
    return spec.style if spec else ""


def _default_model(cfg: ProviderConfig) -> str:
    spec = BY_ID.get(cfg.provider)
    m = (cfg.settings or {}).get("default_model")
    if m:
        return m
    if spec and spec.examples:
        return spec.examples[0]
    return ""


async def image_chain(session: AsyncSession) -> list[tuple[ProviderConfig, str]]:
    cfgs = {c.id: c for c in (await session.scalars(select(ProviderConfig).where(ProviderConfig.kind == "image"))).all()}
    route = await session.scalar(select(TaskRoute).where(TaskRoute.task == "image"))
    chain: list[tuple[ProviderConfig, str]] = []
    if route and route.chain:
        for step in route.chain:
            try:
                cfg = cfgs.get(uuid.UUID(str(step.get("provider_id"))))
            except ValueError:
                cfg = None
            if cfg and cfg.enabled:
                chain.append((cfg, step.get("model") or _default_model(cfg)))
        if chain:
            return chain
    enabled = [c for c in cfgs.values() if c.enabled]
    enabled.sort(key=lambda c: (BY_ID.get(c.provider).local if BY_ID.get(c.provider) else False,
                                c.provider == "ai_horde", c.created_at))  # the slow community queue goes last
    return [(c, _default_model(c)) for c in enabled]


async def has_image_provider(session: AsyncSession) -> bool:
    return bool(await image_chain(session))


# ----------------------------------------------------------------------------- prompt building
async def build_prompt(session: AsyncSession, brief: str, *, brand_hint: str = "", orientation: str = "square") -> tuple[str, str]:
    """Turn a content brief into an image prompt (LLM task 'image_prompt'); falls back to a template prompt."""
    from app.services.llm import router

    from app.services import media_policy

    no_people = (await media_policy.get(session)).no_people
    brief = (brief or "").strip()[:1500]
    if not brief:
        brief = "abstract modern technology background"
    if no_people:
        brief = media_policy.strip_people(brief) if media_policy.mentions_people(brief) else brief
    people_rule = (media_policy.AI_RULE + " ") if no_people else "Inclusive, no real people's likeness. "
    people_neg = media_policy.NEGATIVE if no_people else ""
    try:
        data = await router.complete_json(
            session, "image_prompt",
            "Write a prompt for an image generation model for a social media post background.\n"
            f"Brief: {brief}\n"
            + (f"Brand look: {brand_hint}\n" if brand_hint else "")
            + f"Orientation: {orientation}.\n"
            "Rules: photographic or clean editorial illustration; describe subject, setting, lighting, composition and mood; "
            "leave calm negative space for a headline; absolutely no text, letters, numbers, logos or watermarks in the image; "
            "brand-safe, no trademarks. " + people_rule + "Under 70 words.\n"
            'Return JSON: {"prompt": "...", "negative": "comma separated things to avoid"}',
            system="You write concise, safe, vivid prompts for image models.", temperature=0.6, max_tokens=400,
        )
        prompt = str((data or {}).get("prompt") or "").strip()
        negative = str((data or {}).get("negative") or "").strip()
        if prompt:
            if no_people:
                prompt = f"{prompt}. No people, no faces, no hands"
            return f"{prompt}, {STYLE_SUFFIX}", ", ".join(x for x in [negative, NEGATIVE, people_neg] if x)
    except Exception as e:  # noqa: BLE001 - no text model configured or it failed: use the brief directly
        log.info("image_prompt fallback: %s", e)
    if no_people:
        return (f"{brief}, editorial photograph of objects and places, no people, no faces, no hands, {STYLE_SUFFIX}",
                f"{NEGATIVE}, {people_neg}")
    return f"{brief}, editorial photograph, {STYLE_SUFFIX}", NEGATIVE


# ----------------------------------------------------------------------------- image utils
def cover_fit(data: bytes, width: int, height: int) -> bytes:
    from PIL import Image, ImageOps

    im = Image.open(io.BytesIO(data))
    im = ImageOps.exif_transpose(im)
    if im.mode not in ("RGB", "RGBA"):
        im = im.convert("RGBA" if "A" in im.getbands() else "RGB")
    im = ImageOps.fit(im, (width, height), method=Image.Resampling.LANCZOS, centering=(0.5, 0.45))
    out = io.BytesIO()
    im.save(out, format="PNG", optimize=False)
    return out.getvalue()


def _aspect(width: int, height: int) -> float:
    return width / max(1, height)


def _closest(width: int, height: int, options: list[tuple[int, int]]) -> tuple[int, int]:
    a = _aspect(width, height)
    return min(options, key=lambda o: abs(_aspect(*o) - a))


def _ratio_label(width: int, height: int, allowed: list[str]) -> str:
    a = _aspect(width, height)

    def val(s: str) -> float:
        x, y = s.split(":")
        return int(x) / int(y)

    return min(allowed, key=lambda s: abs(val(s) - a))


def _gen_dims(width: int, height: int, max_side: int = 1024, multiple: int = 64) -> tuple[int, int]:
    s = max_side / max(width, height)
    w = max(multiple, int(round(width * s / multiple)) * multiple)
    h = max(multiple, int(round(height * s / multiple)) * multiple)
    return w, h


def _raise_for(r: httpx.Response, label: str) -> None:
    if r.status_code >= 400:
        from app.services.llm.discovery import readable_error

        if plain := readable_error(r.status_code, r.text, str(r.request.url) if r.request else ""):
            raise ImageGenError(f"{label}: {plain}")
        try:
            body = r.json()
            msg = body.get("error") or body.get("message") or body.get("errors") or body.get("detail") or body
            if isinstance(msg, dict):
                msg = msg.get("message") or msg
        except Exception:  # noqa: BLE001
            msg = r.text[:300]
        raise ImageGenError(f"{label}: {r.status_code} {str(msg)[:300]}")


async def _download(http: httpx.AsyncClient, url: str) -> bytes:
    r = await http.get(url)
    _raise_for(r, "download")
    return r.content


# ----------------------------------------------------------------------------- provider calls
async def _openai_image(cfg, model, prompt, negative, width, height, seed) -> bytes:
    key = _secrets(cfg).get("api_key")
    body: dict = {"model": model, "prompt": prompt, "n": 1}
    if cfg.provider == "together_images":
        w, h = _gen_dims(width, height, 1024, 64)
        body.update(width=w, height=h, steps=4 if "schnell" in model.lower() else 28, response_format="b64_json")
        if negative:
            body["negative_prompt"] = negative
    elif cfg.provider == "xai_images":
        body["response_format"] = "b64_json"
    elif cfg.provider == "nebius_images":
        w, h = _gen_dims(width, height, 1024, 64)
        body.update(width=w, height=h, response_format="b64_json", response_extension="png")
        if negative:
            body["negative_prompt"] = negative
    elif cfg.provider in ("deepinfra_images", "zai_images"):
        body["size"] = "%dx%d" % _closest(width, height, [(1024, 1024), (1344, 768), (768, 1344), (1152, 864), (864, 1152)])
        if cfg.provider == "deepinfra_images":
            body["response_format"] = "b64_json"
    else:
        if model.startswith("dall-e-3"):
            body["size"] = "%dx%d" % _closest(width, height, [(1024, 1024), (1792, 1024), (1024, 1792)])
            body["response_format"] = "b64_json"
        elif model.startswith("dall-e-2"):
            body["size"] = "1024x1024"
            body["response_format"] = "b64_json"
        else:  # gpt-image-*: always base64
            body["size"] = "%dx%d" % _closest(width, height, [(1024, 1024), (1536, 1024), (1024, 1536)])
    async with http_client(180) as http:
        r = await http.post(f"{_base(cfg)}/images/generations", json=body,
                            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        _raise_for(r, cfg.name)
        item = (r.json().get("data") or [{}])[0]
        if item.get("b64_json"):
            return base64.b64decode(item["b64_json"])
        if item.get("url"):
            return await _download(http, item["url"])
    raise ImageGenError(f"{cfg.name}: no image in the response")


async def _gemini_image(cfg, model, prompt, negative, width, height, seed) -> bytes:
    key = _secrets(cfg).get("api_key")
    ratio = _ratio_label(width, height, ["1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "21:9"])
    body = {
        "contents": [{"parts": [{"text": f"{prompt}\nAvoid: {negative}"}]}],
        "generationConfig": {"responseModalities": ["TEXT", "IMAGE"], "imageConfig": {"aspectRatio": ratio}},
    }
    async with http_client(180) as http:
        r = await http.post(f"{_base(cfg)}/models/{model}:generateContent", json=body,
                            headers={"x-goog-api-key": key or "", "Content-Type": "application/json"})
        _raise_for(r, cfg.name)
        for cand in r.json().get("candidates") or []:
            for part in (cand.get("content") or {}).get("parts") or []:
                inline = part.get("inlineData") or part.get("inline_data")
                if inline and inline.get("data"):
                    return base64.b64decode(inline["data"])
    raise ImageGenError(f"{cfg.name}: the model returned no image (it may have refused the prompt)")


async def _hf_image(cfg, model, prompt, negative, width, height, seed) -> bytes:
    key = _secrets(cfg).get("api_key")
    w, h = _gen_dims(width, height, 1024, 64)
    body = {"inputs": prompt, "parameters": {"negative_prompt": negative, "width": w, "height": h, "seed": seed}}
    async with http_client(180) as http:
        r = await http.post(f"{_base(cfg)}/{model}", json=body,
                            headers={"Authorization": f"Bearer {key}", "Accept": "image/png"})
        _raise_for(r, cfg.name)
        if not r.headers.get("content-type", "").startswith("image/"):
            raise ImageGenError(f"{cfg.name}: unexpected response {r.text[:200]}")
        return r.content


async def _stability(cfg, model, prompt, negative, width, height, seed) -> bytes:
    key = _secrets(cfg).get("api_key")
    model = (model or "core").lower()
    endpoint = model if model in ("core", "ultra") else "sd3"
    ratio = _ratio_label(width, height, ["16:9", "1:1", "21:9", "2:3", "3:2", "4:5", "5:4", "9:16", "9:21"])
    fields = {"prompt": prompt, "negative_prompt": negative, "aspect_ratio": ratio, "output_format": "png", "seed": str(seed)}
    if endpoint == "sd3":
        fields["model"] = model
    async with http_client(180) as http:
        r = await http.post(f"{_base(cfg)}/v2beta/stable-image/generate/{endpoint}",
                            files={k: (None, v) for k, v in fields.items()},
                            headers={"Authorization": f"Bearer {key}", "Accept": "image/*"})
        _raise_for(r, cfg.name)
        return r.content


async def _a1111(cfg, model, prompt, negative, width, height, seed) -> bytes:
    w, h = _gen_dims(width, height, int((cfg.settings or {}).get("max_side") or 1024), 8)
    body = {"prompt": prompt, "negative_prompt": negative, "width": w, "height": h, "seed": seed,
            "steps": int((cfg.settings or {}).get("steps") or 25), "cfg_scale": 6, "sampler_name": "DPM++ 2M"}
    if model and model not in ("default", "local"):
        body["override_settings"] = {"sd_model_checkpoint": model}
    async with LOCAL_GPU_LOCK, http_client(600) as http:
        r = await http.post(f"{_base(cfg)}/sdapi/v1/txt2img", json=body)
        _raise_for(r, cfg.name)
        images = r.json().get("images") or []
        if not images:
            raise ImageGenError(f"{cfg.name}: no image returned")
        return base64.b64decode(images[0].split(",", 1)[-1])


def comfy_workflow(raw: str, prompt: str, negative: str, width: int, height: int, seed: int) -> dict:
    """Fill {{prompt}}, {{negative}}, {{width}}, {{height}}, {{seed}} in an API-format ComfyUI workflow."""
    if not raw or not raw.strip():
        raise ImageGenError("ComfyUI needs a workflow: in ComfyUI use Workflow → Export (API) and paste the file in the integration.")

    def s(v: str) -> str:
        return json.dumps(v)[1:-1]  # JSON-escape without the quotes

    text = raw
    for k, v in (("width", width), ("height", height), ("seed", seed)):
        text = text.replace(f'"{{{{{k}}}}}"', str(v)).replace(f"{{{{{k}}}}}", str(v))
    text = text.replace("{{prompt}}", s(prompt)).replace("{{negative}}", s(negative))
    try:
        wf = json.loads(text)
    except json.JSONDecodeError as e:
        raise ImageGenError(f"The ComfyUI workflow isn't valid JSON: {e}") from e
    if isinstance(wf, dict) and "prompt" in wf and isinstance(wf["prompt"], dict) and "nodes" not in wf:
        wf = wf["prompt"]
    if isinstance(wf, dict) and "nodes" in wf:
        raise ImageGenError("That's the UI workflow format. In ComfyUI use 'Save (API format)' and paste that instead.")
    return wf


# ---------------------------------------------------------------- ComfyUI without a pasted workflow
async def _comfy_options(http: httpx.AsyncClient, base: str) -> dict[str, list[str]]:
    """The model files ComfyUI has, per loader node."""
    out: dict[str, list[str]] = {}
    for node, field in (("CheckpointLoaderSimple", "ckpt_name"), ("UNETLoader", "unet_name"),
                        ("CLIPLoader", "clip_name"), ("VAELoader", "vae_name")):
        try:
            r = await http.get(f"{base}/object_info/{node}")
            out[node] = [n for n in r.json()[node]["input"]["required"][field][0] if isinstance(n, str)] if r.is_success else []
        except Exception:  # noqa: BLE001 - an older ComfyUI without that node
            out[node] = []
    return out


def pick_text_encoder(clips: list[str]) -> str | None:
    """Z-Image Turbo / Lumina 2 need the Qwen3 4B text encoder (2560 values per token). The Qwen2.5-VL 7B encoder that
    Qwen-Image-Edit uses (3584) sits in the same folder and sorts first, but fails in the sampler ("expected input
    with shape [*2560]"), so it is only a last resort."""
    low = [(c, c.lower().replace("-", "_").replace(" ", "_")) for c in clips]
    for test in (lambda n: "qwen_3" in n or "qwen3" in n,
                 lambda n: "qwen" in n and "vl" not in n and "2.5" not in n and "2_5" not in n,
                 lambda n: "qwen" in n):
        hit = next((c for c, n in low if test(n)), None)
        if hit:
            return hit
    return None


def comfy_default_workflow(opts: dict[str, list[str]], model: str | None, prompt: str, negative: str,
                           width: int, height: int, seed: int) -> dict:
    """A ready-made workflow for the chosen model, so nothing has to be pasted:
    - a diffusion model with a Qwen text encoder (Z-Image Turbo, Lumina 2): ComfyUI's own Z-Image template;
    - a checkpoint (SD 1.5, SDXL and similar): the standard text-to-image graph."""
    unets, ckpts = opts.get("UNETLoader") or [], opts.get("CheckpointLoaderSimple") or []
    clips, vaes = opts.get("CLIPLoader") or [], opts.get("VAELoader") or []
    pick = model if model in unets or model in ckpts else None
    if pick is None:
        pick = next((u for u in unets if "z_image" in u.lower() or "lumina" in u.lower()), None) or (ckpts[0] if ckpts else None)
    if pick in unets:
        clip = pick_text_encoder(clips)
        vae = next((v for v in vaes if v.lower().startswith("ae")), None) or (vaes[0] if vaes else None)
        if not clip or not vae:
            raise ImageGenError("ComfyUI: this diffusion model needs a Qwen text encoder and a VAE (ae.safetensors) in "
                                "ComfyUI's models folders, or paste your own workflow (Workflow → Export (API)).")
        return {
            "1": {"class_type": "UNETLoader", "inputs": {"unet_name": pick, "weight_dtype": "default"}},
            "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": clip, "type": "lumina2"}},
            "3": {"class_type": "VAELoader", "inputs": {"vae_name": vae}},
            "4": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["1", 0], "shift": 3.0}},
            "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": prompt}},
            "6": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": negative or ""}},
            "7": {"class_type": "EmptySD3LatentImage", "inputs": {"width": width, "height": height, "batch_size": 1}},
            "8": {"class_type": "KSampler", "inputs": {"model": ["4", 0], "positive": ["5", 0], "negative": ["6", 0],
                                                     "latent_image": ["7", 0], "seed": seed, "steps": 8, "cfg": 1.0,
                                                     "sampler_name": "res_multistep", "scheduler": "simple", "denoise": 1.0}},
            "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["3", 0]}},
            "10": {"class_type": "SaveImage", "inputs": {"images": ["9", 0], "filename_prefix": "hrp-studio"}},
        }
    if pick in ckpts:
        return {
            "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": pick}},
            "2": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["1", 1], "text": prompt}},
            "3": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["1", 1], "text": negative or "blurry, low quality, text, watermark"}},
            "4": {"class_type": "EmptyLatentImage", "inputs": {"width": width, "height": height, "batch_size": 1}},
            "5": {"class_type": "KSampler", "inputs": {"model": ["1", 0], "positive": ["2", 0], "negative": ["3", 0],
                                                     "latent_image": ["4", 0], "seed": seed, "steps": 25, "cfg": 6.5,
                                                     "sampler_name": "euler", "scheduler": "normal", "denoise": 1.0}},
            "6": {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0], "vae": ["1", 2]}},
            "7": {"class_type": "SaveImage", "inputs": {"images": ["6", 0], "filename_prefix": "hrp-studio"}},
        }
    raise ImageGenError("ComfyUI has no model yet: add a checkpoint or a diffusion model (ComfyUI → Models), or paste "
                        "your own workflow (Workflow → Export (API)).")


def _comfy_reachable(base: str) -> None:
    from app.services.llm.discovery import cloud_cant_reach

    if why := cloud_cant_reach(base):
        raise ImageGenError(why)


async def comfy_free(http: httpx.AsyncClient, base: str) -> None:
    """Ask ComfyUI to unload its models. Normally done only when another model family needs the GPU (local_gpu), so
    consecutive pictures load the model once; the setting free_after_each frees after every job instead."""
    try:
        await http.post(f"{base}/free", json={"unload_models": True, "free_memory": True}, timeout=15)
    except Exception:  # noqa: BLE001 - only a courtesy
        pass


async def _comfyui(cfg, model, prompt, negative, width, height, seed) -> bytes:
    raw = _secrets(cfg).get("workflow_json") or (cfg.settings or {}).get("workflow_json") or ""
    w, h = _gen_dims(width, height, int((cfg.settings or {}).get("max_side") or 1024), 8)
    base = _base(cfg)
    _comfy_reachable(base)
    from app.services.llm.discovery import access_headers

    async with LOCAL_GPU_LOCK, http_client(60, headers=access_headers(cfg)) as http:
        from app.services import local_gpu

        local_gpu.remember("comfy", base, access_headers(cfg))
        await local_gpu.switch_to("comfy")
        if raw.strip():
            wf = comfy_workflow(raw, prompt, negative, w, h, seed)
        else:  # no workflow pasted: the built-in one for the chosen model
            wf = comfy_default_workflow(await _comfy_options(http, base), model or (cfg.settings or {}).get("default_model"), prompt, negative, w, h, seed)
        r = await http.post(f"{base}/prompt", json={"prompt": wf, "client_id": uuid.uuid4().hex})
        _raise_for(r, cfg.name)
        pid = r.json().get("prompt_id")
        if not pid:
            raise ImageGenError(f"{cfg.name}: no prompt id returned ({r.text[:200]})")
        deadline = time.monotonic() + float((cfg.settings or {}).get("timeout_s") or 600)
        poll = float((cfg.settings or {}).get("poll_s") or 1.5)
        while time.monotonic() < deadline:
            hr = await http.get(f"{base}/history/{pid}")
            _raise_for(hr, cfg.name)
            entry = (hr.json() or {}).get(pid)
            if entry:
                status = entry.get("status") or {}
                if status.get("status_str") == "error":
                    raise ImageGenError(f"{cfg.name}: the workflow failed ({str(status.get('messages'))[:300]})")
                for out in (entry.get("outputs") or {}).values():
                    for img in out.get("images") or []:
                        vr = await http.get(f"{base}/view", params={"filename": img.get("filename"),
                                                                    "subfolder": img.get("subfolder", ""),
                                                                    "type": img.get("type", "output")})
                        _raise_for(vr, cfg.name)
                        if (cfg.settings or {}).get("free_after_each"):
                            await comfy_free(http, base)
                        return vr.content
                if status.get("completed"):
                    raise ImageGenError(f"{cfg.name}: the workflow finished without an image output (add a SaveImage node)")
            await asyncio.sleep(poll)
    raise ImageGenError(f"{cfg.name}: timed out waiting for the image")


async def _pollinations(cfg, model, prompt, negative, width, height, seed) -> bytes:
    from urllib.parse import quote

    key = _secrets(cfg).get("api_key")
    w, h = _gen_dims(width, height, 1280, 16)
    params = {"width": w, "height": h, "seed": seed, "model": model or "flux", "nologo": "true", "private": "true",
              "enhance": "false"}
    if negative:
        params["negative_prompt"] = negative[:400]
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    async with http_client(240) as http:
        r = await http.get(f"{_base(cfg)}/prompt/{quote(prompt[:1500], safe='')}", params=params, headers=headers)
        _raise_for(r, cfg.name)
        if not r.headers.get("content-type", "").startswith("image/"):
            raise ImageGenError(f"{cfg.name}: unexpected response {r.text[:200]}")
        return r.content


async def _cf_image(cfg, model, prompt, negative, width, height, seed) -> bytes:
    key = _secrets(cfg).get("api_key")
    base = _base(cfg)
    if "YOUR_ACCOUNT_ID" in base:
        raise ImageGenError(f"{cfg.name}: put your Cloudflare account ID in the address (replace YOUR_ACCOUNT_ID).")
    model = model or "@cf/black-forest-labs/flux-1-schnell"
    body: dict = {"prompt": prompt[:2000], "seed": seed % 2**31}
    if "flux" in model:
        body["steps"] = 8
    else:
        w, h = _gen_dims(width, height, 1024, 64)
        body.update(width=w, height=h, negative_prompt=negative or "", num_steps=20)
    async with http_client(180) as http:
        r = await http.post(f"{base}/{model}", json=body, headers={"Authorization": f"Bearer {key}"})
        _raise_for(r, cfg.name)
        if r.headers.get("content-type", "").startswith("image/"):
            return r.content
        img = ((r.json() or {}).get("result") or {}).get("image")
        if img:
            return base64.b64decode(img)
    raise ImageGenError(f"{cfg.name}: no image in the response")


async def _nvidia_image(cfg, model, prompt, negative, width, height, seed) -> bytes:
    key = _secrets(cfg).get("api_key")
    model = model or "black-forest-labs/flux.1-schnell"
    w, h = _gen_dims(width, height, 1024, 64)
    body: dict = {"prompt": prompt[:2000], "seed": seed % 2**31, "width": w, "height": h}
    if "schnell" in model:
        body["steps"] = 4
    elif "flux" in model:
        body.update(steps=30, cfg_scale=3.5, mode="base")
    else:
        body.update(negative_prompt=negative or "", steps=30, cfg_scale=5, aspect_ratio=_ratio_label(width, height, ["1:1", "16:9", "9:16", "4:5", "5:4", "3:2", "2:3"]))
        body.pop("width"), body.pop("height")
    async with http_client(180) as http:
        r = await http.post(f"{_base(cfg)}/{model}", json=body,
                            headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
        _raise_for(r, cfg.name)
        d = r.json()
        art = (d.get("artifacts") or [{}])[0]
        b64 = art.get("base64") or d.get("image")
        if b64:
            return base64.b64decode(b64)
    raise ImageGenError(f"{cfg.name}: no image in the response")


async def _siliconflow_image(cfg, model, prompt, negative, width, height, seed) -> bytes:
    key = _secrets(cfg).get("api_key")
    model = model or "Kwai-Kolors/Kolors"
    size = "%dx%d" % _closest(width, height, [(1024, 1024), (960, 1280), (768, 1024), (720, 1440), (720, 1280)])
    body: dict = {"model": model, "prompt": prompt[:2000], "image_size": size, "batch_size": 1, "seed": seed % 9999999999}
    if negative and "kolors" in model.lower():
        body["negative_prompt"] = negative
    async with http_client(180) as http:
        r = await http.post(f"{_base(cfg)}/images/generations", json=body, headers={"Authorization": f"Bearer {key}"})
        _raise_for(r, cfg.name)
        d = r.json()
        url = ((d.get("images") or d.get("data") or [{}])[0]).get("url")
        if url:
            return await _download(http, url)
    raise ImageGenError(f"{cfg.name}: no image in the response")


HORDE_AGENT = "hrp-ai-studio:1.0:https://hrpai.in"


async def _horde(cfg, model, prompt, negative, width, height, seed) -> bytes:
    key = _secrets(cfg).get("api_key") or "0000000000"
    w, h = _gen_dims(width, height, 1024, 64)
    body = {"prompt": f"{prompt[:900]} ### {negative[:300]}" if negative else prompt[:1000],
            "params": {"width": w, "height": h, "steps": 25, "n": 1, "sampler_name": "k_euler_a", "seed": str(seed),
                       "cfg_scale": 6},
            "nsfw": False, "censor_nsfw": True, "r2": True, "shared": False, "trusted_workers": True,
            **({"models": [model]} if model else {})}
    headers = {"apikey": key, "Client-Agent": HORDE_AGENT}
    async with http_client(60) as http:
        r = await http.post(f"{_base(cfg)}/generate/async", json=body, headers=headers)
        _raise_for(r, cfg.name)
        job = r.json().get("id")
        if not job:
            raise ImageGenError(f"{cfg.name}: the request wasn't accepted ({r.text[:200]})")
        for _ in range(100):  # up to ~8 minutes
            await asyncio.sleep(5)
            c = await http.get(f"{_base(cfg)}/generate/check/{job}", headers={"Client-Agent": HORDE_AGENT})
            _raise_for(c, cfg.name)
            st = c.json()
            if st.get("faulted") or st.get("is_possible") is False:
                raise ImageGenError(f"{cfg.name}: no worker can make this image right now")
            if st.get("done"):
                break
        else:
            await http.delete(f"{_base(cfg)}/generate/status/{job}", headers={"Client-Agent": HORDE_AGENT})
            raise ImageGenError(f"{cfg.name}: timed out in the queue")
        s = await http.get(f"{_base(cfg)}/generate/status/{job}", headers={"Client-Agent": HORDE_AGENT})
        _raise_for(s, cfg.name)
        gens = s.json().get("generations") or []
        if gens and gens[0].get("img"):
            img = gens[0]["img"]
            return await _download(http, img) if img.startswith("http") else base64.b64decode(img)
    raise ImageGenError(f"{cfg.name}: no image in the response")


# ----------------------------------------------------------------------------- from a reference photo
REF_PROMPT = (
    "Create a brand-new, realistic photograph of the same person as in the reference photo: keep their face and "
    "identity, but use a different pose, expression, clothing and background. Do not copy or crop the reference photo. "
    "Scene: {scene}. Professional, natural light, candid office or work setting, no text, no logos, no watermark.")


def _ref_capable(cfg: ProviderConfig, model: str) -> bool:
    if _style(cfg) == "gemini_image":
        return True
    return cfg.provider == "openai_images" and model.startswith("gpt-image")


async def _gemini_ref(cfg, model, prompt, ref: bytes, ref_mime: str, width, height) -> bytes:
    key = _secrets(cfg).get("api_key")
    ratio = _ratio_label(width, height, ["1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "21:9"])
    body = {
        "contents": [{"parts": [{"inline_data": {"mime_type": ref_mime, "data": base64.b64encode(ref).decode()}},
                                {"text": prompt}]}],
        "generationConfig": {"responseModalities": ["TEXT", "IMAGE"], "imageConfig": {"aspectRatio": ratio}},
    }
    async with http_client(180) as http:
        r = await http.post(f"{_base(cfg)}/models/{model}:generateContent", json=body,
                            headers={"x-goog-api-key": key or "", "Content-Type": "application/json"})
        _raise_for(r, cfg.name)
        for cand in r.json().get("candidates") or []:
            for part in (cand.get("content") or {}).get("parts") or []:
                inline = part.get("inlineData") or part.get("inline_data")
                if inline and inline.get("data"):
                    return base64.b64decode(inline["data"])
    raise ImageGenError(f"{cfg.name}: the model returned no image (it may have refused the prompt)")


async def _openai_ref(cfg, model, prompt, ref: bytes, ref_mime: str, width, height) -> bytes:
    key = _secrets(cfg).get("api_key")
    size = "%dx%d" % _closest(width, height, [(1024, 1024), (1536, 1024), (1024, 1536)])
    ext = "png" if "png" in ref_mime else "jpg"
    data = {"model": model, "prompt": prompt, "size": size, "n": "1", "input_fidelity": "high"}
    async with http_client(240) as http:
        r = await http.post(f"{_base(cfg)}/images/edits", data=data, files={"image[]": (f"ref.{ext}", ref, ref_mime)},
                            headers={"Authorization": f"Bearer {key}"})
        _raise_for(r, cfg.name)
        item = (r.json().get("data") or [{}])[0]
        if item.get("b64_json"):
            return base64.b64decode(item["b64_json"])
        if item.get("url"):
            return await _download(http, item["url"])
    raise ImageGenError(f"{cfg.name}: no image in the response")


@timed("AI pictures")
async def generate_from_reference(session: AsyncSession, scene: str, ref: bytes, ref_mime: str, width: int, height: int,
                                  *, task: str = "image") -> GeneratedImage:
    """A NEW photo of the person in `ref` (a team photo) in the given scene: the reference is only used for the face
    and is never shown itself. Needs an image service that accepts a reference photo (Google Gemini image models, or
    OpenAI GPT Image). Raises ImageGenError when none is set up or all fail."""
    from app.services.llm import health, keys
    from app.services.llm.router import over_budget

    chain = [(c, m) for c, m in await image_chain(session) if _ref_capable(c, m)]
    if not chain:
        raise ImageGenError("No image service that can work from a reference photo is set up (Google Gemini image "
                            "or OpenAI GPT Image).")
    chain, _ = await health.order_chain(session, chain)
    prompt = REF_PROMPT.format(scene=(scene or "at work at a modern office")[:600])
    errors: list[str] = []
    for cfg, model in chain:
        if await over_budget(session, cfg):
            errors.append(f"{cfg.name}: monthly budget reached")
            continue
        fn = _gemini_ref if _style(cfg) == "gemini_image" else _openai_ref
        from app.core.db import release

        await release(session)  # in a job: don't hold an idle database connection through a slow image call
        t0 = time.perf_counter()
        try:
            raw = await keys.with_keys(cfg, lambda: fn(cfg, model, prompt, ref, ref_mime, width, height))
            data = await asyncio.to_thread(cover_fit, raw, width, height)
        except Exception as e:  # noqa: BLE001
            await _log_usage(session, cfg, model, task, ok=False, error=str(e)[:1000], latency=int((time.perf_counter() - t0) * 1000))
            v = await health.record_failure(cfg, model, e)
            errors.append(f"{cfg.name}: {(v.reason + '. ') if v.reason else ''}{str(e)[:200]}")
            continue
        await _log_usage(session, cfg, model, task, ok=True, error=None, latency=int((time.perf_counter() - t0) * 1000))
        await session.flush()
        await health.record_success(cfg, model)
        return GeneratedImage(data, cfg.provider, cfg.id, model, prompt, "")
    await session.flush()
    raise ImageGenError("Couldn't create a photo from the team photo. " + " | ".join(errors))


STYLES = {
    "openai_image": _openai_image,
    "gemini_image": _gemini_image,
    "hf_image": _hf_image,
    "stability": _stability,
    "a1111": _a1111,
    "comfyui": _comfyui,
    "pollinations": _pollinations,
    "cf_image": _cf_image,
    "nvidia_image": _nvidia_image,
    "siliconflow_image": _siliconflow_image,
    "horde": _horde,
}


# ----------------------------------------------------------------------------- public API
async def _log_usage(session: AsyncSession, cfg: ProviderConfig, model: str, task: str, *, ok: bool, error: str | None,
                     latency: int) -> None:
    """Recorded in its own transaction (best effort), never in the caller's: see llm.router._log_now."""
    from app.core.db import SessionLocal, set_tenant
    from app.services.llm import pricing

    price = pricing.cost(cfg.provider, cfg.settings or {}, model or "", "image", units=1).cost
    try:
        async with SessionLocal() as s:
            set_tenant(s, cfg.organization_id)
            s.add(LlmUsage(
                organization_id=cfg.organization_id, provider_id=cfg.id, provider=cfg.provider, model=model or "-",
                task=task, kind="image", units=1 if ok else 0, cost_usd=round(price if ok else 0, 6), ok=ok, error=error,
                latency_ms=latency,
            ))
            await s.commit()
    except Exception as e:  # noqa: BLE001 - usage records are best effort
        log.warning("couldn't record image usage: %s", e)


@timed("AI pictures")
async def generate(session: AsyncSession, prompt: str, width: int, height: int, *, negative: str | None = None,
                   task: str = "image", seed: int | None = None, check_people: bool | None = None) -> GeneratedImage:
    """Generate one image with the first provider in the chain that succeeds. Raises ImageGenError.

    check_people (default: when Brand → Visuals allows no people): an image that shows a face or a person is thrown
    away and tried once more with another seed, then with the next provider."""
    from app.services import media_policy
    from app.services.llm.router import over_budget

    if check_people is None:
        check_people = (await media_policy.get(session)).no_people

    chain = await image_chain(session)
    if not chain:
        raise ImageGenError("No image provider is set up. Add one in Settings → Integrations → Images.")
    from app.services.llm import health

    chain, _ = await health.order_chain(session, chain)
    negative = negative if negative is not None else NEGATIVE
    # a picture asked for with a fixed seed is the same picture every time: keep it, so a stopped video build that
    # carries on (or "make again") never draws it twice (see step_cache)
    from app.services import step_cache

    ck = step_cache.key("img", prompt, negative, width, height, seed, bool(check_people)) if seed is not None else None
    if ck:
        kept = await step_cache.get(session, ck, "png")
        if kept:
            m = kept[1]
            return GeneratedImage(kept[0].read_bytes(), m.get("provider") or "cache", uuid.UUID(m["provider_id"]) if m.get("provider_id") else uuid.uuid4(),
                                  m.get("model") or "", prompt, negative)
    seed = seed if seed is not None else random.randint(1, 2**31 - 1)
    errors: list[str] = []
    for cfg, model in chain:
        fn = STYLES.get(_style(cfg))
        if fn is None:
            continue
        if await over_budget(session, cfg):
            errors.append(f"{cfg.name}: monthly budget reached")
            continue
        from app.core.db import release

        await release(session)  # in a job: don't hold an idle database connection through a slow image call
        t0 = time.perf_counter()
        try:
            from app.services.llm import keys

            data = None
            for attempt in range(2 if check_people else 1):
                s_ = seed + attempt * 7919
                raw = await keys.with_keys(cfg, lambda: fn(cfg, model, prompt, negative, width, height, s_))
                data = await asyncio.to_thread(cover_fit, raw, width, height)
                if not check_people or not await asyncio.to_thread(media_policy.image_has_people, data):
                    break
                log.info("%s drew people (attempt %s); not used", cfg.name, attempt + 1)
                data = None
            if data is None:
                errors.append(f"{cfg.name}: the image showed people")
                continue
        except Exception as e:  # noqa: BLE001
            log.warning("image provider %s failed: %s", cfg.name, e)
            await _log_usage(session, cfg, model, task, ok=False, error=str(e)[:1000], latency=int((time.perf_counter() - t0) * 1000))
            v = await health.record_failure(cfg, model, e)
            errors.append(f"{cfg.name}: {(v.reason + '. ') if v.reason else ''}{str(e)[:200]}")
            continue
        await _log_usage(session, cfg, model, task, ok=True, error=None, latency=int((time.perf_counter() - t0) * 1000))
        await session.flush()
        await health.record_success(cfg, model)
        if ck:
            import tempfile

            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as fh:
                fh.write(data)
            await step_cache.put(session, ck, "png", Path(fh.name), {"provider": cfg.provider, "provider_id": str(cfg.id), "model": model})
            Path(fh.name).unlink(missing_ok=True)
        return GeneratedImage(data, cfg.provider, cfg.id, model, prompt, negative)
    await session.flush()
    raise ImageGenError("All image providers failed. " + " | ".join(errors))


# ----------------------------------------------------------------------------- connection tests
from app.api.integrations import tester  # noqa: E402


@tester("openai_image")
async def _test_openai_image(cfg: ProviderConfig) -> str:
    key = _secrets(cfg).get("api_key")
    if not key:
        raise ImageGenError("Add the API key.")
    async with http_client(20) as http:
        r = await http.get(f"{_base(cfg)}/models", headers={"Authorization": f"Bearer {key}"})
        _raise_for(r, cfg.name)
        data = r.json()
        items = data.get("data", data) if isinstance(data, dict) else data
        ids = [m.get("id") for m in items if isinstance(m, dict)] if isinstance(items, list) else []
    model = _default_model(cfg)
    hint = "" if not model or not ids or model in ids else f" Note: {model} isn't in the model list."
    return f"Connected. {len(ids)} models available. Images will use {model or 'the default model'}.{hint}"


@tester("gemini_image")
async def _test_gemini_image(cfg: ProviderConfig) -> str:
    key = _secrets(cfg).get("api_key")
    if not key:
        raise ImageGenError("Add the API key.")
    async with http_client(20) as http:
        r = await http.get(f"{_base(cfg)}/models", headers={"x-goog-api-key": key})
        _raise_for(r, cfg.name)
        n = len(r.json().get("models") or [])
    return f"Connected. {n} models available. Images will use {_default_model(cfg)}."


@tester("hf_image")
async def _test_hf(cfg: ProviderConfig) -> str:
    key = _secrets(cfg).get("api_key")
    if not key:
        raise ImageGenError("Add your Hugging Face access token.")
    async with http_client(20) as http:
        r = await http.get("https://huggingface.co/api/whoami-v2", headers={"Authorization": f"Bearer {key}"})
        _raise_for(r, cfg.name)
        name = r.json().get("name")
    return f"Signed in as {name}. Images will use {_default_model(cfg)}."


@tester("stability")
async def _test_stability(cfg: ProviderConfig) -> str:
    key = _secrets(cfg).get("api_key")
    if not key:
        raise ImageGenError("Add the API key.")
    async with http_client(20) as http:
        r = await http.get(f"{_base(cfg)}/v1/user/balance", headers={"Authorization": f"Bearer {key}"})
        _raise_for(r, cfg.name)
        credits = r.json().get("credits")
    return f"Connected. Credits left: {credits}."


@tester("a1111")
async def _test_a1111(cfg: ProviderConfig) -> str:
    async with http_client(15) as http:
        r = await http.get(f"{_base(cfg)}/sdapi/v1/sd-models")
        _raise_for(r, cfg.name)
        models = [m.get("model_name") for m in r.json() if isinstance(m, dict)]
    return f"Connected. {len(models)} checkpoints found" + (f", e.g. {models[0]}." if models else ". Add a checkpoint to generate images.")


@tester("comfyui")
async def _test_comfyui(cfg: ProviderConfig) -> str:
    raw = _secrets(cfg).get("workflow_json") or (cfg.settings or {}).get("workflow_json") or ""
    missing = [p for p in ("{{prompt}}",) if raw.strip() and p not in raw]
    _comfy_reachable(_base(cfg))
    from app.services.llm.discovery import access_headers

    async with http_client(15, headers=access_headers(cfg)) as http:
        r = await http.get(f"{_base(cfg)}/system_stats")
        _raise_for(r, cfg.name)
        dev = ((r.json().get("devices") or [{}])[0]).get("name", "unknown device")
        if raw.strip():
            wf = comfy_workflow(raw, "test", "test", 512, 512, 1)
            how = f"your workflow ({len(wf)} nodes)"
        else:
            wf = comfy_default_workflow(await _comfy_options(http, _base(cfg)), (cfg.settings or {}).get("default_model"), "test", "", 512, 512, 1)
            loader = next(iter(wf.values()))["inputs"]
            how = f"the built-in workflow for {loader.get('unet_name') or loader.get('ckpt_name')}"
    msg = f"Connected to ComfyUI on {dev}. Images use {how}."
    if missing:
        msg += " Warning: the workflow has no {{prompt}} placeholder, so every image will look the same."
    return msg


@tester("pollinations")
async def _test_pollinations(cfg: ProviderConfig) -> str:
    async with http_client(30) as http:
        r = await http.get("https://image.pollinations.ai/models")
        _raise_for(r, cfg.name)
        models = r.json() if isinstance(r.json(), list) else []
    return f"Reachable. Models: {', '.join(map(str, models[:6])) or 'flux'}. Images will use {_default_model(cfg)}."


@tester("cf_image")
async def _test_cf_image(cfg: ProviderConfig) -> str:
    key = _secrets(cfg).get("api_key")
    if not key:
        raise ImageGenError("Add a Cloudflare API token with Workers AI access.")
    if "YOUR_ACCOUNT_ID" in _base(cfg):
        raise ImageGenError("Put your Cloudflare account ID in the address (replace YOUR_ACCOUNT_ID).")
    async with http_client(20) as http:
        r = await http.get("https://api.cloudflare.com/client/v4/user/tokens/verify", headers={"Authorization": f"Bearer {key}"})
        _raise_for(r, cfg.name)
    return f"Token is valid. Images will use {_default_model(cfg)}."


@tester("nvidia_image")
async def _test_nvidia_image(cfg: ProviderConfig) -> str:
    if not _secrets(cfg).get("api_key"):
        raise ImageGenError("Add your NVIDIA API key (nvapi-…) from build.nvidia.com.")
    return f"Key saved. Images will use {_default_model(cfg)}; use Generate a test image to check it."


@tester("siliconflow_image")
async def _test_siliconflow(cfg: ProviderConfig) -> str:
    key = _secrets(cfg).get("api_key")
    if not key:
        raise ImageGenError("Add your SiliconFlow API key.")
    async with http_client(20) as http:
        r = await http.get(f"{_base(cfg)}/user/info", headers={"Authorization": f"Bearer {key}"})
        _raise_for(r, cfg.name)
        bal = ((r.json() or {}).get("data") or {}).get("totalBalance")
    return f"Connected{f'. Balance: {bal}' if bal is not None else ''}. Images will use {_default_model(cfg)}."


@tester("horde")
async def _test_horde(cfg: ProviderConfig) -> str:
    key = _secrets(cfg).get("api_key") or "0000000000"
    async with http_client(20) as http:
        r = await http.get(f"{_base(cfg)}/find_user", headers={"apikey": key, "Client-Agent": HORDE_AGENT})
        _raise_for(r, cfg.name)
        u = r.json()
    return f"Connected as {u.get('username', 'anonymous')} (kudos {int(u.get('kudos') or 0)}). Images queue on community GPUs, so they can take a few minutes."
