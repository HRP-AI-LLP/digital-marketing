"""Kids Social videos, built with the computer's GPU and local AI models.

Each scene of a checked episode script becomes a picture in a bright 3D animated cartoon look (the local image model
in ComfyUI, with the series' character descriptions in every prompt so the characters stay the same), animated either
by the local video model (Wan in ComfyUI: "AI clips") or by a gentle camera move over the picture ("stills"). Stories
and learning videos are narrated (the series' voice: a custom voice on the computer, else a standard child-friendly
voice) over soft music. Rhymes, songs and lullabies are sung by ACE-Step in ComfyUI when that model is installed,
else chanted over music. Big read-along captions, a short branded end card. Full episodes are 16:9 (YouTube,
Facebook); shorts are 9:16 (YouTube Shorts, Instagram and Facebook Reels).
"""
from __future__ import annotations

import hashlib
import html
import logging
import random
import time
from pathlib import Path

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import MediaAsset, Post

log = logging.getLogger(__name__)

VIDEO_SIZE = (1280, 720)
SHORT_SIZE = (720, 1280)
FPS = 24
SHORT_MAX_S = 58.0
VIDEO_MAX_S = 10 * 60.0
STYLE = ("bright colourful 3D animated cartoon for young children, Pixar-like soft lighting, cute rounded shapes, big "
         "friendly eyes, gentle smiles, clean and cheerful, vivid but soft colours, storybook atmosphere, high detail")
NEGATIVE = ("scary, creepy, dark, horror, violence, blood, weapon, angry, crying in pain, realistic photo, adult, "
            "text, words, letters, logo, watermark, signature, deformed, extra limbs, ugly")
CAPTION_FONTS = "'Baloo 2','Noto Sans Devanagari','Plus Jakarta Sans',system-ui,sans-serif"
CHILD_VOICES = {"en": "en-US-AnaNeural", "hi": "hi-IN-SwaraNeural"}  # standard voices when no custom voice is set
SUNG = ("rhyme", "song", "lullaby")


class KidsMediaError(Exception):
    pass


def scene_prompt(scene: dict, characters: str, short: bool) -> str:
    frame = "vertical portrait composition, subject centred" if short else "wide cinematic composition"
    return f"{scene.get('visual')}. {characters + '. ' if characters else ''}{STYLE}, {frame}, mood: {scene.get('mood') or 'happy'}"


def caption_html(text: str, w: int, h: int, *, short: bool, accent: str) -> str:
    size = int((w if short else h) * (0.062 if short else 0.058))
    bottom = int(h * (0.16 if short else 0.07))
    t = html.escape(text.strip())
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
html,body{{margin:0;width:{w}px;height:{h}px;background:transparent;overflow:hidden}}
.c{{position:absolute;left:5%;right:5%;bottom:{bottom}px;display:flex;justify-content:center}}
.b{{background:rgba(255,255,255,.92);color:#1d2a4a;border-radius:{size}px;padding:{int(size*.35)}px {int(size*.8)}px;
font-family:{CAPTION_FONTS};font-weight:800;font-size:{size}px;line-height:1.25;text-align:center;
box-shadow:0 {int(size*.15)}px 0 {accent};border:{max(3,int(size*.08))}px solid {accent};max-width:100%}}
</style></head><body><div class="c"><div class="b">{t}</div></div></body></html>"""


async def _comfy_cfg(session: AsyncSession):
    """The ComfyUI connection (from Integrations → Images), for the song model."""
    from app.services import image_gen

    for cfg, _model in await image_gen.image_chain(session):
        if image_gen._style(cfg) == "comfyui":
            return cfg
    return None


def ace_step_workflow(ckpt: str, tags: str, lyrics: str, seconds: float, seed: int) -> dict:
    return {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ckpt}},
        "2": {"class_type": "TextEncodeAceStepAudio",
              "inputs": {"clip": ["1", 1], "tags": tags, "lyrics": lyrics, "lyrics_strength": 0.99}},
        "3": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["2", 0]}},
        "4": {"class_type": "EmptyAceStepLatentAudio", "inputs": {"seconds": round(seconds, 1), "batch_size": 1}},
        "5": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["1", 0], "shift": 5.0}},
        "6": {"class_type": "KSampler", "inputs": {"model": ["5", 0], "seed": seed, "steps": 50, "cfg": 5.0,
                                                   "sampler_name": "euler", "scheduler": "simple", "positive": ["2", 0],
                                                   "negative": ["3", 0], "latent_image": ["4", 0], "denoise": 1.0}},
        "7": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["6", 0], "vae": ["1", 2]}},
        "8": {"class_type": "SaveAudio", "inputs": {"audio": ["7", 0], "filename_prefix": "kids_song"}},
    }


def song_lyrics(lines: list[str]) -> str:
    """ACE-Step lyrics: a verse, then the repeated lines as a chorus."""
    seen: dict[str, int] = {}
    for x in lines:
        seen[x] = seen.get(x, 0) + 1
    chorus = [x for x, k in seen.items() if k > 1][:4]
    body = "\n".join(lines)
    return "[verse]\n" + body + ("\n\n[chorus]\n" + "\n".join(chorus) if chorus else "")


async def comfy_song(session: AsyncSession, lyrics: list[str], tags: str, seconds: float, out: Path) -> Path | None:
    """Sing the lyrics with ACE-Step in ComfyUI. None when ComfyUI or the model isn't there."""
    from app.services import image_gen
    from app.services.llm.discovery import access_headers

    cfg = await _comfy_cfg(session)
    if cfg is None:
        return None
    base = image_gen._base(cfg)
    from app.core.db import release

    await release(session)
    try:
        async with image_gen.LOCAL_GPU_LOCK, image_gen.http_client(60, headers=access_headers(cfg)) as http:
            r = await http.get(f"{base}/object_info/CheckpointLoaderSimple")
            if r.status_code >= 400:
                return None
            names = (((r.json().get("CheckpointLoaderSimple") or {}).get("input") or {}).get("required") or {}) \
                .get("ckpt_name", [[]])[0]
            ckpt = next((n for n in names if "ace" in n.lower() and "step" in n.lower()), None)
            if not ckpt:
                return None
            wf = ace_step_workflow(ckpt, tags, song_lyrics(lyrics), seconds, random.randint(1, 2**31 - 1))
            r = await http.post(f"{base}/prompt", json={"prompt": wf})
            if r.status_code >= 400:
                log.info("ACE-Step workflow refused: %s", r.text[:300])
                return None
            pid = r.json().get("prompt_id")
            deadline = time.monotonic() + 1200
            while time.monotonic() < deadline:
                await __import__("asyncio").sleep(4)
                hr = await http.get(f"{base}/history/{pid}")
                entry = (hr.json() or {}).get(pid) if hr.is_success else None
                if not entry:
                    continue
                st = entry.get("status") or {}
                if st.get("status_str") == "error":
                    log.info("ACE-Step failed: %s", str(st.get("messages"))[:300])
                    return None
                for node in (entry.get("outputs") or {}).values():
                    for f in node.get("audio") or []:
                        vr = await http.get(f"{base}/view", params={"filename": f.get("filename"),
                                                                    "subfolder": f.get("subfolder", ""),
                                                                    "type": f.get("type", "output")})
                        if vr.status_code < 400 and vr.content:
                            raw = out.with_suffix(Path(str(f.get("filename"))).suffix or ".flac")
                            raw.write_bytes(vr.content)
                            from app.services.media_render import run_ffmpeg

                            await run_ffmpeg(["-y", "-i", str(raw), "-ac", "2", "-ar", "44100", str(out)])
                            if not (cfg.settings or {}).get("keep_loaded"):
                                await image_gen.comfy_free(http, base)
                            return out
                if st.get("completed"):
                    return None
    except (httpx.HTTPError, ValueError) as e:
        log.info("ACE-Step unavailable: %s", e)
    return None


async def scene_visual(session: AsyncSession, scene: dict, characters: str, w: int, h: int, out_dir: Path, i: int, *,
                       motion: str, short: bool, notes: list[str]) -> tuple[Path, str]:
    """(file, "video" | "image") for one scene: an AI clip when chosen and possible, else a picture."""
    from app.services import image_gen, video

    prompt = scene_prompt(scene, characters, short)
    if motion == "ai_clips":
        try:
            clip = await video.replicate_generate(session, prompt, out_dir / f"clip_{i:02d}.mp4",
                                                  aspect_ratio="9:16" if short else "16:9", timeout_s=1500)
            return clip, "video"
        except Exception as e:  # noqa: BLE001 - the picture still tells the scene
            notes.append(f"scene {i + 1}: AI clip unavailable, a moving picture is used ({str(e)[:140]})")
    try:
        img = await image_gen.generate(session, prompt, w, h, negative=NEGATIVE, task="image", check_people=False,
                                       seed=int(hashlib.sha1(prompt.encode()).hexdigest()[:8], 16))
    except Exception as e:  # noqa: BLE001
        raise KidsMediaError(f"The picture for scene {i + 1} couldn't be made: {str(e)[:200]}") from e
    p = out_dir / f"img_{i:02d}.png"
    p.write_bytes(img.data)
    return p, "image"


async def make_kids_video(session: AsyncSession, post: Post, meta: dict, style) -> MediaAsset:
    from app.services import media, tts, video, voice_clone
    from app.services import media_render as render
    from app.services.jobs import WaitForNetwork
    from app.services.media_templates import motion as motion_tpl
    from app.services.media_templates.kit import Kit

    ks = meta.get("kids_script") or {}
    script = [s for s in ks.get("scenes") or [] if isinstance(s, dict) and s.get("text")]
    if not script:
        raise media.MediaUnavailable("This kids post has no scenes yet. Write the episode again.")
    short = meta.get("kids_format") != "video"
    w, h = SHORT_SIZE if short else VIDEO_SIZE
    lang = meta.get("lang") or "en"
    kind = ks.get("kind") or "story"
    characters = str(ks.get("characters") or "")
    motion = meta.get("kids_motion") or "stills"
    accent = meta.get("kids_accent") or "#ff9f1c"  # a warm, child-friendly colour (not the company's palette)
    tmp = render.tmp_dir("kids-")
    notes: list[str] = []
    try:
        # 1. the sound: a sung track for rhymes and songs (when the song model is there), else the narration
        song = None
        sung = kind in SUNG
        if sung and (lang == "en" or meta.get("kids_hindi_singing")):
            lyrics = [str(x) for x in ((ks.get("song") or {}).get("lyrics") or [s["text"] for s in script])]
            secs = min(SHORT_MAX_S - 4 if short else 180.0, max(20.0, 3.4 * len(lyrics) + 6))
            song = await comfy_song(session, lyrics, str((ks.get("song") or {}).get("tags") or "children's song"),
                                    secs, tmp / "song.wav")
            if song is None:
                notes.append("The song model (ACE-Step in ComfyUI) isn't available: the words are spoken in rhythm.")
        clips: list = [None] * len(script)
        if song is None:
            try:
                clips = await tts.synthesize_lines(session, [str(s["text"]) for s in script], tmp,
                                                   voice=meta.get("voice") or CHILD_VOICES.get(lang),
                                                   custom=await voice_clone.choice_for(session, post))
            except WaitForNetwork:
                raise
            except Exception as e:  # noqa: BLE001
                raise media.voice_failed(e) from e  # never a children's video without its voice
            if not any(clips):
                raise media.voice_failed(RuntimeError("no voice-over came back"))
        # 2. the pictures, the captions and the timing
        if song is not None:
            total = float((await render.probe(song)).get("duration") or 30.0)
            per = [max(2.5, total / len(script))] * len(script)
        else:
            per = [((c.duration + 0.6) if c else max(3.0, len(str(s["text"]).split()) / 2.2)) for s, c in zip(script, clips)]
        cap = SHORT_MAX_S - 3.5 if short else VIDEO_MAX_S
        if sum(per) > cap:  # keep a Short a Short
            k = cap / sum(per)
            per = [d * k for d in per]
        scenes: list[video.Scene] = []
        voice_clips: list[tuple[Path, float]] = []
        t = 0.0
        moves = ("in", "right", "out", "left")
        for i, (s, d) in enumerate(zip(script, per)):
            vis, vkind = await scene_visual(session, s, characters, w, h, tmp, i, motion=motion, short=short, notes=notes)
            cap_png = tmp / f"cap_{i:02d}.png"
            cap_png.write_bytes(await render.render_png(caption_html(str(s["text"]), w, h, short=short, accent=accent),
                                                        w, h, transparent=True))
            if song is None and clips[i]:
                voice_clips.append((clips[i].path, t + 0.3))
            scenes.append(video.Scene(duration=d, visual=vis, visual_kind=vkind, overlay=cap_png,
                                      zoom="none" if vkind == "video" else moves[i % len(moves)],
                                      transition="fade" if i % 2 else "smoothleft"))
            t += d
        body = t
        if song is not None:
            voice_clips = [(song, 0.2)]
        outro = 2.5
        ek = Kit(w, h, style, theme="light", motion="intro", duration=outro)
        end_html = motion_tpl.end_card(ek, {"heading": meta.get("kids_channel") or meta.get("series_title") or style.name,
                                            "body": "",
                                            "cta": "फिर मिलेंगे!" if lang == "hi" else "See you next time!"})
        end_mp4 = await render.render_video(end_html, w, h, outro + video.XFADE, tmp / "end.mp4", fps=FPS)
        scenes.append(video.Scene(duration=outro, visual=end_mp4, visual_kind="video", zoom="none", transition="fade"))
        files = media.music_files()
        music = None
        if song is None and files and meta.get("music") != "none":
            music = files[int(hashlib.sha1(str(post.id).encode()).hexdigest(), 16) % len(files)]
        out = tmp / "kids.mp4"
        info = await video.build_video(scenes, out, w, h, work=tmp, voice_clips=voice_clips, music=music, fps=FPS,
                                       music_volume=0.10, overlay_until=body, max_seconds=SHORT_MAX_S if short else VIDEO_MAX_S,
                                       crf=21, piece_crf=20)
        poster = await render.poster_frame(out, tmp / "poster.jpg", at=1.2)
        poster_rel = await media._side_file(post.organization_id, poster.read_bytes(), "jpg")
        m = {"poster_path": poster_rel, "scenes": len(script), "template": "kids", "fps": FPS, "platform": post.platform,
             "lang": lang, "kind": kind, "format": "short" if short else "video", "motion": motion,
             "sung": song is not None,
             "voice": "song" if song is not None else next((c.voice for c in clips if c), None),
             "voice_provider": "ace_step" if song is not None else next((c.provider for c in clips if c), None),
             "music": music.name if music else None, "captions": [str(s["text"])[:120] for s in script],
             "made_for_kids": True}
        if notes:
            m["kids_notes"] = notes[:8]
        return await media.store_file(session, post.organization_id, out, "mp4", source="template:kids", kind="video",
                                      mime="video/mp4", alt_text=f"Kids video: {post.title or post.topic or ''}"[:300],
                                      width=info["width"], height=info["height"], duration=info["duration"], meta=m)
    finally:
        render.rm_tree(tmp)
