"""Headless Chromium renderer (Playwright) + ffmpeg encoders.

- One browser per process, launched lazily under a lock and relaunched if it dies or the event loop changes.
- `render_png(html, w, h)` renders at exactly w x h (device scale 1).
- `render_video(html, w, h, duration, fps, out)` pauses every CSS animation and seeks it frame by frame
  (deterministic output), piping JPEG frames into ffmpeg -> H.264 MP4 (yuv420p, faststart).
- `mp4_to_gif(...)` makes a palette-optimised GIF under a size cap.

Chromium: settings.playwright_chromium_path, else /opt/pw-browsers/chromium-*/chrome-linux/chrome when present
(dev container), else Playwright's own download (`python -m playwright install chromium`).
"""

from __future__ import annotations

import asyncio
import base64
import glob
import io
import logging
import os
import re
import time
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path

from app.core.config import get_settings
from app.services.step_timing import timed

log = logging.getLogger("media.render")

MAX_PAGES = 3  # concurrent pages per process
# WebGL for the 3D scenes: use the GPU when there is one, otherwise ANGLE's SwiftShader software rasteriser
# (works headless on servers without a GPU; measured ~250 ms per 540x960 frame on 2 vCPUs).
GL_ARGS = ["--ignore-gpu-blocklist", "--enable-unsafe-swiftshader", "--enable-webgl"]
JPEG_Q = 92


class RenderError(Exception):
    pass


# ----------------------------------------------------------------------------- browser lifecycle
_state: dict = {"loop": None, "pw": None, "browser": None, "lock": None, "sem": None}


def chromium_path() -> str | None:
    p = (get_settings().playwright_chromium_path or "").strip()
    if p and Path(p).exists():
        return p
    for pattern in ("/opt/pw-browsers/chromium-*/chrome-linux/chrome", "/opt/pw-browsers/chromium-*/chrome-linux64/chrome"):
        found = sorted(glob.glob(pattern))
        if found:
            return found[-1]
    return None


def _kill_driver(st: dict) -> None:
    """Hard-stop a Playwright driver started on another (possibly closed) event loop; Chromium exits with it."""
    try:
        proc = st["pw"]._connection._transport._proc  # noqa: SLF001 - no public API for this
        if proc.returncode is None:
            proc.kill()
    except Exception:  # noqa: BLE001
        pass


def _loop_state() -> dict:
    loop = asyncio.get_running_loop()
    if _state["loop"] is not loop:
        if _state.get("pw") is not None:
            _kill_driver(_state)
        _state.update(loop=loop, pw=None, browser=None, lock=asyncio.Lock(), sem=asyncio.Semaphore(MAX_PAGES))
    return _state


async def get_browser():
    st = _loop_state()
    async with st["lock"]:
        b = st["browser"]
        if b is not None and b.is_connected():
            return b
        try:
            from playwright.async_api import async_playwright
        except ImportError as e:  # pragma: no cover
            raise RenderError("Playwright isn't installed. Run: pip install playwright") from e
        args = ["--force-color-profile=srgb", "--font-render-hinting=none", "--disable-dev-shm-usage",
                "--hide-scrollbars", "--disable-lcd-text", *GL_ARGS]
        exe = chromium_path()
        try:
            if st["pw"] is None:
                st["pw"] = await async_playwright().start()
            st["browser"] = await st["pw"].chromium.launch(executable_path=exe, args=args, headless=True)
        except NotImplementedError as e:
            raise RenderError("The renderer needs an event loop with subprocess support. On Windows, start the API "
                              "without --reload (the default Proactor loop works).") from e
        except Exception as e:  # noqa: BLE001
            raise RenderError(
                "Couldn't start the image renderer (Chromium). Run `python -m playwright install chromium` once, "
                f"or set PLAYWRIGHT_CHROMIUM_PATH. Details: {str(e).splitlines()[0][:300]}"
            ) from e
        log.info("chromium started (%s)", exe or "playwright default")
        return st["browser"]


async def shutdown() -> None:
    """Close the browser. From a different event loop than the one that started it, the driver is killed."""
    st = _state
    if st.get("pw") is not None and st.get("loop") is not asyncio.get_running_loop():
        _kill_driver(st)
        st.update(browser=None, pw=None, loop=None)
        return
    for what, fn in (("browser", lambda: st["browser"].close()), ("pw", lambda: st["pw"].stop())):
        if st.get(what) is None:
            continue
        try:
            await asyncio.wait_for(fn(), timeout=10)
        except Exception as e:  # noqa: BLE001
            log.info("renderer shutdown (%s): %s", what, e)
    st.update(browser=None, pw=None)


@asynccontextmanager
async def _page(width: int, height: int, assets: dict[str, tuple[bytes, str]] | None = None):
    """A fresh offline page. `assets`: {url: (bytes, mime)} served from memory (3D models); every other
    request is refused, so templates can never pull anything from a CDN or the network."""
    st = _loop_state()
    async with st["sem"]:
        browser = await get_browser()
        ctx = await browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=1,
                                        java_script_enabled=True, offline=True)
        try:
            page = await ctx.new_page()
            if assets:
                async def handle(route):
                    hit = assets.get(route.request.url)
                    if hit:
                        await route.fulfill(body=hit[0], content_type=hit[1], headers={"Access-Control-Allow-Origin": "*"})
                    else:
                        await route.abort()
                await page.route("**/*", handle)
            yield page
        finally:
            await ctx.close()


async def _load(page, html: str, timeout_s: float) -> None:
    await page.set_content(html, wait_until="load", timeout=timeout_s * 1000)
    try:
        await page.wait_for_function("document.body && document.body.getAttribute('data-ready')==='1'",
                                     timeout=min(30000, timeout_s * 1000))
    except Exception:  # noqa: BLE001 - custom HTML without the runtime: render as is
        pass


async def _seek_still(page) -> None:
    await page.evaluate("() => { if (window.__seek) window.__seek(window.__stillTime || 0);"
                        " document.getAnimations().forEach(a => { try { a.finish(); } catch (e) { a.pause(); } }); }")


async def page_error(page) -> str | None:
    return await page.evaluate("() => window.__glError || window.__runtimeError || null")


async def _shot(page, **kw) -> bytes:
    """page.screenshot, tried up to 3 times: Chromium sometimes answers "Unable to capture screenshot" when its
    compositor is busy (heavy scenes, a loaded machine); a moment later the same capture works."""
    for attempt in range(3):
        try:
            return await page.screenshot(**kw)
        except Exception as e:  # noqa: BLE001
            if "Unable to capture screenshot" not in str(e) or attempt == 2:
                raise
            await page.wait_for_timeout(600 * (attempt + 1))
    raise RenderError("Couldn't capture the frame.")


def _check_size(width: int, height: int) -> None:
    if not (16 <= width <= 4096 and 16 <= height <= 4096):
        raise RenderError("Size must be between 16 and 4096 pixels.")


@timed("frame capture")
async def render_png(html: str, width: int, height: int, *, transparent: bool = False, timeout_s: float = 20,
                     at: float | None = None, require_ok: bool = False, assets: dict | None = None) -> bytes:
    """PNG of the composed state (or the state at `at` seconds). require_ok: raise when the page reports a
    WebGL/runtime error (3D scenes use this to fall back to 2D)."""
    _check_size(width, height)
    await need_heavy()
    async with _page(width, height, assets) as page:
        await _load(page, html, timeout_s)
        if require_ok:
            err = await page_error(page)
            if err:
                raise RenderError(f"Scene failed to render: {err[:300]}")
        if at is None:
            await _seek_still(page)
        else:
            await page.evaluate("(t) => window.__seek && window.__seek(t)", at)
        return await _shot(page, type="png", omit_background=transparent,
                                     clip={"x": 0, "y": 0, "width": width, "height": height}, timeout=timeout_s * 1000)


_SEEK_CSS = "(t) => { document.getAnimations().forEach(a => { a.pause(); a.currentTime = t * 1000; }); }"
_SEEK = """(t) => { if (window.__seek) { window.__seek(t); return window.__activeAt ? !!window.__activeAt(t) : true; }
  document.getAnimations().forEach(a => { a.pause(); a.currentTime = t * 1000; }); return true; }"""
_BGL = re.compile(r"<!--bgl:(\w+)-->(.*?)<!--/bgl-->", re.S)


async def flatten_background(html: str, width: int, height: int, *, timeout_s: float = 20) -> str:
    """Replace the (expensive) layered background - blurred blobs, grain, scrims, photo - with one pre-rendered
    JPEG that keeps a gentle Ken Burns move. Cuts per-frame cost roughly in half; the look is unchanged."""
    m = _BGL.search(html)
    if not m:
        return html
    hide = "<style>.canvas>*:not(.bgl){visibility:hidden!important}</style>"
    async with _page(width, height) as page:
        await _load(page, html.replace("</head>", hide + "</head>", 1), timeout_s)
        await page.evaluate("() => { document.querySelectorAll('.bgl [data-kb],.bgl [data-drift]').forEach(e => "
                            "{ e.removeAttribute('data-kb'); e.removeAttribute('data-drift'); e.style.transform='none'; }); }")
        jpg = await _shot(page, type="jpeg", quality=95, clip={"x": 0, "y": 0, "width": width, "height": height})
    uri = "data:image/jpeg;base64," + base64.b64encode(jpg).decode()
    kb = m.group(1) if m.group(1) in ("in", "out", "left", "right", "drift") else "drift"
    loop = "data-mode='loop'" in html  # GIF loops keep a still background: smaller files, seamless loop
    kb_attr = "" if loop else f" data-kb='{kb}'"
    flat = (f"<div class='bgl layer' style='overflow:hidden'><div class='layer'{kb_attr} style=\"will-change:transform;"
            f"background:url('{uri}') center/cover\"></div></div>")
    return html[:m.start()] + flat + html[m.end():]


async def _capture(cdp, fmt: str = "jpeg") -> bytes:
    params = {"format": fmt, "fromSurface": True, "captureBeyondViewport": False}
    if fmt == "jpeg":
        params["quality"] = JPEG_Q
    r = await cdp.send("Page.captureScreenshot", params)
    return base64.b64decode(r["data"])


@timed("frame capture")
async def capture_frames(html: str, width: int, height: int, duration: float, fps: int, sink, *, alpha: bool = False,
                         flatten: bool = True, timeout_s: float = 30, max_frames: int = 3600, require_ok: bool = False,
                         assets: dict | None = None) -> int:
    """Seek the page frame by frame (window.__seek contract, CSS animations as fallback) and hand each frame's
    bytes to `sink(bytes)`. Frames where nothing moves reuse the previous capture. Returns frames written."""
    _check_size(width, height)
    frames = max(1, min(max_frames, round(duration * fps)))
    if flatten and not alpha:
        html = await flatten_background(html, width, height)
    async with _page(width, height, assets) as page:
        await _load(page, html, timeout_s)
        if require_ok:
            err = await page_error(page)
            if err:
                raise RenderError(f"Scene failed to render: {err[:300]}")
        cdp = await page.context.new_cdp_session(page)
        if alpha:
            await cdp.send("Emulation.setDefaultBackgroundColorOverride", {"color": {"r": 0, "g": 0, "b": 0, "a": 0}})
        last: bytes | None = None
        for i in range(frames):
            active = await page.evaluate(_SEEK, i / fps)
            if active or last is None:
                last = await _capture(cdp, "png" if alpha else "jpeg")
            r = sink(last)
            if asyncio.iscoroutine(r):
                await r
    return frames


async def render_video(html: str, width: int, height: int, duration: float, out_path: Path, *, fps: int = 30,
                       timeout_s: float = 300, crf: int = 18, require_ok: bool = False, flatten: bool = True,
                       assets: dict | None = None) -> Path:
    """Record an animated page to H.264 MP4 (yuv420p, high profile, faststart), frame-accurate."""
    _check_size(width, height)
    await need_heavy()
    async with _slots():
        return await _render_video(html, width, height, duration, out_path, fps=fps, timeout_s=max(timeout_s, 120 + duration * 20),
                                   crf=crf, require_ok=require_ok, flatten=flatten, assets=assets)


async def _render_video(html: str, width: int, height: int, duration: float, out_path: Path, *, fps: int,
                        timeout_s: float, crf: int, require_ok: bool, flatten: bool, assets: dict | None) -> Path:
    w2, h2 = width - width % 2, height - height % 2
    args = ["-f", "image2pipe", "-framerate", str(fps), "-c:v", "mjpeg", "-i", "-",
            "-vf", f"scale={w2}:{h2}:flags=lanczos,format=yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf),
            "-profile:v", "high", "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-r", str(fps), str(out_path)]
    proc = await asyncio.create_subprocess_exec(
        ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", *args,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)

    async def sink(b: bytes) -> None:
        proc.stdin.write(b)
        await proc.stdin.drain()

    try:
        await asyncio.wait_for(capture_frames(html, width, height, duration, fps, sink, flatten=flatten, require_ok=require_ok,
                                              assets=assets),
                               timeout=timeout_s)
        proc.stdin.close()
        _, err = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
    except BaseException:
        if proc.returncode is None:
            proc.kill()
        raise
    if proc.returncode != 0:
        raise RenderError(f"ffmpeg failed ({_exit(proc.returncode)}): {err.decode(errors='ignore')[-600:]}")
    return out_path


def _exit(code: int | None) -> str:
    """'exit code 1', or 'killed (out of memory?)' for a signal kill (negative code / 137)."""
    if code is not None and (code < 0 or code == 137):
        return "killed by the system, probably out of memory"
    return f"exit code {code}"


async def render_alpha_video(html: str, width: int, height: int, duration: float, out_path: Path, *, fps: int = 30,
                             timeout_s: float = 600) -> Path:
    """Transparent overlay track for compositing in ffmpeg. Only frames that change are written (as PNGs with
    alpha); `out_path` is an ffconcat list giving each one its on-screen duration. Read it with
    `-f concat -safe 0 -i out_path` (build_video does). No intermediate encode."""
    folder = out_path.parent / (out_path.stem + "_frames")
    folder.mkdir(parents=True, exist_ok=True)
    entries: list[list] = []  # [file, frames]
    state = {"last": None}

    def sink(b: bytes) -> None:
        if b is state["last"] and entries:
            entries[-1][1] += 1
            return
        state["last"] = b
        f = folder / f"f{len(entries):05d}.png"
        f.write_bytes(b)
        entries.append([f, 1])

    await asyncio.wait_for(capture_frames(html, width, height, duration, fps, sink, alpha=True, max_frames=60 * fps),
                           timeout=timeout_s)
    lines = ["ffconcat version 1.0"]
    for f, n in entries:
        lines += [f"file '{f.name}'", f"duration {n / fps:.6f}"]
    if entries:
        lines.append(f"file '{entries[-1][0].name}'")  # the concat demuxer needs the last file repeated
    out_path = folder / "list.ffconcat"
    out_path.write_text("\n".join(lines) + "\n")
    return out_path


# ----------------------------------------------------------------------------- ffmpeg helpers
def ffmpeg_exe() -> str:
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as e:  # noqa: BLE001
        raise RenderError("ffmpeg isn't available. Run: pip install imageio-ffmpeg") from e


# Video encodes are CPU-bound: on a small server several at once only make every one of them slow enough to time
# out. Queue them instead (time spent waiting here doesn't count towards any ffmpeg time limit).
_FFMPEG_SLOTS = max(1, (os.cpu_count() or 2) // 2)
_ffmpeg_sem: dict[int, asyncio.Semaphore] = {}
STALL_S = 180  # stop ffmpeg only when it has printed no progress for this long


def _slots() -> asyncio.Semaphore:
    """One semaphore per event loop (a semaphore can't be shared across loops, e.g. between tests)."""
    loop = id(asyncio.get_running_loop())
    if loop not in _ffmpeg_sem:
        if len(_ffmpeg_sem) > 8:
            _ffmpeg_sem.clear()
        _ffmpeg_sem[loop] = asyncio.Semaphore(_FFMPEG_SLOTS)
    return _ffmpeg_sem[loop]


_heavy_sem: dict[int, asyncio.Semaphore] = {}
# How many videos this server renders at the same time (each is a browser plus ffmpeg at full size). The slow parts
# that happen on your computer (voice-over, AI pictures and clips) don't count: several videos prepare those at once
# while one renders here. Raise with HEAVY_SLOTS only on a bigger server (about 2 CPUs and 2 GB per slot).
def _heavy_slots() -> int:
    """Videos rendered at the same time: 1 on the small cloud instance, 2 on the laptop (about 2 CPUs and 2 GB each;
    the GPU steps still take turns). HEAVY_SLOTS overrides."""
    raw = os.environ.get("HEAVY_SLOTS", "")
    if raw.strip():
        return max(1, int(raw))
    if get_settings().heavy_slots:
        return max(1, get_settings().heavy_slots)
    return 1 if get_settings().cloud else 2


HEAVY_SLOTS = _heavy_slots()
_zone: "ContextVar[dict | None]" = ContextVar("heavy_zone", default=None)


RENDER_TTL = 240  # a render slot held by a server that stopped frees itself after this (while working it's renewed)


@asynccontextmanager
async def heavy_zone():
    """Around a whole video build. The render slot is taken only when the build reaches its first heavy step
    (need_heavy: browser captures, ffmpeg composing), so the voice-over and pictures made on your computer for the
    next videos go on while this server renders another one. Both the builds in progress (render slots + 1 preparing)
    and the render slots are database leases (leases.py): shared by every server instance, and freed on their own if
    a server stops mid-build, so a lost build never leaves the queue waiting for it."""
    from app.services import leases

    builds = await leases.try_acquire("builds", HEAVY_SLOTS + 1, RENDER_TTL)
    if builds is None:
        # Enough videos rendering and preparing already: give the worker's slot back (the video keeps its place and
        # is tried again shortly), so other tasks (text posts, checks, analyses) aren't stuck behind a waiting video.
        from app.services.jobs import WaitForNetwork

        raise WaitForNetwork(60 if get_settings().cloud else 20, "Waiting for the videos ahead of it")
    z = {"held": False, "lease": None}
    token = _zone.set(z)
    try:
        yield
    finally:
        if z["lease"] is not None:
            await z["lease"].release()
        _zone.reset(token)
        await builds.release()


async def need_heavy() -> None:
    """Take the render slot for the build in progress (once; a no-op outside a video build)."""
    z = _zone.get()
    if z is None or z["held"]:
        return
    from app.core.db import release
    from app.services import leases

    lease = await leases.try_acquire("render", HEAVY_SLOTS, RENDER_TTL)
    while lease is None:
        if get_settings().cloud:
            from app.services.jobs import REQUEST_ENDS, WaitForNetwork

            ends = REQUEST_ENDS.get()
            if ends is not None and ends - time.monotonic() < HEAVY_NEEDS_S:
                raise WaitForNetwork(60, "Waiting for the server to finish rendering another video")
        await release()
        await asyncio.sleep(3)
        lease = await leases.try_acquire("render", HEAVY_SLOTS, RENDER_TTL)
    z["held"], z["lease"] = True, lease
HEAVY_NEEDS_S = 15 * 60  # on the cloud: a video starts only with at least this much of its request left


@asynccontextmanager
async def heavy():
    """Hold while building a whole video (browser captures + several ffmpeg runs): one at a time per server."""
    from app.core.db import release

    loop = id(asyncio.get_running_loop())
    if loop not in _heavy_sem:
        if len(_heavy_sem) > 8:
            _heavy_sem.clear()
        _heavy_sem[loop] = asyncio.Semaphore(1)
    sem = _heavy_sem[loop]
    if get_settings().cloud:
        # Cloud Run gives CPU only while a request is open, and the request running jobs ends after 30 minutes.
        # So don't queue behind another video or start one late in a request: hand the job back to wait for a
        # fresh run (no attempt used up; the post keeps its text).
        from app.services.jobs import REQUEST_ENDS, WaitForNetwork

        if sem.locked():
            raise WaitForNetwork(120, "Waiting for another video to finish on the server")
        ends = REQUEST_ENDS.get()
        if ends is not None and ends - time.monotonic() < HEAVY_NEEDS_S:
            raise WaitForNetwork(60, "Waiting for a fresh run with enough time to build the video")
    elif sem.locked():
        await release()  # waiting our turn: don't hold a database connection meanwhile
    async with sem:
        yield


def _cpu_usec() -> int | None:
    """CPU time this container has used so far (cgroup v2, as on Cloud Run gen2), or None where it can't be read."""
    try:
        for line in Path("/sys/fs/cgroup/cpu.stat").read_text().splitlines():
            if line.startswith("usage_usec "):
                return int(line.split()[1])
    except (OSError, ValueError):
        pass
    return None


def _cpu_note(cpu0: int | None, t0: float) -> str:
    """How much CPU the server actually gave while ffmpeg ran: tells a starved server from a slow video."""
    cpu1 = _cpu_usec()
    wall = time.monotonic() - t0
    if cpu0 is None or cpu1 is None or wall <= 0:
        return ""
    cores = (cpu1 - cpu0) / 1e6 / wall
    return f" The server gave it {cores:.2f} of {os.cpu_count() or '?'} CPUs on average."


def _last_progress(text: str) -> str:
    m = re.findall(r"time=\s*(\d+:\d+:\d+(?:\.\d+)?)", text)
    return f" (it had reached {m[-1].split('.')[0]} of video)" if m else ""


async def _exec(cmd: list[str], timeout_s: float) -> tuple[int, str]:
    """Run a command, returning (exit code, stderr). Falls back to a thread when the event loop has no
    subprocess support (e.g. a Windows SelectorEventLoop).

    A run is stopped when it prints no progress for STALL_S seconds (or `timeout_s`, if shorter). One that keeps
    making progress may take up to 4× `timeout_s` (at least 30 minutes), so a slow, busy server finishes the
    video instead of throwing the work away."""
    from app.core.db import release

    await release()  # in a job: an ffmpeg run shouldn't hold an idle database connection
    hard = max(timeout_s * 4, 1800.0)
    stall = float(min(timeout_s, STALL_S))
    async with _slots():
        try:
            proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        except NotImplementedError:
            import subprocess

            def run() -> tuple[int, str]:
                try:
                    r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=hard, check=False)
                except subprocess.TimeoutExpired:
                    raise RenderError("ffmpeg took too long and was stopped.")
                return r.returncode, r.stderr.decode(errors="ignore")

            return await asyncio.to_thread(run)
        started = time.monotonic()
        cpu0 = _cpu_usec()
        buf = bytearray()
        moved_at, last_mark = started, None  # ffmpeg keeps printing its status line even when stuck: watch the numbers
        try:
            while True:
                left = hard - (time.monotonic() - started)
                if left <= 0:
                    raise RenderError(f"ffmpeg ran for {int(hard // 60)} minutes and was stopped"
                                      f"{_last_progress(buf.decode(errors='ignore'))}. The server is too busy or the video too long."
                                      f"{_cpu_note(cpu0, started)}")
                try:
                    chunk = await asyncio.wait_for(proc.stderr.read(8192), timeout=min(stall, left))
                except TimeoutError:
                    if time.monotonic() - started >= hard:
                        continue
                    raise RenderError(f"ffmpeg stopped making progress for {int(stall)} seconds and was stopped"
                                      f"{_last_progress(buf.decode(errors='ignore'))}.{_cpu_note(cpu0, started)}") from None
                if not chunk:
                    break
                buf += chunk
                if len(buf) > 65536:
                    del buf[:-65536]
                # judged only on what was just read: if this process was busy for a while, ffmpeg waited for us to
                # read its output, and that wait isn't ffmpeg being stuck
                mark = _progress_mark(buf)
                now = time.monotonic()
                if mark != last_mark or last_mark is None:
                    moved_at, last_mark = now, mark
                elif now - moved_at > stall:
                    raise RenderError(f"ffmpeg stopped making progress for {int(stall)} seconds (its frame count didn't "
                                      f"move) and was stopped{_last_progress(buf.decode(errors='ignore'))}."
                                      f"{_cpu_note(cpu0, started)}")
            await asyncio.wait_for(proc.wait(), timeout=60)
        except BaseException:
            if proc.returncode is None:
                proc.kill()
            raise
        return proc.returncode or 0, buf.decode(errors="ignore")


_MARK_RE = re.compile(rb"(?:frame=\s*\d+|size=\s*\d+\w*|time=\s*[\d:.]+)")


def _progress_mark(buf: bytearray) -> bytes | None:
    """The latest frame / size / time numbers ffmpeg printed (None before the first status line)."""
    found = _MARK_RE.findall(bytes(buf[-600:]))
    return b"|".join(found[-3:]) if found else None


_NVENC: dict[str, bool] = {}


async def gpu_encoder_ready() -> bool:
    """The laptop's NVIDIA video encoder (NVENC) can be used: GPU_ENCODING=auto (default) tries it once and remembers;
    "off" never; the cloud never (it has no GPU)."""
    mode = (get_settings().gpu_encoding or "auto").lower()
    if get_settings().cloud or mode == "off":
        return False
    if "ok" not in _NVENC:
        code, _ = await _exec([ffmpeg_exe(), "-hide_banner", "-nostdin", "-f", "lavfi", "-i",
                               "color=c=black:s=256x256:d=0.3", "-c:v", "h264_nvenc", "-f", "null", "-"], 30)
        _NVENC["ok"] = code == 0
        log.info("NVIDIA video encoder %s", "in use" if _NVENC["ok"] else "not available: encoding on the processor")
    return _NVENC["ok"]


def nvenc_args(args: list[str]) -> list[str] | None:
    """The same ffmpeg arguments with x264 (processor) swapped for NVENC (graphics card): several times faster for
    the same look. None when the command doesn't encode H.264 with x264."""
    if "libx264" not in args:
        return None
    out: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        nxt = args[i + 1] if i + 1 < len(args) else None
        if a in ("-c:v", "-vcodec") and nxt == "libx264":
            out += [a, "h264_nvenc"]
            i += 2
        elif a == "-preset" and nxt is not None:
            out += ["-preset", "p4"]
            i += 2
        elif a == "-crf" and nxt is not None:
            out += ["-rc", "vbr", "-cq", str(int(float(nxt)) + 2), "-b:v", "0"]
            i += 2
        elif a in ("-tune", "-x264-params", "-x264opts") and nxt is not None:
            i += 2
        else:
            out.append(a)
            i += 1
    return out


@timed("encoding")
async def run_ffmpeg(args: list[str], timeout_s: float = 300) -> str:
    """Run ffmpeg; returns stderr text. Raises RenderError on failure. On the laptop, H.264 encodes use the graphics
    card's encoder when it works, and go back to the processor for that run if it doesn't."""
    fast = nvenc_args(args) if await gpu_encoder_ready() else None
    if fast is not None:
        try:
            code, text = await _exec([ffmpeg_exe(), "-hide_banner", "-nostdin", "-y", *fast], timeout_s)
        except RenderError as e:  # the GPU encoder got stuck: this laptop encodes on the processor from now on
            _NVENC["ok"] = False
            log.warning("NVENC got stuck (%s): switching to the processor for this run and the next ones", str(e)[:200])
            code, text = 1, str(e)
        if code == 0:
            return text
        log.info("NVENC run failed, encoding on the processor instead: %s", text.strip().splitlines()[-1:] or "")
    code, text = await _exec([ffmpeg_exe(), "-hide_banner", "-nostdin", "-y", *args], timeout_s)
    if code != 0:
        tail = "\n".join(line for line in text.splitlines()[-12:] if line.strip())
        errs = [ln for ln in text.splitlines() if "error" in ln.lower() or "invalid" in ln.lower()][-3:]
        raise RenderError(f"ffmpeg failed ({_exit(code)}): " + ("; ".join(errs)[:400] + " | " if errs else "") + tail[-600:])
    return text


async def probe(path: Path | str) -> dict:
    """Width, height, duration (s), has_audio, video codec — parsed from `ffmpeg -i`."""
    _, text = await _exec([ffmpeg_exe(), "-hide_banner", "-nostdin", "-i", str(path)], 60)
    return parse_probe(text)


def parse_probe(text: str) -> dict:
    info: dict = {"width": None, "height": None, "duration": None, "has_audio": False, "has_video": False, "vcodec": None, "fps": None}
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if m:
        info["duration"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    for line in text.splitlines():
        if "Stream #" in line and "Video:" in line and not info["has_video"]:
            info["has_video"] = True
            cm = re.search(r"Video:\s*([a-z0-9_]+)", line)
            info["vcodec"] = cm.group(1) if cm else None
            sm = re.search(r"[,\s](\d{2,5})x(\d{2,5})[,\s\[]", line)
            if sm:
                info["width"], info["height"] = int(sm.group(1)), int(sm.group(2))
            fm = re.search(r"([\d.]+)\s*fps", line)
            if fm:
                info["fps"] = float(fm.group(1))
            rm = re.search(r"rotate\s*:\s*(-?\d+)", text) or re.search(r"rotation of (-?\d+)", text)
            if rm and abs(int(float(rm.group(1)))) in (90, 270) and info["width"]:
                info["width"], info["height"] = info["height"], info["width"]
        elif "Stream #" in line and "Audio:" in line:
            info["has_audio"] = True
            sr = re.search(r"(\d{4,6}) Hz", line)
            if sr and not info.get("sample_rate"):
                info["sample_rate"] = int(sr.group(1))
    return info


async def mp4_to_gif(src: Path, out: Path, *, max_width: int = 720, fps: int = 15, max_bytes: int = 8 * 1024 * 1024,
                     max_seconds: float = 6.0) -> Path:
    """Palette-optimised GIF, shrinking until it fits under max_bytes."""
    width, colors = max_width, 192
    for _ in range(5):
        vf = (f"fps={fps},scale='min({width},iw)':-2:flags=lanczos,split[a][b];"
              f"[a]palettegen=max_colors={colors}:stats_mode=diff[p];[b][p]paletteuse=dither=sierra2_4a:diff_mode=rectangle")
        await run_ffmpeg(["-t", f"{max_seconds:.2f}", "-i", str(src), "-filter_complex", vf, "-loop", "0", str(out)], timeout_s=180)
        if out.stat().st_size <= max_bytes:
            return out
        width, colors = int(width * 0.8), max(64, colors - 48)
        fps = max(10, fps - 2)
    raise RenderError("Couldn't make the GIF small enough; shorten the text or use the MP4 instead.")


async def poster_frame(src: Path, out: Path, at: float = 0.5) -> Path:
    await run_ffmpeg(["-ss", f"{at:.2f}", "-i", str(src), "-frames:v", "1", "-q:v", "3", str(out)], timeout_s=60)
    if not out.exists():  # very short clip: take the first frame
        await run_ffmpeg(["-i", str(src), "-frames:v", "1", str(out)], timeout_s=60)
    return out


# ----------------------------------------------------------------------------- PDF from slides
def _pngs_to_pdf(pngs: list[bytes], dpi: int = 144) -> bytes:
    from PIL import Image

    imgs = [Image.open(io.BytesIO(b)).convert("RGB") for b in pngs]
    if not imgs:
        raise RenderError("No pages to put in the PDF.")
    buf = io.BytesIO()
    imgs[0].save(buf, format="PDF", save_all=True, append_images=imgs[1:], resolution=dpi, quality=92)
    return buf.getvalue()


async def html_to_pdf(html: str, *, timeout_s: float = 30) -> bytes:
    """A printable A4 PDF of a self-contained HTML page (offline page: nothing is fetched from the network)."""
    async with _page(794, 1123) as page:
        await page.set_content(html, wait_until="load", timeout=timeout_s * 1000)
        return await page.pdf(format="A4", print_background=True,
                              margin={"top": "16mm", "bottom": "16mm", "left": "14mm", "right": "14mm"})


async def pngs_to_pdf(pngs: list[bytes]) -> bytes:
    return await asyncio.to_thread(_pngs_to_pdf, pngs)


def tmp_root() -> Path:
    from app.core import storage

    p = storage.root() / "tmp"
    p.mkdir(parents=True, exist_ok=True)
    return p


def tmp_dir(prefix: str = "media-") -> Path:
    import tempfile

    return Path(tempfile.mkdtemp(prefix=prefix, dir=tmp_root()))


def rm_tree(p: Path | None) -> None:
    import shutil

    if p and p.exists():
        shutil.rmtree(p, ignore_errors=True)

