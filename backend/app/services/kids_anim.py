"""Kids Social animation on the computer's GPU (ComfyUI, free local models).

Three jobs, each done by the best model ComfyUI has, falling back step by step:
1. Draw a scene with the SAME characters every time: with Qwen-Image-Edit (2509 or later) the scene is composed from
   the characters' reference pictures (up to three); otherwise the picture model draws it from their fixed looks.
2. Make a character TALK or SING with lip-sync: Wan 2.2 S2V (speech-to-video) animates the scene picture to the
   character's own voice line, mouth, face and body moving with the words. Lines longer than one clip are made in
   pieces of about 4.8 seconds.
3. Make everything else MOVE (narration, action: a ball rolling, leaves swaying, the camera flying through the 3D
   scene): Wan 2.2 TI2V 5B animates the scene picture; without it, S2V with silence (no talking); without either, a
   camera move over the picture.

Nothing here is a paid service. One GPU job at a time (LOCAL_GPU_LOCK), and the models are unloaded after a video
so the voice server has the GPU back. `readiness()` tells which model files are missing and where they go.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import time
import uuid
from pathlib import Path

import httpx

log = logging.getLogger(__name__)

S2V_FPS = 16
S2V_MAX_FRAMES = 77  # about 4.8 s per clip: what fits an 8 GB GPU
TI2V_FPS = 24
TI2V_FRAMES = 121  # 5 s
NEG = ("static, still image, frozen, blurry, low quality, distorted face, deformed mouth, extra limbs, extra fingers, "
       "text, subtitles, watermark, scary, dark, realistic photo, worst quality")

# what to download for each ability (ComfyUI's own repackaged files)
FILES = {
    "s2v": ("Lip-sync (characters talk and sing)", "models/diffusion_models",
            "wan2.2_s2v_14B_fp8_scaled.safetensors",
            "https://huggingface.co/Comfy-Org/Wan_2.2_ComfyUI_Repackaged/tree/main/split_files/diffusion_models"),
    "audio_encoder": ("Lip-sync voice listener", "models/audio_encoders", "wav2vec2_large_english_fp16.safetensors",
                      "https://huggingface.co/Comfy-Org/Wan_2.2_ComfyUI_Repackaged/tree/main/split_files/audio_encoders"),
    "ti2v": ("Moving scenes (objects and camera move)", "models/diffusion_models", "wan2.2_ti2v_5B_fp16.safetensors",
             "https://huggingface.co/Comfy-Org/Wan_2.2_ComfyUI_Repackaged/tree/main/split_files/diffusion_models"),
    "wan22_vae": ("Moving scenes decoder", "models/vae", "wan2.2_vae.safetensors",
                  "https://huggingface.co/Comfy-Org/Wan_2.2_ComfyUI_Repackaged/tree/main/split_files/vae"),
    "qwen_edit": ("Same characters in every scene (from their pictures)", "models/diffusion_models",
                  "qwen_image_edit_2509_fp8_e4m3fn.safetensors",
                  "https://huggingface.co/Comfy-Org/Qwen-Image-Edit_ComfyUI/tree/main/split_files/diffusion_models"),
    "qwen_clip": ("Scene composer text encoder", "models/text_encoders", "qwen_2.5_vl_7b_fp8_scaled.safetensors",
                  "https://huggingface.co/Comfy-Org/Qwen-Image_ComfyUI/tree/main/split_files/text_encoders"),
    "qwen_vae": ("Scene composer decoder", "models/vae", "qwen_image_vae.safetensors",
                 "https://huggingface.co/Comfy-Org/Qwen-Image_ComfyUI/tree/main/split_files/vae"),
    "qwen_lora": ("Scene composer speed-up (optional)", "models/loras", "Qwen-Image-Lightning-4steps-V1.0.safetensors",
                  "https://huggingface.co/lightx2v/Qwen-Image-Lightning/tree/main"),
    "lightx2v": ("Lip-sync speed-up, 4 steps (optional)", "models/loras",
                 "wan2.2_t2v_lightx2v_4steps_lora_v1.1_high_noise.safetensors",
                 "https://huggingface.co/Comfy-Org/Wan_2.2_ComfyUI_Repackaged/tree/main/split_files/loras"),
}


class AnimError(Exception):
    pass


def choices(spec) -> list[str]:
    """The options of a ComfyUI combo input, old ([[...]]) or new ("COMBO", {"options": [...]}) format."""
    try:
        first = spec[0]
        if isinstance(first, list):
            return [str(x) for x in first]
        if first == "COMBO" and len(spec) > 1:
            return [str(o.get("key") if isinstance(o, dict) else o) for o in (spec[1] or {}).get("options") or []]
    except (IndexError, TypeError, AttributeError):
        pass
    return []


def _find(names: list[str], *needles: str, avoid: tuple[str, ...] = ()) -> str | None:
    for n in names:
        low = n.lower().replace("-", "_")
        if all(x in low for x in needles) and not any(a in low for a in avoid):
            return n
    return None


def kit_from(info: dict) -> dict:
    """Which models and nodes ComfyUI has, from its /object_info."""
    def opts(node: str, field: str) -> list[str]:
        return choices((((info.get(node) or {}).get("input") or {}).get("required") or {}).get(field) or [])

    unets, clips, vaes = opts("UNETLoader", "unet_name"), opts("CLIPLoader", "clip_name"), opts("VAELoader", "vae_name")
    loras, encs = opts("LoraLoaderModelOnly", "lora_name"), opts("AudioEncoderLoader", "audio_encoder_name")
    k = {
        "s2v": _find(unets, "s2v"),
        "audio_encoder": _find(encs, "wav2vec") or (encs[0] if encs else None),
        "ti2v": _find(unets, "ti2v"),
        "umt5": _find(clips, "umt5"),
        "wan21_vae": _find(vaes, "wan", "2.1") or _find(vaes, "wan_2_1") or _find(vaes, "wan", avoid=("2.2", "2_2")),
        "wan22_vae": _find(vaes, "wan2.2") or _find(vaes, "wan", "2_2"),
        "qwen_edit": _find(unets, "qwen", "edit"),
        "qwen_clip": _find(clips, "qwen_2.5_vl") or _find(clips, "qwen2.5_vl") or _find(clips, "qwen", "vl"),
        "qwen_vae": _find(vaes, "qwen"),
        "qwen_lora": _find(loras, "qwen", "lightning"),
        "lightx2v": _find(loras, "lightx2v", "high") or _find(loras, "lightx2v", avoid=("low", "i2v")),
        "nodes": {n: n in info for n in ("WanSoundImageToVideo", "AudioEncoderEncode", "Wan22ImageToVideoLatent",
                                         "TextEncodeQwenImageEditPlus", "CFGNorm", "SaveWEBM", "LoadAudio")},
    }
    nodes = k["nodes"]
    k["can_talk"] = bool(k["s2v"] and k["audio_encoder"] and k["umt5"] and k["wan21_vae"]
                         and nodes["WanSoundImageToVideo"] and nodes["AudioEncoderEncode"] and nodes["LoadAudio"])
    k["can_move"] = bool(k["ti2v"] and k["umt5"] and k["wan22_vae"] and nodes["Wan22ImageToVideoLatent"])
    k["can_compose"] = bool(k["qwen_edit"] and k["qwen_clip"] and k["qwen_vae"] and nodes["TextEncodeQwenImageEditPlus"])
    return k


NODES_NEEDED = ("UNETLoader", "CLIPLoader", "VAELoader", "LoraLoaderModelOnly", "AudioEncoderLoader",
                "WanSoundImageToVideo", "AudioEncoderEncode", "Wan22ImageToVideoLatent", "TextEncodeQwenImageEditPlus",
                "CFGNorm", "SaveWEBM", "LoadAudio")


async def fetch_kit(http: httpx.AsyncClient, base: str) -> dict:
    info: dict = {}
    for n in NODES_NEEDED:
        try:
            r = await http.get(f"{base}/object_info/{n}", timeout=30)
            if r.is_success:
                info.update(r.json() or {})
        except (httpx.HTTPError, ValueError):
            continue
    return kit_from(info)


def readiness(k: dict | None, reachable: bool = True, why: str = "") -> dict:
    """What the kids videos can do on this computer now, and the files that would add the rest."""
    if not reachable or k is None:
        return {"reachable": False, "note": why or "ComfyUI isn't connected (Settings → Integrations → Images).",
                "abilities": [], "missing": []}
    miss = []
    want = {"talk": ("s2v", "audio_encoder"), "move": ("ti2v", "wan22_vae"), "compose": ("qwen_edit", "qwen_clip", "qwen_vae")}
    for ability, keys in want.items():
        for key in keys:
            if not k.get(key):
                label, folder, file, url = FILES[key]
                miss.append({"ability": ability, "label": label, "folder": folder, "file": file, "url": url})
    for key in ("lightx2v", "qwen_lora"):
        if not k.get(key):
            label, folder, file, url = FILES[key]
            miss.append({"ability": "speed", "label": label, "folder": folder, "file": file, "url": url, "optional": True})
    abilities = [
        {"key": "talk", "label": "Characters talk and sing with lip-sync", "ok": k["can_talk"],
         "model": k.get("s2v"), "fallback": "the narrator reads their lines over a moving scene"},
        {"key": "move", "label": "Scenes move (objects, characters and camera)", "ok": k["can_move"] or k["can_talk"],
         "model": k.get("ti2v") or (f"{k.get('s2v')} (without sound)" if k["can_talk"] else None),
         "fallback": "a gentle camera move over each picture"},
        {"key": "compose", "label": "Each character drawn from its own picture", "ok": k["can_compose"],
         "model": k.get("qwen_edit"), "fallback": "characters drawn from their written look (close, not exact)"},
    ]
    return {"reachable": True, "abilities": abilities, "missing": miss,
            "note": "Put each file in the folder shown inside ComfyUI, then restart ComfyUI."}


# ----------------------------------------------------------------------------- workflows
def s2v_workflow(k: dict, image: str, audio: str, prompt: str, w: int, h: int, length: int, seed: int,
                 fast: bool = True) -> dict:
    model = ["1", 0]
    wf: dict = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": k["s2v"], "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": k["umt5"], "type": "wan", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": k["wan21_vae"]}},
        "4": {"class_type": "AudioEncoderLoader", "inputs": {"audio_encoder_name": k["audio_encoder"]}},
        "5": {"class_type": "LoadAudio", "inputs": {"audio": audio}},
        "6": {"class_type": "AudioEncoderEncode", "inputs": {"audio_encoder": ["4", 0], "audio": ["5", 0]}},
        "7": {"class_type": "LoadImage", "inputs": {"image": image}},
        "8": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": prompt}},
        "9": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": NEG}},
        "10": {"class_type": "WanSoundImageToVideo",
               "inputs": {"positive": ["8", 0], "negative": ["9", 0], "vae": ["3", 0], "width": w, "height": h,
                          "length": length, "batch_size": 1, "audio_encoder_output": ["6", 0], "ref_image": ["7", 0]}},
    }
    quick = fast and bool(k.get("lightx2v"))
    if quick:
        wf["11"] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": model, "lora_name": k["lightx2v"],
                                                                    "strength_model": 1.0}}
        model = ["11", 0]
    wf["12"] = {"class_type": "ModelSamplingSD3", "inputs": {"model": model, "shift": 8.0}}
    wf["13"] = {"class_type": "KSampler", "inputs": {"model": ["12", 0], "positive": ["10", 0], "negative": ["10", 1],
                                                     "latent_image": ["10", 2], "seed": seed,
                                                     "steps": 4 if quick else 20, "cfg": 1.0 if quick else 6.0,
                                                     "sampler_name": "uni_pc", "scheduler": "simple", "denoise": 1.0}}
    wf["14"] = {"class_type": "VAEDecode", "inputs": {"samples": ["13", 0], "vae": ["3", 0]}}
    wf["15"] = {"class_type": "SaveWEBM", "inputs": {"images": ["14", 0], "filename_prefix": "kids-talk", "codec": "vp9",
                                                     "fps": float(S2V_FPS), "crf": 20.0}}
    return wf


def ti2v_workflow(k: dict, image: str, prompt: str, w: int, h: int, length: int, seed: int) -> dict:
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": k["ti2v"], "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": k["umt5"], "type": "wan", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": k["wan22_vae"]}},
        "4": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["1", 0], "shift": 8.0}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": prompt}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": NEG}},
        "7": {"class_type": "LoadImage", "inputs": {"image": image}},
        "8": {"class_type": "Wan22ImageToVideoLatent", "inputs": {"vae": ["3", 0], "width": w, "height": h,
                                                                  "length": length, "batch_size": 1,
                                                                  "start_image": ["7", 0]}},
        "9": {"class_type": "KSampler", "inputs": {"model": ["4", 0], "positive": ["5", 0], "negative": ["6", 0],
                                                   "latent_image": ["8", 0], "seed": seed, "steps": 20, "cfg": 5.0,
                                                   "sampler_name": "uni_pc", "scheduler": "simple", "denoise": 1.0}},
        "10": {"class_type": "VAEDecode", "inputs": {"samples": ["9", 0], "vae": ["3", 0]}},
        "11": {"class_type": "SaveWEBM", "inputs": {"images": ["10", 0], "filename_prefix": "kids-move", "codec": "vp9",
                                                    "fps": float(TI2V_FPS), "crf": 20.0}},
    }


def compose_workflow(k: dict, refs: list[str], prompt: str, w: int, h: int, seed: int) -> dict:
    """Qwen-Image-Edit-Plus: a new scene with the characters taken from their reference pictures (image1..3)."""
    model = ["1", 0]
    wf: dict = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": k["qwen_edit"], "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": k["qwen_clip"], "type": "qwen_image", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": k["qwen_vae"]}},
    }
    quick = bool(k.get("qwen_lora"))
    if quick:
        wf["4"] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": model, "lora_name": k["qwen_lora"],
                                                                   "strength_model": 1.0}}
        model = ["4", 0]
    wf["5"] = {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": model, "shift": 3.0}}
    model = ["5", 0]
    if (k.get("nodes") or {}).get("CFGNorm"):
        wf["6"] = {"class_type": "CFGNorm", "inputs": {"model": model, "strength": 1.0}}
        model = ["6", 0]
    pos = {"clip": ["2", 0], "prompt": prompt, "vae": ["3", 0]}
    neg = {"clip": ["2", 0], "prompt": "", "vae": ["3", 0]}
    for i, name in enumerate(refs[:3], start=1):
        wf[f"2{i}"] = {"class_type": "LoadImage", "inputs": {"image": name}}
        pos[f"image{i}"] = [f"2{i}", 0]
        neg[f"image{i}"] = [f"2{i}", 0]
    wf["30"] = {"class_type": "TextEncodeQwenImageEditPlus", "inputs": pos}
    wf["31"] = {"class_type": "TextEncodeQwenImageEditPlus", "inputs": neg}
    wf["32"] = {"class_type": "EmptySD3LatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}}
    wf["33"] = {"class_type": "KSampler", "inputs": {"model": model, "positive": ["30", 0], "negative": ["31", 0],
                                                     "latent_image": ["32", 0], "seed": seed,
                                                     "steps": 4 if quick else 20, "cfg": 1.0 if quick else 2.5,
                                                     "sampler_name": "euler", "scheduler": "simple", "denoise": 1.0}}
    wf["34"] = {"class_type": "VAEDecode", "inputs": {"samples": ["33", 0], "vae": ["3", 0]}}
    wf["35"] = {"class_type": "SaveImage", "inputs": {"images": ["34", 0], "filename_prefix": "kids-scene"}}
    return wf


def s2v_length(seconds: float) -> int:
    return min(S2V_MAX_FRAMES, 4 * math.ceil(max(0.5, seconds) * S2V_FPS / 4) + 1)


def pieces(duration: float, most: float = (S2V_MAX_FRAMES - 1) / S2V_FPS) -> list[tuple[float, float]]:
    """(start, length) pieces of at most one clip each, equal in size."""
    n = max(1, math.ceil(duration / most - 1e-6))
    step = duration / n
    return [(round(i * step, 3), round(step, 3)) for i in range(n)]


def dims(short: bool, kind: str) -> tuple[int, int]:
    w, h = (832, 480) if kind == "talk" else (960, 544) if kind == "move" else (1280, 720)
    return (h, w) if short else (w, h)


# ----------------------------------------------------------------------------- the animator
class Animator:
    """One video's GPU work in ComfyUI. Use `async with Animator.open(session) as an:`; `an` is None when ComfyUI
    isn't connected (the caller falls back to pictures with a camera move)."""

    def __init__(self, cfg, base: str, http: httpx.AsyncClient, kit: dict, fast: bool = True, session=None):
        self.cfg, self.base, self.http, self.kit, self.fast = cfg, base, http, kit, fast
        self.session = session
        self.used = False
        self._resume: str | None = None

    async def _kept(self, parts: tuple, out: Path, make):
        """A finished clip or picture is kept (step_cache): a stopped build carries on without redoing it."""
        from app.services import step_cache

        k = step_cache.key("anim", self.fast, *parts)
        got = await step_cache.get(self.session, k, out.suffix.lstrip("."), out) if self.session is not None else None
        if got:
            return got[0]
        self._resume = k
        try:
            res = await make()
        finally:
            self._resume = None
        if res is not None and self.session is not None:
            await step_cache.put(self.session, k, out.suffix.lstrip("."), res)
        return res

    @classmethod
    def open(cls, session):
        return _AnimatorCtx(session)

    async def upload(self, path: Path) -> str:
        """Put a file in ComfyUI's input folder; returns the name its loaders take."""
        name = f"hrp-kids-{uuid.uuid4().hex[:10]}{path.suffix}"
        r = await self.http.post(f"{self.base}/upload/image", files={"image": (name, path.read_bytes())},
                                 data={"type": "input", "overwrite": "true"}, timeout=120)
        if r.status_code >= 400:
            raise AnimError(f"ComfyUI refused the upload ({r.status_code} {r.text[:160]})")
        d = r.json() or {}
        sub = d.get("subfolder") or ""
        return f"{sub}/{d.get('name') or name}" if sub else (d.get("name") or name)

    async def run(self, wf: dict, out: Path, *, timeout_s: float = 1800, want: str = "video") -> Path:
        from app.services.image_gen import LOCAL_GPU_LOCK
        from app.services.media_render import run_ffmpeg

        self.used = True
        async with LOCAL_GPU_LOCK:
            from app.services import local_gpu

            await local_gpu.switch_to("comfy", self.session)
            if self.session is not None:  # that may have opened a transaction: don't hold it through minutes of GPU work
                from app.core.db import release

                await release(self.session)
            pid = await self._resumable(out)  # the same piece already sent in a run that was stopped: collect it
            if pid is None:
                r = await self.http.post(f"{self.base}/prompt", json={"prompt": wf, "client_id": uuid.uuid4().hex}, timeout=60)
                if r.status_code >= 400:
                    from app.services.llm.discovery import readable_error

                    raise AnimError(readable_error(r.status_code, r.text, f"{self.base}/prompt") or f"{r.status_code} {r.text[:300]}")
                pid = (r.json() or {}).get("prompt_id")
                await self._remember_pending(out, pid)
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline:
                await asyncio.sleep(4)
                try:
                    hr = await self.http.get(f"{self.base}/history/{pid}", timeout=30)
                except httpx.HTTPError:
                    continue
                entry = (hr.json() or {}).get(pid) if hr.is_success else None
                if not entry:
                    continue
                st = entry.get("status") or {}
                if st.get("status_str") == "error":
                    raise AnimError(f"the workflow failed ({json.dumps(st.get('messages'))[:300]})")
                for node_out in (entry.get("outputs") or {}).values():
                    for f in (node_out.get("videos") or node_out.get("gifs") or node_out.get("images") or []):
                        name = str(f.get("filename") or "")
                        is_video = name.lower().endswith((".webm", ".mp4", ".mov", ".gif"))
                        if (want == "video") != is_video:
                            continue
                        vr = await self.http.get(f"{self.base}/view", params={"filename": name,
                                                 "subfolder": f.get("subfolder", ""), "type": f.get("type", "output")},
                                                 timeout=300)
                        if vr.status_code >= 400:
                            raise AnimError(f"couldn't download the result ({vr.status_code})")
                        if want == "image":
                            out.write_bytes(vr.content)
                            return out
                        raw = out.with_name(out.stem + "_raw" + Path(name).suffix)
                        raw.write_bytes(vr.content)
                        await run_ffmpeg(["-y", "-i", str(raw), "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                                          "-crf", "18", str(out)])
                        return out
                if st.get("completed"):
                    raise AnimError("the workflow finished without a result")
            raise AnimError("timed out (is the computer awake?)")

    async def _resumable(self, out: Path) -> str | None:
        """A prompt this piece already sent to ComfyUI (the run that sent it was stopped at the end of its request):
        if ComfyUI still has it queued, running or finished, wait for it instead of making it again."""
        if not self._resume or self.session is None:
            return None
        from app.services import step_cache

        got = await step_cache.get(self.session, step_cache.key("pending", self._resume, out.name), "pid")
        pid = (got[1] or {}).get("prompt_id") if got else None
        if not pid:
            return None
        try:
            h = await self.http.get(f"{self.base}/history/{pid}", timeout=20)
            if h.is_success and (h.json() or {}).get(pid):
                return pid
            q = await self.http.get(f"{self.base}/queue", timeout=20)
            if q.is_success and pid in json.dumps(q.json() or {}):
                return pid
        except (httpx.HTTPError, ValueError):
            pass
        return None

    async def _remember_pending(self, out: Path, pid: str | None) -> None:
        if not (self._resume and pid and self.session is not None):
            return
        import tempfile

        from app.services import step_cache

        with tempfile.NamedTemporaryFile("w", suffix=".pid", delete=False) as fh:
            fh.write(pid)
        await step_cache.put(self.session, step_cache.key("pending", self._resume, out.name), "pid", Path(fh.name),
                             {"prompt_id": pid})
        Path(fh.name).unlink(missing_ok=True)

    # -- the three jobs
    async def compose(self, refs: list[Path], prompt: str, w: int, h: int, out: Path) -> Path | None:
        if not self.kit.get("can_compose") or not refs:
            return None
        return await self._kept(("compose", [_sha(p) for p in refs], prompt, w, h, self.kit.get("qwen_edit")), out,
                                lambda: self._compose(refs, prompt, w, h, out))

    async def _compose(self, refs: list[Path], prompt: str, w: int, h: int, out: Path) -> Path | None:
        names = [await self.upload(p) for p in refs[:3]]
        cw, ch = _fit(w, h, 1024)
        return await self.run(compose_workflow(self.kit, names, prompt, cw, ch, random.randint(1, 2**31 - 1)), out,
                              timeout_s=1200, want="image")

    async def talk(self, picture: Path, audio: Path, prompt: str, short: bool, out: Path,
                   size: tuple[int, int] | None = None) -> Path:
        """A lip-synced clip of the scene picture speaking / singing `audio`, as long as the audio."""
        if not self.kit.get("can_talk"):
            raise AnimError("the lip-sync model (Wan 2.2 S2V) isn't in ComfyUI")
        return await self._kept(("talk", _sha(picture), _sha(audio), prompt, short, self.kit.get("s2v"),
                                 *([size] if size else [])), out,
                                lambda: self._talk(picture, audio, prompt, short, out, size))

    async def _talk(self, picture: Path, audio: Path, prompt: str, short: bool, out: Path,
                    size: tuple[int, int] | None = None) -> Path:
        from app.services.media_render import probe, run_ffmpeg

        dur = float((await probe(audio)).get("duration") or 0)
        if dur <= 0.2:
            raise AnimError("the line has no sound")
        w, h = size or dims(short, "talk")
        img = await self.upload(picture)
        parts: list[Path] = []
        for i, (start, length) in enumerate(pieces(dur)):
            frames = s2v_length(length)
            wav = out.with_name(f"{out.stem}_a{i}.wav")
            await run_ffmpeg(["-y", "-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", str(audio), "-ac", "1", "-ar",
                              "16000", "-af", f"apad=whole_dur={frames / S2V_FPS:.3f}", str(wav)])
            name = await self.upload(wav)
            clip = await self.run(s2v_workflow(self.kit, img, name, prompt, w, h, frames, random.randint(1, 2**31 - 1),
                                               self.fast), out.with_name(f"{out.stem}_p{i}.mp4"))
            parts.append(await _trim(clip, length, out.with_name(f"{out.stem}_t{i}.mp4")))
        return await _join(parts, out)

    async def move(self, picture: Path, seconds: float, prompt: str, short: bool, out: Path, max_pieces: int = 2) -> Path:
        """A moving clip that starts from the scene picture (about 5 s per piece, the next piece continues from the
        last frame of the one before)."""
        n = max(1, min(max_pieces, math.ceil(seconds / (TI2V_FRAMES / TI2V_FPS) - 0.15)))
        return await self._kept(("move", _sha(picture), n, prompt, short,
                                 self.kit.get("ti2v") or self.kit.get("s2v")), out,
                                lambda: self._move(picture, seconds, prompt, short, out, max_pieces))

    async def _move(self, picture: Path, seconds: float, prompt: str, short: bool, out: Path, max_pieces: int = 2) -> Path:
        from app.services.media_render import run_ffmpeg

        if self.kit.get("can_move"):
            w, h = dims(short, "move")
            n = max(1, min(max_pieces, math.ceil(seconds / (TI2V_FRAMES / TI2V_FPS) - 0.15)))
            parts, start = [], picture
            for i in range(n):
                name = await self.upload(start)
                clip = await self.run(ti2v_workflow(self.kit, name, prompt, w, h, TI2V_FRAMES, random.randint(1, 2**31 - 1)),
                                      out.with_name(f"{out.stem}_m{i}.mp4"))
                parts.append(clip)
                if i + 1 < n:
                    start = out.with_name(f"{out.stem}_last{i}.png")
                    await run_ffmpeg(["-y", "-sseof", "-0.1", "-i", str(clip), "-frames:v", "1", str(start)])
            return await _join(parts, out)
        if self.kit.get("can_talk"):  # the lip-sync model with silence: characters move without talking
            silent = out.with_name(f"{out.stem}_silence.wav")
            secs = min(seconds, max_pieces * (S2V_MAX_FRAMES - 1) / S2V_FPS)
            await run_ffmpeg(["-y", "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", f"{secs:.2f}", str(silent)])
            return await self.talk(picture, silent, prompt + ", mouths closed, nobody is talking", short, out)
        raise AnimError("no image-to-video model in ComfyUI")


class _AnimatorCtx:
    def __init__(self, session):
        self.session = session
        self.an: Animator | None = None
        self._http: httpx.AsyncClient | None = None

    async def __aenter__(self) -> Animator | None:
        from app.core.db import release
        from app.services import image_gen
        from app.services.kids_media import _comfy_cfg
        from app.services.llm.discovery import access_headers, cloud_cant_reach

        cfg = await _comfy_cfg(self.session)
        if cfg is None:
            return None
        base = image_gen._base(cfg)
        if cloud_cant_reach(base):
            return None
        await release(self.session)
        self._http = image_gen.http_client(60, headers=access_headers(cfg))
        await self._http.__aenter__()
        try:
            kit = await fetch_kit(self._http, base)
        except Exception as e:  # noqa: BLE001
            log.info("ComfyUI not reachable for animation: %s", e)
            return None
        self.an = Animator(cfg, base, self._http, kit, fast=(cfg.settings or {}).get("kids_quality") != "high",
                           session=self.session)
        return self.an

    async def __aexit__(self, *exc):
        if self._http is not None:
            await self._http.__aexit__(*exc)
        return False


def _sha(p: Path) -> str:
    import hashlib

    return hashlib.sha256(Path(p).read_bytes()).hexdigest()[:24]


def _fit(w: int, h: int, side: int) -> tuple[int, int]:
    k = side / max(w, h)
    return int(w * k) // 16 * 16, int(h * k) // 16 * 16


async def _trim(clip: Path, seconds: float, out: Path) -> Path:
    from app.services.media_render import run_ffmpeg

    await run_ffmpeg(["-y", "-i", str(clip), "-t", f"{seconds:.3f}", "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                      "-crf", "18", str(out)])
    return out


async def _join(parts: list[Path], out: Path) -> Path:
    from app.services.media_render import run_ffmpeg

    if len(parts) == 1:
        parts[0].replace(out)
        return out
    lst = out.with_suffix(".txt")
    lst.write_text("".join(f"file '{p.resolve()}'\n" for p in parts))
    await run_ffmpeg(["-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                      "-crf", "18", str(out)])
    return out


async def check(session) -> dict:
    """readiness() for the current ComfyUI connection (for the Kids settings page)."""
    from app.services import image_gen
    from app.services.kids_media import _comfy_cfg
    from app.services.llm.discovery import access_headers, cloud_cant_reach

    cfg = await _comfy_cfg(session)
    if cfg is None:
        return readiness(None, False)
    base = image_gen._base(cfg)
    if why := cloud_cant_reach(base):
        return readiness(None, False, why)
    try:
        async with image_gen.http_client(30, headers=access_headers(cfg)) as http:
            return readiness(await fetch_kit(http, base))
    except Exception as e:  # noqa: BLE001
        return readiness(None, False, f"ComfyUI didn't answer ({str(e)[:160]}). Is the computer on?")
