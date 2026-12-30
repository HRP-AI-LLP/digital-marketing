"""Live model lists for every AI provider (text, embeddings, images, voices, video).

`discover(cfg)` asks the provider which models this key can use right now and labels each one:
chat | embed | image | tts_model | voice | video | other. Providers without a listing API fall back to the
catalog's suggestions (source = "suggested").

`sync_provider(...)` stores the list in the provider's settings and flags models you configured that are gone.
It runs when a provider is added or its key changes, every 6 hours in the worker, and from the Refresh button.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import decrypt_json
from app.models import ModelStatus, ProviderConfig, TaskRoute
from app.services.llm.catalog import BY_ID

log = logging.getLogger(__name__)

AI_KINDS = ("llm", "image", "tts", "video")
TIMEOUT = httpx.Timeout(20.0, connect=8.0)

_EMBED = re.compile(r"embed|bge-|bge_|/bge|e5-|minilm|mxbai|gte-|nomic-embed|arctic-embed|jina-embeddings|voyage", re.I)
_IMAGE = re.compile(r"image|dall-e|imagen|flux|stable-diffusion|sdxl|sd3|kandinsky|playground-v|recraft|ideogram", re.I)
_TTS = re.compile(r"\btts\b|tts-|-tts|text-to-speech|speech", re.I)
_VIDEO = re.compile(r"video|veo|sora|kling|hunyuan-video|wan2|ltx", re.I)
_OTHER = re.compile(r"whisper|transcri|moderation|guard|rerank|audio|realtime|search-preview|computer-use|babbage|davinci-00", re.I)


@dataclass
class Discovered:
    models: list[str]
    types: dict[str, str]
    source: str  # live | suggested


def classify_model(mid: str, raw: dict | None = None) -> str:
    raw = raw or {}
    t = str(raw.get("type") or raw.get("task") or "").lower()
    if t in ("embedding", "embeddings", "feature-extraction"):
        return "embed"
    if t in ("image", "text-to-image"):
        return "image"
    if t in ("chat", "language", "text-generation", "code"):
        return "chat" if not _EMBED.search(mid) else "embed"
    methods = [m.lower() for m in raw.get("supportedGenerationMethods", []) or []]
    if methods:
        if "embedcontent" in methods or "embedtext" in methods:
            return "embed"
        if "predict" in methods and _IMAGE.search(mid):
            return "image"
        if "predictlongrunning" in methods and _VIDEO.search(mid):
            return "video"
    if _EMBED.search(mid):
        return "embed"
    if _TTS.search(mid):
        return "tts_model"
    if _VIDEO.search(mid) and not re.search(r"vision|vl\b|-vl-", mid, re.I):
        return "video"
    if _IMAGE.search(mid) and not re.search(r"vision|-vl|image-?to-?text|understanding", mid, re.I):
        return "image"
    if _OTHER.search(mid):
        return "other"
    return "chat"


def _secrets(cfg: ProviderConfig) -> dict:
    from app.services.llm import keys

    return keys.secrets_of(cfg)


def _base(cfg: ProviderConfig) -> str:
    spec = BY_ID.get(cfg.provider)
    return (cfg.base_url or (spec.base_url if spec else "")).rstrip("/")


def _bearer(key: str | None) -> dict:
    return {"Authorization": f"Bearer {key}"} if key else {}


def readable_error(status: int, text: str, url: str = "") -> str | None:
    """A plain explanation for an HTML error page (Cloudflare's tunnel or Access pages) instead of its markup."""
    t = (text or "").lstrip()[:4000].lower()
    if not (t.startswith("<!doctype") or t.startswith("<html") or "cloudflare" in t or t.startswith("error code:")):
        return None
    host = httpx.URL(url).host if url else "the address"
    if status in (502, 503, 504, 530) or "error code: 502" in t or "error code: 1033" in t:
        return (f"{status}: Cloudflare couldn't reach your computer at {host}. Is the computer on, the program "
                "(ComfyUI / the helper) running, and the Cloudflare Tunnel connected? Check the Address too.")
    if status in (401, 403) or "access" in t and "cloudflare" in t:
        return (f"{status}: Cloudflare Access blocked the request to {host}. Check the Access client ID and secret "
                "(the service token) in this integration, and that the Access policy allows it.")
    if status == 404:
        return f"404: nothing at {host} answers this address. Check the Address."
    return f"{status}: {host} returned an error page instead of an answer."


async def _get_json(url: str, headers: dict | None = None, params: dict | None = None):
    async with httpx.AsyncClient(timeout=TIMEOUT) as http:
        r = await http.get(url, headers=headers or {}, params=params)
    if r.status_code >= 400:
        if plain := readable_error(r.status_code, r.text, url):
            raise RuntimeError(plain)
        msg = r.text[:300]
        try:
            body = r.json()
            err = body.get("error") if isinstance(body, dict) else None
            msg = (err.get("message") if isinstance(err, dict) else err) or msg
        except Exception:  # noqa: BLE001
            pass
        raise RuntimeError(f"{r.status_code}: {msg}")
    return r.json()


def _items(data) -> list:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for k in ("data", "models", "items"):
            if isinstance(data.get(k), list):
                return data[k]
    return []


def _ids(items: list) -> list[tuple[str, dict]]:
    out = []
    for m in items:
        if isinstance(m, str):
            out.append((m, {}))
        elif isinstance(m, dict):
            mid = m.get("id") or m.get("name") or m.get("model") or m.get("model_name") or m.get("title")
            if mid:
                out.append((str(mid).removeprefix("models/"), m))
    return out


async def _openai_style(cfg: ProviderConfig) -> list[tuple[str, dict]]:
    return _ids(_items(await _get_json(f"{_base(cfg)}/models", _bearer(_secrets(cfg).get("api_key")))))


async def _anthropic(cfg: ProviderConfig) -> list[tuple[str, dict]]:
    key = _secrets(cfg).get("api_key") or ""
    data = await _get_json(f"{_base(cfg)}/v1/models", {"x-api-key": key, "anthropic-version": "2023-06-01"},
                           {"limit": 1000})
    return [(i, {**raw, "type": "chat"}) for i, raw in _ids(_items(data))]


async def _gemini_native(cfg: ProviderConfig) -> list[tuple[str, dict]]:
    key = _secrets(cfg).get("api_key") or ""
    base = _base(cfg)
    base = base[: base.index("/v1beta") + 7] if "/v1beta" in base else "https://generativelanguage.googleapis.com/v1beta"
    out: list[tuple[str, dict]] = []
    token = None
    for _ in range(5):
        params = {"key": key, "pageSize": 1000}
        if token:
            params["pageToken"] = token
        data = await _get_json(f"{base}/models", params=params)
        out += _ids(_items(data))
        token = data.get("nextPageToken") if isinstance(data, dict) else None
        if not token:
            break
    return out


async def _a1111(cfg: ProviderConfig) -> list[tuple[str, dict]]:
    data = await _get_json(f"{_base(cfg)}/sdapi/v1/sd-models")
    return [((m.get("model_name") or m.get("title")), {"type": "image"}) for m in _items(data) if isinstance(m, dict)]


async def _edge_voices(cfg: ProviderConfig) -> list[tuple[str, dict]]:
    from app.services.tts import list_voices

    return [(v["id"], {"type": "voice"}) for v in await list_voices() if v.get("provider") == "edge_tts"]


async def _openai_tts(cfg: ProviderConfig) -> list[tuple[str, dict]]:
    from app.services.tts import OPENAI_VOICES

    voices = [(v, {"type": "voice"}) for v in OPENAI_VOICES]
    try:
        models = [(i, {"type": "tts_model"}) for i, _ in await _openai_style(cfg) if _TTS.search(i)]
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(str(e)) from e
    return models + voices


async def _openai_images(cfg: ProviderConfig) -> list[tuple[str, dict]]:
    found = await _openai_style(cfg)
    return [(i, {**raw, "type": raw.get("type") or ("image" if _IMAGE.search(i) else "other")}) for i, raw in found]


async def _gemini_images(cfg: ProviderConfig) -> list[tuple[str, dict]]:
    return [(i, raw) for i, raw in await _gemini_native(cfg) if _IMAGE.search(i)]


STABILITY_MODELS = ["core", "ultra", "sd3.5-large", "sd3.5-large-turbo", "sd3.5-medium", "sd3.5-flash"]


async def _hf_text_to_image(cfg: ProviderConfig) -> list[tuple[str, dict]]:
    """Text-to-image models that Hugging Face's own inference serves (official Hub API), most liked first."""
    key = _secrets(cfg).get("api_key")
    data = await _get_json("https://huggingface.co/api/models", _bearer(key), {
        "pipeline_tag": "text-to-image", "inference_provider": "hf-inference", "sort": "likes", "direction": "-1",
        "limit": "80"})
    return [(m.get("id") or m.get("modelId"), {"type": "image"}) for m in _items(data) if isinstance(m, dict)]


async def _replicate_video(cfg: ProviderConfig) -> list[tuple[str, dict]]:
    """Replicate's curated text-to-video collection (official API)."""
    key = _secrets(cfg).get("api_key")
    data = await _get_json(f"{_base(cfg)}/collections/text-to-video", _bearer(key))
    out = []
    for m in data.get("models", []) if isinstance(data, dict) else []:
        if isinstance(m, dict) and m.get("owner") and m.get("name"):
            out.append((f"{m['owner']}/{m['name']}", {"type": "video"}))
    return out


def access_headers(cfg: ProviderConfig) -> dict:
    """Cloudflare Access service-token headers for a self-hosted server published through a tunnel."""
    from app.core.crypto import decrypt_json

    sec = decrypt_json(cfg.secrets_enc) if cfg.secrets_enc else {}
    cid, csec = (sec.get("access_client_id") or "").strip(), (sec.get("access_client_secret") or "").strip()
    return {"CF-Access-Client-Id": cid, "CF-Access-Client-Secret": csec} if cid and csec else {}


async def _comfyui(cfg: ProviderConfig) -> list[tuple[str, dict]]:
    """The models ComfyUI has: checkpoints and diffusion models (the workflow decides which one is used)."""
    h = access_headers(cfg)
    names: list[str] = []
    for node, field in (("CheckpointLoaderSimple", "ckpt_name"), ("UNETLoader", "unet_name")):
        data = await _get_json(f"{_base(cfg)}/object_info/{node}", headers=h)
        try:
            names += [n for n in data[node]["input"]["required"][field][0] if isinstance(n, str)]
        except (KeyError, IndexError, TypeError):
            pass
    return [(n, {"type": "image"}) for n in dict.fromkeys(names)]


async def _edge_all_voices(cfg: ProviderConfig) -> list[tuple[str, dict]]:
    """Every Microsoft Edge voice (all languages), Indian and English voices first."""
    try:
        import edge_tts

        voices = await edge_tts.list_voices()
    except Exception:  # noqa: BLE001 - offline: the app's built-in short list
        return await _edge_voices(cfg)
    first = ("en-IN", "hi-IN", "en-US", "en-GB")
    voices = sorted(voices, key=lambda v: (first.index(v.get("Locale")) if v.get("Locale") in first else 9,
                                           v.get("Locale", ""), v.get("ShortName", "")))
    return [(v["ShortName"], {"type": "voice"}) for v in voices if v.get("ShortName")]


async def _discover_raw(cfg: ProviderConfig) -> list[tuple[str, dict]] | None:
    """None means the provider has no listing API (use the catalog's suggestions)."""
    spec = BY_ID.get(cfg.provider)
    style = spec.style if spec else "openai"
    if cfg.kind == "llm":
        if cfg.provider == "perplexity":
            return None  # no model-list API: use the catalog's suggestions
        if style == "anthropic":
            return await _anthropic(cfg)
        if cfg.provider == "gemini":
            # The native list carries supportedGenerationMethods, so embeddings are labelled exactly.
            try:
                return await _gemini_native(cfg)
            except Exception:  # noqa: BLE001
                return await _openai_style(cfg)
        return await _openai_style(cfg)
    if cfg.kind == "image":
        if style == "openai_image":
            return await _openai_images(cfg)
        if style == "gemini_image":
            return await _gemini_images(cfg)
        if style == "a1111":
            return await _a1111(cfg)
        if style == "hf_image":
            return await _hf_text_to_image(cfg)
        if style == "comfyui":
            return await _comfyui(cfg)
        if style == "stability":
            return [(m, {"type": "image"}) for m in STABILITY_MODELS]
        return None
    if cfg.kind == "tts":
        if style == "edge_tts":
            return await _edge_all_voices(cfg)
        if style == "openai_tts":
            return await _openai_tts(cfg)
        return None
    if cfg.kind == "video" and style == "replicate":
        return await _replicate_video(cfg)
    if cfg.kind == "video" and style == "comfyui":
        from app.services.video import comfy_video_models

        names = [n for n, _ in await _comfyui(cfg)]
        return [(n, {"type": "video"}) for n in comfy_video_models(names)] or None
    return None


def _suggested(cfg: ProviderConfig) -> Discovered:
    spec = BY_ID.get(cfg.provider)
    ex = list(spec.examples) if spec else []
    default_type = {"image": "image", "video": "video", "tts": "voice"}.get(cfg.kind)
    types = {m: default_type or classify_model(m) for m in ex}
    if cfg.provider == "openai_tts":
        from app.services.tts import OPENAI_VOICES

        types = {m: "tts_model" for m in ex} | {v: "voice" for v in OPENAI_VOICES}
        ex = list(types)
    return Discovered(ex, types, "suggested")


async def discover(cfg: ProviderConfig) -> Discovered:
    raw = await _discover_raw(cfg)
    if raw is None:
        return _suggested(cfg)
    types: dict[str, str] = {}
    for mid, meta in raw:
        if not mid:
            continue
        t = meta.get("type") if meta.get("type") in ("chat", "embed", "image", "tts_model", "voice", "video", "other") else None
        types[mid] = t or classify_model(mid, meta)
    if cfg.kind == "image":
        types = {m: t for m, t in types.items() if t == "image"} or types
    models = sorted(types, key=lambda m: ({"chat": 0, "embed": 1, "image": 2, "voice": 3, "tts_model": 4, "video": 5}.get(types[m], 9), m.lower()))
    return Discovered(models, types, "live")


# ----------------------------------------------------------------------------- storing + checks
def configured_models(cfg: ProviderConfig, routes: list[TaskRoute]) -> set[str]:
    s = cfg.settings or {}
    used = {m for m in (s.get("default_model"), s.get("embed_model"), s.get("voice")) if m}
    for r in routes:
        for step in r.chain or []:
            if str(step.get("provider_id")) == str(cfg.id) and step.get("model"):
                used.add(step["model"])
    return used


async def sync_provider(session: AsyncSession, cfg: ProviderConfig, *, notify_missing: bool = True) -> dict:
    """Refresh cfg.settings['models'] from the provider. Caller commits. Never raises."""
    from app.services.llm import health

    now = datetime.now(UTC)
    settings = dict(cfg.settings or {})
    try:
        d = await discover(cfg)
    except Exception as e:  # noqa: BLE001
        settings.update(models_error=str(e)[:300], models_checked_at=now.isoformat())
        cfg.settings = settings
        return {"ok": False, "error": str(e)[:300], "models": settings.get("models", [])}
    settings.update(models=d.models, model_types=d.types, models_source=d.source, models_synced_at=now.isoformat(),
                    models_checked_at=now.isoformat(), models_error=None)
    missing: list[str] = []
    if d.source == "live" and d.models:
        routes = (await session.scalars(select(TaskRoute))).all()
        offered = set(d.models)
        rows = await health.statuses(session, [cfg.id])
        for m in sorted(configured_models(cfg, routes)):
            if m in offered or m.removeprefix("models/") in offered or f"{m}:latest" in offered:
                continue
            row = rows.get((cfg.id, m))
            # A model that answered recently is clearly still offered (aliases are often missing from lists).
            if row and row.last_ok_at and now - row.last_ok_at < timedelta(hours=24):
                continue
            missing.append(m)
    settings["missing_models"] = missing
    cfg.settings = settings
    if notify_missing:
        for m in missing:
            await health.mark_unavailable(cfg, m, f"{cfg.name} no longer lists {m}")
    return {"ok": True, "models": d.models, "types": d.types, "source": d.source, "missing": missing}


async def sync_org(session: AsyncSession) -> int:
    cfgs = (await session.scalars(select(ProviderConfig).where(ProviderConfig.kind.in_(AI_KINDS),
                                                               ProviderConfig.enabled.is_(True)))).all()
    n = 0
    for cfg in cfgs:
        r = await sync_provider(session, cfg)
        n += 1 if r.get("ok") else 0
    return n


def cloud_cant_reach(base_url: str | None) -> str | None:
    """In the cloud, a localhost or private-network address points at the cloud server, never at your computer."""
    import ipaddress
    from urllib.parse import urlsplit

    from app.core.config import get_settings

    if not get_settings().cloud or not base_url:
        return None
    try:
        host = (urlsplit(base_url).hostname or "").lower()
    except ValueError:
        return None
    private = host in ("localhost", "host.docker.internal") or host.endswith((".local", ".lan", ".internal"))
    try:
        ip = ipaddress.ip_address(host)
        private = private or ip.is_loopback or ip.is_private or ip.is_link_local
    except ValueError:
        pass
    if not private:
        return None
    return (f"The studio runs in the cloud, so {host} there is the cloud server itself, not your computer: it can't "
            "reach a server running on your laptop by that address. Publish it through a Cloudflare Tunnel (a public "
            "hostname such as https://comfy.hrpai.in pointing to http://127.0.0.1:8188), protect it with Cloudflare "
            "Access, and use that https address here.")


def explain_list_error(e: BaseException, base_url: str | None = None) -> str:
    """The provider's own reason, in words people can act on."""
    if isinstance(e, httpx.HTTPError) and (why := cloud_cant_reach(base_url)):
        return why
    msg = str(e) or type(e).__name__
    code = msg.split(":", 1)[0].strip()
    if code in ("401", "403") and "cloudflareaccess" in msg.lower():
        return ("Cloudflare Access blocked the request: add the service token's client ID and secret, and allow that "
                "token in the Access application's policy (Action: Service Auth).")
    if code in ("401", "403"):
        return (f"The provider didn't accept this API key ({msg}). Check that the whole key was pasted, that it "
                "hasn't been revoked, and (for paid providers) that billing is set up.")
    if code == "404":
        return f"The address doesn't list models ({msg}). Check the Address (base URL)."
    if code == "429":
        return f"The provider is rate-limiting this key right now ({msg}). Try again in a minute."
    if isinstance(e, httpx.TimeoutException):
        return "The provider didn't answer in time. Try again, or check the Address (base URL)."
    if isinstance(e, httpx.HTTPError):
        return f"Couldn't reach the provider ({type(e).__name__}). Check the Address (base URL)."
    return f"Couldn't list models: {msg}"


async def discover_unsaved(provider: str, base_url: str | None, secrets: dict, settings: dict | None = None) -> Discovered:
    """For the Add form: list models before the integration is saved."""
    from app.core.crypto import encrypt_json

    spec = BY_ID.get(provider)
    if spec is None:
        raise ValueError(f"Unknown provider: {provider}")
    cfg = ProviderConfig(kind=spec.kind, provider=spec.id, name=spec.label, base_url=(base_url or "").strip() or None,
                         secrets_enc=encrypt_json({k: v for k, v in secrets.items() if v}), settings=settings or {})
    return await discover(cfg)


async def statuses_for_ui(session: AsyncSession) -> list[dict]:
    rows = [r for r in (await session.scalars(select(ModelStatus))).all() if not r.model.startswith("key:")]  # keys: see /keys
    from app.services.llm.health import LABELS, resting

    now = datetime.now(UTC)
    return [{
        "provider_id": str(r.provider_id), "model": r.model,
        "state": r.state if (r.state == "ok" or resting(r, now)) else "ok",
        "label": LABELS.get(r.state if resting(r, now) else "ok"),
        "reason": r.reason if resting(r, now) else None,
        "until": r.cooldown_until.isoformat() if resting(r, now) else None,
        "last_error": r.last_error, "last_ok_at": r.last_ok_at.isoformat() if r.last_ok_at else None,
        "last_fail_at": r.last_fail_at.isoformat() if r.last_fail_at else None,
    } for r in rows]
