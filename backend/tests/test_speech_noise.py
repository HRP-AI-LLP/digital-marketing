"""Noises between the words of a voice-over (breaths, air, pops, hiss) are found in finished videos and removed from
new takes (the same detector as voice-server/cleanup.py)."""
import numpy as np

from app.services import speech_noise
from tests.test_content import mk_account, new_org

SR = 16000


def _voice(seconds: float, f0: float = 140.0) -> np.ndarray:
    t = np.arange(int(SR * seconds)) / SR
    return sum(np.sin(2 * np.pi * f0 * k * t) / k for k in range(1, 30)).astype(np.float32) * 0.2  # harmonics to ~4 kHz


def _take(noisy: bool) -> np.ndarray:
    rng = np.random.default_rng(1)
    parts = []
    for i in range(8):
        parts.append(_voice(1.2, 120 + 10 * i))
        pause = np.zeros(int(SR * 0.9), dtype=np.float32)
        if noisy:  # a breath (hiss) and a low pop in the pause
            pause[1000:7000] += rng.normal(0, 0.05, 6000).astype(np.float32)
            t = np.arange(2000) / SR
            pause[9000:11000] += (0.3 * np.sin(2 * np.pi * 60 * t)).astype(np.float32)
        parts.append(pause)
    return np.concatenate(parts)


def test_noisy_voice_overs_are_found():
    assert speech_noise.artifact_seconds_per_minute(_take(True), SR) > speech_noise.ARTIFACT_LIMIT
    assert speech_noise.artifact_seconds_per_minute(_take(False), SR) < 0.5


def test_the_noises_are_removed_and_the_words_kept():
    noisy = _take(True)
    clean = speech_noise.tidy(noisy, SR)
    assert speech_noise.artifact_seconds_per_minute(clean, SR) < 0.5
    mask = speech_noise.speech_mask(noisy, SR)
    voiced = _voice(1.2, 120)
    assert mask[: len(voiced)].mean() > 0.9  # the words are kept
    assert len(clean) < len(noisy)  # long noisy pauses are shortened


async def test_published_noisy_videos_are_deleted_and_made_again(client, monkeypatch):
    import uuid
    from datetime import UTC, datetime

    from sqlalchemy import select

    from app.core.db import SessionLocal, set_tenant
    from app.models import Organization, Post
    from app.services import media, media_check, post_audit, publishing

    o = await new_org(client)
    yt = await mk_account(o["id"], "youtube")
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        assets = [await media.store_bytes(s, o["id"], b"\x00" * 100 + bytes([i]), "mp4", source="template:short",
                                          kind="video", mime="video/mp4", meta={"template": "short"}, duration=30.0,
                                          width=720, height=1280) for i in range(2)]
        posts = []
        for i, a in enumerate(assets):
            p = Post(id=uuid.uuid4(), organization_id=o["id"], social_account_id=yt.id, platform="youtube",
                     status="published", post_type="video", title=f"Short {i}", text="x", hashtags=[], media_ids=[str(a.id)],
                     qa={}, external_id=f"v{i}", external_url=f"https://youtube.com/shorts/v{i}",
                     published_at=datetime.now(UTC), meta={"voice_profile": "someone"})
            s.add(p)
            posts.append(p)
        await s.commit()
    noisy_file = assets[0].path.split("/")[-1]

    async def noise(path):
        return 9.0 if str(path).endswith(noisy_file) else 0.1
    deleted = []

    async def delete_remote(session, post, account):
        deleted.append(post.external_url)
    monkeypatch.setattr(media_check, "noise_between_words", noise)
    monkeypatch.setattr(publishing, "delete_remote", delete_remote, raising=False)
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        out = await post_audit.noisy_voice_sweep(s, await s.get(Organization, o["id"]))
    assert (out["checked"], out["noisy"], out["deleted"], out["remade"]) == (2, 1, 1, 1)
    assert deleted == ["https://youtube.com/shorts/v0"]
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        assert (await s.get(Post, posts[0].id)).status == "removed"
        assert (await s.get(Post, posts[1].id)).status == "published"
        new = (await s.scalars(select(Post).where(Post.status == "planned"))).one()
        assert new.meta["replaces_post_id"] == str(posts[0].id) and new.meta["voice_profile"] == "standard"


async def test_edge_voices_take_turns_and_retry(monkeypatch, tmp_path):
    """Microsoft's free voices refuse parallel requests ("No audio was received"): they take turns and a refusal is
    tried again, so a video doesn't fail for it."""
    import asyncio as _asyncio

    from app.services import tts

    calls = {"n": 0, "at_once": 0, "max": 0}

    async def once(text, voice, out, rate, pitch):
        calls["n"] += 1
        calls["at_once"] += 1
        calls["max"] = max(calls["max"], calls["at_once"])
        await _asyncio.sleep(0.01)
        calls["at_once"] -= 1
        if calls["n"] in (1, 3):
            raise RuntimeError("No audio was received. Please verify that your parameters are correct.")
        out.write_bytes(b"x")
        return []

    monkeypatch.setattr(tts, "_edge_once", once)
    async def instant(_s):
        return None

    monkeypatch.setattr(tts, "_pause", instant)
    outs = [tmp_path / f"{i}.mp3" for i in range(3)]
    await _asyncio.gather(*[tts._edge("hello", "en-US-AriaNeural", o) for o in outs])
    assert all(o.exists() for o in outs) and calls["max"] == 1 and calls["n"] == 5



def test_voice_over_compared_with_the_script():
    from app.services import speech_match

    script = "Close the REPL and your code is gone. Save it in a py file and run it again."
    assert speech_match.match(script, "close the repl and your code is gone, save it in a py file and run it again") == 1.0
    assert speech_match.match(script, "close the and your gone") < 0.6  # garbled / skipped
    assert speech_match.script_text({"video_script": [{"voiceover": "Hello."}, {"voiceover": "World."}], "lang": "en"}) == ("Hello. World.", "en")
    assert speech_match.script_text({"kids_episode_id": "e", "video_script": [{"voiceover": "x"}]}) is None
    hi = "Variables की आम गलतियाँ और उनसे बचाव"
    assert speech_match.match(hi, "variables की आम गलतियाँ और उनसे बचाव") == 1.0


async def test_voice_over_mismatch_is_a_problem(monkeypatch, tmp_path):
    from app.services import speech_match

    async def heard(path, lang, seconds=0):
        return "something else entirely"

    monkeypatch.setattr(speech_match, "transcribe", heard)
    meta = {"video_script": [{"voiceover": "Python keeps your code safe in files you can run again."}], "lang": "en"}
    p = await speech_match.problem(tmp_path / "v.mp4", meta)
    assert p and "doesn't say what the script says" in p

    async def good(path, lang, seconds=0):
        return "python keeps your code safe in files you can run again"

    monkeypatch.setattr(speech_match, "transcribe", good)
    assert await speech_match.problem(tmp_path / "v.mp4", meta) is None


async def test_listener_never_holds_up_a_video(monkeypatch, tmp_path):
    """While the model loads, or when a transcript takes too long, the video goes on without the check."""
    import asyncio as _asyncio
    import time

    from app.services import speech_match

    monkeypatch.setattr(speech_match, "enabled", lambda: True)
    monkeypatch.setattr(speech_match, "_model", {"m": None, "off_until": 0.0, "loading": None})

    def slow_load():
        time.sleep(0.3)
        return object()

    monkeypatch.setattr(speech_match, "_load_sync", slow_load)
    assert await speech_match.transcribe(tmp_path / "v.mp4", "en", 5) is None  # still loading: no wait
    await _asyncio.sleep(0.5)
    assert speech_match._model["m"] is not None

    def hang(path, lang):
        time.sleep(2)
        return "late"

    monkeypatch.setattr(speech_match, "_transcribe_sync", hang)
    real_wait_for = _asyncio.wait_for

    async def short_wait(aw, timeout):
        return await real_wait_for(aw, min(timeout, 0.2))

    monkeypatch.setattr(speech_match.asyncio, "wait_for", short_wait)
    assert await speech_match.transcribe(tmp_path / "v.mp4", "en", 5) is None  # too long: skipped
    assert speech_match._model["off_until"] > time.time()  # and the check rests
