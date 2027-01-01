"""Model lists, automatic fallback with cooldowns, and per-model usage."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.services.llm import client as llm
from app.services.llm import discovery, health
from tests.conftest import auth, login

ADMIN_PW = "Str0ngPassw0rd!"


@pytest.fixture
async def a(client, admin):
    return await login(client, "admin@hrpai.in", ADMIN_PW)


@pytest.fixture
def no_discovery(monkeypatch):
    """Adding a provider lists its models; keep tests offline."""
    async def fake(cfg):
        return [("good", {}), ("bad", {}), ("nomic-embed-text", {}), ("gemini-embedding-2-preview", {})]
    monkeypatch.setattr(discovery, "_openai_style", fake)


# ----------------------------------------------------------------------------- classification
async def test_classify_errors():
    now = datetime(2026, 10, 16, 9, 0, tzinfo=UTC)
    v = health.classify(llm.ProviderError('402: Your prepayment credits are depleted.', 402), now=now)
    assert v.state == "billing"
    v = health.classify(llm.ProviderError("429: Quota exceeded for metric GenerateRequestsPerDay", 429), now=now)
    assert v.state == "cooldown" and v.reason == "Daily limit reached"
    assert v.seconds == int((datetime(2026, 10, 17, 8, 0, tzinfo=UTC) - now).total_seconds()) + 1
    v = health.classify(llm.ProviderError("429: Rate limit reached. Please try again in 20s.", 429), now=now)
    assert v.state == "cooldown" and v.seconds == 30  # at least 30 s
    v = health.classify(llm.ProviderError("429: rate limit, try again in 5m", 429), now=now)
    assert v.seconds == 300
    assert health.classify(llm.ProviderError("401: Incorrect API key provided", 401)).state == "auth"
    assert health.classify(llm.ProviderError("404: model 'llama9' not found", 404)).state == "unavailable"
    assert health.classify(Exception("The model `x` has been decommissioned")).state == "unavailable"
    v = health.classify(Exception("All connection attempts failed"), local=True)
    assert v.state == "cooldown" and v.seconds == 120
    assert health.classify(Exception("Replicate: 402 Insufficient credit")).state == "billing"
    assert health.classify(Exception("400: bad request")).state == "none"


async def test_rate_limit_with_billing_link_is_not_out_of_credits():
    """Groq's per-minute limit ends with an upgrade link to .../settings/billing: that's a short rest, not "no credits"."""
    groq = ("429: Rate limit reached for model `openai/gpt-oss-120b` in organization `org_01x` service tier `on_demand` "
            "on tokens per minute (TPM): Limit 8000, Used 7088, Requested 2239. Please try again in 9.981s. Need more "
            "tokens? Upgrade to Dev Tier today at https://console.groq.com/settings/billing")
    v = health.classify(llm.ProviderError(groq, 429))
    assert v.state == "cooldown" and v.reason == "Rate limit reached" and 30 <= v.seconds <= 60
    mistral = "429: {'object': 'error', 'message': 'Rate limit exceeded', 'type': 'rate_limited', 'code': '1300'}"
    assert health.classify(llm.ProviderError(mistral, 429)).state == "cooldown"
    # real "no credits" answers still are
    assert health.classify(llm.ProviderError("429: You exceeded your current quota, please check your plan and billing "
                                             "details.", 429)).state == "billing"
    assert health.classify(llm.ProviderError("402: Payment required", 402)).state == "billing"


async def test_all_rate_limited_says_when_to_retry(client, a, monkeypatch, no_discovery):
    """Every provider only rate-limited: the error carries when to try again, so a task waits instead of failing."""
    from app.core.db import SessionLocal, set_tenant
    from app.services import jobs
    from app.services.llm import router

    p1 = (await client.post("/integrations/providers", headers=auth(a), json={"provider": "groq", "name": "rl-1",
          "secrets": {"api_key": "k1"}, "settings": {"default_model": "bad"}})).json()["id"]
    await client.put("/integrations/routes", headers=auth(a), json={"routes": {"write": [{"provider_id": p1, "model": "bad"}]}})

    async def limited(conn, model, messages, **kw):
        raise llm.ProviderError("429: Rate limit reached ... tokens per minute (TPM). Please try again in 40s.", 429)

    monkeypatch.setattr(llm, "chat", limited)
    org = a["organization"]["id"]
    async with SessionLocal() as s:
        set_tenant(s, org)
        monkeypatch.setattr(router, "resolve_chain", _only_chain(s, p1))
        with pytest.raises(router.AllProvidersFailed) as ei:
            await router.complete(s, "write", "hi")
    assert ei.value.retry_after is not None and 30 <= ei.value.retry_after <= 60
    assert jobs.ai_wait(RuntimeError("wrapped")) is None
    try:
        try:
            raise ei.value
        except router.AllProvidersFailed as inner:
            raise jobs.PermanentError("Couldn't write this post") from inner
    except jobs.PermanentError as outer:
        assert jobs.ai_wait(outer) == ei.value.retry_after

    async def bad_key(conn, model, messages, **kw):
        raise llm.ProviderError("401: Invalid API Key", 401)

    monkeypatch.setattr(llm, "chat", bad_key)
    await client.post("/integrations/model-status/reset", headers=auth(a), json={"provider_id": p1, "model": "bad"})
    async with SessionLocal() as s:
        set_tenant(s, org)
        monkeypatch.setattr(router, "resolve_chain", _only_chain(s, p1))
        with pytest.raises(router.AllProvidersFailed) as ei:
            await router.complete(s, "write", "hi")
    assert ei.value.retry_after is None  # a rejected key won't fix itself
    await client.put("/integrations/routes", headers=auth(a), json={"routes": {"write": []}})
    await client.delete(f"/integrations/providers/{p1}", headers=auth(a))


def _only_chain(session, pid):
    import uuid as _uuid

    from app.models import ProviderConfig

    async def chain(s, task):
        cfg = await session.get(ProviderConfig, _uuid.UUID(pid))
        return [(cfg, "bad")]
    return chain


async def test_classify_model_types():
    c = discovery.classify_model
    assert c("nomic-embed-text") == "embed"
    assert c("text-embedding-3-small") == "embed"
    assert c("gemini-3.8-flash") == "chat"
    assert c("gpt-image-1") == "image"
    assert c("gpt-4o-mini-tts") == "tts_model"
    assert c("whisper-1") == "other"
    assert c("qwen2.5-vl-7b") == "chat"
    assert c("models/x", {"supportedGenerationMethods": ["embedContent"]}) == "embed"


# ----------------------------------------------------------------------------- fallback + cooldown
async def test_fallback_rests_limited_model(client, a, monkeypatch, no_discovery):
    p1 = (await client.post("/integrations/providers", headers=auth(a), json={"provider": "groq", "name": "first",
          "secrets": {"api_key": "k1"}, "settings": {"default_model": "bad"}})).json()["id"]
    p2 = (await client.post("/integrations/providers", headers=auth(a), json={"provider": "lmstudio", "name": "second",
          "settings": {"default_model": "good"}})).json()["id"]
    await client.put("/integrations/routes", headers=auth(a), json={"routes": {"write": [
        {"provider_id": p1, "model": "bad"}, {"provider_id": p2, "model": "good"}]}})
    calls: list[str] = []

    async def fake_chat(conn, model, messages, **kw):
        calls.append(model)
        if model == "bad":
            raise llm.ProviderError("429: Quota exceeded for metric GenerateRequestsPerDay", 429)
        return llm.ChatResult("hello", 5, 3, 10, model)

    monkeypatch.setattr(llm, "chat", fake_chat)
    r = await client.post("/integrations/playground", headers=auth(a), json={"task": "write", "prompt": "hi"})
    assert r.json()["model"] == "good" and calls == ["bad", "good"]

    st = (await client.get("/integrations/model-status", headers=auth(a))).json()["statuses"]
    bad = next(x for x in st if x["model"] == "bad")
    assert bad["state"] == "cooldown" and bad["reason"] == "Daily limit reached" and bad["until"]

    # Next call goes straight to the backup.
    calls.clear()
    r = await client.post("/integrations/playground", headers=auth(a), json={"task": "write", "prompt": "hi"})
    assert r.json()["model"] == "good" and calls == ["good"]

    # 'Try again now' clears the rest period.
    assert (await client.post("/integrations/model-status/reset", headers=auth(a),
                              json={"provider_id": p1, "model": "bad"})).status_code == 204
    calls.clear()
    await client.post("/integrations/playground", headers=auth(a), json={"task": "write", "prompt": "hi"})
    assert calls == ["bad", "good"]

    # Usage keeps per-model totals, all time.
    u = (await client.get("/integrations/usage?days=0", headers=auth(a))).json()
    good = next(m for m in u["models"] if m["model"] == "good")
    assert good["calls"] == 3 and good["input_tokens"] == 15 and good["output_tokens"] == 9 and good["integration"] == "second"
    badrow = next(m for m in u["models"] if m["model"] == "bad")
    assert badrow["failures"] == 2 and u["totals"]["calls"] >= 5

    await client.put("/integrations/routes", headers=auth(a), json={"routes": {"write": []}})
    for p in (p1, p2):
        await client.delete(f"/integrations/providers/{p}", headers=auth(a))


async def test_resting_models_are_last_resort(client, a, monkeypatch, no_discovery):
    p1 = (await client.post("/integrations/providers", headers=auth(a), json={"provider": "lmstudio", "name": "only",
          "settings": {"default_model": "good"}})).json()["id"]
    from app.core.db import SessionLocal, set_tenant
    from app.models import ModelStatus, ProviderConfig

    async with SessionLocal() as s:
        set_tenant(s, a["organization"]["id"])
        s.add(ModelStatus(organization_id=a["organization"]["id"], provider_id=p1, model="good", state="cooldown",
                          reason="Rate limit reached", cooldown_until=datetime.now(UTC) + timedelta(hours=1)))
        await s.commit()

    async def fake_chat(conn, model, messages, **kw):
        return llm.ChatResult("ok", 1, 1, 1, model)

    monkeypatch.setattr(llm, "chat", fake_chat)
    r = await client.post("/integrations/playground", headers=auth(a), json={"task": "write", "prompt": "hi"})
    assert r.status_code == 200
    async with SessionLocal() as s:
        set_tenant(s, a["organization"]["id"])
        row = await s.scalar(select(ModelStatus).where(ModelStatus.provider_id == p1))
        assert row.state == "ok" and row.cooldown_until is None  # success clears the rest
        assert await s.get(ProviderConfig, p1)
    await client.delete(f"/integrations/providers/{p1}", headers=auth(a))


async def test_embedding_fallback(client, a, monkeypatch, no_discovery):
    p1 = (await client.post("/integrations/providers", headers=auth(a), json={"provider": "groq", "name": "e1",
          "secrets": {"api_key": "k"}, "settings": {"embed_model": "bad-embed"}})).json()["id"]
    p2 = (await client.post("/integrations/providers", headers=auth(a), json={"provider": "lmstudio", "name": "e2",
          "settings": {"embed_model": "nomic-embed-text"}})).json()["id"]
    await client.put("/integrations/routes", headers=auth(a), json={"routes": {"embed": [
        {"provider_id": p1, "model": "bad-embed"}, {"provider_id": p2, "model": "nomic-embed-text"}]}})

    async def fake_embed(conn, model, texts):
        if model == "bad-embed":
            raise llm.ProviderError("402: credits depleted", 402)
        return [[0.1, 0.2, 0.3] for _ in texts], 7

    monkeypatch.setattr(llm, "embed", fake_embed)
    from app.core.db import SessionLocal, set_tenant
    from app.services.llm.router import embed_texts

    async with SessionLocal() as s:
        set_tenant(s, a["organization"]["id"])
        vecs, tag = await embed_texts(s, ["one", "two"])
        await s.commit()
    assert tag == "lmstudio:nomic-embed-text" and len(vecs) == 2
    st = {x["model"]: x for x in (await client.get("/integrations/model-status", headers=auth(a))).json()["statuses"]}
    assert st["bad-embed"]["state"] == "billing"
    # A billing problem notifies the admin once.
    n = (await client.get("/notifications", headers=auth(a))).json()
    assert any("credits" in i["title"] for i in n["items"])
    await client.put("/integrations/routes", headers=auth(a), json={"routes": {"embed": []}})
    for p in (p1, p2):
        await client.delete(f"/integrations/providers/{p}", headers=auth(a))


# ----------------------------------------------------------------------------- model lists
async def test_model_list_sync_and_missing(client, a, monkeypatch):
    offered = [("gemini-3.8-flash", {}), ("gemini-embedding-2-preview", {}), ("whisper-1", {})]

    async def fake(cfg):
        return list(offered)

    monkeypatch.setattr(discovery, "_openai_style", fake)
    r = await client.post("/integrations/providers", headers=auth(a), json={
        "provider": "mistral", "secrets": {"api_key": "k"},
        "settings": {"default_model": "gemini-3.8-flash", "embed_model": "text-embedding-004"}})
    pid = r.json()["id"]
    m = (await client.get(f"/integrations/providers/{pid}/models", headers=auth(a))).json()
    assert m["source"] == "live" and m["models"][0] == "gemini-3.8-flash"
    assert m["types"]["gemini-embedding-2-preview"] == "embed" and m["types"]["whisper-1"] == "other"
    assert m["missing"] == ["text-embedding-004"]

    # The provider drops the writing model: a refresh flags it and notifies once.
    offered[:] = [("gemini-4-flash", {}), ("gemini-embedding-2-preview", {})]
    m = (await client.get(f"/integrations/providers/{pid}/models?refresh=true", headers=auth(a))).json()
    assert "gemini-4-flash" in m["models"] and set(m["missing"]) == {"gemini-3.8-flash", "text-embedding-004"}
    st = {x["model"]: x for x in (await client.get("/integrations/model-status", headers=auth(a))).json()["statuses"]}
    assert st["gemini-3.8-flash"]["state"] == "unavailable"
    titles = [i["title"] for i in (await client.get("/notifications", headers=auth(a))).json()["items"]]
    assert sum("gemini-3.8-flash" in t for t in titles) == 1

    # Refresh everything (the worker does this every 6 hours).
    r = (await client.post("/integrations/models/refresh", headers=auth(a))).json()
    assert any(p["id"] == pid and p["ok"] for p in r["providers"])
    titles = [i["title"] for i in (await client.get("/notifications", headers=auth(a))).json()["items"]]
    assert sum("gemini-3.8-flash" in t for t in titles) == 1  # no repeat notification
    await client.delete(f"/integrations/providers/{pid}", headers=auth(a))


async def test_discover_before_saving(client, a, monkeypatch):
    async def fake(cfg):
        assert cfg.provider == "groq"
        return [("llama-3.3-70b-versatile", {}), ("llama-3.1-8b-instant", {})]

    monkeypatch.setattr(discovery, "_openai_style", fake)
    r = await client.post("/integrations/discover", headers=auth(a), json={"provider": "groq", "secrets": {"api_key": "k"}})
    assert r.status_code == 200 and "llama-3.1-8b-instant" in r.json()["models"]

    async def refused(cfg):
        raise RuntimeError("401: invalid x-api-key")
    monkeypatch.setattr(discovery, "_anthropic", refused)
    r = await client.post("/integrations/discover", headers=auth(a), json={"provider": "anthropic", "secrets": {"api_key": "bad"}})
    assert r.status_code == 400 and "didn't accept this API key (401: invalid x-api-key)" in r.json()["detail"]


async def test_suggested_lists_for_media_providers(client, a):
    r = await client.post("/integrations/providers", headers=auth(a), json={"provider": "stability", "secrets": {"api_key": "k"}})
    m = (await client.get(f"/integrations/providers/{r.json()['id']}/models", headers=auth(a))).json()
    assert "core" in m["models"] and m["types"]["core"] == "image"
    await client.delete(f"/integrations/providers/{r.json()['id']}", headers=auth(a))


async def test_media_routes_check_kind(client, a, no_discovery):
    img = (await client.post("/integrations/providers", headers=auth(a), json={"provider": "stability", "secrets": {"api_key": "k"}})).json()["id"]
    txt = (await client.post("/integrations/providers", headers=auth(a), json={"provider": "lmstudio"})).json()["id"]
    r = await client.put("/integrations/routes", headers=auth(a), json={"routes": {"image": [{"provider_id": txt, "model": "x"}]}})
    assert r.status_code == 400
    r = await client.put("/integrations/routes", headers=auth(a), json={"routes": {"image": [{"provider_id": img, "model": "core"}]}})
    assert r.status_code == 200 and r.json()["routes"]["image"][0]["model"] == "core"
    assert "tts" in r.json()["route_tasks"]
    await client.put("/integrations/routes", headers=auth(a), json={"routes": {"image": []}})
    for p in (img, txt):
        await client.delete(f"/integrations/providers/{p}", headers=auth(a))


async def test_voice_falls_back_to_edge(client, a, monkeypatch, tmp_path):
    from app.core.db import SessionLocal, set_tenant
    from app.services import media_render, tts

    vo = (await client.post("/integrations/providers", headers=auth(a), json={
        "provider": "openai_tts", "secrets": {"api_key": "k"}, "settings": {"voice": "nova"}})).json()["id"]

    async def bad_openai(cfg, text, voice, out):
        raise tts.TtsError("OpenAI text-to-speech: 429 rate limit reached")

    async def fake_edge(text, voice, out, rate="+0%"):
        out.write_bytes(b"ID3")
        return []

    async def fake_probe(path):
        return {"duration": 2.4}

    monkeypatch.setattr(tts, "_openai", bad_openai)
    monkeypatch.setattr(tts, "_edge", fake_edge)
    monkeypatch.setattr(media_render, "probe", fake_probe)
    async with SessionLocal() as s:
        set_tenant(s, a["organization"]["id"])
        res = await tts.synthesize(s, "Hello there", tmp_path / "vo.mp3")
        await s.commit()
    assert res.provider == "edge_tts" and res.voice == tts.DEFAULT_VOICE
    u = (await client.get("/integrations/usage?days=0", headers=auth(a))).json()
    rows = {(m["provider"], m["kind"]): m for m in u["models"]}
    assert rows[("openai_tts", "tts")]["failures"] >= 1
    assert rows[("edge_tts", "tts")]["units"] >= 2
    await client.delete(f"/integrations/providers/{vo}", headers=auth(a))


async def test_more_providers_list_their_models(client, a, monkeypatch):
    calls = []

    async def fake_get(url, headers=None, params=None):
        calls.append(url)
        if "huggingface.co/api/models" in url:
            assert params["pipeline_tag"] == "text-to-image"
            return [{"id": "black-forest-labs/FLUX.1-schnell"}, {"id": "stabilityai/stable-diffusion-xl-base-1.0"}]
        if url.endswith("/collections/text-to-video"):
            return {"models": [{"owner": "minimax", "name": "video-01"}, {"owner": "kwaivgi", "name": "kling-v2.1"}]}
        raise AssertionError(url)

    monkeypatch.setattr(discovery, "_get_json", fake_get)
    ids = {}
    for prov in ("hf_images", "replicate_video", "stability"):
        r = await client.post("/integrations/providers", headers=auth(a), json={"provider": prov, "secrets": {"api_key": "k"}})
        ids[prov] = r.json()["id"]
    hf = (await client.get(f"/integrations/providers/{ids['hf_images']}/models", headers=auth(a))).json()
    assert hf["source"] == "live" and "black-forest-labs/FLUX.1-schnell" in hf["models"]
    rep = (await client.get(f"/integrations/providers/{ids['replicate_video']}/models", headers=auth(a))).json()
    assert rep["models"] == ["kwaivgi/kling-v2.1", "minimax/video-01"] and rep["types"]["minimax/video-01"] == "video"
    st = (await client.get(f"/integrations/providers/{ids['stability']}/models", headers=auth(a))).json()
    assert "sd3.5-large" in st["models"]
    for pid in ids.values():
        await client.delete(f"/integrations/providers/{pid}", headers=auth(a))


async def test_timeouts_get_a_readable_reason():
    import httpx

    e = httpx.ReadTimeout("")
    assert "took too long" in health.describe(e)
    v = health.classify(e, local=True)
    assert v.state == "cooldown" and v.reason.startswith("Took too long")


async def test_pricing_rules():
    from app.services.llm import pricing

    paid = pricing.cost("openai", {}, "gpt-4o-mini", "chat", 1_000_000, 1_000_000)
    assert paid.source == "list" and paid.cost > 0 and paid.cost == paid.list_value
    free = pricing.cost("gemini", {}, "gemini-2.5-flash", "chat", 1_000_000, 0)
    assert free.source == "free" and free.cost == 0 and free.list_value > 0
    assert pricing.cost("gemini", {"billing": "paid"}, "gemini-2.5-flash", "chat", 1_000_000, 0).cost == free.list_value
    mine = pricing.cost("openai", {"prices": {"*": [2, 4]}}, "gpt-4o-mini", "chat", 1_000_000, 500_000)
    assert mine.source == "custom" and mine.cost == 4.0
    assert pricing.cost("ollama", {}, "llama3.1:8b", "chat", 10**6, 10**6).source == "local"
    assert pricing.cost("openrouter", {}, "meta-llama/llama-3.3-70b-instruct:free", "chat", 10**6, 10**6).cost == 0
    assert pricing.cost("openai", {}, "no-such-model-xyz", "chat", 10, 10).source == "unknown"
    assert pricing.cost("openai_tts", {}, "tts-1", "tts", units=60).cost > 0
    assert pricing.cost("openai_images", {"prices": {"image": 0.05}}, "x", "image", units=2).cost == 0.1
    assert pricing.default_billing("groq") == "free" and pricing.default_billing("anthropic") == "paid"


async def test_falls_through_to_every_connection(client, a, monkeypatch, no_discovery):
    """A request too large for a model is retried smaller on that model; a key added without a default model still
    takes part (with the catalog's suggestion); usage is recorded without touching the caller's session."""
    from app.core.db import SessionLocal, set_tenant
    from app.models import LlmUsage, Post
    from app.services.llm import router

    p1 = (await client.post("/integrations/providers", headers=auth(a), json={"provider": "groq", "name": "big-limit",
          "secrets": {"api_key": "k1"}, "settings": {"default_model": "bad"}})).json()["id"]
    p2 = (await client.post("/integrations/providers", headers=auth(a), json={"provider": "cerebras", "name": "no-model",
          "secrets": {"api_key": "k2"}, "settings": {}})).json()["id"]
    await client.put("/integrations/routes", headers=auth(a), json={"routes": {"write": [{"provider_id": p1, "model": "bad"}]}})
    calls: list[tuple[str, int]] = []

    async def fake_chat(conn, model, messages, max_tokens=1500, **kw):
        groq = "groq" in (conn.base_url or "")
        calls.append((model, max_tokens))
        if groq and max_tokens > router.SMALLER:
            raise llm.ProviderError("413: Request too large for model `bad` on tokens per minute (TPM): Limit 8000, "
                                    "Requested 11023", 413)
        if groq:
            raise llm.ProviderError("500: upstream error", 500)
        return llm.ChatResult('{"ok": true}', 5, 3, 10, model)

    monkeypatch.setattr(llm, "chat", fake_chat)
    org = a["organization"]["id"]
    async with SessionLocal() as s:
        set_tenant(s, org)
        chain = await router.resolve_chain(s, "write")
        names = [(c.name, m) for c, m in chain]
        suggested = "bad"  # cerebras has no catalog suggestion: the first chat model it listed when added
        assert ("no-model", suggested) in names  # a key without a chosen model still takes part
        # the caller's unsaved (broken) work isn't flushed by the AI call
        bad = Post(platform="x", status="planned")  # no organization: can't be saved
        s.add(bad)
        r = await router.complete(s, "write", "hi", max_tokens=9000)
        assert r.model == suggested
        s.expunge(bad)
    assert calls[:2] == [("bad", 9000), ("bad", router.SMALLER)]  # retried smaller before moving on
    st = (await client.get("/integrations/model-status", headers=auth(a))).json()["statuses"]
    assert not any(x["model"] == "bad" and x["reason"] == "Rate limit reached" for x in st)
    async with SessionLocal() as s:
        set_tenant(s, org)
        n = len((await s.scalars(select(LlmUsage).where(LlmUsage.model == suggested))).all())
    assert n >= 1
    assert health.too_large("400: max_tokens is too large: 9000. This model supports at most 8192 completion tokens")
    assert not health.too_large("429: Rate limit reached ... Limit 8000, Used 6000, Requested 3000. Try again in 7s")
    await client.put("/integrations/routes", headers=auth(a), json={"routes": {"write": []}})
    for p in (p1, p2):
        await client.delete(f"/integrations/providers/{p}", headers=auth(a))


async def test_anthropic_models_that_refuse_temperature(monkeypatch):
    """Newer Claude models refuse `temperature`: the call is sent again without it, and later calls skip it."""
    import httpx

    from app.services.llm import client as llm_client

    seen = []

    def handler(req):
        body = __import__("json").loads(req.content)
        seen.append("temperature" in body)
        if "temperature" in body:
            return httpx.Response(400, json={"type": "error", "error": {"type": "invalid_request_error",
                                                                          "message": "`temperature` is deprecated for this model."}})
        return httpx.Response(200, json={"content": [{"type": "text", "text": "ok"}], "usage": {"input_tokens": 3, "output_tokens": 1},
                                         "model": "claude-x"})

    real = httpx.AsyncClient
    monkeypatch.setattr(llm_client.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler)))
    llm_client._NO_TEMPERATURE.discard("claude-x")
    c = llm_client.Conn("anthropic", "https://api.anthropic.com", "k", {})
    r = await llm_client.chat(c, "claude-x", [{"role": "user", "content": "hi"}])
    assert r.text == "ok" and seen == [True, False]
    await llm_client.chat(c, "claude-x", [{"role": "user", "content": "hi"}])
    assert seen == [True, False, False]


async def test_claude_for_every_text_task(client, a, monkeypatch, no_discovery):
    """One button: every text task goes to Claude (newest Sonnet for writing/judging, Haiku for light work, each with
    the other as fallback); other text models are switched off, not removed; requests really go to Claude."""
    async def models(cfg):
        return [("claude-sonnet-4-5", {}), ("claude-sonnet-5-5", {}), ("claude-haiku-5-5", {}), ("claude-opus-5-5", {})]

    monkeypatch.setattr(discovery, "_anthropic", models)
    r = await client.post("/integrations/routes/claude-everywhere", headers=auth(a))
    assert r.status_code == 400 and "Anthropic" in r.json()["detail"]  # no key yet
    local = (await client.post("/integrations/providers", headers=auth(a), json={"provider": "lmstudio", "name": "local",
             "settings": {"default_model": "good"}})).json()["id"]
    claude = (await client.post("/integrations/providers", headers=auth(a), json={"provider": "anthropic", "name": "Claude",
              "secrets": {"api_key": "sk-ant-x"}})).json()["id"]
    r = await client.post("/integrations/routes/claude-everywhere", headers=auth(a))
    assert r.status_code == 200 and r.json()["switched_off"] == ["local"]
    assert r.json()["models"]["write"] == "claude-sonnet-5-5" and r.json()["models"]["extract"] == "claude-haiku-5-5"
    routes = (await client.get("/integrations/routes", headers=auth(a))).json()["routes"]
    assert [s["model"] for s in routes["qa"]] == ["claude-sonnet-5-5", "claude-haiku-5-5"]
    assert all(s["provider_id"] == claude for t in ("write", "plan", "qa", "extract", "longform", "image_prompt") for s in routes[t])
    provs = (await client.get("/integrations/providers", headers=auth(a))).json()
    items = provs if isinstance(provs, list) else provs.get("items", provs.get("providers", []))
    assert next(p for p in items if p["id"] == local)["enabled"] is False  # kept, switched off
    seen = []

    async def fake_chat(conn, model, messages, **kw):
        seen.append((conn.style, model))
        return llm.ChatResult("hello", 5, 3, 10, model)

    monkeypatch.setattr(llm, "chat", fake_chat)
    r = await client.post("/integrations/playground", headers=auth(a), json={"task": "write", "prompt": "hi"})
    assert r.status_code == 200 and seen == [("anthropic", "claude-sonnet-5-5")]
    # leave nothing behind for the next tests (they share the platform admin's organisation)
    from sqlalchemy import delete

    from app.core.db import platform_session
    from app.models import ProviderConfig, TaskRoute

    async with platform_session() as s:
        await s.execute(delete(TaskRoute))
        await s.execute(delete(ProviderConfig).where(ProviderConfig.id.in_([uuid.UUID(local), uuid.UUID(claude)])))
        await s.commit()


async def test_cut_off_json_answer_is_asked_again_with_more_room(monkeypatch):
    """A long answer cut off at the length limit (unclosed JSON) is asked again with twice the room."""
    from app.services.llm import router

    calls = []

    async def fake_complete(session, task, prompt, *, system=None, json_mode=False, temperature=0.5, max_tokens=2500, **kw):
        calls.append(max_tokens)
        if len(calls) == 1:
            return router.LlmResult('{"text": "a very long lesson that never clo', "anthropic", uuid.uuid4(), "m", max_tokens)
        return router.LlmResult('{"text": "done"}', "anthropic", uuid.uuid4(), "m", 20)

    monkeypatch.setattr(router, "complete", fake_complete)
    assert await router.complete_json(None, "write", "x", max_tokens=9000) == {"text": "done"}
    assert calls == [9000, 18000]
