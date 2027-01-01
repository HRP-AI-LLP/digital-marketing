"""3D models made on your computer: an image (or a short description, drawn first by your image model) → TripoSR
(MIT licence, on the laptop helper) → a .glb in the Media library. The 3D turntable scene then shows it in posts,
videos and Academy lessons ("model3d" slides).

Models made from a description are kept and reused (same description → same model), so a lesson that is made
again doesn't make its model again."""

from __future__ import annotations

import hashlib
import logging

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import MediaAsset

log = logging.getLogger(__name__)


class Model3DError(Exception):
    pass


# The 3D models the computer can run (each its own helper, see voice-server/<folder>/README.md), best first for
# lessons and posts: textured models before a shape-only one.
ENGINES = {
    "sf3d": {"label": "Stable Fast 3D (best: clean mesh and texture)", "folder": "sf3d",
             "note": "Stability AI Community Licence: free under USD 1M annual revenue."},
    "triposr": {"label": "TripoSR (fast, coloured)", "folder": "tripo3d", "note": "MIT licence."},
    "hunyuan3d": {"label": "Hunyuan3D-2mini (detailed shape, shown in your brand colour)", "folder": "hunyuan3d",
                  "note": "Tencent Hunyuan 3D 2.0 Community Licence (not for use in the EU, UK or South Korea)."},
}


OBJECT_STYLE = ("a single {obj}, centred, whole object visible, isolated on a plain white background, soft studio "
                "lighting, product photo, three-quarter view from slightly above, no text, no people, no shadow clutter")


async def running(session: AsyncSession) -> list[str]:
    """The 3D models running on the computer now, best first."""
    from app.services import voice_clone

    cfg = await voice_clone.server(session)
    if cfg is None:
        return []
    try:
        eng = (await voice_clone.health(cfg, timeout=4)).get("engines", {})
    except voice_clone.VoiceError:
        return []
    return [k for k in ENGINES if eng.get(k)]


async def available(session: AsyncSession) -> bool:
    return bool(await running(session))


async def glb_from_image(session: AsyncSession, image: bytes, remove_background: bool = True,
                         engine: str | None = None) -> bytes:
    from app.services import voice_clone

    cfg = await voice_clone.server(session)
    if cfg is None:
        raise Model3DError("Connect your computer's helper first (Settings → Integrations → Your computer's helper).")
    voice_clone._reachable(cfg)
    try:
        from app.services.llm.client import LOCAL_GPU_LOCK

        async with LOCAL_GPU_LOCK, httpx.AsyncClient(timeout=httpx.Timeout(900, connect=15),
                                                      headers=voice_clone._headers(cfg)) as c:
            from app.services import local_gpu

            await local_gpu.switch_to("3d", session)
            params = {"remove_background": str(remove_background).lower()}
            if engine:
                params["engine"] = engine
            r = await c.post(f"{voice_clone._base(cfg)}/3d", content=image, params=params,
                             headers={"Content-Type": "application/octet-stream"})
    except httpx.HTTPError as e:
        raise Model3DError(f"Your computer can't be reached right now ({type(e).__name__}). Is it on, with the helper "
                           "running?") from e
    if r.status_code == 501 or r.status_code == 404:
        folder = ENGINES.get(engine or "triposr", ENGINES["triposr"])["folder"]
        raise Model3DError(f"{ENGINES.get(engine or 'triposr', ENGINES['triposr'])['label'].split(' (')[0]} isn't set up "
                           f"on your computer yet: run voice-server\\{folder}\\setup.bat, then start.bat again.")
    if r.status_code >= 400:
        try:
            msg = r.json().get("detail")
        except ValueError:
            msg = r.text[:200]
        raise Model3DError(f"3D model: {msg}")
    if not r.content.startswith(b"glTF"):
        raise Model3DError("The computer didn't return a 3D model.")
    return r.content


async def pick_engine(session: AsyncSession, engine: str | None) -> str:
    """The asked-for model, or the best one running."""
    if engine and engine in ENGINES:
        return engine
    run = await running(session)
    if not run:
        raise Model3DError("No 3D model is running on your computer. Set one up (voice-server\\sf3d, tripo3d or "
                           "hunyuan3d → setup.bat), then start.bat again.")
    return run[0]


async def model_from_image(session: AsyncSession, org_id, image: bytes, name: str, *, remove_background: bool = True,
                           extra_meta: dict | None = None, engine: str | None = None) -> MediaAsset:
    from app.services import media

    engine = await pick_engine(session, engine)
    glb = await glb_from_image(session, image, remove_background, engine)
    asset = await media.save_upload(session, org_id, glb, f"{name[:60] or 'model'}.glb")
    asset.source = "triposr"  # (all models made on the computer; the engine is in meta)
    asset.meta = {**(asset.meta or {}), "made_with": ENGINES[engine]["label"].split(" (")[0], "engine": engine,
                  **(extra_meta or {})}
    await session.flush()
    return asset


def _key(obj: str, engine: str = "") -> str:
    return hashlib.sha1((" ".join(obj.lower().split()) + ("|" + engine if engine else "")).encode()).hexdigest()[:16]


async def model_from_text(session: AsyncSession, org_id, obj: str, engine: str | None = None) -> MediaAsset:
    """A model of `obj` ("a server rack", "a Raspberry Pi"): drawn by the image model, then made 3D. Reused."""
    from app.services import image_gen

    obj = " ".join((obj or "").split())[:160]
    if not obj:
        raise Model3DError("Say what to make in 3D.")
    engine = await pick_engine(session, engine)
    key = _key(obj, engine)
    for a in (await session.scalars(select(MediaAsset).where(MediaAsset.kind == "model3d",
                                                             MediaAsset.source == "triposr"))).all():
        if (a.meta or {}).get("object_key") == key:
            return a
    try:
        img = await image_gen.generate(session, OBJECT_STYLE.format(obj=obj), 1024, 1024, check_people=False)
    except image_gen.ImageGenError as e:
        raise Model3DError(f"Couldn't draw {obj} first: {e}") from e
    return await model_from_image(session, org_id, img.data, obj, engine=engine,
                                  extra_meta={"object": obj, "object_key": key})
