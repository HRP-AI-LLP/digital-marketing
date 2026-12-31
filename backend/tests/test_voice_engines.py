"""Voice models: Chatterbox / IndicF5 on your computer, ElevenLabs in the cloud. Choosing a model per voice, comparing
them in the preview, ElevenLabs cloning (once, again when the recordings change, deleted with the voice)."""

import json
import subprocess
import uuid

import httpx

from app.core.crypto import encrypt_json
from app.core.db import SessionLocal, set_tenant
from app.models import ProviderConfig, VoiceProfile
from app.services import tts, voice_clone
from app.services.media_render import ffmpeg_exe
from tests.test_content import new_org
from tests.test_voice import _ready_voice


def _tone(path, fmt="wav"):
    subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=2", str(path)], check=True)
    return path.read_bytes()


async def test_engines_choice_compare_and_elevenlabs(client, tmp_path, monkeypatch):
    o = await new_org(client)
    vid = await _ready_voice(o["id"], tmp_path)
    d = (await client.get("/voices", headers=o["h"])).json()
    eng = {e["id"]: e for e in d["engines"]}
    assert eng["chatterbox"]["available"] and not eng["elevenlabs"]["available"] and not eng["indicf5"]["available"]
    assert d["voices"][0]["engine"] == "chatterbox"

    calls = {"local": [], "add": 0, "tts": [], "del": []}

    def handler(req: httpx.Request) -> httpx.Response:
        host = req.url.host
        if host == "voice.test":
            if req.method == "PUT":
                assert json.loads(__import__("base64").b64decode(req.headers["x-script"]))
                return httpx.Response(200, json={"saved": True})
            if req.url.path == "/health":
                return httpx.Response(200, json={"engines": {"chatterbox": True, "indicf5": True}})
            body = json.loads(req.content)
            calls["local"].append(body)
            return httpx.Response(200, content=_tone(tmp_path / "l.wav"))
        assert host == "api.elevenlabs.io" and req.headers["xi-api-key"] == "k"
        if req.url.path == "/v1/voices/add":
            calls["add"] += 1
            return httpx.Response(200, json={"voice_id": f"el{calls['add']}"})
        if req.method == "DELETE":
            calls["del"].append(req.url.path)
            return httpx.Response(200, json={})
        if req.url.path.startswith("/v1/text-to-speech/"):
            calls["tts"].append((req.url.path, json.loads(req.content)))
            return httpx.Response(200, content=_tone(tmp_path / "e.mp3"))
        return httpx.Response(404)

    real = httpx.AsyncClient
    monkeypatch.setattr(voice_clone.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))

    # IndicF5 shows as ready once the computer reports it; choosing it is sent to the computer
    d = (await client.get("/voices", headers=o["h"])).json()
    assert {e["id"]: e for e in d["engines"]}["indicf5"]["available"]
    r = await client.put(f"/voices/{vid}", headers=o["h"], json={"engine": "indicf5", "exaggeration": 0.6})
    assert r.json()["engine"] == "indicf5" and r.json()["engine_settings"]["exaggeration"] == 0.6
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        res = await tts.synthesize(s, "नमस्ते दोस्तों।", tmp_path / "a.mp3")
        assert res.provider == "voice_clone"
    assert calls["local"][-1]["engine"] == "indicf5" and calls["local"][-1]["exaggeration"] == 0.6

    # ElevenLabs: needs its key; then cloned once and reused
    r = await client.post(f"/voices/{vid}/preview", headers=o["h"], json={"text": "Hi", "engine": "elevenlabs"})
    assert r.status_code == 400 and "ElevenLabs" in r.json()["detail"]
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        s.add(ProviderConfig(organization_id=o["id"], kind="tts", provider="elevenlabs", name="ElevenLabs",
                             base_url="https://api.elevenlabs.io/v1", enabled=True, settings={},
                             secrets_enc=encrypt_json({"api_key": "k"})))
        await s.commit()
    r = await client.post(f"/voices/{vid}/preview", headers=o["h"], json={"text": "Hello there", "engine": "elevenlabs"})
    assert r.status_code == 200 and r.content[:4] == b"RIFF" and calls["add"] == 1
    await client.put(f"/voices/{vid}", headers=o["h"], json={"engine": "elevenlabs", "similarity": 0.8})
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        res = await tts.synthesize(s, "Welcome back, everyone.", tmp_path / "b.mp3")
        assert res.provider == "elevenlabs"
    assert calls["add"] == 1 and calls["tts"][-1][0] == "/v1/text-to-speech/el1"
    assert calls["tts"][-1][1]["voice_settings"]["similarity_boost"] == 0.8
    assert calls["tts"][-1][1]["model_id"] == "eleven_multilingual_v2"
    # the standard tts chain never picks ElevenLabs by itself
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        assert all(c.provider != "elevenlabs" for c in await tts._tts_configs(s))
    # recordings changed: cloned again, the old clone deleted
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        prof = await s.get(VoiceProfile, vid)
        prof.reference_hash = "changed"
        await s.commit()
    await client.post(f"/voices/{vid}/preview", headers=o["h"], json={"text": "Again"})
    assert calls["add"] == 2 and calls["del"] == ["/v1/voices/el1"]
    # deleting the voice deletes the clone on ElevenLabs
    await client.delete(f"/voices/{vid}", headers=o["h"])
    assert calls["del"][-1] == "/v1/voices/el2"


async def test_elevenlabs_plan_without_cloning_is_explained(client, tmp_path, monkeypatch):
    o = await new_org(client)
    vid = await _ready_voice(o["id"], tmp_path)
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        s.add(ProviderConfig(organization_id=o["id"], kind="tts", provider="elevenlabs", name="ElevenLabs",
                             base_url="https://api.elevenlabs.io/v1", enabled=True, settings={},
                             secrets_enc=encrypt_json({"api_key": "k"})))
        await s.commit()

    def handler(req):
        return httpx.Response(401 if "subscription" in req.url.path else 400,
                              json={"detail": {"status": "can_not_use_instant_voice_cloning", "message": "Your subscription does not include instant voice cloning"}})

    real = httpx.AsyncClient
    monkeypatch.setattr(voice_clone.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    r = await client.post(f"/voices/{vid}/preview", headers=o["h"], json={"text": "Hi", "engine": "elevenlabs"})
    assert r.status_code == 400 and "doesn't include voice cloning" in r.json()["detail"]


def test_mood_per_sentence_matches_the_computer():
    import importlib.util
    from pathlib import Path

    from app.services import voice_mood

    spec = importlib.util.spec_from_file_location("prosody", Path(__file__).resolve().parents[2] / "voice-server" / "prosody.py")
    prosody = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(prosody)
    lines = ["Wow, this is amazing!", "Have you ever wondered why?", "Be careful: never share your password.",
             "नमस्ते दोस्तों, स्वागत है।", "अरे वाह, कमाल हो गया।", "Now open the file.",
             "Python stores the value in memory and gives it a name so that later in the program you can use that "
             "name instead of typing the value again and again."]
    want = ["excited", "curious", "serious", "warm", "excited", "normal", "calm"]
    assert [voice_mood.mood(x) for x in lines] == want == [prosody.mood(x) for x in lines]
    ex, cw, _ = prosody.params("excited", 0.5, 0.5)
    assert ex > 0.5 and cw < 0.5 and prosody.params("serious", 0.5, 0.5)[0] < 0.5
    g = voice_mood.groups("Open the file. Type the name. Wow, it works! Careful: don't delete it.")
    assert [m for m, _ in g] == ["normal", "excited", "serious"]


async def test_elevenlabs_speaks_each_mood_its_own_way(client, tmp_path, monkeypatch):
    o = await new_org(client)
    vid = await _ready_voice(o["id"], tmp_path)
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        s.add(ProviderConfig(organization_id=o["id"], kind="tts", provider="elevenlabs", name="ElevenLabs",
                             base_url="https://api.elevenlabs.io/v1", enabled=True, settings={},
                             secrets_enc=encrypt_json({"api_key": "k"})))
        prof = await s.get(VoiceProfile, vid)
        prof.engine = "elevenlabs"
        await s.commit()
    sent = []

    def handler(req):
        if req.url.path == "/v1/voices/add":
            return httpx.Response(200, json={"voice_id": "el1"})
        sent.append(json.loads(req.content))
        return httpx.Response(200, content=_tone(tmp_path / f"e{len(sent)}.mp3"))

    real = httpx.AsyncClient
    monkeypatch.setattr(voice_clone.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        res = await tts.synthesize(s, "Let me show you something. Wow, it works! Careful: don't delete the file.",
                                   tmp_path / "x.mp3")
        assert res.provider == "elevenlabs" and res.duration > 5  # three pieces joined
    assert [round(x["voice_settings"]["stability"], 2) for x in sent] == [0.45, 0.3, 0.6]
    assert sent[1]["previous_text"].startswith("Let me") and sent[1]["next_text"].startswith("Careful")


async def test_preview_in_the_background(client, tmp_path, monkeypatch):
    import app.modules.voices  # noqa: F401
    from app.services.jobs import run_inline

    o = await new_org(client)
    vid = await _ready_voice(o["id"], tmp_path)

    def handler(req):
        if req.method == "PUT":
            return httpx.Response(200, json={"saved": True})
        return httpx.Response(200, content=_tone(tmp_path / "p.wav"))

    real = httpx.AsyncClient
    monkeypatch.setattr(voice_clone.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    r = await client.post(f"/voices/{vid}/preview", headers=o["h"], json={"text": "Hello!", "background": True})
    jid = r.json()["job_id"]
    r = await client.get(f"/voices/previews/{jid}", headers=o["h"])
    assert r.status_code == 202 and r.json()["status"] == "queued"
    result = await run_inline("voice.preview", o["id"], {"voice_id": str(vid), "text": "Hello!", "as_video": False,
                                                         "engine": None})
    async with SessionLocal() as s:
        from app.models import Job

        set_tenant(s, o["id"])
        job = await s.get(Job, uuid.UUID(jid))
        job.status, job.result = "done", result
        await s.commit()
    r = await client.get(f"/voices/previews/{jid}", headers=o["h"])
    assert r.status_code == 200 and r.content[:4] == b"RIFF"
    assert (await client.get(f"/voices/previews/{jid}", headers=o["h"])).status_code == 410  # played once, then deleted
    other = await new_org(client)
    assert (await client.get(f"/voices/previews/{jid}", headers=other["h"])).status_code == 404


def test_voice_cloned_from_recording_as_spoken():
    from app.services import voice_clone as vc

    quiet = {"raw_path": "r", "path": "c", "analysis": {"noise_db": -55}}
    gated = {"raw_path": "r", "path": "c", "analysis": {"noise_db": None}}
    noisy = {"raw_path": "r", "path": "c", "analysis": {"noise_db": -30}}
    assert vc.cloning_source(quiet) == ("r", "")
    assert vc.cloning_source(gated) == ("r", "")  # never the RNNoise copy
    assert vc.cloning_source(noisy) == ("r", vc.GENTLE_CLEAN) and "arnndn" not in vc.GENTLE_CLEAN
    assert vc.cloning_source({"path": "c", "analysis": {}}) == ("c", "")


async def test_only_real_clipping_counts(tmp_path):
    import subprocess

    from app.services import voice_clone as vc
    from app.services.media_render import ffmpeg_exe

    ok, bad = tmp_path / "ok.wav", tmp_path / "bad.wav"
    subprocess.run([ffmpeg_exe(), "-y", "-f", "lavfi", "-i", "sine=f=300:d=2", "-af", "volume=7.9", str(ok)], check=True,
                   capture_output=True)  # peaks touch about 0 dB, no flat tops
    subprocess.run([ffmpeg_exe(), "-y", "-f", "lavfi", "-i", "sine=f=300:d=2", "-af", "volume=30", str(bad)], check=True,
                   capture_output=True)  # driven far past full scale: flat tops
    assert await vc.clipped_runs(ok) < 5
    assert await vc.clipped_runs(bad) >= 5
