"""Stable Fast 3D (Stability AI, Community Licence: free for organisations under USD 1M annual revenue): one image →
a textured, UV-unwrapped 3D model (.glb) in about a second on the GPU. Cleaner meshes and textures than TripoSR.

A helper next to the main helper, in its own Python environment, on http://127.0.0.1:8768. Set it up once with
setup.bat (needs Visual Studio Build Tools and the CUDA toolkit, see README.md); start.bat in the folder above
starts it.
"""
from __future__ import annotations

import io
import os
import sys
import threading
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "stable-fast-3d"))
PORT = int(os.environ.get("SF3D_PORT", "8768"))
TEXTURE = int(os.environ.get("SF3D_TEXTURE", "1024"))
app = FastAPI(title="Stable Fast 3D helper")
_lock = threading.Lock()
_model = None
_rembg = None
_device = "cpu"


def model():
    global _model, _rembg, _device
    if _model is None:
        import rembg
        import torch
        from sf3d.system import SF3D

        _device = "cuda" if torch.cuda.is_available() else "cpu"
        _model = SF3D.from_pretrained("stabilityai/stable-fast-3d", config_name="config.yaml",
                                      weight_name="model.safetensors")
        _model.to(_device)
        _model.eval()
        _rembg = rembg.new_session()
    return _model


def _to_glb(data: bytes, remove_bg: bool) -> bytes:
    import torch
    from PIL import Image
    from sf3d.utils import remove_background, resize_foreground

    m = model()
    img = Image.open(io.BytesIO(data)).convert("RGBA")
    if remove_bg:
        img = remove_background(img, _rembg)
    img = resize_foreground(img, 0.85)
    with _lock, torch.no_grad():
        ctx = torch.autocast(device_type="cuda", dtype=torch.bfloat16) if _device == "cuda" else torch.no_grad()
        with ctx:
            mesh, _ = m.run_image([img], bake_resolution=TEXTURE, remesh="none", vertex_count=-1)
    if isinstance(mesh, list):
        mesh = mesh[0]
    return mesh.export(file_type="glb", include_normals=True)


# ---- GPU sharing: the model is loaded on the first request and freed after a few idle minutes, so the 3D helpers,
# the voice model and ComfyUI can share one 8 GB GPU.
import time as _time

IDLE_S = int(os.environ.get("MODEL3D_IDLE_SECONDS", "180"))
_last_use = [0.0]


def _unload_when_idle() -> None:
    global _model
    while True:
        _time.sleep(30)
        if _model is not None and _last_use[0] and _time.time() - _last_use[0] > IDLE_S and not _lock.locked():
            with _lock:
                _model = None
                try:
                    import gc

                    import torch

                    gc.collect()
                    torch.cuda.empty_cache()
                except Exception:  # noqa: BLE001
                    pass
            print("Model freed from the GPU (idle).")


threading.Thread(target=_unload_when_idle, daemon=True).start()


@app.post("/unload")
def unload():
    """The voice server needs the GPU memory: free the model now (it loads again on the next request)."""
    global _model
    if _model is None or _lock.locked():
        return {"freed": False}
    with _lock:
        _model = None
        try:
            import gc

            import torch

            gc.collect()
            torch.cuda.empty_cache()
        except Exception:  # noqa: BLE001
            pass
    print("Model freed from the GPU (asked by the voice server).")
    return {"freed": True}


@app.get("/health")
def health():
    return {"ok": True, "model": "stabilityai/stable-fast-3d", "loaded": _model is not None}


@app.post("/to3d")
async def to3d(request: Request, remove_background: bool = True):
    data = await request.body()
    if len(data) < 100 or len(data) > 25 * 1024 * 1024:
        raise HTTPException(400, "Send a PNG or JPG image of at most 25 MB.")
    try:
        _last_use[0] = _time.time()
        glb = await run_in_threadpool(_to_glb, data, remove_background)
        _last_use[0] = _time.time()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"Stable Fast 3D couldn't make a model from this image: {e}") from e
    return Response(glb, media_type="model/gltf-binary")


if __name__ == "__main__":
    import uvicorn

    print(f"Stable Fast 3D helper ready (the model loads on the first request) on http://127.0.0.1:{PORT}")
    uvicorn.run(app, host="127.0.0.1", port=PORT)
