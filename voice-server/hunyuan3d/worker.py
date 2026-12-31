"""Hunyuan3D-2mini (Tencent, Hunyuan 3D 2.0 Community Licence; not for use in the EU, UK or South Korea): one image →
a detailed 3D shape (.glb). On an 8 GB GPU only the shape is made (texturing needs 16 GB), so models come out in one
colour: the studio shows them in your brand colour.

A helper next to the main helper, in its own Python environment, on http://127.0.0.1:8769. Set it up once with
setup.bat; start.bat in the folder above starts it.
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
sys.path.insert(0, str(HERE / "Hunyuan3D-2"))
PORT = int(os.environ.get("HUNYUAN3D_PORT", "8769"))
REPO = os.environ.get("HUNYUAN3D_MODEL", "tencent/Hunyuan3D-2mini")
SUBFOLDER = os.environ.get("HUNYUAN3D_SUBFOLDER", "hunyuan3d-dit-v2-mini")
STEPS = int(os.environ.get("HUNYUAN3D_STEPS", "30"))
app = FastAPI(title="Hunyuan3D-2 helper")
_lock = threading.Lock()
_pipe = None
_rembg = None


def pipe():
    global _pipe, _rembg
    if _pipe is None:
        import torch
        from hy3dgen.rembg import BackgroundRemover
        from hy3dgen.shapegen import Hunyuan3DDiTFlowMatchingPipeline

        _pipe = Hunyuan3DDiTFlowMatchingPipeline.from_pretrained(
            REPO, subfolder=SUBFOLDER, use_safetensors=True, device="cuda" if torch.cuda.is_available() else "cpu")
        _rembg = BackgroundRemover()
    return _pipe


def _to_glb(data: bytes, remove_bg: bool) -> bytes:
    import torch
    from hy3dgen.shapegen import DegenerateFaceRemover, FaceReducer, FloaterRemover
    from PIL import Image

    p = pipe()
    img = Image.open(io.BytesIO(data))
    img = _rembg(img.convert("RGB")) if remove_bg or img.mode != "RGBA" else img
    with _lock, torch.no_grad():
        mesh = p(image=img, num_inference_steps=STEPS, octree_resolution=256, num_chunks=8000,
                 generator=torch.manual_seed(12345), output_type="trimesh")[0]
    mesh = FloaterRemover()(mesh)
    mesh = DegenerateFaceRemover()(mesh)
    mesh = FaceReducer()(mesh, max_facenum=40000)
    return mesh.export(file_type="glb")


# ---- GPU sharing: the model is loaded on the first request and freed after a few idle minutes, so the 3D helpers,
# the voice model and ComfyUI can share one 8 GB GPU.
import time as _time

IDLE_S = int(os.environ.get("MODEL3D_IDLE_SECONDS", "180"))
_last_use = [0.0]


def _unload_when_idle() -> None:
    global _pipe
    while True:
        _time.sleep(30)
        if _pipe is not None and _last_use[0] and _time.time() - _last_use[0] > IDLE_S and not _lock.locked():
            with _lock:
                _pipe = None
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
    global _pipe
    if _pipe is None or _lock.locked():
        return {"freed": False}
    with _lock:
        _pipe = None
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
    return {"ok": True, "model": f"{REPO}/{SUBFOLDER}", "loaded": _pipe is not None}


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
        raise HTTPException(500, f"Hunyuan3D couldn't make a model from this image: {e}") from e
    return Response(glb, media_type="model/gltf-binary")


if __name__ == "__main__":
    import uvicorn

    print(f"Loading {REPO} (the first start downloads a few GB)...")
    pipe()
    print(f"Hunyuan3D helper ready (the model loads on the first request) on http://127.0.0.1:{PORT}")
    uvicorn.run(app, host="127.0.0.1", port=PORT)
