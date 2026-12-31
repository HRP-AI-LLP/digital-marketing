"""TripoSR (Stability AI and Tripo AI, MIT licence): one image → a textured 3D model (.glb) in a few seconds.

A small helper next to the main helper, in its own Python environment, on http://127.0.0.1:8767. The main helper
(server.py, POST /3d) passes images to it; the studio puts the model in your Media library, where the 3D turntable
scene uses it in posts and videos. Set it up once with setup.bat; start.bat in the folder above starts it.

TripoSR normally needs torchmcubes, which has to be compiled on Windows; here scikit-image's marching cubes stands in
for it, so no compiler is needed.
"""
from __future__ import annotations

import io
import os
import sys
import threading
import types
from pathlib import Path

import numpy as np
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "TripoSR"))
PORT = int(os.environ.get("TRIPOSR_PORT", "8767"))
RESOLUTION = int(os.environ.get("TRIPOSR_RESOLUTION", "256"))  # mesh detail: 256 is a good balance on 8 GB


def _install_mcubes_shim() -> None:
    """`torchmcubes.marching_cubes(field, threshold)` using scikit-image (vertices in z, y, x order like the original)."""
    import torch
    from skimage.measure import marching_cubes as sk_mc

    def marching_cubes(field, threshold):
        vol = field.detach().float().cpu().numpy()
        verts, faces, _, _ = sk_mc(vol, level=float(threshold))
        v = torch.from_numpy(np.ascontiguousarray(verts[:, ::-1])).float().to(field.device)
        f = torch.from_numpy(faces.astype(np.int64)).to(field.device)
        return v, f

    mod = types.ModuleType("torchmcubes")
    mod.marching_cubes = marching_cubes
    sys.modules.setdefault("torchmcubes", mod)


app = FastAPI(title="TripoSR helper")
_lock = threading.Lock()
_model = None
_rembg = None
_device = "cpu"


def model():
    global _model, _rembg, _device
    if _model is None:
        import torch

        _install_mcubes_shim()
        import rembg
        from tsr.system import TSR

        _device = "cuda:0" if torch.cuda.is_available() else "cpu"
        _model = TSR.from_pretrained("stabilityai/TripoSR", config_name="config.yaml", weight_name="model.ckpt")
        _model.renderer.set_chunk_size(8192)
        _model.to(_device)
        _rembg = rembg.new_session()
    return _model


def _to_glb(data: bytes, remove_bg: bool) -> bytes:
    import torch
    import trimesh
    from PIL import Image
    from tsr.utils import remove_background, resize_foreground

    m = model()
    img = Image.open(io.BytesIO(data))
    img = remove_background(img, _rembg, force=True) if remove_bg else img.convert("RGBA")
    img = resize_foreground(img, 0.85)
    arr = np.array(img).astype(np.float32) / 255.0
    arr = arr[:, :, :3] * arr[:, :, 3:4] + (1 - arr[:, :, 3:4]) * 0.5  # on grey, as TripoSR was trained
    img = Image.fromarray((arr * 255.0).astype(np.uint8))
    with _lock, torch.no_grad():
        codes = m([img], device=_device)
        try:
            mesh = m.extract_mesh(codes, True, resolution=RESOLUTION)[0]
        except TypeError:  # older TripoSR without the vertex-colour flag
            mesh = m.extract_mesh(codes, resolution=RESOLUTION)[0]
    # TripoSR's axes → glTF's (y up, facing the camera), as in TripoSR's own demo
    mesh.apply_transform(trimesh.transformations.rotation_matrix(-np.pi / 2, [1, 0, 0]))
    mesh.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [0, 1, 0]))
    trimesh.repair.fix_normals(mesh)
    return mesh.export(file_type="glb")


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
    return {"ok": True, "model": "stabilityai/TripoSR", "loaded": _model is not None}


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
        raise HTTPException(500, f"TripoSR couldn't make a model from this image: {e}") from e
    return Response(glb, media_type="model/gltf-binary")


if __name__ == "__main__":
    import uvicorn

    print(f"TripoSR helper ready (the model loads on the first request) on http://127.0.0.1:{PORT}")
    uvicorn.run(app, host="127.0.0.1", port=PORT)
