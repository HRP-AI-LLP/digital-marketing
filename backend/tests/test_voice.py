"""Custom voice: consent, recordings (analysis, encryption), the reference clip, and every voice-over in it."""
import subprocess
import uuid
from pathlib import Path

import httpx
import pytest

from app.core import storage
from app.core.db import SessionLocal, set_tenant
from app.models import ProviderConfig, VoiceProfile
from app.services import tts, voice_clone
from app.services.jobs import WaitForNetwork
from app.services.media_render import ffmpeg_exe
from tests.test_content import new_org


def _speechlike(path: Path, seconds: int, noise: bool = False) -> bytes:
    """A voice-like test recording: a pitch that wobbles, words with short pauses between them."""
    src = f"sine=frequency=180:duration={seconds}"
    af = "volume='if(lt(mod(t,1.0),0.75),0.5,0.0)':eval=frame,vibrato=f=6:d=0.4"
    args = [ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", src]
    if noise:
        args += ["-f", "lavfi", "-i", f"anoisesrc=d={seconds}:a=0.05", "-filter_complex", f"[0:a]{af}[v];[v][1:a]amix=2[o]",
                 "-map", "[o]"]
    else:
        args += ["-af", af]
    subprocess.run([*args, "-ar", "44100", str(path)], check=True)
    return path.read_bytes()


async def test_voice_from_recordings_with_consent(client, tmp_path):
    o = await new_org(client)
    h = o["h"]
    d = (await client.get("/voices?speaker=Priya", headers=h)).json()
    assert d["voices"] == [] and d["script"][0]["consent"] and "My name is Priya" in d["script"][0]["text"]
    assert any("हिन्दी" in s["title"] for s in d["script"]) and d["server"]["connected"] is False
    # consent is required
    r = await client.post("/voices", headers=h, json={"speaker_name": "Priya"})
    assert r.status_code == 400 and "agreed" in r.json()["detail"]
    v = (await client.post("/voices", headers=h, json={"speaker_name": "Priya", "consent": True})).json()
    assert v["name"] == "Priya's voice" and v["status"] == "recording" and v["consent_at"]
    # a short noisy take: analysed, not enough yet
    noisy = _speechlike(tmp_path / "noisy.wav", 14, noise=True)
    r = await client.post(f"/voices/{v['id']}/recordings", headers=h, files={"file": ("take1.wav", noisy, "audio/wav")})
    assert r.status_code == 200, r.text
    v1 = r.json()["voice"]
    assert v1["status"] == "recording" and not v1["ready"]
    a = r.json()["recording"]["analysis"]
    assert a["speech_seconds"] > 5 and a["seconds"] == pytest.approx(14, abs=0.5)
    assert any("background noise" in t for t in a["tips"]) and any("more seconds" in t for t in v1["analysis"]["tips"])
    # a longer clean take makes it ready
    clean = _speechlike(tmp_path / "clean.m4a", 50)
    r = await client.post(f"/voices/{v['id']}/recordings", headers=h, files={"file": ("take2.m4a", clean, "audio/mp4")})
    v2 = r.json()["voice"]
    assert v2["status"] == "ready" and v2["analysis"]["speech_seconds"] >= 30 and len(v2["samples"]) == 2
    # stored encrypted, playable through the API
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        prof = await s.get(VoiceProfile, uuid.UUID(v["id"]))
        raw = storage.abs_path(prof.samples[1]["path"]).read_bytes()
        assert not raw.startswith(b"RIFF") and prof.reference_path and prof.reference_hash
        ref = voice_clone.load(prof.reference_path, "reference")
        assert ref.startswith(b"RIFF")
        paths = [x["path"] for x in prof.samples] + [prof.reference_path]
    au = await client.get(f"/voices/{v['id']}/recordings/{v2['samples'][1]['id']}/audio", headers=h)
    assert au.status_code == 200 and au.content.startswith(b"RIFF")
    # not a valid recording
    r = await client.post(f"/voices/{v['id']}/recordings", headers=h, files={"file": ("x.mp3", b"not audio" * 400, "audio/mpeg")})
    assert r.status_code == 400
    # default for every voice-over; only one default
    r = await client.put(f"/voices/{v['id']}", headers=h, json={"is_default": True})
    assert r.json()["is_default"] is True
    # preview needs the voice server
    r = await client.post(f"/voices/{v['id']}/preview", headers=h, json={"text": "Hello"})
    assert r.status_code == 400 and "voice server" in r.json()["detail"]
    # deleting removes every recording
    assert (await client.delete(f"/voices/{v['id']}", headers=h)).json()["deleted"]
    assert all(not (storage.root() / p).exists() for p in paths)
    assert (await client.get("/voices", headers=h)).json()["voices"] == []


async def _ready_voice(org_id, tmp_path, when_offline="wait"):
    async with SessionLocal() as s:
        set_tenant(s, org_id)
        prof = VoiceProfile(organization_id=org_id, name="Priya's voice", speaker_name="Priya", consent_text="x",
                            samples=[], analysis={}, when_offline=when_offline)
        s.add(prof)
        await s.flush()
        await voice_clone.add_recording(s, prof, _speechlike(tmp_path / "v.wav", 45), "v.wav")
        prof.is_default = True
        s.add(ProviderConfig(organization_id=org_id, kind="tts", provider="voice_clone", name="Laptop voice",
                             base_url="http://voice.test", enabled=True, settings={}))
        await s.commit()
        return prof.id


async def test_every_voice_over_uses_the_custom_voice(client, tmp_path, monkeypatch):
    o = await new_org(client)
    await _ready_voice(o["id"], tmp_path)
    seen = {"put": 0, "tts": []}
    have: set[str] = set()

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "PUT":
            seen["put"] += 1
            have.add(req.url.path.rsplit("/", 1)[-1])
            return httpx.Response(200, json={"saved": True})
        body = __import__("json").loads(req.content)
        if body["voice_id"] not in have:
            return httpx.Response(404, json={"detail": "unknown voice"})
        seen["tts"].append(body)
        wav = tmp_path / "out.wav"
        subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=2", str(wav)], check=True)
        return httpx.Response(200, content=wav.read_bytes(), headers={"content-type": "audio/wav"})

    real = httpx.AsyncClient
    monkeypatch.setattr(voice_clone.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        res = await tts.synthesize(s, "नमस्ते दोस्तों, आज हम Python सीखेंगे।", tmp_path / "vo.mp3")
        assert res.provider == "voice_clone" and res.voice == "Priya's voice" and res.duration == pytest.approx(2, abs=0.3)
        assert res.words and seen["put"] == 1 and seen["tts"][0]["language"] == "hi"
        res2 = await tts.synthesize(s, "Hello everyone, welcome back.", tmp_path / "vo2.mp3")
        assert seen["put"] == 1 and seen["tts"][1]["language"] == "en" and res2.provider == "voice_clone"
        # the standard voices only when asked for explicitly
        assert voice_clone.language_of("Simple है ना? अगले lesson में हम loops सीखेंगे।") == "hi"


async def test_computer_off_waits_or_falls_back(client, tmp_path, monkeypatch):
    o = await new_org(client)
    vid = await _ready_voice(o["id"], tmp_path, when_offline="wait")

    def down(req):
        raise httpx.ConnectError("refused")

    real = httpx.AsyncClient
    monkeypatch.setattr(voice_clone.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(down), **kw))
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        with pytest.raises(WaitForNetwork, match="voice server"):
            await tts.synthesize(s, "Hello there.", tmp_path / "a.mp3")
        prof = await s.get(VoiceProfile, vid)
        prof.when_offline = "standard"
        await s.commit()

        async def edge(text, voice, out, rate="+0%"):
            subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=1", str(out)], check=True)
            return []
        monkeypatch.setattr(tts, "_edge", edge)
        res = await tts.synthesize(s, "Hello there.", tmp_path / "b.mp3")
        assert res.provider == "edge_tts"
