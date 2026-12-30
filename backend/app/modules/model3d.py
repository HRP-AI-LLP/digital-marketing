"""Media job: a 3D model from an image or a description, made by TripoSR on your computer."""

from __future__ import annotations

import uuid

from app.core import storage
from app.models import MediaAsset
from app.services import model3d_gen
from app.services.jobs import JobContext, PermanentError, WaitForNetwork, handler


@handler("media.model3d")
async def make_model(ctx: JobContext) -> dict:
    p = ctx.payload or {}
    s = ctx.session
    await ctx.progress("Making the 3D model on your computer…")
    try:
        if p.get("asset_id"):
            img = await s.get(MediaAsset, uuid.UUID(str(p["asset_id"])))
            if img is None or img.kind != "image":
                raise PermanentError("The image no longer exists.")
            name = ((img.meta or {}).get("filename") or "model").rsplit(".", 1)[0]
            asset = await model3d_gen.model_from_image(s, ctx.org_id, storage.abs_path(img.path).read_bytes(), name,
                                                       remove_background=bool(p.get("remove_background", True)),
                                                       extra_meta={"from_image": str(img.id)},
                                                       engine=p.get("engine") or None)
        else:
            asset = await model3d_gen.model_from_text(s, ctx.org_id, str(p.get("object") or ""),
                                                      p.get("engine") or None)
    except model3d_gen.Model3DError as e:
        raise PermanentError(str(e)) from None
    except WaitForNetwork:
        raise
    await s.commit()
    return {"asset_ids": [str(asset.id)]}
