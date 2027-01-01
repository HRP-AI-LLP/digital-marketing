"""Integrations: configure AI providers and other external services, route tasks, see usage."""

import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import case, func, literal_column, select

from app.core.crypto import decrypt_json, encrypt_json, mask
from app.core.deps import Context, require
from app.models import LlmUsage, ProviderConfig, TaskRoute
from app.services import audit
from app.services.llm import client as llm
from app.services.llm import discovery, health, keys
from app.services.llm.catalog import BY_ID, CATALOG, MEDIA_TASKS, ROUTE_TASKS, TASKS
from app.services.llm.router import AllProvidersFailed, NoProviderError, complete, conn_from, month_spend

router = APIRouter(prefix="/integrations", tags=["integrations"])

# Other modules register connection testers per provider style: async fn(cfg) -> message
TESTERS: dict[str, Callable[[ProviderConfig], Awaitable[str]]] = {}


def tester(*styles: str):
    def deco(fn):
        for s in styles:
            TESTERS[s] = fn
        return fn
    return deco


# ------------------------------------------------------------------ schemas
class ProviderIn(BaseModel):
    provider: str
    name: str | None = Field(None, max_length=120)
    base_url: str | None = Field(None, max_length=300)
    secrets: dict[str, str | None] = {}
    settings: dict = {}
    enabled: bool = True
    monthly_budget_usd: float | None = Field(None, ge=0)


class ProviderPatch(BaseModel):
    name: str | None = Field(None, max_length=120)
    base_url: str | None = Field(None, max_length=300)
    secrets: dict[str, str | None] | None = None
    settings: dict | None = None
    enabled: bool | None = None
    monthly_budget_usd: float | None = Field(None, ge=0)


class RouteStep(BaseModel):
    provider_id: uuid.UUID
    model: str


class RoutesIn(BaseModel):
    routes: dict[str, list[RouteStep]]


class DiscoverIn(BaseModel):
    provider: str
    base_url: str | None = None
    secrets: dict[str, str | None] = {}
    provider_id: uuid.UUID | None = None  # editing: use the saved key when the form leaves it empty


class PlaygroundIn(BaseModel):
    task: str = "write"
    prompt: str = Field(min_length=1, max_length=8000)
    system: str | None = None


def _secret_fields(provider: str) -> list[str]:
    spec = BY_ID.get(provider)
    names = ["api_key"] if (spec and spec.key) else []
    if spec:
        names += [f for f, _, secret in spec.fields if secret]
    return names


def _billing(cfg: ProviderConfig) -> str:
    from app.services.llm import pricing

    return pricing.billing_of(cfg.provider, cfg.settings)


def _out(cfg: ProviderConfig, spend: float | None = None) -> dict:
    secrets = decrypt_json(cfg.secrets_enc)
    spec = BY_ID.get(cfg.provider)
    return {
        "id": cfg.id, "kind": cfg.kind, "provider": cfg.provider, "name": cfg.name,
        "label": spec.label if spec else cfg.provider,
        "base_url": cfg.base_url or (spec.base_url if spec else ""),
        "secrets": {k: mask(v) for k, v in secrets.items() if k in _secret_fields(cfg.provider) and v},
        "fields": {k: v for k, v in secrets.items() if k not in _secret_fields(cfg.provider) and k != "extra_keys"},
        "key_count": len(keys.all_keys(cfg)),
        "settings": cfg.settings or {}, "enabled": cfg.enabled, "billing": _billing(cfg),
        "monthly_budget_usd": float(cfg.monthly_budget_usd) if cfg.monthly_budget_usd is not None else None,
        "month_spend_usd": spend, "last_test_ok": cfg.last_test_ok, "last_test_at": cfg.last_test_at,
        "last_test_message": cfg.last_test_message, "created_at": cfg.created_at,
    }


async def _get(ctx: Context, pid: uuid.UUID) -> ProviderConfig:
    cfg = await ctx.session.scalar(select(ProviderConfig).where(ProviderConfig.id == pid))
    if cfg is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Integration not found.")
    return cfg


# ------------------------------------------------------------------ catalog & CRUD
@router.get("/catalog")
async def catalog(ctx: Context = Depends(require("integration.view"))):
    from app.services.platforms import hidden_app_providers

    hidden = hidden_app_providers()  # developer apps of switched-off platforms (TikTok in India) aren't offered
    return {
        "providers": [
            {"id": p.id, "kind": p.kind, "label": p.label, "style": p.style, "base_url": p.base_url, "key": p.key,
             "free": p.free, "docs": p.docs, "examples": list(p.examples), "local": p.local, "slow": p.slow,
             "setup": list(p.setup),
             "offered": p.id not in hidden,
             "fields": [{"name": n, "label": lbl, "secret": s} for n, lbl, s in p.fields]}
            for p in CATALOG
        ],
        "tasks": TASKS,
        "media_tasks": MEDIA_TASKS,
        "route_tasks": ROUTE_TASKS,
    }


@router.get("/providers")
async def list_providers(kind: str | None = None, ctx: Context = Depends(require("integration.view"))):
    q = select(ProviderConfig).order_by(ProviderConfig.kind, ProviderConfig.created_at)
    if kind:
        q = q.where(ProviderConfig.kind == kind)
    rows = (await ctx.session.scalars(q)).all()
    return [_out(c, await month_spend(ctx.session, c.id) if c.kind in discovery.AI_KINDS else None) for c in rows]


@router.post("/providers", status_code=201)
async def add_provider(body: ProviderIn, ctx: Context = Depends(require("integration.manage"))):
    spec = BY_ID.get(body.provider)
    if spec is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Unknown provider: {body.provider}")
    if spec.key and not (body.secrets.get("api_key") or "").strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"{spec.label} needs an API key.")
    secrets = {k: v.strip() for k, v in body.secrets.items() if v and v.strip()}
    cfg = ProviderConfig(
        organization_id=ctx.org_id, kind=spec.kind, provider=spec.id, name=body.name or spec.label,
        base_url=(body.base_url or "").strip() or None, secrets_enc=encrypt_json(secrets),
        settings=body.settings or {}, enabled=body.enabled, monthly_budget_usd=body.monthly_budget_usd,
    )
    ctx.session.add(cfg)
    audit.record(ctx.session, action="integration.added", organization_id=ctx.org_id, actor=ctx.user,
                 entity_type="integration", entity_id=cfg.id, summary=f"Added {spec.label}", ip=ctx.ip)
    await ctx.session.commit()
    if cfg.kind in discovery.AI_KINDS:
        await discovery.sync_provider(ctx.session, cfg, notify_missing=False)
        await ctx.session.commit()
    return _out(cfg)


@router.patch("/providers/{pid}")
async def update_provider(pid: uuid.UUID, body: ProviderPatch, ctx: Context = Depends(require("integration.manage"))):
    cfg = await _get(ctx, pid)
    data = body.model_dump(exclude_unset=True)
    if "secrets" in data and data["secrets"] is not None:
        current = decrypt_json(cfg.secrets_enc)
        for k, v in data["secrets"].items():
            if v is None:
                current.pop(k, None)
            elif v.strip() and not v.startswith("••"):
                current[k] = v.strip()
        cfg.secrets_enc = encrypt_json(current)
    if "settings" in data and data["settings"] is not None:
        cfg.settings = {**(cfg.settings or {}), **data["settings"]}
    for k in ("name", "enabled", "monthly_budget_usd"):
        if k in data:
            setattr(cfg, k, data[k])
    old_base = cfg.base_url
    if "base_url" in data:
        cfg.base_url = (data["base_url"] or "").strip() or None
    access_changed = cfg.base_url != old_base or any(
        v and v.strip() and not v.startswith("••") for v in (data.get("secrets") or {}).values())
    if access_changed or data.get("enabled") is True:
        await health.clear_provider(ctx.session, cfg.id)  # new key or address: give every model a fresh start
    audit.record(ctx.session, action="integration.updated", organization_id=ctx.org_id, actor=ctx.user,
                 entity_type="integration", entity_id=cfg.id, summary=f"Updated {cfg.name}", ip=ctx.ip)
    await ctx.session.commit()
    if cfg.kind in discovery.AI_KINDS and (access_changed or not (cfg.settings or {}).get("models_synced_at")):
        await discovery.sync_provider(ctx.session, cfg, notify_missing=False)
        await ctx.session.commit()
    return _out(cfg, await month_spend(ctx.session, cfg.id))


@router.delete("/providers/{pid}", status_code=204)
async def delete_provider(pid: uuid.UUID, ctx: Context = Depends(require("integration.manage"))):
    cfg = await _get(ctx, pid)
    audit.record(ctx.session, action="integration.removed", organization_id=ctx.org_id, actor=ctx.user,
                 entity_type="integration", entity_id=cfg.id, summary=f"Removed {cfg.name}", ip=ctx.ip)
    await ctx.session.delete(cfg)
    await ctx.session.commit()


def _models_out(cfg: ProviderConfig, error: str | None = None) -> dict:
    st = cfg.settings or {}
    return {
        "models": st.get("models") or [], "types": st.get("model_types") or {}, "source": st.get("models_source"),
        "synced_at": st.get("models_synced_at"), "error": error or st.get("models_error"),
        "missing": st.get("missing_models") or [],
    }


@router.get("/providers/{pid}/models")
async def provider_models(pid: uuid.UUID, refresh: bool = False, ctx: Context = Depends(require("integration.view"))):
    """The provider's model list. Served from the last refresh; refreshed live when asked or older than 6 hours."""
    cfg = await _get(ctx, pid)
    st = cfg.settings or {}
    stale = True
    if st.get("models_synced_at"):
        try:
            stale = datetime.now(UTC) - datetime.fromisoformat(st["models_synced_at"]) > timedelta(hours=6)
        except ValueError:
            stale = True
    if cfg.kind in discovery.AI_KINDS and (refresh or stale or not st.get("models")):
        if refresh and "integration.manage" not in ctx.permissions:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "You can't refresh integrations.")
        r = await discovery.sync_provider(ctx.session, cfg, notify_missing=refresh)
        await ctx.session.commit()
        return _models_out(cfg, None if r.get("ok") else r.get("error"))
    return _models_out(cfg)


@router.post("/discover")
async def discover_models(body: DiscoverIn, ctx: Context = Depends(require("integration.manage"))):
    """List models for the Add/Edit form before saving (uses the saved key when the form leaves it empty)."""
    secrets = {k: v for k, v in body.secrets.items() if v and v.strip() and not v.startswith("••")}
    settings: dict = {}
    if body.provider_id:
        cfg = await _get(ctx, body.provider_id)
        secrets = {**decrypt_json(cfg.secrets_enc), **secrets}
        settings = cfg.settings or {}
    try:
        d = await discovery.discover_unsaved(body.provider, body.base_url, secrets, settings)
    except Exception as e:  # noqa: BLE001
        # 400, not 502: a 502 can be swapped for a proxy's own error page on the way back, hiding the reason
        raise HTTPException(status.HTTP_400_BAD_REQUEST, discovery.explain_list_error(
            e, body.base_url or (cfg.base_url if body.provider_id else None) or (BY_ID[body.provider].base_url if body.provider in BY_ID else None)))
    return {"models": d.models, "types": d.types, "source": d.source}


@router.post("/models/refresh")
async def refresh_all_models(ctx: Context = Depends(require("integration.manage"))):
    cfgs = (await ctx.session.scalars(select(ProviderConfig).where(
        ProviderConfig.kind.in_(discovery.AI_KINDS), ProviderConfig.enabled.is_(True)))).all()
    out = []
    for cfg in cfgs:
        r = await discovery.sync_provider(ctx.session, cfg)
        out.append({"id": cfg.id, "name": cfg.name, "ok": r.get("ok"), "count": len(r.get("models") or []),
                    "error": r.get("error"), "missing": r.get("missing", [])})
    await ctx.session.commit()
    return {"providers": out}


@router.get("/model-status")
async def model_status(ctx: Context = Depends(require("integration.view"))):
    return {"statuses": await discovery.statuses_for_ui(ctx.session)}


@router.post("/model-status/reset", status_code=204)
async def reset_model_status(body: RouteStep, ctx: Context = Depends(require("integration.manage"))):
    """'Try it again now': clear a model's rest period."""
    from app.models import ModelStatus

    row = await ctx.session.scalar(select(ModelStatus).where(
        ModelStatus.provider_id == body.provider_id, ModelStatus.model == body.model))
    if row:
        row.state, row.cooldown_until, row.reason, row.fail_count = "ok", None, None, 0
        await ctx.session.commit()


async def _test_llm(cfg: ProviderConfig) -> str:
    c = conn_from(cfg)
    models = [] if cfg.provider == "perplexity" else await llm.list_models(c)  # Perplexity has no model list
    st = cfg.settings or {}
    model, emb = st.get("default_model"), st.get("embed_model")
    parts = [f"Connected. {len(models)} models available." if models else "Connected."]
    if model:
        try:
            r = await llm.chat(c, model, [{"role": "user", "content": "Reply with the single word: ready"}], max_tokens=10, temperature=0)
        except Exception as e:  # noqa: BLE001
            await health.record_failure(cfg, model, e)
            raise
        await health.record_success(cfg, model)
        parts.append(f"{model} replied: {r.text.strip()[:40]}.")
    else:
        parts.append("Choose a default model to use it.")
    if emb:
        try:
            vecs, _ = await llm.embed(c, emb, ["ready"])
        except Exception as e:  # noqa: BLE001
            await health.record_failure(cfg, emb, e)
            raise llm.ProviderError(f"{' '.join(parts)} Embedding model {emb} failed: {e}") from e
        await health.record_success(cfg, emb)
        parts.append(f"Embeddings OK ({len(vecs[0]) if vecs else 0} dimensions).")
    return " ".join(parts)


TESTERS["openai"] = _test_llm
TESTERS["anthropic"] = _test_llm


@router.post("/providers/{pid}/test")
async def test_provider(pid: uuid.UUID, ctx: Context = Depends(require("integration.manage"))):
    cfg = await _get(ctx, pid)
    spec = BY_ID.get(cfg.provider)
    fn = TESTERS.get(cfg.provider) or TESTERS.get(spec.style if spec else "")
    if fn is None:
        ok, msg = True, "Saved. There's no live test for this integration; it's checked when first used."
    else:
        try:
            msg, ok = await fn(cfg), True
        except Exception as e:  # noqa: BLE001
            msg, ok = f"{e}", False
    cfg.last_test_ok, cfg.last_test_at, cfg.last_test_message = ok, datetime.now(UTC), msg[:1000]
    if cfg.kind in discovery.AI_KINDS:
        if ok:
            await health.clear_provider(ctx.session, cfg.id)
        await discovery.sync_provider(ctx.session, cfg, notify_missing=False)
    await ctx.session.commit()
    return {"ok": ok, "message": msg}


# ------------------------------------------------------------------ routing
@router.get("/routes")
async def get_routes(ctx: Context = Depends(require("integration.view"))):
    rows = (await ctx.session.scalars(select(TaskRoute))).all()
    return {"tasks": TASKS, "route_tasks": ROUTE_TASKS, "routes": {r.task: r.chain for r in rows}}


@router.put("/routes")
async def set_routes(body: RoutesIn, ctx: Context = Depends(require("integration.manage"))):
    existing = {r.task: r for r in (await ctx.session.scalars(select(TaskRoute))).all()}
    kinds = {c.id: c.kind for c in (await ctx.session.scalars(select(ProviderConfig))).all()}
    for task, steps in body.routes.items():
        if task not in ROUTE_TASKS:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Unknown task: {task}")
        for s in steps:
            if s.provider_id not in kinds:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "A route points to an integration that doesn't exist.")
            if kinds[s.provider_id] != ROUTE_TASKS[task]["kind"]:
                raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                    f"'{ROUTE_TASKS[task]['label']}' can only use {ROUTE_TASKS[task]['kind']} integrations.")
            if not s.model.strip():
                raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Choose a model for every step of '{ROUTE_TASKS[task]['label']}'.")
        chain = [{"provider_id": str(s.provider_id), "model": s.model} for s in steps]
        if task in existing:
            existing[task].chain = chain
        else:
            ctx.session.add(TaskRoute(organization_id=ctx.org_id, task=task, chain=chain))
    audit.record(ctx.session, action="integration.routes", organization_id=ctx.org_id, actor=ctx.user,
                 summary="Updated AI task routing", ip=ctx.ip)
    await ctx.session.commit()
    return await get_routes(ctx)


# Claude for every text task: which Claude family does each task (writing and judging need the stronger model; reading
# pages and describing pictures are light work). Each task falls back to the other family of the same key.
CLAUDE_TASKS = {"write": "sonnet", "plan": "sonnet", "qa": "sonnet", "longform": "sonnet",
                "extract": "haiku", "image_prompt": "haiku"}
CLAUDE_DEFAULT = {"sonnet": "claude-sonnet-5-5", "haiku": "claude-haiku-5-5"}


def _claude_model(cfg: ProviderConfig, family: str) -> str:
    """The newest model of a family that this key lists (claude-sonnet-5-5 over claude-sonnet-4-5), else the default."""
    import re as _re

    models = [m for m in (cfg.settings or {}).get("models") or [] if f"-{family}-" in m or m.startswith(f"claude-{family}")]

    def version(m: str) -> tuple:
        nums = [int(x) for x in _re.findall(r"\d+", m.split(family, 1)[-1])[:2] if len(x) < 4]
        return tuple(nums) + (0,) * (2 - len(nums))

    return max(models, key=version) if models else CLAUDE_DEFAULT[family]


@router.post("/routes/claude-everywhere")
async def claude_everywhere(ctx: Context = Depends(require("integration.manage"))):
    """Every text task uses Claude (your Anthropic key); the other text models are switched off, not removed, so
    nothing falls back to them. Embeddings have no Claude model: duplicate checks use text matching instead."""
    cfgs = (await ctx.session.scalars(select(ProviderConfig).where(ProviderConfig.kind == "llm"))).all()
    claude = next((c for c in cfgs if c.provider == "anthropic" and c.enabled), None) or \
        next((c for c in cfgs if c.provider == "anthropic"), None)
    if claude is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Add your Anthropic key first (Add integration → Anthropic Claude).")
    claude.enabled = True
    existing = {r.task: r for r in (await ctx.session.scalars(select(TaskRoute))).all()}
    chosen = {}
    for task, family in CLAUDE_TASKS.items():
        other = "haiku" if family == "sonnet" else "sonnet"
        chain = [{"provider_id": str(claude.id), "model": _claude_model(claude, family)},
                 {"provider_id": str(claude.id), "model": _claude_model(claude, other)}]
        chosen[task] = chain[0]["model"]
        if task in existing:
            existing[task].chain = chain
        else:
            ctx.session.add(TaskRoute(organization_id=ctx.org_id, task=task, chain=chain))
    if "embed" in existing:
        existing["embed"].chain = []
    off = []
    for c in cfgs:
        if c.id != claude.id and c.enabled:
            c.enabled = False
            off.append(c.name)
    audit.record(ctx.session, action="integration.routes", organization_id=ctx.org_id, actor=ctx.user,
                 summary="Claude for every text task" + (f"; switched off {', '.join(off)}" if off else ""), ip=ctx.ip)
    await ctx.session.commit()
    return {"models": chosen, "switched_off": off}


# ------------------------------------------------------------------ usage & playground
KIND_NAMES = {"chat": "Text", "embed": "Embeddings", "image": "Images", "tts": "Voice", "video": "Video"}


def _period(days: int, start: str | None, end: str | None) -> tuple[datetime, datetime | None]:
    try:
        if start:
            s = datetime.fromisoformat(start).replace(tzinfo=UTC) if "T" not in start else datetime.fromisoformat(start)
            e = (datetime.fromisoformat(end).replace(tzinfo=UTC) + timedelta(days=1)) if end else None
            return s, e
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Dates must look like 2026-10-01.") from None
    if days:
        return datetime.now(UTC) - timedelta(days=max(1, min(days, 3650))), None
    return datetime(2000, 1, 1, tzinfo=UTC), None


@router.get("/usage")
async def usage(days: int = 30, start: str | None = None, end: str | None = None,
                ctx: Context = Depends(require("integration.view"))):
    """Usage and cost per model, provider and type. days=0 means since the beginning; start/end (YYYY-MM-DD) win.

    Costs are worked out from the recorded tokens/images/seconds at today's prices (see services/llm/pricing):
    your own price first, then free tier / local (0, with the list-price value shown), then the public list price.
    """
    from app.services.llm import pricing

    since, until = _period(days, start, end)
    cond = [LlmUsage.created_at >= since] + ([LlmUsage.created_at < until] if until else [])
    fails = func.sum(case((LlmUsage.ok.is_(False), 1), else_=0))
    ok_units = func.sum(case((LlmUsage.ok.is_(True), LlmUsage.units), else_=0))
    per_model = (await ctx.session.execute(
        select(
            LlmUsage.provider_id, LlmUsage.provider, LlmUsage.model, LlmUsage.kind,
            func.count(), fails, func.sum(LlmUsage.input_tokens), func.sum(LlmUsage.output_tokens), ok_units,
            func.max(LlmUsage.created_at), func.array_agg(func.distinct(LlmUsage.task)), func.min(LlmUsage.created_at),
        ).where(*cond).group_by(LlmUsage.provider_id, LlmUsage.provider, LlmUsage.model, LlmUsage.kind)
        .order_by(func.max(LlmUsage.created_at).desc())
    )).all()
    cfgs = {c.id: c for c in (await ctx.session.scalars(select(ProviderConfig))).all()}

    def settings_of(pid):
        c = cfgs.get(pid)
        return (c.settings or {}) if c else {}

    models = []
    for pid, p, m, k, n, f, i, o, u, last, tasks, first in per_model:
        tin, tout, units = int(i or 0), int(o or 0), int(u or 0)
        c = pricing.cost(p, settings_of(pid), m, k, tin, tout, units)
        spec = BY_ID.get(p)
        models.append({
            "provider_id": pid, "integration": cfgs[pid].name if pid in cfgs else None,
            "provider": p, "provider_label": spec.label if spec else p, "model": m, "kind": k,
            "calls": n, "failures": int(f or 0), "input_tokens": tin, "output_tokens": tout, "units": units,
            "cost_usd": c.cost, "list_value_usd": c.list_value, "price_source": c.source,
            "billing": pricing.billing_of(p, settings_of(pid)), "price": pricing.describe_price(p, m, k),
            "first_used": first, "last_used": last, "tasks": sorted(t for t in (tasks or []) if t),
        })

    def roll(key) -> list[dict]:
        out: dict = {}
        for r in models:
            g = out.setdefault(key(r), {"calls": 0, "failures": 0, "input_tokens": 0, "output_tokens": 0, "units": 0,
                                        "cost_usd": 0.0, "list_value_usd": 0.0, "models": 0})
            for f in ("calls", "failures", "input_tokens", "output_tokens", "units", "cost_usd", "list_value_usd"):
                g[f] += r[f]
            g["models"] += 1
        return [{"key": k, **{f: (round(v, 6) if isinstance(v, float) else v) for f, v in g.items()}} for k, g in out.items()]

    by_provider = roll(lambda r: str(r["provider_id"] or r["provider"]))
    for g in by_provider:
        ex = next(r for r in models if str(r["provider_id"] or r["provider"]) == g["key"])
        g.update({"provider_id": ex["provider_id"], "provider": ex["provider"], "label": ex["integration"] or ex["provider_label"],
                  "billing": ex["billing"]})
    by_provider.sort(key=lambda g: (-g["cost_usd"], -(g["input_tokens"] + g["output_tokens"])))
    by_kind = roll(lambda r: r["kind"])
    for g in by_kind:
        g["label"] = KIND_NAMES.get(g["key"], g["key"])

    task_rows = (await ctx.session.execute(
        select(LlmUsage.provider_id, LlmUsage.provider, LlmUsage.model, LlmUsage.kind, LlmUsage.task, func.count(),
               func.sum(LlmUsage.input_tokens), func.sum(LlmUsage.output_tokens), ok_units, fails)
        .where(*cond).group_by(LlmUsage.provider_id, LlmUsage.provider, LlmUsage.model, LlmUsage.kind, LlmUsage.task)
    )).all()
    by_task = [
        {"provider": p, "model": m, "kind": k, "task": t, "calls": n, "input_tokens": int(i or 0), "output_tokens": int(o or 0),
         "units": int(u or 0), "failures": int(f or 0),
         "cost_usd": pricing.cost(p, settings_of(pid), m, k, int(i or 0), int(o or 0), int(u or 0)).cost}
        for pid, p, m, k, t, n, i, o, u, f in task_rows
    ]

    # daily series (max 120 days), priced the same way
    day = func.date_trunc(literal_column("'day'"), LlmUsage.created_at)
    dstart = max(since, (until or datetime.now(UTC)) - timedelta(days=120))
    drows = (await ctx.session.execute(
        select(day, LlmUsage.provider_id, LlmUsage.provider, LlmUsage.model, LlmUsage.kind, func.count(),
               func.sum(LlmUsage.input_tokens), func.sum(LlmUsage.output_tokens), ok_units)
        .where(LlmUsage.created_at >= dstart, *([LlmUsage.created_at < until] if until else []))
        .group_by(day, LlmUsage.provider_id, LlmUsage.provider, LlmUsage.model, LlmUsage.kind).order_by(day)
    )).all()
    daily: dict[str, dict] = {}
    for d, pid, p, m, k, n, i, o, u in drows:
        c = pricing.cost(p, settings_of(pid), m, k, int(i or 0), int(o or 0), int(u or 0))
        x = daily.setdefault(d.date().isoformat(), {"day": d.date().isoformat(), "calls": 0, "tokens": 0, "cost_usd": 0.0,
                                                    "list_value_usd": 0.0})
        x["calls"] += n
        x["tokens"] += int(i or 0) + int(o or 0)
        x["cost_usd"] = round(x["cost_usd"] + c.cost, 6)
        x["list_value_usd"] = round(x["list_value_usd"] + c.list_value, 6)

    _, _, src = pricing.table()
    return {
        "days": days, "start": since if since.year > 2000 else None, "end": until,
        "totals": {
            "calls": sum(x["calls"] for x in models), "failures": sum(x["failures"] for x in models),
            "input_tokens": sum(x["input_tokens"] for x in models), "output_tokens": sum(x["output_tokens"] for x in models),
            "images": sum(x["units"] for x in models if x["kind"] == "image"),
            "audio_seconds": sum(x["units"] for x in models if x["kind"] == "tts"),
            "videos": sum(x["units"] for x in models if x["kind"] == "video"),
            "cost_usd": round(sum(x["cost_usd"] for x in models), 6),
            "list_value_usd": round(sum(x["list_value_usd"] for x in models), 6),
            "unpriced_models": sum(1 for x in models if x["price_source"] == "unknown"),
        },
        "models": models, "by_provider": by_provider, "by_kind": by_kind, "by_model": by_task, "daily": list(daily.values()),
        "price_list": {"source": src, "updated_at": pricing.updated_at()},
    }


@router.post("/prices/refresh")
async def refresh_prices(ctx: Context = Depends(require("integration.manage"))):
    """Download the latest public AI price list now (it also refreshes daily)."""
    from app.services.llm import pricing

    n = await pricing.refresh()
    if not n:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Couldn't download the price list right now. The last copy is still used.")
    return {"models": n, "message": f"Prices updated for {n:,} models."}


@router.post("/playground")
async def playground(body: PlaygroundIn, ctx: Context = Depends(require("integration.manage"))):
    if body.task not in TASKS or body.task == "embed":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Pick a text task.")
    try:
        r = await complete(ctx.session, body.task, body.prompt, system=body.system, max_tokens=800)
    except (NoProviderError, AllProvidersFailed) as e:
        await ctx.session.commit()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))
    await ctx.session.commit()
    return {"text": r.text, "provider": r.provider, "model": r.model}


# ------------------------------------------------------------------ several keys (accounts) per connection
class KeyIn(BaseModel):
    key: str = Field(min_length=8, max_length=500)
    test: bool = True


def _with_keys(cfg: ProviderConfig, ordered: list[str]) -> None:
    sec = decrypt_json(cfg.secrets_enc) or {}
    sec["api_key"] = ordered[0] if ordered else ""
    sec["extra_keys"] = ordered[1:]
    if not sec["extra_keys"]:
        sec.pop("extra_keys")
    cfg.secrets_enc = encrypt_json(sec)


def _key_at(cfg: ProviderConfig, fp: str) -> tuple[list[str], int]:
    ks = keys.all_keys(cfg)
    for i, k in enumerate(ks):
        if keys.fingerprint(k) == fp:
            return ks, i
    raise HTTPException(status.HTTP_404_NOT_FOUND, "That key isn't on this connection any more.")


@router.get("/providers/{pid}/keys")
async def list_keys(pid: uuid.UUID, ctx: Context = Depends(require("integration.view"))):
    cfg = await _get(ctx, pid)
    return {"keys": await keys.key_states(cfg)}


@router.post("/providers/{pid}/keys", status_code=201)
async def add_key(pid: uuid.UUID, body: KeyIn, ctx: Context = Depends(require("integration.manage"))):
    """Add another account's API key. Calls switch to it automatically when the others run out or hit limits."""
    cfg = await _get(ctx, pid)
    spec = BY_ID.get(cfg.provider)
    if spec is not None and not spec.key and cfg.kind in discovery.AI_KINDS and spec.local:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"{spec.label} runs on this laptop and doesn't use API keys.")
    new = body.key.strip()
    ks = keys.all_keys(cfg)
    if new in ks:
        raise HTTPException(status.HTTP_409_CONFLICT, "This key is already on this connection.")
    note = None
    if body.test and cfg.kind in discovery.AI_KINDS:
        try:
            with keys.using(cfg, new):
                await discovery.discover(cfg)
        except Exception as e:  # noqa: BLE001 - tell the person why instead of saving a dead key
            v = health.classify(e)
            if v.state == "auth":
                raise HTTPException(status.HTTP_400_BAD_REQUEST, f"{cfg.name} rejected this key: {health.describe(e)[:200]}")
            note = f"Saved, but the quick check said: {v.reason or health.describe(e)[:160]}"
    _with_keys(cfg, ks + [new])
    audit.record(ctx.session, action="integration.key_added", organization_id=ctx.org_id, actor=ctx.user,
                 entity_type="integration", entity_id=cfg.id, summary=f"Added a backup API key to {cfg.name}", ip=ctx.ip)
    await ctx.session.commit()
    return {"keys": await keys.key_states(cfg), "note": note}


@router.post("/providers/{pid}/keys/{fp}/main")
async def make_main_key(pid: uuid.UUID, fp: str, ctx: Context = Depends(require("integration.manage"))):
    cfg = await _get(ctx, pid)
    ks, i = _key_at(cfg, fp)
    _with_keys(cfg, [ks[i]] + ks[:i] + ks[i + 1:])
    audit.record(ctx.session, action="integration.key_main", organization_id=ctx.org_id, actor=ctx.user,
                 entity_type="integration", entity_id=cfg.id, summary=f"Changed the main API key of {cfg.name}", ip=ctx.ip)
    await ctx.session.commit()
    return {"keys": await keys.key_states(cfg)}


@router.post("/providers/{pid}/keys/{fp}/reset")
async def reset_key(pid: uuid.UUID, fp: str, ctx: Context = Depends(require("integration.manage"))):
    """'I've topped it up': try this key again straight away."""
    cfg = await _get(ctx, pid)
    ks, i = _key_at(cfg, fp)
    from app.models import ModelStatus

    row = await ctx.session.scalar(select(ModelStatus).where(ModelStatus.provider_id == cfg.id,
                                                             ModelStatus.model == keys.status_name(ks[i])))
    if row is not None:
        row.state, row.cooldown_until, row.reason, row.fail_count = "ok", None, None, 0
    await health.clear_provider(ctx.session, cfg.id)
    await ctx.session.commit()
    return {"keys": await keys.key_states(cfg)}


@router.delete("/providers/{pid}/keys/{fp}")
async def remove_key(pid: uuid.UUID, fp: str, ctx: Context = Depends(require("integration.manage"))):
    cfg = await _get(ctx, pid)
    ks, i = _key_at(cfg, fp)
    spec = BY_ID.get(cfg.provider)
    if len(ks) == 1 and spec is not None and spec.key:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This is the only key. Add another one first, or remove the connection.")
    _with_keys(cfg, ks[:i] + ks[i + 1:])
    audit.record(ctx.session, action="integration.key_removed", organization_id=ctx.org_id, actor=ctx.user,
                 entity_type="integration", entity_id=cfg.id, summary=f"Removed an API key from {cfg.name}", ip=ctx.ip)
    await ctx.session.commit()
    return {"keys": await keys.key_states(cfg)}
