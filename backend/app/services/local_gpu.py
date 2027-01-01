"""One AI model family on the computer's GPU at a time.

The computer's 8 GB GPU can't hold the voice model, the picture / video models (ComfyUI) and the 3D models together:
with all of them loaded every job slows to a crawl or runs out of memory. So the studio keeps only what the current
step needs: when a step needs another family, the one before is asked to unload first, and a family stays loaded
while consecutive steps use it (20 scene pictures in a row load the picture model once, not 20 times).

- voice: the voice server (Chatterbox, IndicF5): POST /unload
- comfy: ComfyUI (pictures, video clips, lip-sync, songs): POST /free
- 3d: the 3D helpers are unloaded by the voice server's /unload too (they also unload themselves when idle)

Steps are already one at a time (LOCAL_GPU_LOCK); this is called inside that lock. On the computer itself the voice
server also frees ComfyUI when it is idle (see voice-server/server.py), so nothing stays loaded after the work.
"""
from __future__ import annotations

import logging

import httpx

log = logging.getLogger(__name__)

_current: str | None = None
_known: dict[str, tuple[str, dict]] = {}  # "voice" / "comfy" -> (base URL, headers), learned as they're used


def remember(kind: str, base: str, headers: dict | None = None) -> None:
    _known[kind] = (base.rstrip("/"), dict(headers or {}))


def current() -> str | None:
    return _current


async def switch_to(kind: str, session=None) -> None:
    """Make room on the GPU for `kind` ("voice" | "comfy" | "3d") by unloading the family used before."""
    global _current
    if _current == kind:
        return
    before, _current = _current, kind
    try:
        if kind != "voice" and before in (None, "voice"):
            await _unload_voice(session, also_3d=kind == "comfy")
        if kind != "comfy" and before in (None, "comfy"):
            await _free_comfy(session)
    except Exception:  # noqa: BLE001 - only a courtesy: each server still manages its own memory
        log.debug("GPU switch courtesy call failed", exc_info=True)


async def _post(url: str, headers: dict, body: dict | None = None) -> None:
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(20, connect=8), headers=headers) as http:
            await http.post(url, json=body or {})
    except httpx.HTTPError:
        pass


async def _unload_voice(session, also_3d: bool) -> None:
    if "voice" not in _known and session is not None:
        from app.services import voice_clone
        from app.services.llm.discovery import access_headers

        cfg = await voice_clone.server(session)
        if cfg is not None:
            remember("voice", voice_clone._base(cfg), access_headers(cfg))
    if "voice" in _known:
        base, headers = _known["voice"]
        await _post(f"{base}/unload", headers, {"helpers": also_3d})


async def _free_comfy(session) -> None:
    if "comfy" not in _known and session is not None:
        from app.services import image_gen
        from app.services.kids_media import _comfy_cfg
        from app.services.llm.discovery import access_headers

        cfg = await _comfy_cfg(session)
        if cfg is not None:
            remember("comfy", image_gen._base(cfg), access_headers(cfg))
    if "comfy" in _known:
        base, headers = _known["comfy"]
        await _post(f"{base}/free", headers, {"unload_models": True, "free_memory": True})
