"""Media studio: builds post media in each platform's format, stores uploads, serves public URLs.

Contract (docs/ARCHITECTURE.md):
  async generate_for_post(session, post, brand) -> list[MediaAsset]
  async ensure_public_url(session, asset) -> str
  asset_out(asset) -> dict
  async save_upload(session, org_id, data, filename) -> MediaAsset
  class MediaUnavailable(Exception)

What gets built per post type (post.meta from the content engine: image_brief, alt_text, slides, video_script):
  image      branded template (photo_headline / stat / quote / tips) over an AI image, a stock photo, or a
             generated brand gradient — in that order of preference, whichever is configured
  carousel   cover + 1–6 content slides + closing slide (max 8 and the platform's max_images), PNGs
  document   the same slides as a PDF (LinkedIn document posts)
  gif        animated text card, <= 6 s and <= 8 MB, with an MP4 twin in meta (mp4_path)
  animation  animated branded template as H.264 MP4
  video      15–45 s slideshow from video_script: stock clips/photos or AI images with Ken Burns, burned-in
             captions, Edge/OpenAI voice-over, optional background music from storage/music/ ducked under voice
Extra files of an asset (poster frame, GIF's MP4 twin) live in meta (*_path) and are served as
`/media/file/{id}?...&v=poster|mp4`.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import io
import logging
import re
import time
import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import storage
from app.core.config import get_settings
from app.core.crypto import decrypt_json
from app.core.signing import media_url
from app.models import BrandProfile, MediaAsset, Organization, Post, ProviderConfig
from app.services.jobs import WaitForNetwork
from app.services import media_render as render
from app.services.media_templates import (
    TEMPLATES,
    BrandStyle,
    Page,
    default_logo_uri,
    render_html,
)
from app.services.media_templates import select as tsel
from app.services.media_templates.base import as_list, data_uri, plain
from app.services.platforms import PLATFORMS

log = logging.getLogger("media")


TRANSIENT_VOICE = ("524", "timed out", "timeout", "isn't answering", "can't be reached", "busy", "502", "503", "504",
                   "no audio was received")  # Microsoft's free voices refusing for a while: wait, don't fail


def voice_failed(e: BaseException) -> Exception:
    """What to raise when a narrated video's voice-over can't be made: wait and try again for a passing problem
    (the voice server busy or slow, a tunnel timeout), otherwise a clear error. Never a silent video."""
    msg = str(e)[:240] or type(e).__name__
    if any(w in msg.lower() for w in TRANSIENT_VOICE):
        return WaitForNetwork(900, f"The voice-over couldn't be made yet ({msg}). Trying again in 15 minutes")
    return MediaUnavailable(f"The voice-over couldn't be made: {msg}")


async def release_db(session) -> None:
    """Finish the open transaction before a long step (scene drawing, encoding): a connection left in a transaction
    for many minutes is closed by the database (Neon) and the task then fails at its next query. The next query takes
    a fresh, checked connection from the pool."""
    if session is not None and session.in_transaction():
        await session.commit()


class MediaUnavailable(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


# Motion settings (tests shorten these). GIFs: 15 fps, <= 720 px wide, < 8 MB, seamless loop.
MOTION = {
    "gif": {"seconds": 5.0, "fps": 15, "max_width": 720},
    "animation": {"seconds": 7.0, "fps": 30},
}
VIDEO_FPS = 30
VIDEO_MIN_S, VIDEO_MAX_S = 15.0, 45.0
MAX_SLIDES = 8
DOC_SIZE = (1080, 1350)

UPLOAD_TYPES = {  # ext -> (kind, mime, max bytes)
    "png": ("image", "image/png", 20 * 1024 * 1024),
    "jpg": ("image", "image/jpeg", 20 * 1024 * 1024),
    "webp": ("image", "image/webp", 20 * 1024 * 1024),
    "gif": ("gif", "image/gif", 15 * 1024 * 1024),
    "mp4": ("video", "video/mp4", 300 * 1024 * 1024),
    "mov": ("video", "video/quicktime", 300 * 1024 * 1024),
    "pdf": ("document", "application/pdf", 50 * 1024 * 1024),
    "glb": ("model3d", "model/gltf-binary", 50 * 1024 * 1024),
    "gltf": ("model3d", "model/gltf+json", 20 * 1024 * 1024),
}
MIME_BY_EXT = {ext: v[1] for ext, v in UPLOAD_TYPES.items()} | {"mp3": "audio/mpeg", "m4a": "audio/mp4", "wav": "audio/wav"}


# ============================================================================ storing
def sniff(data: bytes) -> str | None:
    """File type from magic bytes (never trust the extension alone)."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:5] == b"%PDF-":
        return "pdf"
    if data[4:8] == b"ftyp":
        brand = data[8:12]
        return "mov" if brand == b"qt  " else "mp4"
    if data[:3] == b"ID3" or data[:2] in (b"\xff\xfb", b"\xff\xf3"):
        return "mp3"
    if data[:4] == b"glTF":
        return "glb"
    head = data[:4096].lstrip()
    if head[:1] == b"{" and b'"asset"' in data[:200_000]:
        return "gltf"
    return None


def validate_gltf(data: bytes, ext: str) -> dict:
    """Checks a 3D model before it's stored: glTF 2.0, well-formed, self-contained (no external or remote
    URIs - every buffer/image is inside the .glb or a data: URI), sane size. Returns summary info."""
    import json as _json
    import struct

    def fail(msg: str):
        raise MediaUnavailable(msg)

    if ext == "glb":
        if len(data) < 20:
            fail("That .glb file is too short to be a 3D model.")
        magic, version, length = struct.unpack_from("<III", data, 0)
        if version != 2:
            fail("Only glTF 2.0 models are supported. Export the model again as glTF 2.0 (.glb).")
        if length != len(data):
            fail("That .glb file is incomplete or damaged (its length doesn't match). Export it again.")
        clen, ctype = struct.unpack_from("<II", data, 12)
        if ctype != 0x4E4F534A or 20 + clen > len(data):
            fail("That .glb file has no readable glTF header.")
        raw = data[20:20 + clen]
    else:
        raw = data
    try:
        doc = _json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        fail("The model's glTF data isn't valid JSON.")
    if not isinstance(doc, dict) or not str((doc.get("asset") or {}).get("version", "")).startswith("2"):
        fail("Only glTF 2.0 models are supported.")
    for key in ("buffers", "images"):
        for i, item in enumerate(doc.get(key) or []):
            uri = (item or {}).get("uri")
            if uri and not str(uri).startswith("data:"):
                fail("The model refers to external files. Upload a single self-contained .glb (or a .gltf with embedded data).")
    ext_req = set(doc.get("extensionsRequired") or [])
    unsupported = ext_req - {"EXT_meshopt_compression", "KHR_materials_emissive_strength", "KHR_texture_transform",
                             "KHR_mesh_quantization", "KHR_materials_unlit"}
    if unsupported:
        fail(f"The model needs {', '.join(sorted(unsupported))}, which the renderer doesn't support. Export it without "
             "Draco/KTX2 compression.")
    meshes = len(doc.get("meshes") or [])
    if not meshes:
        fail("The model has no meshes to show.")
    return {"meshes": meshes, "materials": len(doc.get("materials") or []), "animations": len(doc.get("animations") or [])}


def _image_info(data: bytes) -> tuple[int | None, int | None]:
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as im:
            return im.size
    except Exception:  # noqa: BLE001
        return None, None


def _pdf_pages(data: bytes) -> int:
    return max(1, len(re.findall(rb"/Type\s*/Page[^s]", data)))


async def store_bytes(session: AsyncSession, org_id, data: bytes, ext: str, *, source: str, kind: str | None = None,
                      mime: str | None = None, prompt: str | None = None, alt_text: str | None = None, meta: dict | None = None,
                      area: str = "media", width: int | None = None, height: int | None = None,
                      duration: float | None = None) -> MediaAsset:
    ext = ext.lower().lstrip(".")
    kind = kind or (UPLOAD_TYPES.get(ext, ("image",))[0] if ext in UPLOAD_TYPES else "audio" if ext in ("mp3", "m4a", "wav") else "image")
    mime = mime or MIME_BY_EXT.get(ext) or storage.guess_mime(f"x.{ext}")
    rel, sha = await asyncio.to_thread(storage.save_bytes, org_id, area, data, ext)
    if width is None and kind in ("image", "gif"):
        width, height = await asyncio.to_thread(_image_info, data)
    if kind in ("video", "audio") and (width is None or duration is None):
        info = await render.probe(storage.abs_path(rel))
        width = width or info.get("width")
        height = height or info.get("height")
        duration = duration or info.get("duration")
    asset = MediaAsset(organization_id=org_id, kind=kind, mime=mime, path=rel, width=width, height=height,
                       duration_s=round(duration, 3) if duration else None, size_bytes=len(data), sha256=sha,
                       source=source[:60], prompt=prompt, alt_text=alt_text, meta=meta or {})
    session.add(asset)
    await session.flush()
    return asset


async def store_file(session: AsyncSession, org_id, path: Path, ext: str, **kw) -> MediaAsset:
    data = await asyncio.to_thread(Path(path).read_bytes)
    return await store_bytes(session, org_id, data, ext, **kw)


async def _side_file(org_id, data: bytes, ext: str, area: str = "media") -> str:
    rel, _ = await asyncio.to_thread(storage.save_bytes, org_id, area, data, ext)
    return rel


def _abs(rel: str | None) -> Path | None:
    if not rel:
        return None
    try:
        p = storage.abs_path(rel)
    except ValueError:
        return None
    return p if p.exists() else None


def asset_file(asset: MediaAsset, variant: str | None = None) -> tuple[Path | None, str]:
    """(absolute path, mime) of an asset or one of its side files (poster, mp4)."""
    meta = asset.meta or {}
    if variant == "poster":
        rel = meta.get("poster_path")
        if rel:
            return _abs(rel), "image/jpeg" if rel.endswith(".jpg") else "image/png"
        if asset.kind in ("image", "gif"):
            return _abs(asset.path), asset.mime
        return None, ""
    if variant == "mp4":
        rel = meta.get("mp4_path")
        return (_abs(rel), "video/mp4") if rel else (None, "")
    if variant == "jpg":
        if asset.mime == "image/jpeg":
            return _abs(asset.path), asset.mime
        rel = meta.get("jpg_path")
        return (_abs(rel), "image/jpeg") if rel else (None, "")
    return _abs(asset.path), asset.mime


def _to_jpeg(data: bytes) -> bytes:
    from PIL import Image

    im = Image.open(io.BytesIO(data))
    im.load()
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, (255, 255, 255))
        bg.paste(im, mask=im.split()[-1])
        im = bg
    elif im.mode != "RGB":
        im = im.convert("RGB")
    out = io.BytesIO()
    im.save(out, "JPEG", quality=92, optimize=True)
    return out.getvalue()


async def ensure_jpeg(session: AsyncSession, asset: MediaAsset) -> str:
    """Instagram only accepts JPEG images. Returns the variant to link to ("jpg", or "" for JPEG originals).

    The JPEG copy itself is made by the public link the first time it's fetched (make_jpeg), in that request's
    own committed transaction: platforms fetch the link while the publishing transaction is still open, so a copy
    recorded there wouldn't be visible to them yet.
    """
    return "" if asset.mime == "image/jpeg" else "jpg"


async def make_jpeg(session: AsyncSession, asset: MediaAsset) -> None:
    """Create and record the JPEG copy of a PNG/WebP image (caller commits)."""
    if asset.mime == "image/jpeg" or asset_file(asset, "jpg")[0] is not None:
        return
    src = _abs(asset.path)
    if src is None:
        raise MediaUnavailable("The media file is missing; generate it again.")
    data = await asyncio.to_thread(_to_jpeg, src.read_bytes())
    rel = await _side_file(asset.organization_id, data, "jpg")
    asset.meta = {**(asset.meta or {}), "jpg_path": rel}
    await session.flush()


# ============================================================================ API shapes
def asset_out(asset: MediaAsset) -> dict:
    meta = dict(asset.meta or {})
    url = media_url(asset.id, asset.organization_id)
    thumb = url if asset.kind in ("image", "gif") else (f"{url}&v=poster" if meta.get("poster_path") else None)
    out = {
        "id": asset.id, "kind": asset.kind, "mime": asset.mime, "width": asset.width, "height": asset.height,
        "duration_s": asset.duration_s, "size_bytes": asset.size_bytes, "source": asset.source, "prompt": asset.prompt,
        "alt_text": asset.alt_text, "created_at": asset.created_at, "url": url, "thumb_url": thumb,
        "public_url": asset.public_url,
        "meta": {k: v for k, v in meta.items() if not k.endswith("_path")},
    }
    if meta.get("mp4_path"):
        out["mp4_url"] = f"{url}&v=mp4"
    return out


# ============================================================================ uploads
async def save_upload(session: AsyncSession, org_id, data: bytes, filename: str) -> MediaAsset:
    if not data:
        raise MediaUnavailable("The file is empty.")
    ext = (filename.rsplit(".", 1)[-1] if "." in filename else "").lower()
    ext = {"jpeg": "jpg", "m4v": "mp4"}.get(ext, ext)
    real = sniff(data)
    if real is None or real not in UPLOAD_TYPES:
        raise MediaUnavailable("Upload PNG, JPG, WebP, GIF, MP4, MOV, PDF or 3D model (.glb, .gltf) files.")
    if ext in UPLOAD_TYPES and {ext, real} not in ({"mp4", "mov"},) and ext != real:
        raise MediaUnavailable(f"“{filename}” looks like a {real.upper()} file, not {ext.upper()}. Rename it or export it again.")
    kind, mime, limit = UPLOAD_TYPES[real]
    if len(data) > limit:
        raise MediaUnavailable(f"“{filename}” is {len(data) / 1048576:.0f} MB; the limit for {real.upper()} is {limit // 1048576} MB.")
    meta: dict = {"filename": filename[:200]}
    width = height = None
    duration = None
    if kind in ("image", "gif"):
        width, height = await asyncio.to_thread(_image_info, data)
        if not width:
            raise MediaUnavailable(f"“{filename}” couldn't be read as an image.")
        if width * height > 60_000_000:
            raise MediaUnavailable("That image is too large (over 60 megapixels).")
    elif kind == "document":
        meta["pages"] = _pdf_pages(data)
    elif kind == "model3d":
        meta.update(validate_gltf(data, real))
    asset = await store_bytes(session, org_id, data, real, source="upload", kind=kind, mime=mime, meta=meta,
                              area="uploads", width=width, height=height, duration=duration)
    if kind == "video":
        if not asset.width:
            raise MediaUnavailable(f"“{filename}” couldn't be read as a video.")
        try:
            tmp = render.tmp_dir("poster-")
            try:
                jpg = await render.poster_frame(storage.abs_path(asset.path), tmp / "poster.jpg", at=min(1.0, (asset.duration_s or 1) / 2))
                asset.meta = {**asset.meta, "poster_path": await _side_file(org_id, jpg.read_bytes(), "jpg", "uploads")}
            finally:
                render.rm_tree(tmp)
        except Exception as e:  # noqa: BLE001
            log.info("poster frame failed: %s", e)
        await session.flush()
    if kind == "model3d":  # preview still for the library (best effort; WebGL may be unavailable)
        try:
            style = await brand_style(session, await load_brand(session), org_id)
            png = await render_3d_png("scene3d_model", {"bare": True}, 800, 800, style, session=session, model_asset_id=asset.id)
            asset.meta = {**asset.meta, "poster_path": await _side_file(org_id, png, "png", "uploads")}
        except Exception as e:  # noqa: BLE001
            log.info("model preview failed: %s", e)
            asset.meta = {**asset.meta, "preview_note": "Preview unavailable (3D rendering isn't available here)."}
        await session.flush()
    return asset


# ============================================================================ public URLs
def _public_sig(asset_id: str, org_id: str, exp: int, variant: str) -> str:
    msg = f"public:{asset_id}:{org_id}:{exp}:{variant}".encode()
    return hmac.new(get_settings().secret_key.encode(), msg, hashlib.sha256).hexdigest()[:32]


def public_token(asset_id, org_id, variant: str = "", ttl: int = 90 * 86400) -> str:
    exp = int(time.time()) + ttl
    return f"{uuid.UUID(str(org_id)).hex}.{exp}.{_public_sig(str(asset_id), str(org_id), exp, variant)}"


def verify_public_token(asset_id: str, token: str, variant: str = "") -> uuid.UUID | None:
    try:
        org_hex, exp_s, sig = token.split(".")
        org_id = uuid.UUID(org_hex)
        exp = int(exp_s)
    except (ValueError, AttributeError):
        return None
    if exp < time.time():
        return None
    if not hmac.compare_digest(_public_sig(str(asset_id), str(org_id), exp, variant), sig):
        return None
    return org_id


async def _media_hosts(session: AsyncSession) -> list[ProviderConfig]:
    q = select(ProviderConfig).where(ProviderConfig.kind == "media_host", ProviderConfig.enabled.is_(True)).order_by(ProviderConfig.created_at)
    return list((await session.scalars(q)).all())


NO_HOST = ("Instagram/Threads/Google need a public media host — add Cloudinary or a public URL in Settings → Integrations.")


async def ensure_public_url(session: AsyncSession, asset: MediaAsset, variant: str | None = None) -> str:
    """Public https URL for an asset (or its mp4 twin with variant='mp4'), cached in the asset."""
    variant = variant or ""
    meta = dict(asset.meta or {})
    cached = (meta.get("public_urls") or {}).get(variant) if variant else asset.public_url
    # Cloudinary URLs are permanent. Self-hosted URLs carry an expiring token and a base URL that may
    # change (tunnels), so they're rebuilt every time (cheap, no network).
    if cached and "cloudinary.com/" in cached:
        return cached
    path, mime = asset_file(asset, variant or None)
    hosts = await _media_hosts(session)
    if path is None and variant == "jpg" and _abs(asset.path) is not None:
        if any(h.provider == "cloudinary" for h in hosts):
            await make_jpeg(session, asset)  # Cloudinary uploads the file now, so it has to exist
            path, mime = asset_file(asset, "jpg")
        else:
            path, mime = _abs(asset.path), "image/jpeg"  # self-hosted link makes the copy on first fetch
    if path is None:
        raise MediaUnavailable("The media file is missing; generate it again.")
    url = None
    for h in hosts:
        sec = decrypt_json(h.secrets_enc)
        if h.provider == "cloudinary" and sec.get("cloud_name") and sec.get("api_key") and sec.get("api_secret"):
            url = await _cloudinary_upload(sec, asset, path, mime, variant)
            break
        if h.provider == "public_base_url":
            base = (sec.get("public_base_url") or (h.settings or {}).get("public_base_url") or h.base_url or "").strip()
            if base:
                url = _self_hosted_url(base, asset, variant)
                break
    if url is None and (get_settings().public_base_url or "").strip():
        url = _self_hosted_url(get_settings().public_base_url, asset, variant)
    if url is None:
        raise MediaUnavailable(NO_HOST)
    if variant:
        meta["public_urls"] = {**(meta.get("public_urls") or {}), variant: url}
        asset.meta = meta
    else:
        asset.public_url = url
    await session.flush()
    return url


def _self_hosted_url(base: str, asset: MediaAsset, variant: str) -> str:
    base = base.strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        base = "https://" + base
    base = base.removesuffix("/api/v1")
    ext = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif", "video/mp4": "mp4",
           "video/quicktime": "mov", "application/pdf": "pdf"}.get(
        "video/mp4" if variant == "mp4" else "image/jpeg" if variant == "jpg" else asset.mime, "")
    q = f"?v={variant}" if variant else ""
    tok = public_token(asset.id, asset.organization_id, variant)
    return f"{base}/api/v1/media/public/{asset.id}/{tok}{('.' + ext) if ext else ''}{q}"


async def _cloudinary_upload(sec: dict, asset: MediaAsset, path: Path, mime: str, variant: str) -> str:
    from app.services.image_gen import http_client

    rtype = "video" if mime.startswith("video/") else "image" if (mime.startswith("image/") or mime == "application/pdf") else "raw"
    ts = int(time.time())
    public_id = f"hrp-dm/{asset.organization_id}/{asset.id}{('-' + variant) if variant else ''}"
    params = {"public_id": public_id, "timestamp": str(ts), "overwrite": "true"}
    to_sign = "&".join(f"{k}={params[k]}" for k in sorted(params))
    signature = hashlib.sha1((to_sign + sec["api_secret"]).encode()).hexdigest()
    data = await asyncio.to_thread(path.read_bytes)
    async with http_client(300) as http:
        r = await http.post(f"https://api.cloudinary.com/v1_1/{sec['cloud_name']}/{rtype}/upload",
                            data={**params, "api_key": sec["api_key"], "signature": signature},
                            files={"file": (path.name, data, mime)})
        if r.status_code >= 400:
            try:
                msg = r.json().get("error", {}).get("message")
            except Exception:  # noqa: BLE001
                msg = r.text[:200]
            raise MediaUnavailable(f"Cloudinary upload failed: {msg}. Check the Cloudinary keys in Settings → Integrations.")
        return r.json()["secure_url"]


# ============================================================================ brand
def _site(url: str | None) -> str | None:
    if not url:
        return None
    return re.sub(r"^https?://(www\.)?", "", url.strip()).rstrip("/")[:60] or None


async def brand_style(session: AsyncSession, brand: BrandProfile | None, org_id) -> BrandStyle:
    org = await session.get(Organization, org_id)
    settings = (brand.settings if brand else None) or {}
    name = settings.get("display_name") or (org.name if org else "")
    name = re.sub(r"\s+(LLP|Pvt\.? Ltd\.?|Private Limited|Ltd\.?|LLC|Inc\.?)$", "", name or "", flags=re.I).strip() or "Brand"
    logo = None
    if brand and brand.logo_asset_id:
        la = await session.get(MediaAsset, brand.logo_asset_id)
        p = _abs(la.path) if la and la.kind in ("image", "gif") else None
        if p:
            logo = data_uri(await asyncio.to_thread(p.read_bytes), la.mime)
    if logo is None and org and org.slug == get_settings().default_org_slug:
        logo = default_logo_uri()  # HRP AI's own mark; other tenants get a monogram until they upload a logo
    return BrandStyle.from_profile(
        colors=(brand.colors if brand else None), fonts=(brand.fonts if brand else None), name=name,
        website=_site(settings.get("website") or (org.website if org else None)), handle=settings.get("handle"), logo_uri=logo)


async def load_brand(session: AsyncSession) -> BrandProfile | None:
    return await session.scalar(select(BrandProfile))


# ============================================================================ helpers
def _cloud_size(size: tuple[int, int]) -> tuple[int, int]:
    """On the cloud, videos render with the long side capped (default 1280: 720×1280 for a Short): less than half
    the work and memory of 1080×1920, and the platforms show it full-screen. 0 turns the cap off."""
    cap = get_settings().cloud_video_max_side if get_settings().cloud else 0
    w, h = size
    if not cap or max(w, h) <= cap:
        return size
    k = cap / max(w, h)
    return round(w * k / 2) * 2, round(h * k / 2) * 2


def _size(meta: dict, default: tuple[int, int]) -> tuple[int, int]:
    s = meta.get("size")
    if isinstance(s, str) and re.fullmatch(r"\d{2,4}x\d{2,4}", s):
        w, h = (int(x) for x in s.split("x"))
        if 64 <= w <= 4096 and 64 <= h <= 4096:
            return w, h
    if isinstance(s, (list, tuple)) and len(s) == 2:
        try:
            w, h = int(s[0]), int(s[1])
            if 64 <= w <= 4096 and 64 <= h <= 4096:
                return w, h
        except (TypeError, ValueError):
            pass
    return default


def _first_sentence(text: str | None, limit: int = 90) -> str:
    t = re.sub(r"#\w+", "", plain(text or "")).strip()
    if not t:
        return ""
    first = re.split(r"(?<=[.!?])\s+|\n", t, maxsplit=1)[0].strip()
    if len(first) > limit:
        first = first[:limit].rsplit(" ", 1)[0] + "…"
    return first


_STOP = set("a an the and or of to for in on with at by from is are be this that your our we you it as how why what into about "
            "can will more most best new using use".split())


def keywords(text: str, n: int = 5) -> str:
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z\-]{2,}", plain(text).lower()) if w not in _STOP]
    seen: list[str] = []
    for w in words:
        if w not in seen:
            seen.append(w)
    return " ".join(seen[:n]) or "technology office"


def _jpeg_data_uri(data: bytes, width: int, height: int) -> str:
    from PIL import Image

    from app.services.image_gen import cover_fit

    png = cover_fit(data, width, height)
    im = Image.open(io.BytesIO(png)).convert("RGB")
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=90)
    return data_uri(buf.getvalue(), "image/jpeg")


async def _asset_bytes(asset: MediaAsset) -> bytes | None:
    p = _abs(asset.path)
    return await asyncio.to_thread(p.read_bytes) if p else None


async def background(session: AsyncSession, org_id, brief: str, width: int, height: int, mode: str = "auto",
                     asset_id: str | None = None) -> tuple[str | None, MediaAsset | None, str]:
    """Background photo for templates -> (data URI | None, asset | None, note).

    mode: auto (AI if configured, else stock, else gradient) | ai | stock | gradient.
    """
    from app.services import image_gen, stock

    if asset_id:
        try:
            a = await session.get(MediaAsset, uuid.UUID(str(asset_id)))
        except ValueError:
            a = None
        if a and a.kind == "image":
            raw = await _asset_bytes(a)
            if raw:
                return await asyncio.to_thread(_jpeg_data_uri, raw, width, height), a, "library"
    mode = (mode or "auto").lower()
    if mode in ("gradient", "none", "brand"):
        return None, None, "gradient"
    notes = []
    team = await _team_visual(session, org_id, brief, width, height)
    if team is not None:
        raw = await _asset_bytes(team)
        if raw:
            return await asyncio.to_thread(_jpeg_data_uri, raw, width, height), team, "team"
    ai_ok = await _ai_images_allowed(session)
    if mode in ("auto", "ai") and ai_ok and await image_gen.has_image_provider(session):
        try:
            orient = "portrait" if height > width * 1.1 else "landscape" if width > height * 1.1 else "square"
            prompt, negative = await image_gen.build_prompt(session, brief, orientation=orient)
            img = await image_gen.generate(session, prompt, width, height, negative=negative)
            a = await store_bytes(session, org_id, img.data, "png", source=f"ai:{img.provider}", prompt=prompt,
                                  alt_text=plain(brief)[:300] or None, meta={"model": img.model, "negative": negative}, area="ai")
            return await asyncio.to_thread(_jpeg_data_uri, img.data, width, height), a, "ai"
        except Exception as e:  # noqa: BLE001
            notes.append(f"AI image failed: {e}")
            log.info("AI background failed: %s", e)
    if mode in ("auto", "stock", "ai") and await stock.has_stock(session):
        try:
            orient = stock.orientation_for(width, height)
            a = await stock.find_image(session, keywords(brief), orient)
            if a:
                raw = await _asset_bytes(a)
                if raw:
                    return await asyncio.to_thread(_jpeg_data_uri, raw, width, height), a, "stock"
        except Exception as e:  # noqa: BLE001
            notes.append(f"Stock photo failed: {e}")
    return None, None, "gradient" + (f" ({'; '.join(notes)[:300]})" if notes else "")


def _alt(post: Post, meta: dict, fallback: str) -> str:
    return (meta.get("alt_text") or fallback or post.title or "")[:500]


# ============================================================================ builders
async def _recent_templates(session: AsyncSession, platform: str | None = None, n: int = 4) -> list[str]:
    """Layouts used by the latest generated images (newest first), for variety."""
    q = (select(MediaAsset.meta).where(MediaAsset.source.startswith("template:"), MediaAsset.kind.in_(("image", "gif", "video")))
         .order_by(MediaAsset.created_at.desc()).limit(12))
    out: list[str] = []
    for m in (await session.scalars(q)).all():
        t = (m or {}).get("template")
        if t and (not platform or (m or {}).get("platform") in (None, platform)) and (m or {}).get("index", 1) == 1:
            out.append(t)
        if len(out) >= n:
            break
    return out


def _photo_ok(meta: dict) -> bool:
    return bool(meta.get("image_brief") or meta.get("background_asset_id")) and (meta.get("background") or "auto") != "gradient"


async def _choose(session, post: Post, meta: dict, kind: str) -> str:
    recent = await _recent_templates(session, post.platform)
    return tsel.choose(meta, text=post.text or "", title=post.title or "", kind=kind, photo_ok=_photo_ok(meta), recent=recent)


def _image_template(meta: dict) -> str:
    """Kept for callers that pick without a session (no variety)."""
    return tsel.choose(meta, kind="image", photo_ok=_photo_ok(meta))


_FIELD_KEYS = ("eyebrow", "cta", "bullets", "stat", "stat_label", "source", "quote", "author", "role", "company", "date", "time",
               "place", "speaker", "location", "job_type", "experience", "perks", "names", "left_label", "left", "right_label", "right",
               "steps", "chart", "device", "theme", "lines", "year", "text3d", "screen_title", "before_label", "after_label")


def _occasion_info(meta: dict) -> tuple[str | None, str]:
    occ = meta.get("occasion")
    name = occ.get("name") if isinstance(occ, dict) else (occ if isinstance(occ, str) else "")
    date = ""
    if isinstance(occ, dict) and occ.get("date"):
        try:
            from datetime import date as _d

            d = _d.fromisoformat(str(occ["date"])[:10])
            date = f"{d.day} {d.strftime('%B %Y')}"
        except ValueError:
            date = str(occ["date"])[:30]
    return (str(name)[:60] if name else None), date


def _image_fields(post: Post, meta: dict, template: str | None = None) -> dict:
    v = meta.get("visual") if isinstance(meta.get("visual"), dict) else {}

    def g(key: str):
        val = meta.get(key)
        return val if val not in (None, "", []) else v.get(key)

    headline = g("headline") or post.title or _first_sentence(post.text)
    out = {"headline": headline, "title": headline, "body": meta.get("subheadline") or g("body") or "",
           "stat_label": g("stat_label") or headline}
    for key in _FIELD_KEYS:
        val = g(key)
        if val not in (None, "", []) and key not in out:
            out[key] = val
    if template and template.startswith("greeting_"):
        name, date = _occasion_info(meta)
        if name:
            out["occasion"] = name
        out.setdefault("eyebrow", date)
        if not (meta.get("headline") or v.get("headline")):
            out["headline"] = ""  # the template's own greeting ("Happy Diwali") reads better than the post title
        if not out.get("body"):
            out["body"] = _first_sentence(post.text, 110)
    return out


async def render_template(name: str, fields: dict, width: int, height: int, style: BrandStyle,
                          photo: str | None = None, theme: str | None = None) -> bytes:
    from app.core.db import release

    await release()  # in a job: rendering shouldn't hold an idle database connection
    spec = TEMPLATES[name]
    if spec.three_d:
        return await render_3d_png(name, fields, width, height, style)
    html = render_html(name, fields, width, height, style, photo=photo, theme=theme)
    return await render.render_png(html, width, height, transparent=spec.name == "video_caption_overlay")


# ---------------------------------------------------------------------------- 3D
THREE_D = {"clip_seconds": 6.0, "fps": 30, "quality": 0.6, "max_seconds": 10.0}
_GL: dict = {}


async def webgl_ok() -> bool:
    """Whether headless WebGL works here (probed once per process)."""
    if "ok" not in _GL:
        try:
            html = ("<html><body><canvas id=c></canvas><script>var g=document.getElementById('c').getContext('webgl2')||"
                    "document.getElementById('c').getContext('webgl');document.body.setAttribute('data-ready','1');"
                    "window.__glError=g?null:'no webgl';</script></body></html>")
            await render.render_png(html, 32, 32, require_ok=True)
            _GL["ok"] = True
        except Exception as e:  # noqa: BLE001
            log.info("WebGL unavailable: %s", e)
            _GL["ok"] = False
    return _GL["ok"]


async def _ui_screens(style: BrandStyle) -> list[str]:
    from app.services.media_templates.three_d import screen_html

    out = []
    for i, (sw, sh) in enumerate([(540, 1100), (900, 600), (900, 600)]):
        png = await render.render_png(screen_html(style, sw, sh, i), sw, sh)
        out.append(data_uri(png, "image/png"))
    return out


async def _three_d_inputs(session, fields: dict, style: BrandStyle, scene: str, model_asset_id=None,
                          screenshot: str | None = None) -> tuple[dict, dict | None]:
    """Fields + in-memory assets a 3D scene needs (model file, device screens)."""
    from app.services.media_templates.three_d import ASSET_HOST

    f = dict(fields)
    assets = None
    if scene == "model":
        a = None
        if model_asset_id and session is not None:
            try:
                a = await session.get(MediaAsset, uuid.UUID(str(model_asset_id)))
            except ValueError:
                a = None
        p = _abs(a.path) if a is not None and a.kind == "model3d" else None
        if p is None and f.get("demo_model"):
            from app.services.media_templates.three_d import demo_glb

            url = f"{ASSET_HOST}/model.glb"
            assets = {url: (demo_glb(), "model/gltf-binary")}
        elif p is None:
            raise MediaUnavailable("Choose a 3D model (.glb or .gltf) from the library first.")
        else:
            ext = "glb" if a.mime == "model/gltf-binary" else "gltf"
            url = f"{ASSET_HOST}/model.{ext}"
            assets = {url: (await asyncio.to_thread(p.read_bytes), a.mime)}
        f["model_url"] = url
    if scene == "cards" and not f.get("screens"):
        f["screens"] = ([screenshot] if screenshot else []) + await _ui_screens(style)
    return f, assets


def _scene_of(name: str) -> str:
    return name.removeprefix("scene3d_")


async def render_3d_png(name: str, fields: dict, width: int, height: int, style: BrandStyle, *, session=None,
                        model_asset_id=None, screenshot: str | None = None) -> bytes:
    from app.core.db import release

    f, assets = await _three_d_inputs(session, fields, style, _scene_of(name), model_asset_id or fields.get("model_asset_id"), screenshot)
    await release()  # in a job: rendering shouldn't hold an idle database connection
    html = render_html(name, f, width, height, style, motion="still", duration=THREE_D["clip_seconds"])
    return await render.render_png(html, width, height, require_ok=True, assets=assets, at=THREE_D["clip_seconds"] / 2, timeout_s=60)


async def render_3d_clip(name: str, fields: dict, width: int, height: int, style: BrandStyle, out: Path, *, seconds: float,
                         loop: bool = True, session=None, model_asset_id=None, fps: int | None = None, quality: float | None = None,
                         screenshot: str | None = None) -> Path:
    from app.core.db import release

    f, assets = await _three_d_inputs(session, fields, style, _scene_of(name), model_asset_id or fields.get("model_asset_id"), screenshot)
    await release()  # in a job: rendering shouldn't hold an idle database connection
    f["quality"] = quality or THREE_D["quality"]
    seconds = min(THREE_D["max_seconds"], seconds)
    html = render_html(name, f, width, height, style, motion="loop" if loop else "intro", duration=seconds)
    return await render.render_video(html, width, height, seconds, out, fps=fps or THREE_D["fps"], require_ok=True, assets=assets,
                                     timeout_s=900)


def _fallback_2d(name: str) -> str:
    return {"scene3d_logo": "animated_text", "scene3d_cards": "feature_spotlight", "scene3d_model": "hook_bold"}.get(name, "hook_bold")


# ---------------------------------------------------------------------------- gallery previews
PREVIEW_SIZES = ("1080x1080", "1080x1350", "1080x1920", "1920x1080", "1000x1500")


def _brand_key(style: BrandStyle) -> str:
    return hashlib.sha1(repr((style.name, style.website, style.colors, style.heading_font, style.body_font,
                              hashlib.sha1((style.logo_uri or "").encode()).hexdigest())).encode()).hexdigest()[:16]


async def template_preview(org_id, style: BrandStyle, name: str, size: str = "1080x1350", theme: str | None = None) -> Path:
    """JPEG thumbnail (480 px wide) of a template with its sample content in this brand; cached on disk."""
    from PIL import Image

    spec = TEMPLATES[name]
    if size not in PREVIEW_SIZES:
        size = "1080x1350"
    theme = theme if theme in ("dark", "light", "brand") else None
    key = hashlib.sha1(f"v4|{name}|{size}|{theme}|{_brand_key(style)}".encode()).hexdigest()[:24]
    folder = storage.root() / "cache" / "previews" / str(org_id)
    path = folder / f"{key}.jpg"
    if path.exists():
        return path
    w, h = (int(x) for x in size.split("x"))
    fields = dict(spec.sample or {})
    if spec.three_d:
        fields["demo_model"] = True
        try:
            png = await render_3d_png(name, fields, w, h, style)
        except (render.RenderError, MediaUnavailable):
            png = await render_template(_fallback_2d(name), {**fields, "lines": [fields.get("headline") or spec.label]}, w, h, style)
    else:
        png = await render_template(name, fields, w, h, style, theme=theme)

    def shrink() -> bytes:
        im = Image.open(io.BytesIO(png)).convert("RGB")
        im.thumbnail((480, 480 * h // w), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=84, optimize=True)
        return buf.getvalue()

    data = await asyncio.to_thread(shrink)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)
    return path


# ---------------------------------------------------------------------------- image
async def _make_image(session, post: Post, meta: dict, style: BrandStyle, size: tuple[int, int],
                      template: str | None = None, theme: str | None = None) -> MediaAsset:
    w, h = size
    if template is None and not meta.get("background_asset_id"):
        demo_img = await _demo_image(session, post, meta, style, w, h)
        if demo_img is not None:
            return demo_img
    tname = template or await _choose(session, post, meta, "image")
    fields = _image_fields(post, meta, tname)
    spec = TEMPLATES[tname]
    photo, bg_asset, note = None, None, "gradient"
    wants_photo = spec.photo and (tname in ("photo_headline", "carousel_cover") or (meta.get("background") in ("ai", "stock"))
                                  or meta.get("background_asset_id"))
    if spec.photo and wants_photo:
        brief = meta.get("image_brief") or fields["headline"] or post.topic or ""
        photo, bg_asset, note = await background(session, post.organization_id, brief, w, h,
                                                 meta.get("background") or "auto", meta.get("background_asset_id"))
    m = {"template": tname, "background": note.split(" ")[0], "platform": post.platform}
    if spec.three_d:
        try:
            png = await render_3d_png(tname, fields, w, h, style, session=session, model_asset_id=meta.get("model_asset_id"))
        except render.RenderError as e:
            log.info("3D render failed, using a 2D layout: %s", e)
            m["fallback_from"] = tname
            tname = _fallback_2d(tname)
            m["template"] = tname
            png = await render_template(tname, fields, w, h, style, theme=theme or fields.get("theme"))
    else:
        png = await render_template(tname, fields, w, h, style, photo=photo, theme=theme or fields.get("theme"))
    if bg_asset:
        m["background_asset_id"] = str(bg_asset.id)
    if note.startswith("gradient ("):
        m["background_note"] = note
    if theme:
        m["theme"] = theme
    alt_fallback = plain(fields.get("headline") or fields.get("quote") or fields.get("stat_label") or fields.get("occasion") or "")
    return await store_bytes(session, post.organization_id, png, "png", source=f"template:{tname}", kind="image",
                             alt_text=_alt(post, meta, alt_fallback), meta=m, width=w, height=h,
                             prompt=bg_asset.prompt if bg_asset else None)


async def _demo_image(session, post: Post, meta: dict, style: BrandStyle, w: int, h: int) -> MediaAsset | None:
    """A post about one of your products: its real screen in a device frame under the headline."""
    from app.services import demos

    _, shots = await _demo_footage(session, post, "phone" if h > w * 1.2 else "laptop")
    if not shots:
        return None
    shot = shots[0]
    vis = meta.get("visual") or {}
    headline = plain(vis.get("headline") or meta.get("headline") or post.title or _first_sentence(post.text or "", 70) or "")
    headline = headline.replace("*", "")
    try:
        png = await demos.framed_png(style, shot, w, h, headline=headline[:90], eyebrow=plain(vis.get("eyebrow") or "")[:30])
    except Exception as e:  # noqa: BLE001
        log.info("demo image failed: %s", e)
        return None
    return await store_bytes(session, post.organization_id, png, "png", source="template:demo", kind="image",
                             alt_text=_alt(post, meta, f"{headline}. Screenshot of {(shot.meta or {}).get('demo') or 'the product'}"),
                             meta={"template": "demo", "demo_of": (shot.meta or {}).get("demo"), "screen_asset_id": str(shot.id),
                                   "platform": post.platform}, width=w, height=h)


# ---------------------------------------------------------------------------- carousel / document
def _slides(post: Post, meta: dict, max_total: int) -> tuple[dict, list[dict], dict]:
    raw = meta.get("slides") or []
    items: list[dict] = []
    for s in raw if isinstance(raw, list) else []:
        if isinstance(s, dict):
            heading = s.get("heading") or s.get("title") or ""
            body = s.get("body") or s.get("text") or ""
            if heading or body:
                items.append({"heading": heading, "body": body, "bullets": s.get("bullets")})
        elif isinstance(s, str) and s.strip():
            items.append({"heading": s.strip(), "body": ""})
    if not items:  # derive from the post text: one slide per paragraph
        paras = [p.strip() for p in re.split(r"\n\s*\n|\n", plain(post.text or "")) if p.strip() and not p.strip().startswith("#")]
        for p in paras[1:7]:
            head = _first_sentence(p, 70)
            rest = p[len(head):].strip() if p.startswith(head.rstrip("…")) else ""
            items.append({"heading": head, "body": rest})
    max_content = max(1, min(6, max_total - 2))
    items = items[:max_content]
    cover = {"headline": meta.get("headline") or post.title or _first_sentence(post.text) or (items[0]["heading"] if items else ""),
             "body": meta.get("subtitle") or meta.get("subheadline") or "", "eyebrow": meta.get("eyebrow") or ""}
    cta = {"heading": meta.get("cta_heading") or "Found this useful?",
           "body": meta.get("cta_body") or "Save it for later and share it with your team.", "cta": meta.get("cta") or ""}
    return cover, items, cta


async def _render_slides(post: Post, meta: dict, style: BrandStyle, size: tuple[int, int], max_total: int,
                         cover_photo: str | None = None) -> list[tuple[str, bytes, str]]:
    cover, items, cta = _slides(post, meta, max_total)
    total = len(items) + 2
    w, h = size
    jobs = [("carousel_cover", {**cover, "total": total}, cover_photo, plain(cover["headline"]))]
    for i, s in enumerate(items):
        jobs.append(("carousel_slide", {**s, "index": i + 2, "total": total, "number": i + 1, "theme": meta.get("slide_theme")},
                     None, plain(f"{s['heading']}. {s.get('body') or ''}")))
    jobs.append(("carousel_cta", {**cta, "index": total, "total": total}, None, plain(cta["heading"])))
    pngs = await asyncio.gather(*[render_template(n, f, w, h, style, photo=p, theme=f.get("theme")) for n, f, p, _ in jobs])
    return [(n, png, alt) for (n, _, _, alt), png in zip(jobs, pngs)]


async def _make_carousel(session, post: Post, meta: dict, style: BrandStyle, size: tuple[int, int], max_images: int) -> list[MediaAsset]:
    w, h = size
    photo = None
    if meta.get("image_brief") and (meta.get("background") or "auto") != "gradient":
        photo, _, _ = await background(session, post.organization_id, meta["image_brief"], w, h, meta.get("background") or "auto",
                                       meta.get("background_asset_id"))
    slides = await _render_slides(post, meta, style, size, min(MAX_SLIDES, max(3, max_images)), cover_photo=photo)
    group = uuid.uuid4().hex[:12]
    alts = meta.get("slide_alt_texts") or []
    out = []
    for i, (name, png, alt) in enumerate(slides):
        a = alts[i] if i < len(alts) and alts[i] else (meta.get("alt_text") if i == 0 and meta.get("alt_text") else alt)
        out.append(await store_bytes(session, post.organization_id, png, "png", source=f"template:{name}", kind="image",
                                     alt_text=str(a)[:500], width=w, height=h,
                                     meta={"group": group, "index": i + 1, "total": len(slides), "template": name, "platform": post.platform}))
    return out


async def _make_document(session, post: Post, meta: dict, style: BrandStyle) -> MediaAsset:
    size = _size(meta, DOC_SIZE)
    slides = await _render_slides(post, meta, style, size, MAX_SLIDES)
    pdf = await render.pngs_to_pdf([png for _, png, _ in slides])
    poster = await _side_file(post.organization_id, slides[0][1], "png")
    title = plain(meta.get("headline") or post.title or _first_sentence(post.text))
    return await store_bytes(session, post.organization_id, pdf, "pdf", source="template:document", kind="document",
                             mime="application/pdf", alt_text=_alt(post, meta, title), width=size[0], height=size[1],
                             meta={"pages": len(slides), "poster_path": poster, "title": title[:200], "platform": post.platform})


# ---------------------------------------------------------------------------- GIF / animation
def _motion_fields(post: Post, meta: dict) -> dict:
    lines = as_list(meta.get("lines"), 5)
    if not lines:
        head = meta.get("headline") or post.title or _first_sentence(post.text, 70)
        lines = [head] if head else []
        extra = [s.get("heading") for s in (meta.get("slides") or []) if isinstance(s, dict) and s.get("heading")]
        extra = extra or as_list(meta.get("bullets"))
        if not extra and post.text:
            sentences = [x.strip() for x in re.split(r"(?<=[.!?])\s+", plain(post.text)) if 8 < len(x.strip()) < 90]
            extra = [x for x in sentences if plain(x).rstrip(".!?").lower() != plain(head or "").rstrip(".!?").lower()][:2]
        lines += [x for x in extra[:2] if x and x != head]
    return {"lines": lines, "eyebrow": meta.get("eyebrow") or "", "cta": meta.get("cta") or ""}


async def _make_motion(session, post: Post, meta: dict, style: BrandStyle, size: tuple[int, int], gif: bool,
                       template: str | None = None, theme: str | None = None) -> MediaAsset:
    cfg = MOTION["gif" if gif else "animation"]
    w, h = size
    if gif and w > cfg["max_width"]:
        h = int(round(h * cfg["max_width"] / w))
        w = cfg["max_width"]
    w, h = w - w % 2, h - h % 2
    seconds = min(6.0, cfg["seconds"]) if gif else cfg["seconds"]
    tname = template or await _choose(session, post, meta, "gif" if gif else "animation")
    fields = {**_image_fields(post, meta, tname), **(_motion_fields(post, meta) if tname == "animated_text" else {})}
    spec = TEMPLATES[tname]
    photo = None
    if spec.photo and (meta.get("background_asset_id") or meta.get("background") in ("ai", "stock")):
        photo, _, _ = await background(session, post.organization_id, meta.get("image_brief") or fields["headline"] or "", w, h,
                                       meta.get("background") or "gradient", meta.get("background_asset_id"))
    tmp = render.tmp_dir("motion-")
    m = {"template": tname, "platform": post.platform, "fps": cfg["fps"]}
    try:
        mp4 = tmp / "anim.mp4"
        if spec.three_d:
            try:
                await render_3d_clip(tname, fields, w, h, style, mp4, seconds=seconds, loop=True, session=session,
                                     model_asset_id=meta.get("model_asset_id"), fps=cfg["fps"])
            except render.RenderError as e:
                log.info("3D clip failed, using a 2D layout: %s", e)
                m["fallback_from"] = tname
                tname = m["template"] = _fallback_2d(tname)
                spec = TEMPLATES[tname]
        if not spec.three_d:
            html = render_html(tname, fields, w, h, style, photo=photo, theme=theme or fields.get("theme"),
                               motion="loop" if gif else "intro", duration=seconds)
            await render.render_video(html, w, h, seconds, mp4, fps=cfg["fps"])
        poster = await render.poster_frame(mp4, tmp / "poster.jpg", at=0.0 if gif else max(0.1, min(seconds - 2.2, 2.8)))
        poster_rel = await _side_file(post.organization_id, poster.read_bytes(), "jpg")
        alt = _alt(post, meta, " ".join(plain(x) for x in (fields.get("lines") or [fields.get("headline") or ""])))
        m["poster_path"] = poster_rel
        if theme:
            m["theme"] = theme
        if gif:
            g = await render.mp4_to_gif(mp4, tmp / "anim.gif", max_width=cfg["max_width"], fps=cfg["fps"], max_seconds=seconds)
            m["mp4_path"] = await _side_file(post.organization_id, mp4.read_bytes(), "mp4")
            return await store_file(session, post.organization_id, g, "gif", source=f"template:{tname}", kind="gif",
                                    mime="image/gif", alt_text=alt, duration=seconds, meta=m)
        m["animated"] = True
        return await store_file(session, post.organization_id, mp4, "mp4", source=f"template:{tname}", kind="video",
                                mime="video/mp4", alt_text=alt, width=w, height=h, duration=seconds, meta=m)
    finally:
        render.rm_tree(tmp)


# ---------------------------------------------------------------------------- live coding
async def _live_clip(session, post: Post, meta: dict, live: dict, w: int, h: int, seconds: float, style: BrandStyle,
                     out: Path, notes: list[str], *, heading: str = "", fps: int = 30, captions: bool = True) -> Path:
    """A live-coding scene: the code really run on your computer's helper (code_runner), then typed, explained and
    run on screen in a real-looking IDE (media_templates/ide.py), timed to the teacher's voice."""
    from app.services import code_runner
    from app.services.media_templates import ide

    live = await code_runner.run_live(session, post, live, notes)
    html = ide.scene_html(live, seconds, width=w, height=h, heading=heading, course=meta.get("course_title") or "",
                          lang_ui=meta.get("lang") or "en", primary=(style.colors or {}).get("primary") or "#2563eb",
                          captions=captions)
    return await render.render_video(html, w, h, seconds, out, fps=fps, require_ok=True)


# ---------------------------------------------------------------------------- short video
def _script(post: Post, meta: dict) -> list[dict]:
    scenes = []
    for s in meta.get("video_script") or []:
        if isinstance(s, dict) and (s.get("caption") or s.get("voiceover")):
            scenes.append({"caption": str(s.get("caption") or "")[:220], "voiceover": str(s.get("voiceover") or "")[:600],
                           "query": s.get("query") or s.get("visual") or s.get("broll") or "",
                           **({"code": s["code"]} if isinstance(s.get("code"), dict) and s["code"].get("text") else {}),
                           **({"live": s["live"]} if isinstance(s.get("live"), dict) and s["live"].get("steps") else {})})
    if not scenes:
        for s in (meta.get("slides") or [])[:6]:
            if isinstance(s, dict) and s.get("heading"):
                scenes.append({"caption": s["heading"], "voiceover": f"{s['heading']}. {s.get('body') or ''}".strip(), "query": ""})
    if not scenes and post.text:
        sentences = [x.strip() for x in re.split(r"(?<=[.!?])\s+", plain(re.sub(r"#\w+", "", post.text))) if len(x.strip()) > 8]
        for x in sentences[:5]:
            scenes.append({"caption": _first_sentence(x, 90), "voiceover": x, "query": ""})
    return scenes[:8]


def music_files() -> list[Path]:
    d = storage.local_dir("music")
    if not d.exists():
        return []
    return sorted(p for p in d.iterdir() if p.suffix.lower() in (".mp3", ".m4a", ".aac", ".wav", ".ogg") and p.is_file())


async def _mesh_png(style: BrandStyle, w: int, h: int, key: str, path: Path, variant: int = 0, icon_name: str | None = None) -> Path:
    """Branded motion background still (Ken Burns adds the movement): aurora, brand gradient or spotlight."""
    from app.services.media_templates.kit import Kit

    from app.services.media_templates.kit import icon

    theme, var = [("dark", "aurora"), ("brand", "aurora"), ("dark", "spot"), ("dark", "aurora"), ("brand", "spot")][variant % 5]
    k = Kit(w, h, style, theme=theme, key=key)
    deco = k.rings("100%" if variant % 2 else "0%", "0%" if variant % 3 else "100%", 420, 5, .12)
    if icon_name:  # a large, faint outline icon for the scene's topic (lower corner, clear of the captions)
        side = "right" if variant % 2 == 0 else "left"
        deco += (f"<div style='position:absolute;{side}:{k.px(-90)};bottom:{h * .16:.0f}px;color:rgba(255,255,255,.10);transform:rotate({-8 if side == 'right' else 8}deg)'>"
                 f"{icon(icon_name, k.px(620), sw=1.1)}</div>")
    html = k.document(f"<div class='canvas'>{k.bg(None, variant=var)}{deco}</div>")
    path.write_bytes(await render.render_png(html, w, h))
    return path


async def _demo_footage(session, post: Post, view: str) -> tuple[list[MediaAsset], list[MediaAsset]]:
    """(recordings, screenshots) of the product this post is about, if Brand → Visuals lists it."""
    from app.services import demos, media_policy

    try:
        demo = demos.find(await media_policy.get(session), post.topic, post.title, post.text)
        if demo is None:
            return [], []
        items = [a for a in await demos.ensure_captured(session, post.organization_id, demo) if _abs(a.path)]
    except Exception as e:  # noqa: BLE001
        log.info("product demo lookup failed: %s", e)
        return [], []
    seed = str(post.id)
    vids = demos.pick(items, kind="video", view=view, seed=seed)
    shots = demos.pick(items, kind="image", view=view, seed=seed) or demos.pick(items, kind="image", seed=seed)
    return vids, shots


async def _ai_images_allowed(session) -> bool:
    """Brand → Visuals "Team photos and stock only": no AI-invented images or clips in posts."""
    from app.services import media_policy

    return (await media_policy.get(session)).ai_images


async def _team_visual(session, org_id, text: str, w: int, h: int) -> MediaAsset | None:
    """Brand → Visuals "Only our team": a scene that needs people gets a NEW AI photo of one of your team members,
    made from their team photo (the face is kept; pose, clothes and setting are new). The uploaded photo itself is
    never put in a post. Without an image service that accepts a reference photo, the scene shows no people."""
    from app.services import image_gen, media_policy

    pol = await media_policy.get(session)
    if pol.people != "team" or not media_policy.mentions_people(text):
        return None
    ref = await media_policy.team_photo(session, seed=text)
    raw = await _asset_bytes(ref) if ref is not None and _abs(ref.path) else None
    if not raw:
        return None
    try:
        img = await image_gen.generate_from_reference(session, plain(text)[:600], raw, ref.mime or "image/jpeg", w, h)
    except Exception as e:  # noqa: BLE001 - no reference-capable service: fall back to visuals without people
        log.info("team photo scene not made: %s", e)
        session.info["team_note"] = (f"Scenes with your team were made without people: {str(e)[:300]} "
                                     "Add credits to Google Gemini image (or add OpenAI GPT Image) in Integrations.")
        return None
    return await store_bytes(session, org_id, img.data, "png", source=f"ai:{img.provider}", kind="image",
                             prompt=img.prompt, alt_text=plain(text)[:300] or None, area="ai", width=w, height=h,
                             meta={"model": img.model, "ai_person": True, "team_ref": str(ref.id)})


async def _scene_visual(session, org_id, query: str, w: int, h: int, mode: str, tmp: Path, i: int,
                        min_duration: float, allow_team: bool = True) -> tuple[Path | None, str, str]:
    """(file, 'image'|'video', source) for a scene."""
    from app.services import image_gen, stock

    team = await _team_visual(session, org_id, query, w, h) if allow_team else None
    if team is not None:
        return _abs(team.path), "image", "team"
    orient = stock.orientation_for(w, h)
    if mode in ("auto", "stock") and await stock.has_stock(session):
        try:
            a = await stock.find_video(session, query, orient, min_duration=min_duration)
            if a and _abs(a.path):
                return _abs(a.path), "video", a.source
        except Exception as e:  # noqa: BLE001
            log.info("stock clip failed: %s", e)
    if mode in ("auto", "ai") and await _ai_images_allowed(session) and await image_gen.has_image_provider(session):
        try:
            prompt, negative = await image_gen.build_prompt(session, query, orientation="portrait" if h > w else "landscape")
            img = await image_gen.generate(session, prompt, w, h, negative=negative)
            a = await store_bytes(session, org_id, img.data, "png", source=f"ai:{img.provider}", prompt=prompt,
                                  alt_text=query[:300], meta={"model": img.model}, area="ai")
            return _abs(a.path), "image", a.source
        except Exception as e:  # noqa: BLE001
            log.info("AI scene image failed: %s", e)
    if mode in ("auto", "stock", "ai") and await stock.has_stock(session):
        try:
            a = await stock.find_image(session, query, orient)
            if a and _abs(a.path):
                return _abs(a.path), "image", a.source
        except Exception as e:  # noqa: BLE001
            log.info("stock photo failed: %s", e)
    return None, "image", "gradient"


_THREE_FOR = [(r"global|world|countr|remote|international", "scene3d_globe"), (r"data|stream|integrat|sync|flow|api", "scene3d_particles"),
              (r"app|product|dashboard|hrms|screen|platform", "scene3d_cards")]
TRANSITIONS = ("smoothleft", "fade", "zoomin", "slideup", "hblur", "fade")


def _three_scene_for(text: str) -> str:
    for rx, name in _THREE_FOR:
        if re.search(rx, text, re.I):
            return name
    return "scene3d_neural"


async def _make_video(session, post: Post, meta: dict, style: BrandStyle, size: tuple[int, int]) -> MediaAsset:
    """Short vertical video (YouTube Shorts / Instagram Reels style): hook in the first 2 s, 4-8 scenes paced by the
    voice-over, footage (stock clip / AI image / 3D scene / branded motion background) with Ken Burns and
    varied transitions, kinetic captions and word-by-word subtitles synced to the voice, a progress bar,
    and an animated end card with the logo and call to action."""
    from app.services import tts, video
    from app.services.media_templates import motion as motion_tpl
    from app.services.media_templates.kit import Kit

    w, h = size
    w, h = w - w % 2, h - h % 2
    script = _script(post, meta)
    if not script:
        raise MediaUnavailable("This video has no script. Add scenes with captions and voice-over text.")
    tmp = render.tmp_dir("video-")
    try:
        # 1. voice-over per scene (all or nothing, so pacing stays consistent)
        voice = meta.get("voice") or None
        voice_on = meta.get("voiceover", True) is not False
        clips: list[tts.TtsResult | None] = [None] * len(script)
        voice_note = None
        if voice_on and any(s["voiceover"] for s in script):
            try:  # one natural take for the whole script, cut per scene
                from app.services import voice_clone

                custom = await voice_clone.choice_for(session, post)
                clips = await tts.synthesize_lines(session, [s["voiceover"] or "" for s in script], tmp, voice=voice,
                                                   custom=custom)
            except WaitForNetwork:
                raise  # the custom voice's computer is off: the post waits for it
            except Exception as e:  # noqa: BLE001
                raise voice_failed(e) from e  # never a narrated video without its voice
        # 2. pacing: the voice drives each scene; the hook stays short
        durations = []
        for i, (s, c) in enumerate(zip(script, clips)):
            d = (c.duration + 0.55) if c else min(6.0, max(2.6, len(plain(s["caption"])) / 13 + 1.2))
            if i == 0 and not c:
                d = min(d, 2.6)
            durations.append(max(1.8, d))
        outro_d = 2.8
        total = sum(durations) + outro_d
        if total < VIDEO_MIN_S:  # stretch to the minimum length
            k = (VIDEO_MIN_S - outro_d) / max(0.1, sum(durations))
            durations = [d * k for d in durations]
        elif total > VIDEO_MAX_S and not any(clips):
            k = (VIDEO_MAX_S - outro_d) / sum(durations)
            durations = [max(2.0, d * k) for d in durations]
        starts, t = [], 0.0
        for d in durations:
            starts.append(t)
            t += d
        body_len = t
        # 3. visuals per scene
        mode = meta.get("visuals") or meta.get("background") or "auto"
        use_3d = mode == "3d" or bool(meta.get("three_d")) and mode != "gradient"
        if use_3d and not await webgl_ok():
            use_3d = False
        scenes: list[video.Scene] = []
        sources, styles = [], []
        ai_clip_budget = 3 if meta.get("ai_video") and await _ai_images_allowed(session) else 0
        three_budget = 2
        used_icons: list[str] = []
        course = bool(meta.get("course_id"))  # Academy Shorts: teaching visuals, no product demos or team
        live_notes: list[str] = []
        demo_videos, demo_shots = ([], []) if course else await _demo_footage(session, post, "phone" if h > w else "laptop")
        for i, (s, d) in enumerate(zip(script, durations)):
            await release_db(session)
            query = s["query"] or keywords(f"{s['caption']} {s['voiceover']} {meta.get('image_brief') or ''}")
            vis, vkind, src = None, "image", "gradient"
            if s.get("live"):
                try:
                    vis = await _live_clip(session, post, meta, s["live"], w, h, d + video.XFADE + .1, style,
                                           tmp / f"live_{i:02d}.mp4", live_notes, fps=VIDEO_FPS, captions=False)
                    vkind, src = "video", "code"
                except WaitForNetwork:
                    raise
                except Exception as e:  # noqa: BLE001
                    log.info("live coding scene failed: %s", e)
                    live_notes.append(f"A live-coding scene couldn't be drawn: {str(e)[:160]}")
                    vis = None
            if vis is None and s.get("code"):
                try:
                    from app.services.media_templates import lesson as lesson_tpl
                    from app.services.media_templates.kit import Kit as _Kit

                    vis = tmp / f"code_{i:02d}.png"
                    vis.write_bytes(await render.render_png(lesson_tpl.code_card_html(_Kit(w, h, style, theme="dark"), s["code"]), w, h))
                    src = "code"
                except Exception as e:  # noqa: BLE001
                    log.info("code card failed: %s", e)
                    vis = None
            if vis is None and i > 0 and i % 2 == 1 and (demo_videos or demo_shots) and mode != "gradient":
                # a post about one of your products shows it working (Brand → Visuals → Product demos)
                try:
                    if demo_videos and (i // 2) % 2 == 0 or not demo_shots:
                        a = demo_videos[(i // 2) % len(demo_videos)]
                        vis, vkind, src = _abs(a.path), "video", "demo"
                    else:
                        from app.services import demos

                        a = demo_shots[(i // 2) % len(demo_shots)]
                        png = await demos.framed_png(style, a, w, h)
                        vis = tmp / f"demo_{i:02d}.png"
                        vis.write_bytes(png)
                        vkind, src = "image", "demo"
                except Exception as e:  # noqa: BLE001
                    log.info("demo scene failed: %s", e)
                    vis = None
            if ai_clip_budget and await video.video_provider(session):
                try:
                    vis = await video.replicate_generate(session, f"{query}. Cinematic, no text.", tmp / f"ai_{i:02d}.mp4",
                                                         aspect_ratio="9:16" if h > w else "16:9")
                    vkind, src = "video", "ai:video"
                    ai_clip_budget -= 1
                except Exception as e:  # noqa: BLE001
                    log.info("AI clip failed: %s", e)
                    vis = None
            if vis is None and use_3d and three_budget and (i == 0 or i == len(script) // 2):
                try:
                    name = _three_scene_for(f"{s['caption']} {s['voiceover']} {post.topic or ''}") if i else "scene3d_neural"
                    if i == 0 and mode == "3d":
                        name = _three_scene_for(f"{s['caption']} {s['voiceover']}")
                    vis = await render_3d_clip(name, {"bare": True}, w, h, style, tmp / f"3d_{i:02d}.mp4",
                                               seconds=d + video.XFADE + .1, loop=True, fps=VIDEO_FPS, quality=.5)
                    vkind, src = "video", "3d:" + name.removeprefix("scene3d_")
                    three_budget -= 1
                except Exception as e:  # noqa: BLE001
                    log.info("3D scene failed: %s", e)
                    vis = None
            if vis is None and mode not in ("gradient", "3d"):
                vis, vkind, src = await _scene_visual(session, post.organization_id, query, w, h, mode, tmp, i, d,
                                                      allow_team=not course and sources.count("team") < 2)  # at most 2 per video
            if vis is None:
                from app.services.media_templates.kit import icon_for

                ic = icon_for(f"{s['caption']} {s['voiceover']}", i)
                if ic in used_icons:
                    ic = icon_for("", i + len(used_icons))
                used_icons.append(ic)
                vis = await _mesh_png(style, w, h, f"{post.id}-{i}", tmp / f"mesh_{i:02d}.png", variant=i, icon_name=ic)
            sources.append(src)
            footage = src not in ("gradient", "code") and not src.startswith("3d:")
            styles.append("caption" if footage or src == "code" else "panel" if src.startswith("3d:") else "kinetic")
            scenes.append(video.Scene(duration=d, visual=vis, visual_kind=vkind, overlay=None,
                                      zoom=("none" if vkind == "video" else "still") if src == "code" else ("in", "right", "out", "left")[i % 4],
                                      transition=TRANSITIONS[i % len(TRANSITIONS)]))
        # 4. overlay track: kinetic captions + subtitles synced to the voice + progress bar + logo
        title = plain(meta.get("headline") or post.title or "")
        ov_scenes = []
        for i, (s, d, st, c) in enumerate(zip(script, durations, starts, clips)):
            vo_start = st + 0.25
            if c and c.words:
                wl = [(vo_start + x.start, vo_start + x.end, x.text) for x in c.words]
            elif c:
                wl = [(vo_start + x.start, vo_start + x.end, x.text) for x in tts._estimate_words(s["voiceover"], c.duration)]
            else:
                wl = []
            cap = s["caption"] or (title if i == 0 else "")
            ov_scenes.append({"start": st, "end": st + d, "caption": cap, "words": wl, "style": styles[i],
                              "kind": "hook" if i == 0 else "scene"})
        k = Kit(w, h, style, theme="dark", transparent=True, motion="intro", duration=body_len)
        ov_html = motion_tpl.short_overlay(k, {"scenes": ov_scenes, "total": body_len + outro_d})
        overlay_mov = await render.render_alpha_video(ov_html, w, h, body_len, tmp / "overlay.mov", fps=VIDEO_FPS)
        # 5. end card (animated logo sting + CTA)
        ek = Kit(w, h, style, theme="dark", motion="intro", duration=outro_d)
        end_html = motion_tpl.end_card(ek, {"heading": meta.get("cta_heading") or title or style.name,
                                             "body": meta.get("cta_body") or (style.website or ""), "cta": meta.get("cta") or ""})
        await release_db(session)
        end_mp4 = await render.render_video(end_html, w, h, outro_d + video.XFADE, tmp / "end.mp4", fps=VIDEO_FPS)
        scenes.append(video.Scene(duration=outro_d, visual=end_mp4, visual_kind="video", zoom="none", transition="fade"))
        # 6. audio: voice clips at scene starts, optional music ducked under the voice
        voice_clips = [(c.path, st + 0.25) for c, st in zip(clips, starts) if c]
        music = None
        if meta.get("music") != "none":
            files = music_files()
            if meta.get("music") and (storage.local_dir("music") / Path(str(meta["music"])).name).exists():
                music = storage.root() / "music" / Path(str(meta["music"])).name
            elif files:
                music = files[int(hashlib.sha1(str(post.id or post.title).encode()).hexdigest(), 16) % len(files)]
        out = tmp / "video.mp4"
        await release_db(session)
        info = await video.build_video(scenes, out, w, h, work=tmp, voice_clips=voice_clips, music=music, fps=VIDEO_FPS,
                                       overlay_video=overlay_mov, overlay_until=body_len, progress_color=style.colors["secondary_light"])
        poster = await render.poster_frame(out, tmp / "poster.jpg", at=min(1.2, info["duration"] / 3))
        poster_rel = await _side_file(post.organization_id, poster.read_bytes(), "jpg")
        captions = [s["caption"] for s in script]
        m = {"poster_path": poster_rel, "scenes": len(script), "visual_sources": sources, "platform": post.platform,
             "voice": clips[0].voice if any(clips) else None, "voice_provider": next((c.provider for c in clips if c), None),
             "music": music.name if music else None, "captions": captions, "template": "short", "fps": VIDEO_FPS,
             "subtitles": any(sc["words"] for sc in ov_scenes)}
        if voice_note:
            m["voice_note"] = voice_note
        if live_notes:
            m["live_notes"] = live_notes[:6]
        if session.info.pop("team_note", None) and "team" not in sources:
            m["team_note"] = ("Scenes with your team were made without people: no image service that works from a "
                              "reference photo is available (Google Gemini image is out of credits, or add OpenAI GPT "
                              "Image in Integrations).")
        return await store_file(session, post.organization_id, out, "mp4", source="template:video", kind="video",
                                mime="video/mp4", alt_text=_alt(post, meta, " ".join(plain(c) for c in captions)[:500]),
                                width=info["width"], height=info["height"], duration=info["duration"], meta=m)
    finally:
        render.rm_tree(tmp)


LESSON_SIZE = (1280, 720)
LESSON_FPS = 24
LESSON_MAX_S = 14.5 * 60  # YouTube accounts that are not verified can upload up to 15 minutes


async def _lesson_description(session, post: Post, meta: dict, script: list[dict], starts: list[float], total: float,
                              lang: str, asset_meta: dict) -> None:
    """YouTube chapters from the slide timings plus a link to the lesson on the public course page, written into
    the description (post.text)."""
    from app.models.academy import Course
    from app.models.identity import Organization
    from app.services import academy
    from app.services.content import platform_of

    try:
        chs = academy.chapters(script, starts, total, lang)
        url = None
        if meta.get("course_id"):
            course = await session.get(Course, uuid.UUID(str(meta["course_id"])))
            org = await session.get(Organization, post.organization_id)
            if course is not None and org is not None and academy.public_page_on(course):
                url = f"{academy.course_url(org.slug, course)}#lesson-{meta.get('lesson')}"
        if chs:
            asset_meta["chapters"] = chs
        if post.platform == "youtube" and (chs or url):
            post.text = academy.with_chapters(post.text, chs, url, platform_of(post.platform).max_chars)
    except Exception as e:  # noqa: BLE001 - chapters are a nicety; the video still ships
        log.info("lesson chapters skipped: %s", e)


async def _make_lesson_video(session, post: Post, meta: dict, style: BrandStyle) -> MediaAsset:
    """Academy full lesson (16:9, 5-10 min): teaching slides (bullets / steps / diagram nodes revealed one by one,
    highlighted code, quiz with the answer), the teacher's voice in one natural take cut per slide, a 3D scene behind
    the title and closing slides, soft music under the voice, the end card."""
    from app.services import tts, video
    from app.services.media_templates import lesson as lesson_tpl
    from app.services.media_templates import motion as motion_tpl
    from app.services.media_templates.kit import Kit

    script = [s for s in meta.get("lesson_script") or [] if isinstance(s, dict)]
    if not script:
        raise MediaUnavailable("This lesson has no slides yet. Write it again to create them.")
    w, h = LESSON_SIZE
    tmp = render.tmp_dir("lesson-")
    try:
        lang = meta.get("lang") or "en"
        clips: list = [None] * len(script)
        voice_note = None
        try:
            from app.services import voice_clone

            clips = await tts.synthesize_lines(session, [str(s.get("voiceover") or s.get("heading") or "") for s in script],
                                               tmp, voice=meta.get("voice") or None,
                                               custom=await voice_clone.choice_for(session, post))
        except WaitForNetwork:
            raise  # the custom voice's computer is off: the post waits for it
        except Exception as e:  # noqa: BLE001
            raise voice_failed(e) from e  # never a lesson without its voice
        ctx = {"course": meta.get("course_title") or "", "lang": lang, "module": meta.get("module") or "",
               "lesson_label": (f"Lesson {meta.get('lesson')}" + (f"/{meta.get('lessons_total')}" if meta.get("lessons_total") else "")),
               "total": len(script), "next_title": meta.get("next_title"),
               "follow": "अगले lesson के लिए subscribe करें" if lang == "hi" else "Subscribe for the next lesson"}
        use_3d = bool(meta.get("three_d", True)) and await webgl_ok()
        live_notes: list[str] = []
        kit = Kit(w, h, style, theme="dark")
        kit_over = Kit(w, h, style, theme="dark", transparent=True)
        scenes: list[video.Scene] = []
        voice_clips: list[tuple[Path, float]] = []
        t = 0.0
        starts: list[float] = []
        for i, (s, c) in enumerate(zip(script, clips)):
            await release_db(session)
            starts.append(t)
            words = len(str(s.get("voiceover") or "").split())
            d = (c.duration + 0.7) if c else max(4.0, words / 2.4)
            kind = s.get("kind")
            bg3d = None
            if use_3d and kind in ("title", "outro"):
                try:
                    name = _three_scene_for(f"{meta.get('course_title') or ''} {post.topic or ''}")
                    bg3d = await render_3d_clip(name, {"bare": True}, w, h, style, tmp / f"3d_{i:02d}.mp4", seconds=min(d, 12),
                                                loop=True, fps=LESSON_FPS, quality=.5)
                except Exception as e:  # noqa: BLE001
                    log.info("lesson 3D scene failed: %s", e)
                    bg3d = None
            c2 = {**ctx, "index": i, "over_3d": bg3d is not None}
            if c:
                voice_clips.append((c.path, t + 0.35))
            if kind == "model3d" and s.get("object"):
                try:
                    from app.services import model3d_gen

                    if not await model3d_gen.available(session):
                        raise model3d_gen.Model3DError("TripoSR isn't running on the computer")
                    m3d = await model3d_gen.model_from_text(session, post.organization_id, s["object"])
                    bullets = " · ".join(s.get("bullets") or [])
                    clip = await render_3d_clip("scene3d_model", {"eyebrow": lesson_tpl.label_of(s, lang), "headline":
                                                                  s.get("heading") or s["object"], "body": bullets},
                                                w, h, style, tmp / f"m3d_{i:02d}.mp4", seconds=d + video.XFADE + .1,
                                                loop=True, session=session, model_asset_id=m3d.id, fps=LESSON_FPS,
                                                quality=.6)
                    scenes.append(video.Scene(duration=d, visual=clip, visual_kind="video", zoom="none",
                                              transition="smoothleft" if i % 3 == 0 else "fade"))
                    t += d
                    continue
                except WaitForNetwork:
                    raise
                except Exception as e:  # noqa: BLE001 - shown as a normal slide instead
                    log.info("3D model slide failed, showing it as a slide: %s", e)
                    live_notes.append(f"A 3D model slide was shown flat: {str(e)[:160]}")
            if kind == "live" and isinstance(s.get("live"), dict):
                try:
                    clip = await _live_clip(session, post, meta, s["live"], w, h, d + video.XFADE + .1, style,
                                            tmp / f"live_{i:02d}.mp4", live_notes, heading=str(s.get("heading") or ""),
                                            fps=LESSON_FPS)
                    scenes.append(video.Scene(duration=d, visual=clip, visual_kind="video", zoom="none",
                                              transition="smoothleft" if i % 3 == 0 else "fade"))
                    t += d
                    continue
                except WaitForNetwork:
                    raise
                except Exception as e:  # noqa: BLE001
                    log.info("live coding slide failed, showing the code as a slide: %s", e)
                    live_notes.append(f"A live-coding slide couldn't be drawn: {str(e)[:160]}")
                    s = {**s, "kind": "code", "code": {"language": s["live"].get("language", "text"),
                                                       "text": __import__("app.services.media_templates.ide",
                                                                          fromlist=["code_of"]).code_of(s["live"])[:1200]}}
            n = lesson_tpl.steps_of(s)
            for step in range(1, n + 1):
                sd = d / n
                html = lesson_tpl.slide_html(kit_over if bg3d else kit, s, step, c2)
                png = tmp / f"s_{i:02d}_{step}.png"
                png.write_bytes(await render.render_png(html, w, h, transparent=bg3d is not None))
                last = step == n
                scenes.append(video.Scene(duration=sd, visual=bg3d if bg3d else png, visual_kind="video" if bg3d else "image",
                                          overlay=png if bg3d else None, zoom="still",
                                          transition=("smoothleft" if i % 3 == 0 else "fade") if last else "fade"))
            t += d
        body_len = t
        outro_d = 3.0
        ek = Kit(w, h, style, theme="dark", motion="intro", duration=outro_d)
        end_html = motion_tpl.end_card(ek, {"heading": style.name, "body": style.website or "",
                                             "cta": "Subscribe" if lang == "en" else "Subscribe करें"})
        await release_db(session)
        end_mp4 = await render.render_video(end_html, w, h, outro_d + video.XFADE, tmp / "end.mp4", fps=LESSON_FPS)
        scenes.append(video.Scene(duration=outro_d, visual=end_mp4, visual_kind="video", zoom="none", transition="fade"))
        files = music_files()
        music = files[int(hashlib.sha1(str(post.id).encode()).hexdigest(), 16) % len(files)] if files and meta.get("music") != "none" else None
        out = tmp / "lesson.mp4"
        await release_db(session)
        info = await video.build_video(scenes, out, w, h, work=tmp, voice_clips=voice_clips, music=music, fps=LESSON_FPS,
                                       music_volume=0.12, overlay_until=body_len, max_seconds=LESSON_MAX_S, crf=21,
                                       piece_crf=20)
        poster = await render.poster_frame(out, tmp / "poster.jpg", at=1.5)
        poster_rel = await _side_file(post.organization_id, poster.read_bytes(), "jpg")
        m = {"poster_path": poster_rel, "scenes": len(script), "template": "lesson", "fps": LESSON_FPS, "platform": post.platform,
             "voice": next((c.voice for c in clips if c), None), "voice_provider": next((c.provider for c in clips if c), None),
             "music": music.name if music else None, "lesson": meta.get("lesson"), "lang": lang,
             "captions": [str(s.get("heading") or "") for s in script]}
        if voice_note:
            m["voice_note"] = voice_note
        if live_notes:
            m["live_notes"] = live_notes[:6]
        m["live_scenes"] = sum(1 for s in script if s.get("kind") == "live")
        await _lesson_description(session, post, meta, script, starts, body_len + outro_d, lang, m)
        return await store_file(session, post.organization_id, out, "mp4", source="template:lesson", kind="video",
                                mime="video/mp4", alt_text=_alt(post, meta, f"Lesson: {post.topic or ''}"),
                                width=info["width"], height=info["height"], duration=info["duration"], meta=m)
    finally:
        render.rm_tree(tmp)


# ============================================================================ contract entry point
async def generate_for_post(session: AsyncSession, post: Post, brand: BrandProfile | None) -> list[MediaAsset]:
    """Build the media for `post.post_type` in the platform's format. Returns flushed MediaAsset rows."""
    kind = (post.post_type or "text").lower()
    if kind in ("text", "link"):
        return []
    plat = PLATFORMS.get(post.platform) or PLATFORMS["manual"]
    meta = dict(post.meta or {})
    style = await brand_style(session, brand, post.organization_id)
    try:
        if kind == "image":
            return [await _make_image(session, post, meta, style, _size(meta, plat.image_size))]
        if kind == "carousel":
            return await _make_carousel(session, post, meta, style, _size(meta, plat.image_size), plat.max_images)
        if kind == "document":
            return [await _make_document(session, post, meta, style)]
        if kind == "gif":
            return [await _make_motion(session, post, meta, style, _size(meta, plat.image_size), gif=True)]
        if kind == "animation":
            default = plat.image_size if "image" in plat.post_types else plat.video_size
            return [await _make_motion(session, post, meta, style, _size(meta, default), gif=False)]
        if kind == "video":
            # one video build at a time on this server: two or three at once (each a browser plus ffmpeg at full
            # size) run a small cloud instance out of memory, and the crash takes every user's request with it
            from app.core.config import get_settings as _gs

            if _gs().cloud and _gs().videos_on_laptop:
                from app.services.jobs import WaitForNetwork

                # Videos are made on the studio's laptop (its GPU). The cloud answers only while the laptop is off,
                # so the video keeps its place in the queue and the laptop makes it as soon as it's back.
                raise WaitForNetwork(900, "Waiting for the studio's laptop: videos are made there")
            org = await session.get(Organization, post.organization_id)
            if (org.publishing or {}).get("video_queue_paused") if org else False:
                from app.services.jobs import WaitForNetwork

                raise WaitForNetwork(300, "The video queue is paused (Video queue → Resume)")
            async with render.heavy_zone():  # the render slot is taken at the first heavy step, not before
                if meta.get("course_format") == "lesson":
                    return [await _make_lesson_video(session, post, meta, style)]
                if meta.get("kids_episode_id"):
                    from app.services import kids_media

                    try:
                        return [await kids_media.make_kids_video(session, post, meta, style)]
                    except kids_media.KidsMediaError as e:
                        raise MediaUnavailable(str(e)) from e
                return [await _make_video(session, post, meta, style, _cloud_size(_size(meta, plat.video_size)))]
    except MediaUnavailable:
        raise
    except render.RenderError as e:
        raise MediaUnavailable(str(e)) from e
    raise MediaUnavailable(f"Media for '{kind}' posts isn't supported.")


async def generate_variants(session: AsyncSession, post: Post, brand: BrandProfile | None, count: int = 3) -> list[MediaAsset]:
    """'Generate variants': the same content in `count` different layouts (or looks, when the layout is fixed)."""
    kind = (post.post_type or "image").lower()
    if kind not in ("image", "gif", "animation"):
        raise MediaUnavailable("Variants are available for images, GIFs and animations.")
    plat = PLATFORMS.get(post.platform) or PLATFORMS["manual"]
    meta = dict(post.meta or {})
    style = await brand_style(session, brand, post.organization_id)
    count = max(1, min(4, count))
    fixed = meta.get("template") if meta.get("template") in TEMPLATES else None
    if fixed:
        themes = [t for t in TEMPLATES[fixed].themes] + [t for t in ("dark", "light", "brand") if t not in TEMPLATES[fixed].themes]
        plan = [(fixed, themes[i % len(themes)]) for i in range(count)]
    else:
        names = tsel.ranked(meta, text=post.text or "", title=post.title or "", kind="gif" if kind != "image" else "image",
                            photo_ok=_photo_ok(meta), n=count)
        plan = [(n, None) for n in names]
    group = uuid.uuid4().hex[:12]
    out = []
    size = _size(meta, plat.image_size if kind != "animation" or "image" in plat.post_types else plat.video_size)
    try:
        for i, (name, theme) in enumerate(plan):
            if kind == "image":
                a = await _make_image(session, post, meta, style, size, template=name, theme=theme)
            else:
                a = await _make_motion(session, post, meta, style, size, gif=kind == "gif", template=name, theme=theme)
            a.meta = {**(a.meta or {}), "variant_group": group, "variant": i + 1}
            out.append(a)
    except render.RenderError as e:
        raise MediaUnavailable(str(e)) from e
    await session.flush()
    return out


async def generate_3d(session: AsyncSession, org_id, style: BrandStyle, scene: str, output: str, fields: dict,
                      size: tuple[int, int], *, model_asset_id=None, seconds: float | None = None) -> MediaAsset:
    """Media studio 3D tab: PNG still, MP4 clip or GIF loop of one 3D scene (2D fallback when WebGL fails)."""
    name = scene if scene.startswith("scene3d_") else f"scene3d_{scene}"
    if name not in TEMPLATES:
        raise MediaUnavailable(f"Unknown 3D scene: {scene}")
    w, h = size
    w, h = w - w % 2, h - h % 2
    post = Post(organization_id=org_id, platform="manual", post_type="image", title=fields.get("headline") or "",
                text=fields.get("body") or "", meta={})
    meta = {**fields, "template": name, "model_asset_id": str(model_asset_id) if model_asset_id else None}
    if output == "image":
        return await _make_image(session, post, meta, style, (w, h), template=name)
    gif = output == "gif"
    if gif:
        return await _make_motion(session, post, meta, style, (w, h), gif=True, template=name)
    tmp = render.tmp_dir("three-")
    try:
        secs = min(THREE_D["max_seconds"], seconds or THREE_D["clip_seconds"])
        mp4 = tmp / "clip.mp4"
        m = {"template": name, "animated": True, "fps": THREE_D["fps"], "three_d": True}
        try:
            await render_3d_clip(name, fields, w, h, style, mp4, seconds=secs, loop=True, session=session, model_asset_id=model_asset_id)
        except render.RenderError as e:
            log.info("3D clip failed, using 2D: %s", e)
            m.update(fallback_from=name, template=_fallback_2d(name), three_d=False)
            html = render_html(m["template"], {**fields, "lines": [fields.get("headline") or style.name]}, w, h, style, motion="intro", duration=secs)
            await render.render_video(html, w, h, secs, mp4, fps=30)
        poster = await render.poster_frame(mp4, tmp / "poster.jpg", at=secs / 2)
        m["poster_path"] = await _side_file(org_id, poster.read_bytes(), "jpg")
        return await store_file(session, org_id, mp4, "mp4", source=f"template:{m['template']}", kind="video", mime="video/mp4",
                                alt_text=plain(fields.get("headline") or TEMPLATES[name].label)[:300], width=w, height=h, duration=secs, meta=m)
    finally:
        render.rm_tree(tmp)


async def generate_ai_image(session: AsyncSession, org_id, prompt: str, width: int, height: int, *, enhance: bool = True) -> MediaAsset:
    """Media studio 'AI image' tab: one image from a prompt, stored in the library."""
    from app.services import image_gen

    if not await image_gen.has_image_provider(session):
        raise MediaUnavailable("No image provider is set up. Add one in Settings → Integrations → Images.")
    if enhance:
        full, negative = await image_gen.build_prompt(session, prompt, orientation="portrait" if height > width else "landscape")
    else:
        full, negative = f"{prompt}, no text, no watermark", image_gen.NEGATIVE
    try:
        img = await image_gen.generate(session, full, width, height, negative=negative)
    except image_gen.ImageGenError as e:
        raise MediaUnavailable(str(e)) from e
    return await store_bytes(session, org_id, img.data, "png", source=f"ai:{img.provider}", prompt=full, kind="image",
                             alt_text=plain(prompt)[:300], meta={"model": img.model, "negative": negative, "user_prompt": prompt[:1000]},
                             area="ai", width=width, height=height)


async def capabilities(session: AsyncSession) -> dict:
    """Which optional providers are configured (for the UI's empty states)."""
    from app.services import image_gen, stock, video

    hosts = await _media_hosts(session)
    tts_cfgs = (await session.scalars(select(ProviderConfig.provider).where(
        ProviderConfig.kind == "tts", ProviderConfig.enabled.is_(True)))).all()
    stock_cfgs = await stock.providers(session)
    return {
        "image": bool(await image_gen.image_chain(session)),
        "stock": [c.provider for c in stock_cfgs],
        "tts": sorted(set(tts_cfgs) | {"edge_tts"}),
        "video": bool(await video.video_provider(session)),
        "media_host": bool(hosts) or bool((get_settings().public_base_url or "").strip()),
        "renderer": render.chromium_path() or "playwright",
        "music": [p.name for p in music_files()],
        "webgl": _GL.get("ok"),  # None until the first 3D render or preview has probed it
    }
