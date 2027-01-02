"""Speed-ups: NVENC encoding on the laptop (with the processor as fallback)."""

from app.core.config import get_settings
from app.services import media_render
from tests.test_content import add, mk_account, new_org


def test_nvenc_arguments():
    args = ["-i", "in.mp4", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-tune", "film",
            "-pix_fmt", "yuv420p", "out.mp4"]
    fast = media_render.nvenc_args(args)
    assert fast == ["-i", "in.mp4", "-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "20", "-b:v", "0",
                    "-pix_fmt", "yuv420p", "out.mp4"]
    assert media_render.nvenc_args(["-i", "a.wav", "-c:a", "aac", "b.m4a"]) is None  # nothing to swap


async def test_gpu_encoding_falls_back_to_the_processor(monkeypatch):
    runs = []

    async def fake_exec(cmd, timeout_s):
        runs.append("h264_nvenc" if "h264_nvenc" in cmd else "libx264")
        return (1, "No NVENC capable devices found") if "h264_nvenc" in cmd else (0, "ok")

    monkeypatch.setattr(media_render, "_exec", fake_exec)
    monkeypatch.setattr(media_render, "_NVENC", {"ok": True})
    monkeypatch.setattr(get_settings(), "gpu_encoding", "auto")
    await media_render.run_ffmpeg(["-i", "x", "-c:v", "libx264", "-crf", "20", "y.mp4"])
    assert runs == ["h264_nvenc", "libx264"]
    runs.clear()
    monkeypatch.setattr(get_settings(), "deploy_mode", "cloud")  # the cloud has no GPU: straight to x264
    await media_render.run_ffmpeg(["-i", "x", "-c:v", "libx264", "-crf", "20", "y.mp4"])
    assert runs == ["libx264"]


async def test_custom_voice_overs_are_made_ahead(client, monkeypatch):
    """The next queued videos get their custom voice-over spoken into the cache, with exactly the lines the build
    speaks; standard voices and kids episodes are left to the build."""
    import uuid

    from app.core.db import platform_session
    from app.models import Job, Post
    from app.services import prefetch, tts, voice_clone

    o = await new_org(client)
    acc = await mk_account(o["id"], "youtube")
    script = [{"caption": "Hook", "voiceover": "Hello there."}, {"caption": "Two", "voiceover": "Second line."}]
    mk = lambda meta: Post(id=uuid.uuid4(), organization_id=o["id"], social_account_id=acc.id, platform="youtube",  # noqa: E731
                           status="planned", post_type="video", text="x", hashtags=[], media_ids=[], qa={}, meta=meta)
    short = await add(o["id"], mk({"video_script": script}))
    kids = await add(o["id"], mk({"video_script": script, "kids_episode_id": "e1"}))
    async with platform_session() as s:
        from sqlalchemy import delete

        await s.execute(delete(Job).where(Job.status == "queued", Job.kind == "post.generate"))
        for p in (kids, short):
            s.add(Job(kind="post.generate", organization_id=o["id"], payload={"post_id": str(p.id)}, status="queued"))
        await s.commit()

    class Voice:
        name = "Prashant"

    spoken = []

    async def choice(session, post):
        return Voice()

    async def lines(session, ls, work, *, voice=None, custom=None):
        spoken.append((ls, custom.name))
        return [None] * len(ls)

    monkeypatch.setattr(voice_clone, "choice_for", choice)
    monkeypatch.setattr(tts, "synthesize_lines", lines)
    assert await prefetch.run() == 1
    assert spoken == [(["Hello there.", "Second line."], "Prashant")]

    async def standard(session, post):
        return "standard"

    spoken.clear()
    monkeypatch.setattr(voice_clone, "choice_for", standard)
    assert await prefetch.run() == 0 and spoken == []
    async with platform_session() as s:
        from sqlalchemy import delete

        await s.execute(delete(Job).where(Job.status == "queued", Job.kind == "post.generate"))
        await s.commit()


async def test_soonest_videos_first(client):
    """Videos due soonest are made first; a video placed by hand keeps its place."""
    import uuid
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import delete

    from app.core.db import platform_session
    from app.models import Job, Post
    from app.modules.content import queue_by_deadline

    o = await new_org(client)
    acc = await mk_account(o["id"], "youtube")
    now = datetime.now(UTC)
    mk = lambda h: Post(id=uuid.uuid4(), organization_id=o["id"], social_account_id=acc.id, platform="youtube",  # noqa: E731
                        status="planned", post_type="video", text="x", hashtags=[], media_ids=[], qa={}, meta={},
                        scheduled_at=now + timedelta(hours=h))
    week, tomorrow, placed = await add(o["id"], mk(170)), await add(o["id"], mk(20)), await add(o["id"], mk(300))
    async with platform_session() as s:
        await s.execute(delete(Job).where(Job.status == "queued", Job.kind == "post.generate"))
        jobs = {}
        for p, extra in ((week, {}), (tomorrow, {}), (placed, {"placed": True})):
            j = Job(kind="post.generate", organization_id=o["id"], payload={"post_id": str(p.id), **extra},
                    status="queued", priority=-1000 if extra else 5)
            s.add(j)
            jobs[p.id] = j
        await s.commit()
        ids = {k: v.id for k, v in jobs.items()}
    await queue_by_deadline()
    async with platform_session() as s:
        pr = {k: (await s.get(Job, v)).priority for k, v in ids.items()}
        assert pr[placed.id] == -1000 < pr[tomorrow.id] < pr[week.id]
        await s.execute(delete(Job).where(Job.status == "queued", Job.kind == "post.generate"))
        await s.commit()


def test_idle_polling_backs_off():
    from datetime import UTC, datetime

    from app.services.jobs import idle_wait

    assert [idle_wait(2, n) for n in (1, 3, 4, 5, 6, 20)] == [2, 2, 4, 8, 16, 30]
    assert idle_wait(2, 20, until=datetime.now(UTC)) == 2  # a cloud tick keeps its pace


async def test_keep_awake_only_while_busy(client, monkeypatch):
    import sys
    import types
    import uuid

    from sqlalchemy import delete

    from app.core.db import platform_session
    from app.models import Job
    from app.services import keep_awake

    async with platform_session() as s:
        await s.execute(delete(Job).where(Job.status.in_(["queued", "running"])))
        await s.commit()
    assert await keep_awake.busy() is False
    async with platform_session() as s:
        s.add(Job(kind="post.generate", payload={"post_id": str(uuid.uuid4())}, status="queued"))
        await s.commit()
    assert await keep_awake.busy() is True
    calls = []
    fake = types.SimpleNamespace(windll=types.SimpleNamespace(kernel32=types.SimpleNamespace(
        SetThreadExecutionState=lambda f: calls.append(f) or 1)))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "ctypes", fake)
    keep_awake.set_awake(True)
    keep_awake.set_awake(False)
    assert calls == [0x80000001, 0x80000000]
    async with platform_session() as s:
        await s.execute(delete(Job).where(Job.status.in_(["queued", "running"])))
        await s.commit()


async def test_helper_watchdog(monkeypatch):
    """A helper that was running and then stops answering 3 checks in a row: the voice server is restarted (once per
    20 minutes), ComfyUI's admins are told; a helper that was never running is left alone."""
    from app.services import helper_watchdog as wd

    alive = {"voice": True, "comfy": False}

    async def fake_alive(urls):
        return alive["voice"] if wd.VOICE_URL in urls else alive["comfy"]

    restarts, told = [], []
    monkeypatch.setattr(wd, "_alive", fake_alive)
    monkeypatch.setattr(wd, "restart_voice_server", lambda: restarts.append(1) or True)

    async def tell(title, body):
        told.append(title)

    monkeypatch.setattr(wd, "_tell_admins", tell)
    monkeypatch.setattr(wd, "_state", {"voice": {}, "comfy": {}})
    assert (await wd.check(1000))["comfy"] == "not running"
    alive["voice"] = False
    for t in (1120, 1240):
        assert "no answer" in (await wd.check(t))["voice"]
    assert (await wd.check(1360))["voice"] == "restarted" and restarts == [1]
    for t in (1480, 1600, 1720):
        await wd.check(t)
    assert restarts == [1]  # not again within 20 minutes
    assert told == ["The voice server was restarted"]


async def test_scripts_learn_from_the_channels_results(client):
    """The writer is told which recent videos on the same account were watched most and least, with their openings."""
    import uuid
    from datetime import UTC, datetime, timedelta

    from app.core.db import SessionLocal, set_tenant
    from app.models import Post, PostMetric
    from app.services.content import what_worked

    o = await new_org(client)
    acc = await mk_account(o["id"], "youtube")
    now = datetime.now(UTC)
    made = []
    for i, views in enumerate([12000, 300, 5000, 40, 900]):
        p = await add(o["id"], Post(id=uuid.uuid4(), organization_id=o["id"], social_account_id=acc.id, platform="youtube",
                                    status="published", post_type="video", text="x", hashtags=[], media_ids=[], qa={},
                                    title=f"Video {i}", published_at=now - timedelta(days=i + 1),
                                    meta={"video_script": [{"caption": "c", "voiceover": f"Opening line {i}?"}]}))
        await add(o["id"], PostMetric(organization_id=o["id"], post_id=p.id, video_views=views, likes=views // 50))
        made.append(p)
    new = await add(o["id"], Post(id=uuid.uuid4(), organization_id=o["id"], social_account_id=acc.id, platform="youtube",
                                  status="planned", post_type="video", text="", hashtags=[], media_ids=[], qa={}, meta={}))
    async with SessionLocal() as s:
        set_tenant(s, o["id"])
        text = await what_worked(s, await s.get(Post, new.id))
    best, worst = text.split("Least watched:")
    assert '12,000 views: "Video 0"' in best and "Opening line 0?" in best and "Video 3" in worst


async def test_dead_links_are_found(monkeypatch):
    import httpx

    from app.core.config import get_settings
    from app.services import link_check

    monkeypatch.setattr(get_settings(), "link_check", True)
    monkeypatch.setattr(link_check, "_seen", {})

    def handler(request: httpx.Request) -> httpx.Response:
        host, path = request.url.host, request.url.path
        if host == "gone.example":
            raise httpx.ConnectError("[Errno -2] Name or service not known")
        if host == "shy.example":
            return httpx.Response(403)  # refuses robots: not dead
        return httpx.Response(404 if path == "/missing" else 200)

    real = httpx.AsyncClient

    def client(**kw):
        return real(transport=httpx.MockTransport(handler), **{k: v for k, v in kw.items() if k != "transport"})

    monkeypatch.setattr(link_check.httpx, "AsyncClient", client)
    text = ("Read more: https://ok.example/page. Also https://ok.example/missing, https://gone.example/x and "
            "https://shy.example/y")
    dead = await link_check.dead_links(text, None)
    assert dead == ["the link https://ok.example/missing is broken: the page isn't there (404)",
                    "the link https://gone.example/x is broken: the site doesn't exist"]
    assert link_check.links_in("see https://a.example/b.") == ["https://a.example/b"]


def test_z_image_gets_the_qwen3_text_encoder():
    from app.services.image_gen import comfy_default_workflow, pick_text_encoder

    clips = ["qwen_2.5_vl_7b_fp8_scaled.safetensors", "qwen_3_4b.safetensors", "umt5_xxl_fp8_e4m3fn_scaled.safetensors"]
    assert pick_text_encoder(clips) == "qwen_3_4b.safetensors"
    assert pick_text_encoder(["qwen_2.5_vl_7b_fp8_scaled.safetensors"]) == "qwen_2.5_vl_7b_fp8_scaled.safetensors"
    wf = comfy_default_workflow({"UNETLoader": ["z_image_turbo_bf16.safetensors"], "CLIPLoader": clips,
                                 "VAELoader": ["ae.safetensors", "qwen_image_vae.safetensors"]},
                                None, "a cat", "", 768, 1024, 1)
    assert wf["2"]["inputs"]["clip_name"] == "qwen_3_4b.safetensors" and wf["3"]["inputs"]["vae_name"] == "ae.safetensors"


async def test_stuck_ffmpeg_is_caught_even_while_it_keeps_printing(monkeypatch, tmp_path):
    """ffmpeg that keeps printing the same status line (frame count not moving) is stopped after the stall time;
    if it was the GPU encoder, the run goes back to the processor and NVENC is off from then on."""
    import sys

    from app.services import media_render

    script = tmp_path / "fake_ffmpeg.py"
    script.write_text("import sys, time\n"
                      "nv = 'h264_nvenc' in sys.argv\n"
                      "for i in range(400 if nv else 3):\n"
                      "    sys.stderr.write('frame=  120 fps=0 size=  1024kB time=00:00:05.00 speed=0x\\r'); sys.stderr.flush()\n"
                      "    time.sleep(0.05)\n"
                      "sys.exit(0)\n")
    monkeypatch.setattr(media_render, "ffmpeg_exe", lambda: sys.executable)
    monkeypatch.setattr(media_render, "STALL_S", 1)
    monkeypatch.setattr(media_render, "_NVENC", {"ok": True})
    monkeypatch.setattr(get_settings(), "gpu_encoding", "auto")
    real = media_render._exec

    async def exec_(cmd, timeout_s):
        return await real([sys.executable, str(script), *cmd[1:]], timeout_s)

    monkeypatch.setattr(media_render, "_exec", exec_)
    await media_render.run_ffmpeg(["-i", "x", "-c:v", "libx264", "-crf", "20", "y.mp4"], timeout_s=1)
    assert media_render._NVENC["ok"] is False  # stuck on the GPU: processor from now on


async def test_music_loops_a_set_number_of_times(monkeypatch, tmp_path):
    """The final video build never feeds ffmpeg an endless music loop; a build stopped after writing a complete
    file keeps the file."""
    from app.services import video

    seen = []

    async def fake_run(args, timeout_s=300):
        seen.append(args)
        if any(str(a).endswith("final.mp4") for a in args):
            raise video.RenderError("ffmpeg stopped making progress for 180 seconds")
        return ""

    async def fake_probe(p):
        return {"duration": 20.0 if "music" in p.name else 45.0, "has_video": True, "has_audio": True,
                "width": 720, "height": 1280}

    async def fake_join(segs, scenes, xf, w, h, fps, work, crf=15):
        return work / "base.mp4"

    async def fake_seg(scene, out, w, h, **kw):
        return out

    async def no_heavy():
        return None

    monkeypatch.setattr(video, "run_ffmpeg", fake_run)
    monkeypatch.setattr(video, "probe", fake_probe)
    monkeypatch.setattr(video, "_join_scenes", fake_join)
    monkeypatch.setattr(video, "make_segment", fake_seg)
    monkeypatch.setattr("app.services.media_render.need_heavy", no_heavy)
    music = tmp_path / "music.mp3"
    music.write_bytes(b"x")
    out = tmp_path / "final.mp4"
    out.write_bytes(b"x" * 20000)  # ffmpeg had written the whole file before it was stopped
    scenes = [video.Scene(duration=22.5), video.Scene(duration=22.5)]
    info = await video.build_video(scenes, out, 720, 1280, work=tmp_path, music=music)
    mix = next(a for a in seen if str(a[-1]).endswith("mix.wav"))  # the sound track is mixed in its own run
    assert mix[mix.index("-stream_loop") + 1] == "3" and info["duration"] == 45.0  # ceil(45/20), not -1
    final = seen[-1]
    assert "-stream_loop" not in final and str(tmp_path / "mix.wav") in final  # the video run has one audio input


def test_laptop_uploads_dont_freeze_the_worker(monkeypatch, tmp_path):
    """On the laptop (shared data) files go to R2 in a background thread; in the cloud the upload is waited for."""
    import threading
    import time

    from app.core import storage

    calls = []
    gate = threading.Event()

    def slow_put(p, key):
        gate.wait(2)
        calls.append((threading.current_thread().name, key))

    monkeypatch.setattr(storage, "_put", slow_put)
    monkeypatch.setattr(get_settings(), "deploy_mode", "local")
    t0 = time.perf_counter()
    storage._upload(tmp_path / "v.mp4", "orgs/x/v.mp4")
    assert time.perf_counter() - t0 < 0.5  # returned at once
    gate.set()
    for _ in range(50):
        if calls:
            break
        time.sleep(0.05)
    assert calls and calls[0][0].startswith("r2-upload")
    calls.clear()
    monkeypatch.setattr(get_settings(), "deploy_mode", "cloud")
    storage._upload(tmp_path / "v.mp4", "orgs/x/w.mp4")
    assert calls and not calls[0][0].startswith("r2-upload")


def test_ops_settings_file_overrides(tmp_path):
    import json

    from app.core.config import Settings, _ops_overrides

    s = Settings(storage_dir=str(tmp_path), deploy_mode="local")
    (tmp_path / "_ops").mkdir()
    (tmp_path / "_ops" / "settings.json").write_text(json.dumps({"heavy_slots": 1, "gpu_encoding": "off",
                                                                 "database_url": "nope"}))
    _ops_overrides(s)
    assert s.heavy_slots == 1 and s.gpu_encoding == "off" and "nope" not in s.database_url


async def test_restart_request_runs_stop_and_start(monkeypatch, tmp_path):
    import asyncio
    import sys

    from app.services import ops_restart

    monkeypatch.setattr(get_settings(), "storage_dir", str(tmp_path))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ops_restart, "CHECK_S", 0.05)
    ran = []
    monkeypatch.setattr(ops_restart, "restart_now", lambda: ran.append(1) or True)
    (tmp_path / "_ops").mkdir()
    (tmp_path / "_ops" / "restart.request").write_text("apply fix")
    stop = asyncio.Event()
    task = asyncio.create_task(ops_restart.loop(stop))
    await asyncio.sleep(0.3)
    stop.set()
    await task
    assert ran == [1] and not (tmp_path / "_ops" / "restart.request").exists()
    assert "apply fix" in (tmp_path / "_ops" / "restart.log").read_text()


async def test_retry_failed_videos_on_request(client):
    import uuid
    from datetime import UTC, datetime

    from sqlalchemy import delete

    from app.core.db import platform_session
    from app.models import Job, Post
    from app.services import ops_restart

    o = await new_org(client)
    acc = await mk_account(o["id"], "youtube")
    mk = lambda st, ext=None: Post(id=uuid.uuid4(), organization_id=o["id"], social_account_id=acc.id,  # noqa: E731
                                   platform="youtube", status=st, post_type="video", text="x", hashtags=[],
                                   media_ids=[], qa={}, meta={}, external_id=ext)
    bad, live = await add(o["id"], mk("failed")), await add(o["id"], mk("published", "yt1"))
    async with platform_session() as s:
        await s.execute(delete(Job).where(Job.status == "failed", Job.kind == "post.generate"))
        ids = []
        for p in (bad, live):
            j = Job(kind="post.generate", organization_id=o["id"], payload={"post_id": str(p.id)}, status="failed",
                    attempts=3, error="ffmpeg stopped", finished_at=datetime.now(UTC))
            s.add(j)
            ids.append(j)
        await s.commit()
        jid = [j.id for j in ids]
    assert await ops_restart.retry_failed() == 1
    async with platform_session() as s:
        a, b = await s.get(Job, jid[0]), await s.get(Job, jid[1])
        assert a.status == "queued" and a.attempts == 0 and b.status == "failed"
        await s.execute(delete(Job).where(Job.id.in_(jid)))
        await s.commit()


def test_edge_refusing_waits_instead_of_failing():
    from app.services.jobs import WaitForNetwork
    from app.services.media import voice_failed

    e = voice_failed(Exception("All voice-over services failed. edge_tts (x): No audio was received. Please verify"))
    assert isinstance(e, WaitForNetwork)


async def test_stalled_edge_voice_times_out_and_waits(monkeypatch, tmp_path):
    import asyncio
    import sys
    import types

    from app.services import tts
    from app.services.jobs import WaitForNetwork
    from app.services.media import voice_failed

    class Comm:
        def __init__(self, *a, **k):
            pass

        async def stream(self):
            yield {"type": "audio", "data": b"x"}
            await asyncio.sleep(3600)  # the connection stalls

    monkeypatch.setitem(sys.modules, "edge_tts", types.SimpleNamespace(Communicate=Comm))
    monkeypatch.setattr(tts, "EDGE_IDLE_S", 0.05)
    monkeypatch.setattr(tts, "_pause", lambda s: asyncio.sleep(0))
    try:
        await asyncio.wait_for(tts._edge("hello", "v", tmp_path / "a.mp3"), 5)
        raise AssertionError("should have failed")
    except tts.TtsError as e:
        assert "timed out" in str(e)
        assert isinstance(voice_failed(e), WaitForNetwork)


async def test_voice_over_ends_the_open_transaction(monkeypatch, tmp_path):
    from app.core.db import SessionLocal
    from app.services import tts
    from sqlalchemy import text

    async def boom(*a, **k):
        raise tts.TtsError("stop here")

    monkeypatch.setattr(tts, "synthesize", boom)
    async with SessionLocal() as s:
        await s.execute(text("select 1"))
        assert s.in_transaction()
        try:
            await tts.synthesize_lines(s, ["hello there"], tmp_path)
        except Exception:  # noqa: BLE001
            pass
        assert not s.in_transaction()


async def test_composer_never_writes_to_a_kids_channel(client):
    import uuid

    from app.models import SocialAccount
    from app.services import kids

    o = await new_org(client)
    own = await mk_account(o["id"], "youtube", name="HRP AI")
    kidsch = await add(o["id"], SocialAccount(id=uuid.uuid4(), organization_id=o["id"], platform="youtube",
                                              name="Kiddie Clouds", status="connected", settings={"module": kids.MODULE}))
    r = await client.post("/content/posts/compose", headers=o["h"], json={
        "account_ids": [str(own.id), str(kidsch.id)], "brief": "AI workflows for teams", "post_type": "video"})
    assert r.status_code == 200, r.text
    assert [m["account_id"] for m in r.json()["posts"]] == [str(own.id)]
    r = await client.post("/content/posts/compose", headers=o["h"], json={
        "account_ids": [str(kidsch.id)], "brief": "AI workflows for teams", "post_type": "video"})
    assert r.status_code == 400 and "Kids Social" in r.json()["detail"]
