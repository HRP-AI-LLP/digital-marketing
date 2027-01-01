"""Short-video pipelines with ffmpeg (imageio-ffmpeg's binary).

build_video(scenes, out, width, height, voice_clips, music):
  1. every scene becomes a silent segment: Ken Burns on stills (zoompan over a supersampled frame, so the
     motion is smooth) or a scaled/cropped/looped clip; its caption overlay PNG fades in on top;
  2. segments are joined with short crossfades (xfade);
  3. voice-over clips are placed at their scene start (adelay); optional music loops underneath and is ducked
     under the voice (sidechaincompress), with fades;
  4. H.264 (yuv420p, high profile) + AAC, `-movflags +faststart`, capped at 60 s (max_seconds: longer for lessons).

Optional: `replicate_generate(...)` creates an AI clip with a configured Replicate video model (paid).
"""

from __future__ import annotations

from app.services.llm import keys as _keys
import asyncio
import logging
import math
import time
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import decrypt_json
from app.models import LlmUsage, ProviderConfig
from app.services.image_gen import http_client
from app.services.llm.catalog import BY_ID
from app.services.media_render import (  # noqa: F401
    RenderError,
    ffmpeg_exe,
    poster_frame,
    probe,
    run_ffmpeg,
)
from app.services.step_timing import timed

log = logging.getLogger("media.video")

MAX_SECONDS = 60.0
XFADE = 0.4
FINAL_PRESET = "veryfast"  # x264 preset for the finished file (medium is ~3x slower for little gain at 1080p social sizes)
SUPERSAMPLE = 1.5  # Ken Burns works on a frame this much larger than the output, for smooth sub-pixel motion


class VideoError(Exception):
    pass


@dataclass
class Scene:
    duration: float
    visual: Path | None = None  # still image or video clip; None = solid brand colour
    visual_kind: str = "image"  # image | video
    overlay: Path | None = None  # full-frame transparent PNG (captions, logo)
    zoom: str = "in"  # Ken Burns direction: in | out | left | right | still (no move, e.g. slides)
    color: str = "#062f59"
    transition: str = "fade"  # xfade into the NEXT scene: fade | smoothleft | slideup | zoomin | hblur | wipeleft | ...


def _even(n: int) -> int:
    return n - n % 2


async def make_segment(scene: Scene, out: Path, width: int, height: int, *, fps: int = 30, tail: float = 0.0,
                       crf: int = 15) -> Path:
    """Render one silent scene segment of `scene.duration + tail` seconds."""
    w, h = _even(width), _even(height)
    dur = max(0.5, scene.duration + tail)
    frames = max(1, round(dur * fps))
    args: list[str] = []
    if scene.visual is not None and scene.visual_kind == "video":
        args += ["-stream_loop", "-1", "-i", str(scene.visual)]
        base = (f"[0:v]scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,crop={w}:{h},"
                f"fps={fps},setsar=1,trim=duration={dur:.3f},setpts=PTS-STARTPTS[bg]")
    elif scene.visual is not None and scene.zoom == "still":  # slides: the picture as it is, no camera move
        args += ["-loop", "1", "-framerate", str(fps), "-i", str(scene.visual)]
        base = (f"[0:v]scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,"
                f"setsar=1,trim=duration={dur:.3f},setpts=PTS-STARTPTS[bg]")
    elif scene.visual is not None:
        args += ["-i", str(scene.visual)]
        # eased Ken Burns (smoothstep), so moves start and settle gently
        e = f"(3*pow(on/{frames},2)-2*pow(on/{frames},3))"
        z = {"in": f"1+0.12*{e}", "out": f"1.12-0.12*{e}"}.get(scene.zoom, "1.10")
        x = {"left": f"(iw-iw/zoom)*(1-{e})", "right": f"(iw-iw/zoom)*{e}"}.get(scene.zoom, "(iw-iw/zoom)/2")
        sw, sh = _even(int(w * SUPERSAMPLE)), _even(int(h * SUPERSAMPLE))
        base = (f"[0:v]scale={sw}:{sh}:force_original_aspect_ratio=increase:flags=lanczos,crop={sw}:{sh},setsar=1,"
                f"zoompan=z='{z}':x='{x}':y='(ih-ih/zoom)/2':d={frames}:s={w}x{h}:fps={fps},"
                f"trim=duration={dur:.3f},setpts=PTS-STARTPTS[bg]")
    else:
        args += ["-f", "lavfi", "-i", f"color=c={scene.color}:s={w}x{h}:r={fps}:d={dur:.3f}"]
        base = "[0:v]setsar=1[bg]"
    if scene.overlay is not None:
        # decode the PNG once and repeat it in memory (re-decoding a 1080x1920 PNG per frame is slow)
        args += ["-i", str(scene.overlay)]
        graph = (f"{base.removesuffix('[bg]')},format=yuv420p[bgy];[1:v]scale={w}:{h},format=yuva420p,loop=loop=-1:size=1:start=0,setpts=N/{fps}/TB,"
                 f"trim=duration={dur:.3f},fade=t=in:st=0.15:d=0.35:alpha=1[ov];"
                 f"[bgy][ov]overlay=0:0:format=yuv420:shortest=1[v]")
    else:
        graph = f"{base};[bg]format=yuv420p[v]"
    args += ["-filter_complex", graph, "-map", "[v]", "-t", f"{dur:.3f}", "-r", str(fps), "-an",
             "-c:v", "libx264", "-preset", "ultrafast", "-crf", str(crf), "-pix_fmt", "yuv420p", str(out)]
    await run_ffmpeg(args, timeout_s=300)
    return out


XFADES = {"fade", "smoothleft", "smoothright", "slideup", "slideleft", "zoomin", "hblur", "wipeleft", "wipeup", "circleopen", "fadeblack", "dissolve"}


def _piece(crf: int = 15) -> list[str]:
    return ["-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", str(crf), "-pix_fmt", "yuv420p"]


async def _join_scenes(segs: list[Path], scenes: list[Scene], xf: float, w: int, h: int, fps: int, work: Path,
                       crf: int = 15) -> Path:
    """The scenes with their transitions as one silent video, built piece by piece so ffmpeg never holds more than
    two short clips at once. (One graph chaining every xfade decodes all scenes together and queues the later scenes'
    frames in memory: several GB for a 40 s 1080x1920 video, which got the job killed.)

    Timeline: scene 0 [0, d0], transition 0→1 (tail of 0 + head of 1, xf s), scene 1 [xf, d1], transition 1→2, ...
    — the same result as the chained xfade."""
    if len(segs) == 1:
        return segs[0]
    piece = _piece(crf)
    pieces: list[Path] = []
    for i, seg in enumerate(segs):
        start, end = (xf if i > 0 else 0.0), scenes[i].duration
        if end - start > 0.04:
            body = work / f"body_{i:02d}.mp4"
            await run_ffmpeg(["-i", str(seg), "-vf", f"trim=start={start:.3f}:end={end:.3f},setpts=PTS-STARTPTS,fps={fps}",
                              *piece, str(body)], timeout_s=300)
            pieces.append(body)
        if i < len(segs) - 1:
            tr = scenes[i].transition if scenes[i].transition in XFADES else "fade"
            t = work / f"tr_{i:02d}.mp4"
            await run_ffmpeg(["-i", str(seg), "-i", str(segs[i + 1]), "-filter_complex",
                              f"[0:v]trim=start={end:.3f}:duration={xf:.3f},setpts=PTS-STARTPTS,fps={fps}[a];"
                              f"[1:v]trim=duration={xf:.3f},setpts=PTS-STARTPTS,fps={fps}[b];"
                              f"[a][b]xfade=transition={tr}:duration={xf:.3f}:offset=0,format=yuv420p[v]",
                              "-map", "[v]", "-t", f"{xf:.3f}", *piece, str(t)], timeout_s=300)
            pieces.append(t)
        if i > 0:  # /tmp is memory on Cloud Run: drop each segment once both of its pieces exist
            segs[i - 1].unlink(missing_ok=True)
    lst = work / "pieces.txt"
    lst.write_text("".join(f"file '{p.as_posix()}'\n" for p in pieces))
    joined = work / "joined.mp4"
    # same encoder settings for every piece, so they join without re-encoding
    await run_ffmpeg(["-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(joined)], timeout_s=600)
    for p in [*pieces, segs[-1]]:
        p.unlink(missing_ok=True)
    return joined


def _calm_inputs(args: list[str]) -> list[str]:
    """ffmpeg arguments with a bigger queue before every input and one filter thread: an ffmpeg run with several
    inputs read at different speeds could otherwise freeze partway (seen on the laptop: the frame count stopped)."""
    out: list[str] = []
    for a in args:
        if a == "-i":
            out += ["-thread_queue_size", "4096"]
        out.append(a)
    return ["-filter_complex_threads", "1", *out]


async def _mix_audio(work: Path, total: float, voice_clips: list[tuple[Path, float]] | None, music: Path | None,
                     music_volume: float) -> Path:
    """The video's whole sound track as one WAV of exactly `total` seconds: voice lines at their start times, the
    music looped just long enough, faded and ducked under the voice (or silence when there's neither)."""
    out = work / "mix.wav"
    clips = [(p, st) for p, st in (voice_clips or []) if p and Path(p).exists() and st < total]
    args: list[str] = []
    parts: list[str] = []
    for p, _ in clips:
        args += ["-i", str(p)]
    labels = []
    for k, (_, st) in enumerate(clips):
        ms = int(st * 1000)
        parts.append(f"[{k}:a]aformat=sample_rates=44100:channel_layouts=stereo,adelay={ms}|{ms}[vo{k}]")
        labels.append(f"[vo{k}]")
    has_voice = bool(labels)
    if has_voice:
        if len(labels) == 1:
            parts.append(f"{labels[0]}apad,atrim=0:{total:.3f}[voice]")
        else:
            parts.append(f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0:dropout_transition=0,apad,"
                         f"atrim=0:{total:.3f}[voice]")
    mi = len(clips)
    if music is not None and Path(music).exists():
        try:
            mdur = float((await probe(music)).get("duration") or 0)
        except Exception:  # noqa: BLE001
            mdur = 0.0
        loops = max(0, math.ceil(total / mdur)) if mdur > 1 else 60  # never an endless loop
        args += ["-stream_loop", str(loops), "-i", str(music)]
        fade_out = max(0.0, total - 1.5)
        parts.append(f"[{mi}:a]aformat=sample_rates=44100:channel_layouts=stereo,atrim=0:{total:.3f},asetpts=PTS-STARTPTS,"
                     f"volume={music_volume:.2f},afade=t=in:st=0:d=1,afade=t=out:st={fade_out:.3f}:d=1.5[mus]")
        if has_voice:
            parts.append("[voice]asplit=2[vmain][vkey]")
            parts.append("[mus][vkey]sidechaincompress=threshold=0.03:ratio=12:attack=20:release=400:makeup=1[duck]")
            parts.append("[vmain][duck]amix=inputs=2:normalize=0:duration=first[aout]")
        else:
            parts.append("[mus]apad,atrim=0:" + f"{total:.3f}" + "[aout]")
    elif has_voice:
        parts.append("[voice]anull[aout]")
    else:
        args += ["-f", "lavfi", "-t", f"{total:.3f}", "-i", "anullsrc=r=44100:cl=stereo"]
        parts.append(f"[{mi}:a]anull[aout]")
    args += ["-filter_complex", ";".join(parts), "-map", "[aout]", "-t", f"{total:.3f}",
             "-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2", str(out)]
    await run_ffmpeg(_calm_inputs(args), timeout_s=600)
    return out


async def _complete_output(out: Path, expected: float) -> bool:
    """The finished file exists, plays to (almost) its full length and has sound."""
    try:
        if not out.exists() or out.stat().st_size < 10_000:
            return False
        info = await probe(out)
    except Exception:  # noqa: BLE001
        return False
    return bool(info.get("has_video") and info.get("has_audio") and float(info.get("duration") or 0) >= expected - 0.6)


async def build_video(scenes: list[Scene], out: Path, width: int, height: int, *, work: Path,
                      voice_clips: list[tuple[Path, float]] | None = None, music: Path | None = None,
                      fps: int = 30, xfade: float = XFADE, music_volume: float = 0.32, overlay_video: Path | None = None,
                      overlay_until: float | None = None, progress_color: str | None = None,
                      max_seconds: float = MAX_SECONDS, crf: int = 19, piece_crf: int = 15) -> dict:
    """Compose scenes + audio into a finished MP4. Returns {duration, width, height}.
    (Takes the server's render slot first, if the build hasn't yet: media_render.need_heavy.)

    overlay_video: a full-frame track with alpha (captions, subtitles, progress bar) laid over the scenes from t=0
    until `overlay_until` seconds (the end card stays clean)."""
    from app.services.media_render import need_heavy

    await need_heavy()
    if not scenes:
        raise VideoError("A video needs at least one scene.")
    w, h = _even(width), _even(height)
    # cap the total length
    total, kept = 0.0, []
    for s in scenes:
        if total >= max_seconds:
            break
        s.duration = min(s.duration, max_seconds - total)
        if s.duration < 0.5:
            break
        kept.append(s)
        total += s.duration
    scenes = kept
    xf = xfade if len(scenes) > 1 else 0.0
    segs: list[Path] = []
    for i, s in enumerate(scenes):
        seg = work / f"seg_{i:02d}.mp4"
        await make_segment(s, seg, w, h, fps=fps, tail=xf if i < len(scenes) - 1 else 0.0, crf=piece_crf)
        segs.append(seg)
    total = sum(s.duration for s in scenes)

    base = await _join_scenes(segs, scenes, xf, w, h, fps, work, crf=piece_crf)
    args: list[str] = ["-i", str(base)]
    parts: list[str] = ["[0:v]null[vbase]"]
    n = 1
    if overlay_video is not None and Path(overlay_video).exists():
        if str(overlay_video).endswith(".ffconcat"):
            args += ["-f", "concat", "-safe", "0", "-i", str(overlay_video)]
        else:
            args += ["-i", str(overlay_video)]
        until = overlay_until if overlay_until is not None else total
        parts.append(f"[{n}:v]fps={fps},format=yuva420p,setpts=PTS-STARTPTS[ovl]")
        parts.append(f"[vbase][ovl]overlay=0:0:eof_action=pass:enable='lt(t,{until:.3f})':format=auto[vov]")
        n += 1
    else:
        parts.append("[vbase]null[vov]")
    if progress_color:  # progress bar along the top edge, drawn per frame by ffmpeg
        bh = max(4, round(min(w, h) / 135))
        until = overlay_until if overlay_until is not None else total
        args += ["-f", "lavfi", "-i", f"color=c={progress_color}:s={w}x{bh}:r={fps}:d={total:.3f}"]
        parts.append(f"[{n}:v]format=yuv420p[pbar]")
        parts.append(f"[vov][pbar]overlay=x='-W+W*min(t/{until:.3f}\\,1)':y=0:enable='lt(t,{until:.3f})',format=yuv420p[vout]")
        n += 1
    else:
        parts.append("[vov]format=yuv420p[vout]")
    # The audio (every voice line at its time, the music looped just long enough and ducked under the voice) is mixed
    # in its own short ffmpeg run into one file; the video run then has a single ready audio input. One run with all
    # of these inputs at once sometimes froze partway on the laptop's ffmpeg (Windows), whichever encoder it used.
    mixed = await _mix_audio(work, total, voice_clips, music, music_volume)
    args += ["-i", str(mixed)]
    parts_v = ";".join(parts)
    args += ["-filter_complex", parts_v, "-map", "[vout]", "-map", f"{n}:a",
             "-c:v", "libx264", "-preset", FINAL_PRESET, "-crf", str(crf), "-maxrate", "12M", "-bufsize", "24M",
             "-profile:v", "high", "-level:v", "4.2", "-pix_fmt", "yuv420p",
             "-r", str(fps), "-g", str(fps * 2), "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2",
             "-t", f"{min(total, max_seconds):.3f}", "-movflags", "+faststart", str(out)]
    try:
        await run_ffmpeg(_calm_inputs(args), timeout_s=1800 if total > 120 else 600)
    except Exception as e:
        # ffmpeg that hangs after writing the whole file (seen on Windows) is stopped; a complete file is still good
        done = await _complete_output(out, min(total, max_seconds))
        if not done:
            raise
        log.warning("ffmpeg had to be stopped after finishing the video; the file is complete, so it's used: %s", str(e)[:160])
    info = await probe(out)
    return {"duration": info.get("duration") or total, "width": info.get("width") or w, "height": info.get("height") or h,
            "has_audio": info.get("has_audio")}


async def fit_clip(src: Path, out: Path, width: int, height: int, max_seconds: float = MAX_SECONDS) -> Path:
    """Scale/crop any clip to width x height H.264/AAC (used for uploads that need a platform format)."""
    w, h = _even(width), _even(height)
    await run_ffmpeg(["-i", str(src), "-t", f"{max_seconds:.2f}",
                      "-vf", f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1,format=yuv420p",
                      "-c:v", "libx264", "-preset", "medium", "-crf", "21", "-c:a", "aac", "-b:a", "160k",
                      "-movflags", "+faststart", str(out)])
    return out


# ----------------------------------------------------------------------------- AI video (optional, paid)
def _usable(c: ProviderConfig) -> bool:
    """A video integration that can work: a local one (ComfyUI) needs its address, a cloud one its key."""
    spec = BY_ID.get(c.provider)
    if spec and spec.style == "comfyui":
        return bool(c.base_url or spec.base_url)
    return bool(decrypt_json(c.secrets_enc).get("api_key"))


async def video_provider(session: AsyncSession) -> ProviderConfig | None:
    q = select(ProviderConfig).where(ProviderConfig.kind == "video", ProviderConfig.enabled.is_(True)).order_by(ProviderConfig.created_at)
    for c in (await session.scalars(q)).all():
        if _usable(c):
            return c
    return None


async def video_chain(session: AsyncSession) -> list[tuple[ProviderConfig, str]]:
    """'video' route first (in order), then any other enabled video integration with a key."""
    import uuid as _uuid

    from app.models import TaskRoute

    q = select(ProviderConfig).where(ProviderConfig.kind == "video", ProviderConfig.enabled.is_(True)).order_by(ProviderConfig.created_at)
    cfgs = [c for c in (await session.scalars(q)).all() if _usable(c)]
    by_id = {c.id: c for c in cfgs}
    chain: list[tuple[ProviderConfig, str]] = []
    route = await session.scalar(select(TaskRoute).where(TaskRoute.task == "video"))
    for st in (route.chain if route else []) or []:
        try:
            cfg = by_id.get(_uuid.UUID(str(st.get("provider_id"))))
        except ValueError:
            cfg = None
        if cfg and st.get("model"):
            chain.append((cfg, st["model"]))
    for c in cfgs:
        spec = BY_ID.get(c.provider)
        m = (c.settings or {}).get("default_model") or (spec.examples[0] if spec and spec.examples else "")
        if (c, m) not in chain:
            chain.append((c, m))
    return chain


@timed("AI clips")
async def replicate_generate(session: AsyncSession, prompt: str, out: Path, *, aspect_ratio: str = "9:16",
                             timeout_s: float = 900, poll_s: float = 5) -> Path:
    """AI clip from the first video model that works; falls back along the chain on limits or errors."""
    from app.services.llm import health
    from app.services.llm.router import over_budget

    chain, _ = await health.order_chain(session, await video_chain(session))
    if not chain:
        raise VideoError("No AI video provider is set up.")
    from app.services import step_cache

    ck = step_cache.key("clip", prompt, aspect_ratio)
    if await step_cache.get(session, ck, "mp4", out):  # made in an earlier, stopped run: not made (or paid) twice
        return out
    errors: list[str] = []
    for cfg, model in chain:
        if await over_budget(session, cfg):
            errors.append(f"{cfg.name}: monthly budget reached")
            continue
        try:
            spec = BY_ID.get(cfg.provider)
            one = _comfy_one if spec and spec.style == "comfyui" else _replicate_one
            result = await one(session, cfg, model, prompt, out, aspect_ratio=aspect_ratio,
                               timeout_s=timeout_s, poll_s=poll_s)
        except Exception as e:  # noqa: BLE001
            v = await health.record_failure(cfg, model, e)
            errors.append(f"{cfg.name} ({model}): {(v.reason + '. ') if v.reason else ''}{str(e)[:200]}")
            continue
        await health.record_success(cfg, model)
        await step_cache.put(session, ck, "mp4", result)
        return result
    raise VideoError("All AI video providers failed. " + " | ".join(errors))


async def _replicate_one(session: AsyncSession, cfg: ProviderConfig, model: str, prompt: str, out: Path, *,
                         aspect_ratio: str, timeout_s: float, poll_s: float) -> Path:
    key = _keys.secrets_of(cfg).get("api_key")
    spec = BY_ID.get(cfg.provider)
    base = (cfg.base_url or (spec.base_url if spec else "")).rstrip("/")
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    t0 = time.perf_counter()
    ok, err = False, None
    try:
        async with http_client(60) as http:
            inp = {"prompt": prompt[:2000], "aspect_ratio": aspect_ratio, **((cfg.settings or {}).get("input") or {})}
            r = await http.post(f"{base}/models/{model}/predictions", json={"input": inp}, headers=headers)
            if r.status_code >= 400:
                raise VideoError(f"Replicate: {r.status_code} {r.text[:300]}")
            pred = r.json()
            deadline = time.monotonic() + timeout_s
            while pred.get("status") not in ("succeeded", "failed", "canceled"):
                if time.monotonic() > deadline:
                    raise VideoError("Replicate: timed out waiting for the video.")
                await asyncio.sleep(poll_s)
                url = (pred.get("urls") or {}).get("get") or f"{base}/predictions/{pred.get('id')}"
                pr = await http.get(url, headers=headers)
                if pr.status_code >= 400:
                    raise VideoError(f"Replicate: {pr.status_code} {pr.text[:300]}")
                pred = pr.json()
            if pred.get("status") != "succeeded":
                raise VideoError(f"Replicate: {pred.get('status')} — {str(pred.get('error'))[:300]}")
            output = pred.get("output")
            link = output[0] if isinstance(output, list) and output else output
            if not isinstance(link, str):
                raise VideoError("Replicate returned no video.")
            dr = await http.get(link)
            if dr.status_code >= 400:
                raise VideoError(f"Download failed: {dr.status_code}")
            out.write_bytes(dr.content)
        ok = True
        return out
    except Exception as e:
        err = str(e)[:1000]
        raise
    finally:
        from app.services.llm import pricing

        price = pricing.cost(cfg.provider, cfg.settings or {}, model or "", "video", units=1).cost
        session.add(LlmUsage(organization_id=cfg.organization_id, provider_id=cfg.id, provider=cfg.provider, model=model or "-",
                             task="video", kind="video", units=1 if ok else 0, cost_usd=price if ok else 0, ok=ok, error=err,
                             latency_ms=int((time.perf_counter() - t0) * 1000)))


# ----------------------------------------------------------------------------- AI video on your computer (ComfyUI)
VIDEO_HINTS = ("wan", "ltx", "hunyuan", "mochi", "cosmos")


def comfy_video_models(unets: list[str]) -> list[str]:
    """Video models among ComfyUI's diffusion models, the ones the built-in workflow supports first."""
    vids = [u for u in unets if any(h in u.lower() for h in VIDEO_HINTS)]
    return sorted(vids, key=lambda u: (not ("wan" in u.lower() and ("t2v" in u.lower() or "ti2v" in u.lower())), u))


def comfy_video_workflow(opts: dict[str, list[str]], model: str | None, prompt: str, negative: str, portrait: bool,
                         seed: int) -> dict:
    """Ready-made text-to-video workflows (ComfyUI's own templates), so nothing has to be pasted:
    - Wan 2.2 TI2V 5B (wan2.2_ti2v_5B…, with wan2.2_vae): 1280x704, 5 s at 24 fps;
    - Wan 2.1 T2V 1.3B or 14B (wan2.1_t2v…, with wan_2.1_vae): 832x480, about 3 s at 16 fps, fits an 8 GB GPU.
    Both use the umt5_xxl text encoder. Saved as WebM."""
    unets, clips, vaes = opts.get("UNETLoader") or [], opts.get("CLIPLoader") or [], opts.get("VAELoader") or []
    vids = comfy_video_models(unets)
    pick = model if model in unets else (vids[0] if vids else None)
    if not pick or "wan" not in pick.lower():
        raise VideoError("ComfyUI has no Wan video model yet. Download wan2.1_t2v_1.3B_fp16.safetensors (or "
                         "wan2.2_ti2v_5B_fp16.safetensors) into ComfyUI/models/diffusion_models, or paste your own video "
                         "workflow (Workflow → Export (API)) in the integration.")
    clip = next((c for c in clips if "umt5" in c.lower()), None)
    v22 = "2.2" in pick or "2_2" in pick or "ti2v" in pick.lower()
    vae = next((v for v in vaes if ("2.2" in v or "2_2" in v) == v22 and "wan" in v.lower()), None)
    if not clip or not vae:
        raise VideoError("ComfyUI: Wan needs the text encoder umt5_xxl_fp8_e4m3fn_scaled.safetensors (models/"
                         f"text_encoders) and the VAE {'wan2.2_vae' if v22 else 'wan_2.1_vae'}.safetensors (models/vae).")
    w, h = (1280, 704) if v22 else (832, 480)
    if portrait:
        w, h = h, w
    neg = negative or ("blurry, low quality, distorted, deformed, text, watermark, subtitles, static, worst quality, "
                       "extra fingers, messy background")
    wf = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": pick, "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": clip, "type": "wan", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": vae}},
        "4": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["1", 0], "shift": 8.0}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": prompt}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": neg}},
        "8": {"class_type": "KSampler", "inputs": {"model": ["4", 0], "positive": ["5", 0], "negative": ["6", 0],
                                                 "latent_image": ["7", 0], "seed": seed, "steps": 20 if v22 else 30,
                                                 "cfg": 5.0 if v22 else 6.0, "sampler_name": "uni_pc",
                                                 "scheduler": "simple", "denoise": 1.0}},
        "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["3", 0]}},
        "10": {"class_type": "SaveWEBM", "inputs": {"images": ["9", 0], "filename_prefix": "hrp-studio-video",
                                                    "codec": "vp9", "fps": 24.0 if v22 else 16.0, "crf": 24.0}},
    }
    wf["7"] = ({"class_type": "Wan22ImageToVideoLatent", "inputs": {"vae": ["3", 0], "width": w, "height": h,
                                                                   "length": 121, "batch_size": 1}} if v22 else
               {"class_type": "EmptyHunyuanLatentVideo", "inputs": {"width": w, "height": h, "length": 49,
                                                                    "batch_size": 1}})
    return wf


async def _comfy_one(session: AsyncSession, cfg: ProviderConfig, model: str, prompt: str, out: Path, *,
                     aspect_ratio: str, timeout_s: float, poll_s: float) -> Path:
    """A clip from ComfyUI on your computer (free; one at a time on the GPU, shared with image generation)."""
    import json as _json
    import random
    import uuid as _uuid

    from app.services.image_gen import LOCAL_GPU_LOCK, _comfy_options, _comfy_reachable, comfy_workflow
    from app.services.llm.discovery import access_headers

    spec = BY_ID.get(cfg.provider)
    base = (cfg.base_url or (spec.base_url if spec else "")).rstrip("/")
    try:
        _comfy_reachable(base)
    except Exception as e:  # noqa: BLE001
        raise VideoError(str(e)) from e
    raw = _keys.secrets_of(cfg).get("workflow_json") or (cfg.settings or {}).get("workflow_json") or ""
    portrait = aspect_ratio == "9:16"
    seed = random.randint(1, 2**31)
    t0 = time.perf_counter()
    ok, err = False, None
    try:
        async with LOCAL_GPU_LOCK, http_client(60, headers=access_headers(cfg)) as http:
            from app.services import local_gpu

            local_gpu.remember("comfy", base, access_headers(cfg))
            await local_gpu.switch_to("comfy", session)
            if raw.strip():
                wf = comfy_workflow(raw, prompt, "", 480 if portrait else 832, 832 if portrait else 480, seed)
            else:
                wf = comfy_video_workflow(await _comfy_options(http, base), model or (cfg.settings or {}).get("default_model"),
                                          prompt, "", portrait, seed)
            r = await http.post(f"{base}/prompt", json={"prompt": wf, "client_id": _uuid.uuid4().hex})
            if r.status_code >= 400:
                from app.services.llm.discovery import readable_error

                raise VideoError(f"{cfg.name}: " + (readable_error(r.status_code, r.text, f"{base}/prompt")
                                                    or f"{r.status_code} {r.text[:300]}"))
            pid = r.json().get("prompt_id")
            deadline = time.monotonic() + float((cfg.settings or {}).get("timeout_s") or timeout_s)
            while time.monotonic() < deadline:
                await asyncio.sleep(max(poll_s, 3))
                hr = await http.get(f"{base}/history/{pid}")
                entry = (hr.json() or {}).get(pid) if hr.is_success else None
                if not entry:
                    continue
                st = entry.get("status") or {}
                if st.get("status_str") == "error":
                    raise VideoError(f"{cfg.name}: the workflow failed ({_json.dumps(st.get('messages'))[:300]})")
                for node_out in (entry.get("outputs") or {}).values():
                    for f in (node_out.get("videos") or node_out.get("gifs") or node_out.get("images") or []):
                        name = str(f.get("filename") or "")
                        if not name.lower().endswith((".webm", ".mp4", ".gif", ".webp", ".mov")):
                            continue
                        vr = await http.get(f"{base}/view", params={"filename": name, "subfolder": f.get("subfolder", ""),
                                                                    "type": f.get("type", "output")})
                        if vr.status_code >= 400:
                            raise VideoError(f"{cfg.name}: couldn't download the clip ({vr.status_code})")
                        raw_clip = out.with_suffix(Path(name).suffix)
                        raw_clip.write_bytes(vr.content)
                        if raw_clip.suffix.lower() == ".webp":
                            raise VideoError(f"{cfg.name}: the workflow saves animated WebP, which can't be converted: "
                                             "use SaveWEBM or Video Combine (mp4) in it.")
                        await run_ffmpeg(["-i", str(raw_clip), "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                                          "-movflags", "+faststart", str(out)])
                        if (cfg.settings or {}).get("free_after_each"):
                            from app.services.image_gen import comfy_free

                            await comfy_free(http, base)
                        ok = True
                        return out
                if st.get("completed"):
                    raise VideoError(f"{cfg.name}: the workflow finished without a video (add SaveWEBM or Video Combine).")
            raise VideoError(f"{cfg.name}: timed out waiting for the clip (is the computer awake?)")
    except VideoError as e:
        err = str(e)[:1000]
        raise
    except Exception as e:  # noqa: BLE001
        err = str(e)[:1000]
        raise VideoError(f"{cfg.name}: {e}") from e
    finally:
        session.add(LlmUsage(organization_id=cfg.organization_id, provider_id=cfg.id, provider=cfg.provider,
                             model=model or "-", task="video", kind="video", units=1 if ok else 0, cost_usd=0, ok=ok,
                             error=err, latency_ms=int((time.perf_counter() - t0) * 1000)))


from app.api.integrations import tester  # noqa: E402


@tester("comfyui_video")
async def _test_comfyui_video(cfg: ProviderConfig) -> str:
    from app.services.image_gen import _comfy_options, _comfy_reachable
    from app.services.llm.discovery import access_headers

    spec = BY_ID.get(cfg.provider)
    base = (cfg.base_url or (spec.base_url if spec else "")).rstrip("/")
    try:
        _comfy_reachable(base)
    except Exception as e:  # noqa: BLE001
        raise VideoError(str(e)) from e
    async with http_client(15, headers=access_headers(cfg)) as http:
        r = await http.get(f"{base}/system_stats")
        if r.status_code >= 400:
            from app.services.llm.discovery import readable_error

            raise VideoError(readable_error(r.status_code, r.text, f"{base}/system_stats") or f"{r.status_code} {r.text[:200]}")
        dev = ((r.json().get("devices") or [{}])[0]).get("name", "unknown device")
        raw = _keys.secrets_of(cfg).get("workflow_json") or ""
        if raw.strip():
            return f"Connected to ComfyUI on {dev}. AI clips use your pasted workflow (free, on your computer)."
        wf = comfy_video_workflow(await _comfy_options(http, base), (cfg.settings or {}).get("default_model"), "test", "",
                                  True, 1)
    return (f"Connected to ComfyUI on {dev}. AI clips use {wf['1']['inputs']['unet_name']} (free, on your computer; "
            "a few minutes per clip). Turn on 'AI video clips' for a video to use it.")


@tester("replicate")
async def _test_replicate(cfg: ProviderConfig) -> str:
    key = _keys.secrets_of(cfg).get("api_key")
    if not key:
        raise VideoError("Add the API token.")
    spec = BY_ID.get(cfg.provider)
    base = (cfg.base_url or (spec.base_url if spec else "")).rstrip("/")
    async with http_client(20) as http:
        r = await http.get(f"{base}/account", headers={"Authorization": f"Bearer {key}"})
        if r.status_code >= 400:
            raise VideoError(f"{r.status_code} {r.text[:200]}")
        user = r.json().get("username")
    model = (cfg.settings or {}).get("default_model") or "minimax/video-01"
    return f"Signed in as {user}. AI clips will use {model} (paid per clip)."
