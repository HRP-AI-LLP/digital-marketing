"""Several custom voices: which one speaks a post (post → course → account → default), the assignments API,
course voice choice, noise cancellation filters, and the YouTube course playlist step."""

import uuid

import pytest

from sqlalchemy import select

from app.core.db import SessionLocal, set_tenant
from app.models import Course, Organization, Post, VoiceProfile
from app.services import voice_clone
from tests.test_content import add, mk_account, new_org


def test_clean_filters_keep_only_the_voice():
    f = voice_clone.clean_filters()
    assert "arnndn" in f and "afftdn" in f and "highpass" in f and voice_clone.RNNOISE_MODEL.exists()


async def _voice(oid, name, status="ready", default=False):
    return await add(oid, VoiceProfile(id=uuid.uuid4(), organization_id=oid, name=name, speaker_name=name, status=status,
                                       is_default=default, samples=[], analysis={}))


async def test_choice_order_and_apis(client):
    o = await new_org(client)
    yt = await mk_account(o["id"], "youtube", name="YT")
    li = await mk_account(o["id"], "linkedin_org", name="LI")
    a = await _voice(o["id"], "Asha", default=True)
    b = await _voice(o["id"], "Bina")
    c_not_ready = await _voice(o["id"], "Chitra", status="recording")
    course = await add(o["id"], Course(id=uuid.uuid4(), organization_id=o["id"], title="Python", settings={},
                                       outline={}, languages=["en"], formats={}, account_ids={}))

    async def pick(meta, account):
        async with SessionLocal() as s:
            set_tenant(s, o["id"])
            p = Post(organization_id=o["id"], social_account_id=account.id, platform=account.platform, meta=meta)
            r = await voice_clone.choice_for(s, p)
            return r if r is None or isinstance(r, str) else r.name

    assert await pick({}, yt) is None  # nothing chosen: the default voice (tts uses default_profile)
    r = await client.get("/voices", headers=o["h"])
    assert "{speaker}" in r.json()["script"][0]["text"] and {x["voice"] for x in r.json()["accounts"]} == {"default"}
    r = await client.post("/voices/assignments", headers=o["h"], json={"accounts": {str(li.id): str(b.id), str(yt.id): "standard"}})
    assert r.status_code == 200, r.text
    assert await pick({}, li) == "Bina" and await pick({}, yt) == "standard"
    assert (await client.post("/voices/assignments", headers=o["h"], json={"accounts": {str(li.id): str(uuid.uuid4())}})).status_code == 400

    # a course's voice comes before the account's; a voice that isn't ready is skipped
    r = await client.patch(f"/academy/courses/{course.id}", headers=o["h"], json={"voice_profile": str(a.id)})
    assert r.status_code == 200 and r.json()["voice_profile"] == str(a.id)
    assert await pick({"course_id": str(course.id)}, yt) == "Asha"
    assert await pick({"course_id": str(course.id), "voice_profile": str(c_not_ready.id)}, yt) == "Asha"
    assert await pick({"course_id": str(course.id), "voice_profile": str(b.id)}, yt) == "Bina"
    r = await client.patch(f"/academy/courses/{course.id}", headers=o["h"], json={"voice_profile": "default"})
    assert r.json()["voice_profile"] == "default" and await pick({"course_id": str(course.id)}, yt) == "standard"
    assert (await client.patch(f"/academy/courses/{course.id}", headers=o["h"], json={"voice_profile": "nope"})).status_code == 400
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        org = await s.get(Organization, o["id"])
        assert org.publishing["voices"] == {str(li.id): str(b.id), str(yt.id): "standard"}


class FakeResp:
    def __init__(self, code, data=None, text=""):
        self.status_code, self._d, self.text = code, data or {}, text or ""
        self.is_success, self.content = code < 300, b"x"

    def json(self):
        return self._d


class FakeClient:
    def __init__(self, log, fail_scope=False):
        self.log, self.fail_scope = log, fail_scope

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, params=None, headers=None):
        self.log.append(("GET", url, params))
        return FakeResp(200, {"items": [{"id": params.get("id")}]})

    async def post(self, url, params=None, json=None, headers=None):
        self.log.append(("POST", url, json))
        if self.fail_scope:
            return FakeResp(403, {"error": {"message": "Request had insufficient authentication scopes."}},
                            "insufficient authentication scopes")
        if url.endswith("/playlists"):
            return FakeResp(200, {"id": "PL1"})
        return FakeResp(200, {"id": "item"})


async def test_course_playlist_in_lesson_order(client, monkeypatch):
    from app.services.social import net, youtube_playlists

    o = await new_org(client)
    yt = await mk_account(o["id"], "youtube", name="YT")
    course = await add(o["id"], Course(id=uuid.uuid4(), organization_id=o["id"], title="Python", topic="Python from zero",
                                       settings={}, outline={}, languages=["en"], formats={}, account_ids={}))
    log: list = []
    monkeypatch.setattr(net, "client", lambda *a, **k: FakeClient(log))
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        acc = await s.get(type(yt), yt.id)
        for n, vid in ((2, "v2"), (1, "v1"), (3, "v3")):
            p = Post(id=uuid.uuid4(), organization_id=o["id"], social_account_id=yt.id, platform="youtube",
                     meta={"course_id": str(course.id), "lesson": n, "lang": "en", "course_format": "lesson"})
            assert await youtube_playlists.add_video(s, "tok", p, acc, vid) is None
        c = await s.get(Course, course.id)
        entry = c.settings["playlists"][f"{yt.id}:en:lesson"]
        assert entry["id"] == "PL1" and entry["items"] == {"1": "v1", "2": "v2", "3": "v3"}
        inserts = [x[2]["snippet"] for x in log if x[0] == "POST" and x[1].endswith("/playlistItems")]
        assert [(i["resourceId"]["videoId"], i["position"]) for i in inserts] == [("v2", 0), ("v1", 0), ("v3", 2)]
        assert sum(1 for x in log if x[0] == "POST" and x[1].endswith("/playlists")) == 1
        # again: nothing is added twice
        p = Post(organization_id=o["id"], social_account_id=yt.id, platform="youtube",
                 meta={"course_id": str(course.id), "lesson": 1, "lang": "en", "course_format": "lesson"})
        await youtube_playlists.add_video(s, "tok", p, acc, "v1")
        assert len([x for x in log if x[1].endswith("/playlistItems")]) == 3
        # missing permission: explained, saved on the course, never raised
        monkeypatch.setattr(net, "client", lambda *a, **k: FakeClient(log, fail_scope=True))
        c.settings = {}
        err = await youtube_playlists.add_video(s, "tok", p, acc, "v9")
        assert "Reply to YouTube comments" in err and "Reply to YouTube comments" in c.settings["playlist_error"]
        await s.commit()
    r = await client.get(f"/academy/courses/{course.id}", headers=o["h"])
    assert "Reply to YouTube comments" in r.json()["playlist_error"]


async def test_before_after_and_as_in_video(client, tmp_path):
    from pathlib import Path

    from app.core import storage
    from tests.test_voice import _speechlike

    o = await new_org(client)
    v = (await client.post("/voices", headers=o["h"], json={"speaker_name": "Priya", "consent": True})).json()
    data = _speechlike(tmp_path / "take.wav", 20, noise=True)
    r = await client.post(f"/voices/{v['id']}/recordings", headers=o["h"], files={"file": ("take.wav", data, "audio/wav")})
    s = r.json()["voice"]["samples"][0]
    assert s["has_before"] is True
    before = await client.get(f"/voices/{v['id']}/recordings/{s['id']}/audio?version=before", headers=o["h"])
    after = await client.get(f"/voices/{v['id']}/recordings/{s['id']}/audio", headers=o["h"])
    assert before.status_code == after.status_code == 200 and before.content[:4] == b"RIFF" and before.content != after.content
    async with SessionLocal() as ss:
        set_tenant(ss, o["id"])
        raw = (await ss.get(VoiceProfile, uuid.UUID(v["id"]))).samples[0]["raw_path"]
    assert storage.abs_path(raw).exists()
    await client.delete(f"/voices/{v['id']}/recordings/{s['id']}", headers=o["h"])
    assert not storage.abs_path(raw).exists()  # the original goes too

    music = tmp_path / "m.mp3"
    _speechlike(music, 6)
    for m in (music, None):
        out = tmp_path / f"out-{bool(m)}.m4a"
        await voice_clone.as_in_video(tmp_path / "take.wav", out, m)
        assert out.exists() and out.stat().st_size > 1000
    from app.services.media_render import probe

    info = await probe(tmp_path / "out-True.m4a")
    assert float(info.get("duration") or 0) > 5


async def test_reference_is_natural_speech_and_old_voices_upgrade(client, tmp_path):
    from app.core import storage
    from app.services.media_render import probe
    from tests.test_voice import _speechlike

    o = await new_org(client)
    v = (await client.post("/voices", headers=o["h"], json={"speaker_name": "Priya", "consent": True})).json()
    for k, secs in enumerate((25, 30)):
        data = _speechlike(tmp_path / f"t{k}.wav", secs)
        await client.post(f"/voices/{v['id']}/recordings", headers=o["h"], files={"file": (f"t{k}.wav", data, "audio/wav")})
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        prof = await s.get(VoiceProfile, uuid.UUID(v["id"]))
        assert prof.status == "ready" and prof.analysis["ref_version"] == voice_clone.REF_VERSION
        ref = tmp_path / "ref.wav"
        ref.write_bytes(voice_clone.load(prof.reference_path, "reference"))
        # both recordings whole, pauses kept (the old clip was 26 s with the pauses cut out)
        assert float((await probe(ref))["duration"]) == pytest.approx(55, abs=1.5)
        old = prof.reference_path
        prof.analysis = {**prof.analysis, "ref_version": 1}
        await s.commit()
    await client.get("/voices", headers=o["h"])
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        prof = await s.get(VoiceProfile, uuid.UUID(v["id"]))
        assert prof.analysis["ref_version"] == voice_clone.REF_VERSION and prof.reference_path != old
    assert not storage.abs_path(old).exists()
