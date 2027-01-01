"""Task routing for text models with fallbacks, monthly budgets and usage logging.

A task's chain comes from TaskRoute (Admin → Integrations → Task routing). Without a route, the
first enabled LLM provider with a default model is used (local providers last, so a cloud free
tier is preferred when configured; set a route to change this).
"""

import json
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import release
from app.core.crypto import decrypt_json
from app.models import LlmUsage, ProviderConfig, TaskRoute
from app.services.llm import client as llm
from app.services.llm import health, pricing
from app.services.llm import keys
from app.services.llm.catalog import BY_ID
from app.services.step_timing import timed


class NoProviderError(Exception):
    pass


class AllProvidersFailed(Exception):
    """Every model in the chain failed. retry_after (seconds) is set when every failure was temporary (a rate
    limit, a timeout, a provider hiccup): the work can simply run again then, instead of failing."""

    def __init__(self, message: str, retry_after: int | None = None):
        super().__init__(message)
        self.retry_after = retry_after


@dataclass
class LlmResult:
    text: str
    provider: str
    provider_id: uuid.UUID
    model: str
    output_tokens: int = 0  # how long the answer was: at max_tokens it was cut off


def conn_from(cfg: ProviderConfig) -> llm.Conn:
    secrets = keys.secrets_of(cfg)  # the key currently in use when the connection has several
    spec = BY_ID.get(cfg.provider)
    base = cfg.base_url or (spec.base_url if spec else "")
    return llm.Conn(provider=cfg.provider, base_url=base, api_key=secrets.get("api_key"), extra={**(cfg.settings or {}), **secrets})


def _price(cfg: ProviderConfig, model: str) -> tuple[float, float]:
    prices = (cfg.settings or {}).get("prices", {})
    p = prices.get(model) or prices.get("*") or [0, 0]
    try:
        return float(p[0]), float(p[1])
    except (TypeError, ValueError, IndexError):
        return 0.0, 0.0


async def month_spend(session: AsyncSession, provider_id: uuid.UUID) -> float:
    start = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    total = await session.scalar(
        select(func.coalesce(func.sum(LlmUsage.cost_usd), 0)).where(
            LlmUsage.provider_id == provider_id, LlmUsage.created_at >= start
        )
    )
    return float(total or 0)


async def over_budget(session: AsyncSession, cfg: ProviderConfig) -> bool:
    if not cfg.monthly_budget_usd:
        return False
    return await month_spend(session, cfg.id) >= float(cfg.monthly_budget_usd)


async def resolve_chain(session: AsyncSession, task: str, kind: str = "llm") -> list[tuple[ProviderConfig, str]]:
    route = await session.scalar(select(TaskRoute).where(TaskRoute.task == task))
    cfgs = {c.id: c for c in (await session.scalars(select(ProviderConfig).where(ProviderConfig.kind == kind))).all()}
    chain: list[tuple[ProviderConfig, str]] = []
    if route and route.chain:
        for step in route.chain:
            try:
                cfg = cfgs.get(uuid.UUID(str(step.get("provider_id"))))
            except ValueError:
                cfg = None
            if cfg and cfg.enabled and step.get("model"):
                chain.append((cfg, step["model"]))
    key = "embed_model" if task == "embed" else "default_model"
    enabled = [(c, m) for c in cfgs.values() if c.enabled and (m := model_for(c, key))
               # Anthropic has no embeddings API: a chat model saved as its embedding model is never tried
               and not (task == "embed" and (BY_ID.get(c.provider) and BY_ID[c.provider].style == "anthropic"))]
    enabled.sort(key=lambda cm: (BY_ID.get(cm[0].provider).local if BY_ID.get(cm[0].provider) else False, cm[0].created_at))
    if chain:
        # After the task's own models, fall back to every other free or local connection (each with its default model,
        # or the catalog's suggested one), so a task keeps working when every model in its route is out of credits or
        # resting. Paid connections are only used when the route names them.
        used = {c.id for c, _ in chain}
        spare = [(c, m) for c, m in enabled if c.id not in used and not _paid(c)]
        return chain + spare
    return enabled


def model_for(cfg: ProviderConfig, key: str = "default_model") -> str | None:
    """The connection's own model, or (text models) the first suggested model of its provider, so a key added
    without choosing a model still takes part in the fallback."""
    st = cfg.settings or {}
    m = st.get(key)
    if m or key != "default_model":
        return m
    spec = BY_ID.get(cfg.provider)
    if spec is None or spec.kind != "llm":
        return None
    suggested = next((e for e in spec.examples if "embed" not in e.lower()), None)
    if suggested:
        return suggested
    types = st.get("model_types") or {}
    listed = [x for x in st.get("models") or [] if types.get(x, "chat") == "chat" and not SKIP_MODEL.search(x)]
    return listed[0] if listed else None


SKIP_MODEL = re.compile(r"embed|whisper|tts|guard|moderat|rerank|vision-only|audio|image|transcrib|speech", re.I)
SMALLER = 4096  # answer size to retry with when a request is too large for a model


def _paid(cfg: ProviderConfig) -> bool:
    spec = BY_ID.get(cfg.provider)
    return bool(spec and not spec.local and (spec.free or "").lower().startswith("paid"))


def _usage(cfg: ProviderConfig, model: str, task: str, kind: str, *, tin=0, tout=0, units=0, ok=True, error=None,
           latency=0) -> LlmUsage:
    c = pricing.cost(cfg.provider, cfg.settings or {}, model, kind, tin, tout, units)
    return LlmUsage(
        organization_id=cfg.organization_id, provider_id=cfg.id, provider=cfg.provider, model=model[:160], task=task[:40],
        kind=kind, input_tokens=tin, output_tokens=tout, units=units,
        cost_usd=c.cost if ok else 0, ok=ok, error=error, latency_ms=latency,
    )


def _log(session: AsyncSession, cfg: ProviderConfig, model: str, task: str, kind: str, **kw) -> None:
    """Record usage in the caller's session (saved with the caller's own work)."""
    session.add(_usage(cfg, model, task, kind, **kw))


async def _log_now(cfg: ProviderConfig, model: str, task: str, kind: str, **kw) -> None:
    """Record usage in its own transaction. Never flushes the caller's session, so a problem saving the caller's
    work surfaces where the caller saves it (with its real error), not inside an AI call it may choose to ignore."""
    from app.core.db import SessionLocal, set_tenant

    try:
        async with SessionLocal() as s:
            set_tenant(s, cfg.organization_id)
            s.add(_usage(cfg, model, task, kind, **kw))
            await s.commit()
    except Exception as e:  # noqa: BLE001 - usage records are best effort
        import logging

        logging.getLogger("llm").warning("couldn't record AI usage: %s", e)


@timed("AI text")
async def complete(
    session: AsyncSession, task: str, prompt: str | None = None, *, messages: list[dict] | None = None,
    system: str | None = None, json_mode: bool = False, temperature: float = 0.7, max_tokens: int = 1500,
) -> LlmResult:
    # The router's own lookups must not save the caller's unsaved work (autoflush): a problem with that work should
    # surface where the caller saves it, with its real error, not inside an AI call the caller may treat as optional.
    with session.no_autoflush:
        return await _complete(session, task, prompt, messages=messages, system=system, json_mode=json_mode,
                               temperature=temperature, max_tokens=max_tokens)


async def _complete(session: AsyncSession, task: str, prompt: str | None, *, messages: list[dict] | None,
                    system: str | None, json_mode: bool, temperature: float, max_tokens: int) -> LlmResult:
    chain = await resolve_chain(session, task)
    if not chain:
        raise NoProviderError(
            "No AI text provider is set up. Add one in Settings → Integrations (local Ollama or a free Gemini/Groq key works)."
        )
    msgs = messages or [{"role": "user", "content": prompt or ""}]
    chain, _ = await health.order_chain(session, chain)

    errors, waits = [], []  # waits: seconds until each failed model can be tried again (None: not temporary)
    for cfg, model in chain:
        if await over_budget(session, cfg):
            errors.append(f"{cfg.name}: monthly budget reached")
            waits.append(None)
            continue
        await release(session)  # in a job: don't hold an idle database connection through a slow AI call
        spec = BY_ID.get(cfg.provider)
        # Claude writes fuller answers than small local models and bills only what it writes: give it room up front
        # instead of cutting it off and asking again (a second full request).
        room = max(max_tokens, CLAUDE_MIN_TOKENS) if spec is not None and spec.style == "anthropic" else max_tokens
        try:
            try:
                r = await keys.with_keys(cfg, lambda: llm.chat(conn_from(cfg), model, msgs, system=system,
                                                               json_mode=json_mode, temperature=temperature,
                                                               max_tokens=room))
            except Exception as e:  # noqa: BLE001
                if max_tokens <= SMALLER or not health.too_large(health.describe(e)):
                    raise
                # bigger than this model / free plan allows: ask the same model for a shorter answer before moving on
                r = await keys.with_keys(cfg, lambda: llm.chat(conn_from(cfg), model, msgs, system=system,
                                                               json_mode=json_mode, temperature=temperature,
                                                               max_tokens=SMALLER))
        except Exception as e:  # noqa: BLE001 - try the next model in the chain
            await _log_now(cfg, model, task, "chat", ok=False, error=health.describe(e)[:1000])
            v = await health.record_failure(cfg, model, e)
            errors.append(f"{cfg.name} ({model}): {_short(e, v)}")
            waits.append(v.seconds if v.state == "cooldown" else None)
            continue
        await _log_now(cfg, model, task, "chat", tin=r.input_tokens, tout=r.output_tokens, latency=r.latency_ms)
        await health.record_success(cfg, model)
        return LlmResult(r.text, cfg.provider, cfg.id, model, r.output_tokens or 0)
    temporary = [w for w in waits if w is not None]
    # the soonest any of them can be used again, if at least one is only resting (others may be out for good)
    retry_after = max(30, min(temporary)) if temporary else None
    raise AllProvidersFailed("All AI providers failed. " + " | ".join(errors), retry_after)


def _short(e: Exception, v: "health.Verdict") -> str:
    text = health.describe(e)
    if v.state != "none":
        return f"{v.reason}. {text[:200]}"
    return text[:300]


_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)


def parse_json(text: str):
    text = text.strip()
    m = _FENCE.search(text)
    if m:
        text = m.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    for open_c, close_c in (("{", "}"), ("[", "]")):
        start, end = text.find(open_c), text.rfind(close_c)
        if start != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                continue
    raise ValueError("Model did not return valid JSON")


async def complete_json(session: AsyncSession, task: str, prompt: str, *, system: str | None = None,
                        temperature: float = 0.5, max_tokens: int = 2500):
    r = await complete(session, task, prompt, system=system, json_mode=True, temperature=temperature, max_tokens=max_tokens)
    try:
        return parse_json(r.text)
    except ValueError:
        pass
    if r.output_tokens and r.output_tokens >= max_tokens * 0.97:
        # The answer was cut off at the length limit (a long lesson script, say): the JSON never closed. Ask again with
        # twice the room rather than for "valid JSON", which would be cut off in the same place.
        bigger = min(max(max_tokens, r.output_tokens) * 2, MAX_ANSWER_TOKENS)
        logging.getLogger("llm").info("AI answer for %s was cut off at %s tokens: asking again with %s", task,
                                      max_tokens, bigger)
        r = await complete(session, task, prompt + "\n\nKeep every field as short as it can be while complete. "
                           "Return ONLY the JSON object.", system=system, json_mode=True, temperature=temperature,
                           max_tokens=bigger)
        try:
            return parse_json(r.text)
        except ValueError:
            pass
    r = await complete(session, task, prompt + "\n\nYour previous answer was not valid JSON. Return ONLY valid JSON.",
                       system=system, json_mode=True, temperature=0.2, max_tokens=max_tokens)
    return parse_json(r.text)


MAX_ANSWER_TOKENS = 32000
CLAUDE_MIN_TOKENS = 8000


async def embed_texts(session: AsyncSession, texts: list[str]) -> tuple[list[list[float]] | None, str | None]:
    """Embeddings via the 'embed' route. Returns (None, None) when no embedding model is set up."""
    with session.no_autoflush:
        chain, _ = await health.order_chain(session, await resolve_chain(session, "embed"))
    for cfg, model in chain:
        with session.no_autoflush:
            if await over_budget(session, cfg):
                continue
        try:
            vecs: list[list[float]] = []
            for i in range(0, len(texts), 32):
                part = [t[:8000] for t in texts[i:i + 32]]
                batch, tokens = await keys.with_keys(cfg, lambda: llm.embed(conn_from(cfg), model, part))
                vecs.extend(batch)
                await _log_now(cfg, model, "embed", "embed", tin=tokens or sum(len(t) // 4 for t in texts[i:i + 32]))
        except Exception as e:  # noqa: BLE001
            await _log_now(cfg, model, "embed", "embed", ok=False, error=health.describe(e)[:1000])
            await health.record_failure(cfg, model, e)
            continue
        await health.record_success(cfg, model)
        return vecs, f"{cfg.provider}:{model}"
    return None, None
