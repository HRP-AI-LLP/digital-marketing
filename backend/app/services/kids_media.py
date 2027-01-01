"""Kids Social videos, built with the computer's GPU and local AI models.

Each scene of a checked episode script becomes a 3D cartoon scene with the series' recurring characters (drawn from
their reference pictures when ComfyUI has a reference-aware model, else from their fixed looks), then animated on the
computer's GPU (see kids_anim): a character's line is lip-synced to the character's OWN voice (every character has
one; see kids_cast), other scenes move (characters, objects, the camera). Without the animation models a scene is its
picture with a gentle camera move ("stills"). The narrator is the series' voice (a custom voice on the computer, else
a standard child-friendly voice), over soft music. Rhymes, songs and lullabies are sung by ACE-Step in ComfyUI when that model is installed,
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
    speaker = scene.get("speaker")
    focus = (f"{speaker} in the foreground facing the viewer, face and mouth clearly visible. "
             if speaker and speaker not in ("narrator", "all") else "")
    return (f"{scene.get('visual')}. {focus}{characters + '. ' if characters else ''}{STYLE}, 3D render with depth, "
            f"{frame}, mood: {scene.get('mood') or 'happy'}")


def anim_prompt(scene: dict, *, talking: bool, sung: bool = False) -> str:
    """What the video model should animate in a scene."""
    who = scene.get("speaker") if scene.get("speaker") not in (None, "", "narrator", "all") else None
    bits = [str(scene.get("visual") or "")]
    if talking and who:
        bits.append(f"{who} is {'singing happily' if sung else 'talking'} with clear mouth movements, expressive face "
                    "and friendly hand gestures")
    elif talking:
        bits.append("the characters sing together happily, mouths moving with the song")
    if scene.get("action"):
        bits.append(str(scene["action"]))
    bits.append(f"camera: {scene.get('camera') or 'slow gentle push in'}")
    bits.append("3D animated cartoon for children, smooth lively motion, soft lighting, things in the background move gently")
    return ". ".join(b for b in bits if b)


def caption_html(text: str, w: int, h: int, *, short: bool, accent: str, who: str | None = None) -> str:
    size = int((w if short else h) * (0.062 if short else 0.058))
    bottom = int(h * (0.16 if short else 0.07))
    t = html.escape(text.strip())
    if who:
        t = (f'<span style="display:block;font-size:.62em;color:{accent};letter-spacing:.02em">'
             f'{html.escape(who)}</span>{t}')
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
    from app.services import step_cache

    ck = step_cache.key("song", lyrics, tags, round(seconds, 1))
    if await step_cache.get(session, ck, "wav", out):
        return out
    from app.core.db import release

    await release(session)
    try:
        async with image_gen.LOCAL_GPU_LOCK, image_gen.http_client(60, headers=access_headers(cfg)) as http:
            from app.services import local_gpu

            local_gpu.remember("comfy", base, access_headers(cfg))
            await local_gpu.switch_to("comfy", session)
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
                            await step_cache.put(session, ck, "wav", out)
                            return out
                if st.get("completed"):
                    return None
    except (httpx.HTTPError, ValueError) as e:
        log.info("ACE-Step unavailable: %s", e)
    return None


async def _asset_path(session: AsyncSession, asset_id) -> Path | None:
    import uuid as _uuid

    from app.services import media

    if not asset_id:
        return None
    try:
        a = await session.get(MediaAsset, _uuid.UUID(str(asset_id)))
    except (ValueError, TypeError):
        return None
    if a is None:
        return None
    f, _mime = media.asset_file(a)
    return f if f is not None and f.exists() else None


async def scene_picture(session: AsyncSession, scene: dict, cast: list[dict], w: int, h: int, out_dir: Path, i: int, *,
                        short: bool, an, refs: dict[str, Path], notes: list[str]) -> Path:
    """The scene's picture with the same characters as always: composed from their reference pictures when ComfyUI
    can, else drawn from their fixed looks."""
    from app.services import image_gen, kids_cast

    names = list(scene.get("characters") or [])
    prompt = scene_prompt(scene, kids_cast.cast_look(cast, names or None), short)
    p = out_dir / f"img_{i:02d}.png"
    pics = [refs[n.lower()] for n in names if n.lower() in refs]
    if an is not None and pics:
        try:
            got = await an.compose(pics, "Make a new picture: " + prompt + ". Keep each character exactly as in its "
                                   "reference picture (same face, colours, clothes, proportions).", w, h, p)
            if got is not None:
                from app.services.image_gen import cover_fit

                p.write_bytes(cover_fit(p.read_bytes(), w, h))
                return p
        except Exception as e:  # noqa: BLE001 - the picture model still draws it
            notes.append(f"scene {i + 1}: drawn from the characters' descriptions ({str(e)[:120]})")
    try:
        img = await image_gen.generate(session, prompt, w, h, negative=NEGATIVE, task="image", check_people=False,
                                       seed=int(hashlib.sha1(prompt.encode()).hexdigest()[:8], 16))
    except Exception as e:  # noqa: BLE001
        raise KidsMediaError(f"The picture for scene {i + 1} couldn't be made: {str(e)[:200]}") from e
    p.write_bytes(img.data)
    return p


async def fit_clip(clip: Path, seconds: float, lead: float, out: Path) -> Path:
    """Make an animation last the scene: `lead` seconds holding the first frame (the voice starts a little after the
    scene), a little slow-motion when it's short, then the last frame held."""
    from app.services.media_render import probe, run_ffmpeg

    c = float((await probe(clip)).get("duration") or 0) or 1.0
    body = seconds - lead
    slow = min(1.5, body / c) if body > c else 1.0
    hold = max(0.0, body - c * slow) + 1.0
    vf = (f"setpts={slow:.4f}*PTS," if slow > 1.01 else "") + \
        f"tpad=start_mode=clone:start_duration={lead:.3f}:stop_mode=clone:stop_duration={hold:.3f},fps={FPS}"
    await run_ffmpeg(["-y", "-i", str(clip), "-an", "-vf", vf, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18",
                      str(out)])
    return out


async def narrate(session: AsyncSession, script: list[dict], cast: list[dict], lang: str, work: Path, *, narrator,
                  narrator_voice: str | None) -> list:
    """Every line in its speaker's own voice: the narrator's lines as flowing takes (consecutive narrator scenes in one
    take), each character's line in that character's voice."""
    from app.services import kids_cast, tts

    by_name = {c["name"].lower(): c for c in cast}
    out: list = [None] * len(script)
    i = 0
    while i < len(script):
        who = by_name.get(str(script[i].get("speaker") or "").lower())
        if who is None:
            j = i
            while j < len(script) and by_name.get(str(script[j].get("speaker") or "").lower()) is None:
                j += 1
            sub = work / f"narr_{i:02d}"
            sub.mkdir(parents=True, exist_ok=True)
            got = await tts.synthesize_lines(session, [str(s["text"]) for s in script[i:j]], sub,
                                             voice=narrator_voice or kids_cast.NARRATOR_VOICES.get(lang), custom=narrator)
            out[i:j] = got
            i = j
            continue
        try:
            out[i] = await kids_cast.speak_as(session, who, str(script[i]["text"]), lang, work / f"line_{i:02d}.mp3")
        except tts.TtsError:
            out[i] = None
        i += 1
    return out


async def make_kids_video(session: AsyncSession, post: Post, meta: dict, style) -> MediaAsset:
    from app.services import kids_anim, media, video, voice_clone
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
    motion = meta.get("kids_motion") or "animated"
    if motion == "ai_clips":
        motion = "animated"
    from app.services import kids_cast

    cast = kids_cast.distinct_voices([c for c in ks.get("cast") or [] if isinstance(c, dict) and c.get("name")])
    by_name = {c["name"].lower(): c for c in cast}
    accent = meta.get("kids_accent") or "#ff9f1c"  # a warm, child-friendly colour (not the company's palette)
    tmp = render.tmp_dir("kids-")
    notes: list[str] = []
    try:
        # 1. the sound: a sung track for rhymes and songs (when the song model is there), else every line in its
        # speaker's own voice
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
                clips = await narrate(session, script, cast, lang, tmp, narrator=await voice_clone.choice_for(session, post),
                                      narrator_voice=meta.get("voice"))
            except WaitForNetwork:
                raise
            except Exception as e:  # noqa: BLE001
                raise media.voice_failed(e) from e  # never a children's video without its voice
            if not any(clips):
                raise media.voice_failed(RuntimeError("no voice-over came back"))
        # 2. the timing
        if song is not None:
            total = float((await render.probe(song)).get("duration") or 30.0)
            per = [max(2.5, total / len(script))] * len(script)
        else:
            per = [((c.duration + 0.6) if c else max(3.0, len(str(s["text"]).split()) / 2.2)) for s, c in zip(script, clips)]
        cap = SHORT_MAX_S - 3.5 if short else VIDEO_MAX_S
        if sum(per) > cap:  # keep a Short a Short
            k = cap / sum(per)
            per = [d * k for d in per]
        starts, t = [], 0.0
        for d in per:
            starts.append(t)
            t += d
        # 3. the pictures and the animation, on your computer (all pictures first, then all animation: fewer model
        # swaps on the GPU). The server's render slot is only needed after them.
        visuals: list[tuple[Path, str]] = []
        async with kids_anim.Animator.open(session) as an:
            refs: dict[str, Path] = {}
            if cast and an is not None and an.kit.get("can_compose"):
                cast = await kids_cast.ensure_pictures(session, cast, notes)
                for c in cast:
                    f = await _asset_path(session, c.get("ref_asset_id"))
                    if f is not None:
                        refs[c["name"].lower()] = f
            pictures = [await scene_picture(session, sc, cast, w, h, tmp, i, short=short, an=an, refs=refs, notes=notes)
                        for i, sc in enumerate(script)]
            for i, (sc, pic) in enumerate(zip(script, pictures)):
                vis: tuple[Path, str] = (pic, "image")
                if motion == "animated" and an is not None:
                    speaker = by_name.get(str(sc.get("speaker") or "").lower())
                    try:
                        raw = None
                        if an.kit.get("can_talk") and song is None and speaker is not None and clips[i]:
                            raw = await an.talk(pic, clips[i].path, anim_prompt(sc, talking=True), short,
                                                tmp / f"talk_{i:02d}.mp4")
                            lead = 0.3
                        elif an.kit.get("can_talk") and song is not None and (speaker is not None or sc.get("characters")):
                            part = tmp / f"sing_{i:02d}.wav"
                            await render.run_ffmpeg(["-y", "-ss", f"{max(0.0, starts[i] - 0.2):.3f}", "-t", f"{per[i]:.3f}",
                                                     "-i", str(song), "-ac", "1", "-ar", "16000", str(part)])
                            raw = await an.talk(pic, part, anim_prompt(sc, talking=True, sung=True), short,
                                                tmp / f"talk_{i:02d}.mp4")
                            lead = 0.0
                        else:
                            raw = await an.move(pic, per[i], anim_prompt(sc, talking=False), short, tmp / f"move_{i:02d}.mp4",
                                                max_pieces=1 if short else 2)
                            lead = 0.0
                        vis = (await fit_clip(raw, per[i] + video.XFADE, lead, tmp / f"anim_{i:02d}.mp4"), "video")
                    except Exception as e:  # noqa: BLE001 - the picture still tells the scene
                        notes.append(f"scene {i + 1}: not animated, a moving picture is used ({str(e)[:140]})")
                visuals.append(vis)
            if motion == "animated" and an is None:
                notes.append("ComfyUI isn't reachable: pictures with a camera move are used.")
        scenes: list[video.Scene] = []
        voice_clips: list[tuple[Path, float]] = []
        moves = ("in", "right", "out", "left")
        for i, (s, d) in enumerate(zip(script, per)):
            vis, vkind = visuals[i]
            cap_png = tmp / f"cap_{i:02d}.png"
            speaker = by_name.get(str(s.get("speaker") or "").lower())
            cap_png.write_bytes(await render.render_png(caption_html(str(s["text"]), w, h, short=short, accent=accent,
                                                                     who=speaker["name"] if speaker else None),
                                                        w, h, transparent=True))
            if song is None and clips[i]:
                voice_clips.append((clips[i].path, starts[i] + 0.3))
            scenes.append(video.Scene(duration=d, visual=vis, visual_kind=vkind, overlay=cap_png,
                                      zoom="none" if vkind == "video" else moves[i % len(moves)],
                                      transition="fade" if (i % 2 or vkind == "video") else "smoothleft"))
        t = sum(per)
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
             "animated_scenes": sum(1 for _v, k in visuals if k == "video"),
             "cast": [{"name": c["name"], "voice": c.get("voice_profile") and "custom" or c.get("voice_type"),
                       "pitch": c.get("pitch")} for c in cast],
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
