"""Media evaluator: looks at the finished file itself before anything is published.

The text of a post is already checked (quality pass, reviewer score, similarity). This checks what the text checks
can't see: a video without its voice-over, silent sound, a mostly black picture, a broken or too-short file. A post
whose media fails is held for review instead of being published (see content.build_media and the post.publish job).
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import MediaAsset, Post

log = logging.getLogger(__name__)

SILENT_DB = -50.0          # average loudness below this: the sound is effectively silent
QUIET_STRETCH_S = 4.0      # a pause this long without any sound counts as a gap in the voice-over
MAX_QUIET_SHARE = 0.35     # more of the video than this in such gaps: the voice-over is missing in places
MAX_BLACK_SHARE = 0.30     # more of the picture than this black: something didn't render
MIN_VIDEO_S = 3.0
VOICED_TEMPLATES = ("lesson", "short", "kids")
ARTIFACT_LIMIT = 2.5       # seconds per minute of breaths / pops / hiss between the words: a noisy voice-over


def expects_voice(post: Post, asset: MediaAsset) -> bool:
    """Lesson videos and Shorts are narrated unless the voice-over was turned off for the post."""
    if asset.kind != "video" or (post.meta or {}).get("voiceover") is False:
        return False
    return (asset.meta or {}).get("template") in VOICED_TEMPLATES


async def _ffmpeg_stderr(args: list[str]) -> str:
    from app.services.media_render import ffmpeg_exe
    import asyncio

    proc = await asyncio.create_subprocess_exec(ffmpeg_exe(), "-hide_banner", "-nostats", *args,
                                                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    _, err = await asyncio.wait_for(proc.communicate(), timeout=600)
    return err.decode("utf-8", "replace")


async def check_video(path: Path, *, voice: bool, voice_meta: dict | None = None) -> list[str]:
    """Problems found in a video file (empty list: it's fine)."""
    from app.services.media_render import probe

    problems: list[str] = []
    try:
        info = await probe(path)
    except Exception as e:  # noqa: BLE001
        return [f"the video file can't be read ({str(e)[:120]})"]
    duration = float(info.get("duration") or 0)
    if duration < MIN_VIDEO_S:
        return [f"the video is only {duration:.1f} seconds long"]
    err = await _ffmpeg_stderr(["-i", str(path), "-map", "0:v:0?", "-map", "0:a:0?",
                                "-vf", "blackdetect=d=1.5:pix_th=0.10", "-af",
                                f"volumedetect,silencedetect=noise={SILENT_DB:g}dB:d={QUIET_STRETCH_S:g}",
                                "-f", "null", "-"])
    has_audio = bool(re.search(r"Stream #0:\d+.*Audio:", err))
    black = sum(float(x) for x in re.findall(r"black_duration:\s*([\d.]+)", err))
    if black / duration > MAX_BLACK_SHARE:
        problems.append(f"{black / duration:.0%} of the picture is black")
    if voice:
        vm = voice_meta or {}
        if vm.get("voice_note") or ("voice_provider" in vm and not vm.get("voice_provider")):
            problems.append("the voice-over is missing" + (f" ({vm['voice_note'][:160]})" if vm.get("voice_note") else ""))
        if not has_audio:
            problems.append("the video has no sound track")
        else:
            m = re.search(r"mean_volume:\s*(-?[\d.]+|-inf) dB", err)
            mean = float(m.group(1)) if m and m.group(1) != "-inf" else -200.0
            quiet = sum(float(x) for x in re.findall(r"silence_duration:\s*([\d.]+)", err))
            if mean < SILENT_DB:
                problems.append("the sound is silent (no voice-over can be heard)")
            elif quiet / duration > MAX_QUIET_SHARE:
                problems.append(f"{quiet / duration:.0%} of the video has no sound (the voice-over is missing in places)")
            else:
                noisy = await noise_between_words(path)
                if noisy is not None and noisy > ARTIFACT_LIMIT:
                    problems.append(f"the voice-over has noises between the words (breaths, air, pops or hiss: about "
                                    f"{noisy:.0f} seconds per minute)")
    return sorted(set(problems), key=problems.index)


async def noise_between_words(path: Path) -> float | None:
    """Seconds per minute of breaths, pops and hiss in the voice-over's pauses (speech_noise), or None."""
    import asyncio

    import numpy as np

    from app.services.media_render import ffmpeg_exe
    from app.services.speech_noise import artifact_seconds_per_minute

    try:
        proc = await asyncio.create_subprocess_exec(ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-i", str(path),
                                                    "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-",
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        raw, _ = await asyncio.wait_for(proc.communicate(), timeout=300)
        audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768
        return await asyncio.to_thread(artifact_seconds_per_minute, audio, 16000)
    except Exception as e:  # noqa: BLE001 - the other checks still count
        log.info("noise check failed: %s", e)
        return None


async def check_post(session: AsyncSession, post: Post) -> list[str]:
    """Problems in a post's media files, checked before it's published. Images and text aren't checked here."""
    try:
        from app.services.media import asset_file
    except ImportError:  # the media studio isn't installed: nothing to look at
        return []

    from app.services import step_timing

    await step_timing.say("checking")
    out: list[str] = []
    for mid in post.media_ids or []:
        asset = await session.get(MediaAsset, mid)
        if asset is None or asset.kind != "video":  # a missing asset is reported by the publisher itself
            continue
        path, _ = asset_file(asset)
        if path is None:
            out.append("the video file is missing")
            continue
        try:
            voiced = expects_voice(post, asset)
            found = await check_video(path, voice=voiced, voice_meta=asset.meta or {})
            out += found
            if voiced and not found and not (asset.meta or {}).get("voice_heard_ok"):  # sound fine: what does it say?
                from app.services import speech_match

                p = await speech_match.problem(path, post.meta or {})
                if p:
                    out.append(p)
                elif speech_match.enabled():
                    asset.meta = {**(asset.meta or {}), "voice_heard_ok": True}  # listened once: not again at publishing
        except Exception as e:  # noqa: BLE001 - an evaluator problem never blocks on its own
            log.warning("media check failed for %s: %s", mid, e)
    return out
