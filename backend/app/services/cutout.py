"""Cut a kids character out of its plain background: a transparent PNG for a picture, a transparent video (WebM VP9
with alpha; ProRes 4444 .mov if this ffmpeg has no VP9) for a clip, so it can be laid over any scene.

Uses rembg (installed by start.ps1) with the isnet-anime model, made for cartoon characters. It runs on the processor,
a frame at a time (about a second a frame), in a thread so the studio keeps working. Without rembg, `available()` is
False and the pack keeps the plain-background versions.
"""
from __future__ import annotations

import asyncio
import io
import logging
import threading
from pathlib import Path

log = logging.getLogger(__name__)

MODEL = "isnet-anime"
_session = None
_lock = threading.Lock()


class CutoutError(Exception):
    pass


def available() -> bool:
    try:
        import rembg  # noqa: F401
    except Exception:  # noqa: BLE001 - not installed, or no onnxruntime
        return False
    return True


def _sess():
    global _session
    with _lock:
        if _session is None:
            import os

            from rembg import new_session

            try:  # half the processor: videos are still being rendered beside it
                import onnxruntime as ort

                opts = ort.SessionOptions()
                opts.intra_op_num_threads = max(1, (os.cpu_count() or 2) // 2)
                _session = new_session(MODEL, sess_opts=opts)
            except TypeError:  # an older rembg without sess_opts
                _session = new_session(MODEL)
        return _session


def cut_png(data: bytes) -> bytes:
    """A picture (any format) → the character alone on transparency (PNG), edges softened."""
    from PIL import Image
    from rembg import remove

    out = remove(Image.open(io.BytesIO(data)).convert("RGB"), session=_sess(), post_process_mask=True)
    buf = io.BytesIO()
    out.save(buf, "PNG")
    return buf.getvalue()


async def cut_image(data: bytes) -> bytes:
    return await asyncio.to_thread(cut_png, data)


async def cut_video(clip: Path, out_dir: Path, *, audio: Path | None = None) -> Path:
    """A clip → a transparent video next to it (clip.webm, or clip.mov). Keeps the clip's frame rate and its sound."""
    from app.services.media_render import probe, run_ffmpeg

    frames = out_dir / f"{clip.stem}_frames"
    cut = out_dir / f"{clip.stem}_cut"
    frames.mkdir(parents=True, exist_ok=True)
    cut.mkdir(parents=True, exist_ok=True)
    info = await probe(clip)
    fps = float(info.get("fps") or 0) or 24.0
    await run_ffmpeg(["-y", "-i", str(clip), "-vsync", "0", str(frames / "f_%05d.png")])
    names = sorted(p.name for p in frames.glob("f_*.png"))
    if not names:
        raise CutoutError("the clip has no frames")

    def work() -> None:
        for n in names:
            (cut / n).write_bytes(cut_png((frames / n).read_bytes()))

    await asyncio.to_thread(work)
    src = ["-framerate", f"{fps:g}", "-i", str(cut / "f_%05d.png")]
    snd = ["-i", str(audio)] if audio else []
    webm = out_dir / f"{clip.stem}.webm"
    try:
        await run_ffmpeg(["-y", *src, *snd, "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-b:v", "0", "-crf", "30",
                          "-auto-alt-ref", "0", "-row-mt", "1", *(["-c:a", "libopus", "-shortest"] if audio else []),
                          str(webm)])
        return webm
    except Exception as e:  # noqa: BLE001 - an ffmpeg without VP9: ProRes 4444 keeps the transparency too
        log.info("VP9 with transparency failed (%s); using ProRes 4444", e)
    mov = out_dir / f"{clip.stem}.mov"
    await run_ffmpeg(["-y", *src, *snd, "-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le",
                      *(["-c:a", "aac", "-shortest"] if audio else []), str(mov)])
    return mov
