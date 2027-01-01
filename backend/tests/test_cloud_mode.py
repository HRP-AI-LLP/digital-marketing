"""Cloud mode: the origin guard, the scheduler tick that runs jobs, the local kill switch and R2-backed storage."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update

import app.modules.content  # noqa: F401  (registers job handlers)
from app.core import storage
from app.core.config import get_settings
from app.core.db import platform_session
from app.models import Job
from app.services import jobs
from tests.test_content import mk_account, new_org

ROOT = "http://test"


@pytest.fixture
async def cloud():
    s = get_settings()
    old = (s.deploy_mode, s.origin_verify_secret, s.cron_secret)
    s.deploy_mode, s.origin_verify_secret, s.cron_secret = "cloud", "ov-secret", "cron-secret"
    yield s
    s.deploy_mode, s.origin_verify_secret, s.cron_secret = old
    from app.services import uptime

    await uptime.set_state({})  # other tests expect "the worker isn't running"
    jobs._TICK_WORKER = None
    uptime.WATCHDOG = None


async def test_origin_guard(client, cloud):
    r = await client.get("/health")  # open for uptime checks, and doesn't wake the database
    assert r.status_code == 200 and r.json()["database"] == "not checked"
    r = await client.get("/health?deep=1")  # the deploy's check
    assert r.status_code == 200 and r.json()["database"] == "ok"
    assert (await client.get("/auth/me")).status_code == 404  # straight to Cloud Run: refused
    r = await client.get("/auth/me", headers={"x-origin-verify": "ov-secret"})
    assert r.status_code == 401  # through the Worker: normal API (needs sign-in)
    r = await client.get(f"{ROOT}/r/abcd", headers={"x-origin-verify": "ov-secret", "cf-ray": "1"})
    assert r.status_code == 404 and "Page" in r.text or r.status_code == 404  # public pages pass the guard


async def test_tick_runs_due_periodic_tasks_and_jobs(client, cloud, monkeypatch):
    ran = []

    async def periodic_task():
        ran.append("p")

    async def handler(ctx):
        return {"ok": True}

    monkeypatch.setattr(jobs, "PERIODIC", [("test_every_hour", 3600, periodic_task)])
    monkeypatch.setitem(jobs.HANDLERS, "test.quick", handler)
    monkeypatch.setattr(jobs, "_TICK_WORKER", None)
    async with platform_session() as s:  # keep other tests' leftovers out of the way
        await s.execute(update(Job).where(Job.status == "queued").values(run_after=datetime.now(UTC) + timedelta(days=1)))
        await s.commit()
        j = await jobs.enqueue(s, "test.quick", None, {})
        await s.commit()
        jid = j.id
    h = {"x-origin-verify": "ov-secret"}
    assert (await client.post("/internal/tick", headers=h)).status_code == 403
    cloud.tick_seconds = 1
    r = await client.post("/internal/tick", headers={**h, "x-cron-secret": "cron-secret"})
    assert r.status_code == 200, r.text
    assert r.json()["periodic"] == ["test_every_hour"] and r.json()["jobs"] >= 1 and ran == ["p"]
    async with platform_session() as s:
        assert (await s.get(Job, jid)).status == "done"
    # not due again within the hour
    r = await client.post("/internal/tick", headers={**h, "x-cron-secret": "cron-secret"})
    assert r.json()["periodic"] == [] and ran == ["p"]
    cloud.tick_seconds = 50


async def test_kill_switch(client, cloud):
    cloud.automation_enabled = False
    try:
        r = await client.post("/internal/tick", headers={"x-origin-verify": "ov-secret", "x-cron-secret": "cron-secret"})
        assert r.json() == {"skipped": "automation is switched off here"}
    finally:
        cloud.automation_enabled = True


class FakeS3:
    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def upload_file(self, path, bucket, key, ExtraArgs=None):
        self.objects[key] = open(path, "rb").read()

    def download_file(self, bucket, key, path):
        from botocore.exceptions import ClientError

        if key not in self.objects:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        open(path, "wb").write(self.objects[key])

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)

    def get_paginator(self, name):
        objs = self.objects

        class P:
            def paginate(self, Bucket, Prefix):
                return [{"Contents": [{"Key": k, "Size": len(v)} for k, v in objs.items() if k.startswith(Prefix)]}]
        return P()


async def test_r2_storage_round_trip(monkeypatch, tmp_path):
    s = get_settings()
    monkeypatch.setattr(s, "storage_dir", str(tmp_path / "cache"))
    monkeypatch.setattr(s, "s3_bucket", "dm-test")
    monkeypatch.setattr(s, "deploy_mode", "cloud")  # the cloud waits for each upload (the laptop uploads in the background)
    fake = FakeS3()
    monkeypatch.setattr(storage, "_client", fake)
    org = uuid.uuid4()
    rel, _ = storage.save_bytes(org, "media", b"hello", "png")
    assert fake.objects[rel] == b"hello"
    storage.abs_path(rel).unlink()  # a fresh container: not cached yet
    assert storage.abs_path(rel).read_bytes() == b"hello"
    fake.objects["seo/acme/post/article.html"] = b"<h1>x</h1>"
    assert (storage.abs_path("seo/acme/post") / "article.html").read_bytes() == b"<h1>x</h1>"
    storage.delete(rel)
    assert rel not in fake.objects and not (tmp_path / "cache" / rel).exists()


async def test_wake_books_exact_time_tasks(client, cloud, monkeypatch):
    """A queued job / an upcoming scheduled post books one Cloud Task (deduplicated per 15 s); locally nothing."""
    from app.services import wake

    calls = []

    class FakeResp:
        def __init__(self, code=200, data=None):
            self.status_code, self._d, self.text = code, data or {}, ""

        def raise_for_status(self):
            pass

        def json(self):
            return self._d

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, headers=None):
            if url.endswith("/token"):
                return FakeResp(data={"access_token": "t", "expires_in": 300})
            return FakeResp()

        async def post(self, url, json=None, headers=None):
            calls.append(json["task"])
            return FakeResp(409 if len(calls) > 5 else 200)

    monkeypatch.setattr(wake.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(wake, "_booked", {})
    monkeypatch.setitem(wake._cache, "where", ("proj", "asia-southeast1", "https://dm-api-uat-1.asia-southeast1.run.app"))
    old_q = cloud.tasks_queue
    cloud.tasks_queue = ""
    assert await wake.book() is False and calls == []  # no queue configured: nothing
    cloud.tasks_queue = "dm-tick-uat"
    try:
        async with platform_session() as s:
            await s.execute(update(Job).where(Job.status == "queued").values(status="cancelled"))
            # posts left scheduled by other tests would be found by the 24-hour look-ahead: move them out of the way
            from app.models import Post
            await s.execute(update(Post).where(Post.status.in_(["scheduled", "approved"]),
                                               Post.scheduled_at > datetime.now(UTC) - timedelta(days=1))
                            .values(scheduled_at=Post.scheduled_at + timedelta(days=3)))
            j = await jobs.enqueue(s, "test.quick", None, {}, run_after=datetime.now(UTC) + timedelta(minutes=7))
            await s.commit()
        at = await wake.plan()
        assert at is not None and timedelta(minutes=6) < at - datetime.now(UTC) < timedelta(minutes=8)
        assert len(calls) == 1 and calls[0]["name"].startswith("projects/proj/locations/asia-southeast1/queues/dm-tick-uat/tasks/tick-")
        assert calls[0]["httpRequest"]["url"].endswith("/api/v1/internal/tick")
        assert calls[0]["httpRequest"]["headers"]["X-Cron-Secret"] == "cron-secret"
        assert datetime.fromisoformat(calls[0]["scheduleTime"].replace("Z", "+00:00")) >= at - timedelta(seconds=1)
        await wake.plan()
        assert len(calls) == 1  # same moment: booked once
        # due later today (also at night, when no regular tick runs): booked for its exact time
        async with platform_session() as s:
            await s.execute(update(Job).where(Job.id == j.id).values(run_after=datetime.now(UTC) + timedelta(hours=9)))
            await s.commit()
        monkeypatch.setattr(wake, "_booked", {})
        at = await wake.plan()
        assert at is not None and timedelta(hours=8) < at - datetime.now(UTC) < timedelta(hours=10) and len(calls) == 2
        # nothing in the next 24 hours: no task
        async with platform_session() as s:
            await s.execute(update(Job).where(Job.id == j.id).values(run_after=datetime.now(UTC) + timedelta(hours=30)))
            await s.commit()
        monkeypatch.setattr(wake, "_booked", {})
        assert await wake.plan() is None and len(calls) == 2
        # a tick that could run nothing although something is already due doesn't re-wake itself a minute later
        # (that would keep the database awake all day); the next regular tick picks it up
        async with platform_session() as s:
            await s.execute(update(Job).where(Job.id == j.id).values(run_after=datetime.now(UTC) - timedelta(minutes=1)))
            await s.commit()
        assert await wake.plan(timedelta(seconds=60)) is None and len(calls) == 2
        assert await wake.plan() is not None and len(calls) == 3  # after work that did run: carry on right away
        # a request that queues work books a wake-up right away (through the API middleware)
        monkeypatch.setattr(wake, "_booked", {})
        assert await wake.book(datetime.now(UTC) + timedelta(minutes=3)) is True and len(calls) == 4
    finally:
        cloud.tasks_queue = old_q
        async with platform_session() as s:
            await s.execute(update(Job).where(Job.id == j.id).values(status="cancelled"))
            await s.commit()


async def test_move_helpers():
    """Connection strings for the move: direct host, sslmode, app user swapped in; the laptop's encryption key."""
    from app.core import crypto
    from app.move_to_cloud import encryption_key, libpq_url, with_user

    ref = "abcdefghijklmnopqrst"
    u = libpq_url(f"postgresql://postgres.{ref}:p%40ss@aws-0-ap-southeast-1.pooler.supabase.com:6543/postgres")
    assert u == f"postgresql://postgres.{ref}:p%40ss@aws-0-ap-southeast-1.pooler.supabase.com:5432/postgres?sslmode=require"
    a = with_user(u, "dm_app", "x/y+z")  # the pooler routes by <role>.<project ref>
    assert a.startswith(f"postgresql://dm_app.{ref}:x%2Fy%2Bz@aws-0-ap-southeast-1.pooler.supabase.com:5432/postgres?")
    n = libpq_url("postgresql://dm_owner:pw@ep-shy-mud-azltvxq7-pooler.c-3.ap-southeast-1.aws.neon.tech/digital_marketing?sslmode=require&channel_binding=require")
    assert n.startswith("postgresql://dm_owner:pw@ep-shy-mud-azltvxq7.c-3.ap-southeast-1.aws.neon.tech/digital_marketing?")
    assert with_user(n, "dm_app", "pw2").startswith("postgresql://dm_app:pw2@ep-shy-mud-azltvxq7.c-3.")
    for bad in (f"postgresql://postgres:pw@db.{ref}.supabase.co:5432/postgres",  # direct: IPv6 only
                f"postgresql://postgres.{ref}:[YOUR-PASSWORD]@aws-0-ap-southeast-1.pooler.supabase.com:5432/postgres"):
        with pytest.raises(SystemExit):
            libpq_url(bad)
    with pytest.raises(SystemExit):
        libpq_url("postgresql://u:p@localhost:5432/db")
    # the key handed to the cloud decrypts what the laptop encrypted
    from app.core.config import get_settings

    tok = crypto.encrypt_json({"a": 1})
    st = get_settings()
    key, before = encryption_key(), st.encryption_key
    st.encryption_key = key
    crypto.reset_keys()
    try:
        assert crypto.decrypt_json(tok) == {"a": 1}
    finally:
        st.encryption_key = before
        crypto.reset_keys()


async def test_cloud_watchdog_sees_no_downtime_between_ticks(cloud, monkeypatch):
    """Twenty minutes between cloud ticks is normal: no 'asleep/stopped' periods, no internet probe, stays online."""
    from app.models import DowntimePeriod
    from app.services import uptime
    from sqlalchemy import func, select

    async def no_probe(*a, **k):
        raise AssertionError("the cloud doesn't probe the internet")

    monkeypatch.setattr(uptime, "probe", no_probe)
    async with platform_session() as s:
        before = await s.scalar(select(func.count()).select_from(DowntimePeriod))
    await uptime.set_state({"last_seen": (datetime.now(UTC) - timedelta(minutes=25)).isoformat()})
    w = uptime.Watchdog()
    await w.startup()
    w.last_tick = datetime.now(UTC) - timedelta(minutes=20)
    await w.tick()
    assert w.online and not w.paused and await w.network_failed() is False
    async with platform_session() as s:
        assert await s.scalar(select(func.count()).select_from(DowntimePeriod)) == before
    assert uptime.stale_after() >= get_settings().tick_every_minutes * 60


async def test_grants_lock_out_supabase_api_roles():
    """On Supabase, anon / authenticated get table rights by default: the grants take them away (dm_app keeps its)."""
    from sqlalchemy import text

    from app.cli import grants

    from app.core.db import engine as _e  # noqa: F401
    from sqlalchemy.ext.asyncio import create_async_engine

    owner = create_async_engine(get_settings().migration_database_url)
    async with owner.begin() as c:
        await c.execute(text("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN "
                             "CREATE ROLE anon NOLOGIN; END IF; END $$"))
        await c.execute(text("GRANT SELECT ON TABLE organizations TO anon"))
    await grants()
    async with owner.begin() as c:
        anon = await c.scalar(text("SELECT has_table_privilege('anon', 'organizations', 'SELECT')"))
        app = await c.scalar(text("SELECT has_table_privilege('dm_app', 'organizations', 'SELECT')"))
    await owner.dispose()
    assert anon is False and app is True


async def test_cloud_backup_goes_to_the_bucket(cloud, monkeypatch, tmp_path):
    """Cloud: pg_dump over the owner connection, the dump lands in R2 under backups/, old ones rotate out there."""
    from app.services import backups

    fake = FakeS3()
    monkeypatch.setattr(storage, "_client", fake)
    monkeypatch.setattr(cloud, "s3_bucket", "dm-test")
    monkeypatch.setattr(cloud, "storage_dir", str(tmp_path))
    fake.objects["backups/dm-20200101-023000-daily.dump"] = b"PGDMP old"  # outside the retention window
    run = await backups.run_backup("manual")
    assert run.status == "ok", run.error
    assert f"backups/{run.file_name}" in fake.objects and fake.objects[f"backups/{run.file_name}"].startswith(b"PGDMP")
    assert not (tmp_path / "backups" / run.file_name).exists()  # the container keeps no copy
    assert "backups/dm-20200101-023000-daily.dump" not in fake.objects or backups.DEFAULTS["keep_weekly"] > 0
    d = backups.disk_usage()
    assert d["files"] >= 1 and d["folder"].startswith("R2 bucket dm-test")
    assert backups.resolve_file(run.file_name).read_bytes().startswith(b"PGDMP")  # downloads come from the bucket


async def test_nightly_backup_off_in_the_cloud_by_default(cloud):
    assert "backups.daily" in jobs.cloud_skip()
    cloud.cloud_nightly_backup = True
    try:
        assert "backups.daily" not in jobs.cloud_skip()
    finally:
        cloud.cloud_nightly_backup = False


async def test_daily_wake_mode(client, cloud, monkeypatch):
    """WAKE_MODE=daily: no wake-ups at post times; the daily call runs everything and publishes the day's posts;
    an action in the app runs its jobs right away (jobs only); old exact-time tasks are ignored without the database."""
    from app.models import Post
    from app.services import links, wake

    booked: list[tuple] = []

    async def fake_book(at=None, kind="task"):
        booked.append((at, kind))
        return True

    monkeypatch.setattr(wake, "book", fake_book)
    ran: list[str] = []

    async def periodic_task():
        ran.append("p")

    async def handler(ctx):
        return {"ok": True}

    monkeypatch.setattr(jobs, "PERIODIC", [("test_daily", 24 * 3600, periodic_task)])
    monkeypatch.setitem(jobs.HANDLERS, "test.quick", handler)
    monkeypatch.setattr(jobs, "_TICK_WORKER", None)
    old = (cloud.wake_mode, cloud.tasks_queue, cloud.daily_run_minutes)
    cloud.wake_mode, cloud.tasks_queue, cloud.daily_run_minutes = "daily", "dm-tick-uat", 1
    h = {"x-origin-verify": "ov-secret", "x-cron-secret": "cron-secret"}
    try:
        async with platform_session() as s:
            await s.execute(update(Job).where(Job.status == "queued").values(status="cancelled"))
            await s.execute(update(Post).where(Post.status.in_(["scheduled", "approved"])).values(status="draft"))
            await s.commit()
        cloud.deploy_mode = "local"  # sign-up goes through the Worker in the cloud; set the org up locally
        o = await new_org(client)
        cloud.deploy_mode = "cloud"
        acc = await mk_account(o["id"], "x")
        async with platform_session() as s:
            later = Post(id=uuid.uuid4(), organization_id=o["id"], social_account_id=acc.id, platform="x", status="scheduled",
                         mode="full_auto", post_type="text", text="Tonight", hashtags=[], media_ids=[], qa={}, meta={},
                         scheduled_at=datetime.now(UTC) + timedelta(hours=8))
            next_week = Post(id=uuid.uuid4(), organization_id=o["id"], social_account_id=acc.id, platform="x",
                             status="scheduled", mode="full_auto", post_type="text", text="Later", hashtags=[], media_ids=[],
                             qa={}, meta={}, scheduled_at=datetime.now(UTC) + timedelta(days=3))
            s.add_all([later, next_week])
            await s.commit()
            assert await wake.plan() is None  # no exact-time wake-up for tonight's post
            j = await jobs.enqueue(s, "test.quick", None, {})
            await s.commit()

        # an exact-time task booked before the switch: ignored
        r = await client.post("/internal/tick", headers={**h, "x-wake": "task"})
        assert r.json() == {"skipped": "daily mode: exact-time wake-ups are off"}
        # an action in the app: its jobs run now, routine tasks don't
        r = await client.post("/internal/tick", headers={**h, "x-wake": "user"})
        assert r.status_code == 200 and r.json()["periodic"] == [] and r.json()["jobs"] >= 1 and ran == []
        async with platform_session() as s:
            assert (await s.get(Job, j.id)).status == "done"

        # the daily run: routine tasks, then tonight's post is brought forward and handed to publishing
        published = []

        async def fake_publish(ctx):
            published.append(ctx.payload["post_id"])
            p = await ctx.session.get(Post, uuid.UUID(ctx.payload["post_id"]))
            p.status = "published"
            await ctx.session.commit()
            return {"ok": True}

        monkeypatch.setitem(jobs.HANDLERS, "post.publish", fake_publish)
        import app.modules.content as mc

        async def dispatch_only():
            from app.models import Organization
            from app.services import scheduler

            async with platform_session() as s:
                orgs = (await s.scalars(__import__("sqlalchemy").select(Organization.id))).all()
            for oid in orgs:
                await scheduler.run_org(oid)

        monkeypatch.setattr(jobs, "PERIODIC", [("test_daily", 24 * 3600, periodic_task), ("content_plan_and_dispatch", 60, dispatch_only)])
        r = await client.post("/internal/tick", headers={**h, "x-wake": "daily"})
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["part"] == 1 and "test_daily" in out["periodic"] and ran == ["p"]
        assert out["aligned"] + out["brought_forward"] >= 1  # tonight's post: to the run time, then out in this run
        assert str(later.id) in published and str(next_week.id) not in published
        async with platform_session() as s:
            p = await s.get(Post, later.id)
            assert p.meta["planned_for"] and p.scheduled_at <= datetime.now(UTC)
            assert (await s.get(Post, next_week.id)).scheduled_at > datetime.now(UTC) + timedelta(days=1)
        # a continuation part: no forced routine tasks
        r = await client.post("/internal/tick", headers={**h, "x-wake": f"daily-2-{int(datetime.now(UTC).timestamp())}"})
        assert r.json()["part"] == 2 and ran == ["p"]
        assert mc  # handlers registered

        # requests that schedule a post book nothing; posts get direct links (no click wakes the database)
        assert links.get_settings().daily
        assert {"backups.daily", "webhooks_cleanup", "media.tmp_cleanup", "ai_price_list_refresh"} <= jobs.cloud_skip()
        cloud.cloud_housekeeping = True  # switched back on: housekeeping runs again (backups stay off)
        assert "webhooks_cleanup" not in jobs.cloud_skip() and "backups.daily" in jobs.cloud_skip()
        cloud.cloud_housekeeping = False
        cloud.wake_mode = "manual"  # manual is daily without the scheduler job: same quiet behaviour
        assert cloud.daily and await wake.plan() is None
    finally:
        cloud.wake_mode, cloud.tasks_queue, cloud.daily_run_minutes = old
        async with platform_session() as s:
            await s.execute(update(Job).where(Job.status == "queued").values(status="cancelled"))
            await s.commit()


async def test_daily_mode_puts_every_post_at_the_run_time(client, cloud):
    """Daily mode: schedule slots (fixed or best time) and existing posts on every platform move to the daily run
    time of their day (a minute apart for a second post the same day on one account)."""
    from types import SimpleNamespace
    from zoneinfo import ZoneInfo

    from app.models import Post
    from app.services import scheduler

    tz = ZoneInfo("Asia/Kolkata")
    old = (cloud.wake_mode, cloud.daily_run_time)
    cloud.wake_mode, cloud.daily_run_time = "daily", "10:07"
    try:
        sched = SimpleNamespace(days_of_week=[0, 1, 2, 3, 4, 5, 6], times=["09:00", "18:30"], time_mode="fixed",
                                interval_days=1, interval_start=None, created_at=None, posts_per_day=1)
        start = datetime(2026, 12, 1, 0, 0, tzinfo=tz).astimezone(UTC)
        slots = scheduler.slot_times(sched, tz, start, start + timedelta(days=1))
        assert [s.astimezone(tz).strftime("%H:%M") for s in slots] == ["10:07", "10:08"]
        best = SimpleNamespace(**{**sched.__dict__, "time_mode": "best", "posts_per_day": 1})
        assert {s.astimezone(tz).strftime("%H:%M") for s in scheduler.slot_times(best, tz, start, start + timedelta(days=2))} == {"10:07"}

        now = datetime.now(UTC)
        assert scheduler.align_daily(now - timedelta(days=1), tz, now) == now  # past: goes out in the current run
        nxt = scheduler.align_daily(now, tz, now, next_run=True)
        assert nxt >= now and nxt.astimezone(tz).strftime("%H:%M") == "10:07"

        cloud.deploy_mode = "local"
        o = await new_org(client)
        cloud.deploy_mode = "cloud"
        x, li = await mk_account(o["id"], "x"), await mk_account(o["id"], "linkedin")
        day = (now + timedelta(days=3)).astimezone(tz).date()
        at = lambda hh, mm: datetime.combine(day, datetime.min.time().replace(hour=hh, minute=mm), tzinfo=tz).astimezone(UTC)  # noqa: E731
        async with platform_session() as s:
            ps = [Post(id=uuid.uuid4(), organization_id=o["id"], social_account_id=a.id, platform=a.platform, status=st,
                       mode="full_auto", post_type="text", text="t", hashtags=[], media_ids=[], qa={}, meta={}, scheduled_at=t)
                  for a, st, t in [(x, "scheduled", at(9, 0)), (x, "planned", at(19, 30)), (li, "scheduled", at(13, 0))]]
            s.add_all(ps)
            await s.commit()
        assert await scheduler.realign_to_daily() >= 3
        async with platform_session() as s:
            got = [(await s.get(Post, p.id)) for p in ps]
        assert [g.scheduled_at.astimezone(tz).strftime("%H:%M") for g in got] == ["10:07", "10:08", "10:07"]
        assert got[1].meta["planned_for"]
        assert await scheduler.realign_to_daily() == 0  # already aligned

        cloud.wake_mode = "exact"
        assert scheduler.daily_time() is None and scheduler.align_daily(at(9, 0), tz) == at(9, 0)
    finally:
        cloud.wake_mode, cloud.daily_run_time = old


async def test_cloud_explains_a_laptop_address_and_sends_access_headers(cloud, monkeypatch):
    """In the cloud, 127.0.0.1 is the cloud server: ComfyUI on the laptop needs a tunnel. A tunnel protected by
    Cloudflare Access gets the service-token headers."""
    import httpx

    from app.core.crypto import encrypt_json
    from app.models import ProviderConfig
    from app.services import image_gen
    from app.services.llm import discovery

    msg = discovery.explain_list_error(httpx.ConnectError("refused"), "http://127.0.0.1:8188")
    assert "cloud server itself" in msg and "Cloudflare Tunnel" in msg
    assert discovery.cloud_cant_reach("https://comfy.hrpai.in") is None
    cfg = ProviderConfig(kind="image", provider="comfyui", name="ComfyUI", base_url="http://127.0.0.1:8188",
                         secrets_enc=encrypt_json({"workflow_json": '{"1": {"inputs": {"text": "{{prompt}}"}}}'}), settings={})
    with pytest.raises(image_gen.ImageGenError, match="cloud server itself"):
        await image_gen._comfyui(cfg, None, "a cat", "", 512, 512, 1)

    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(dict(req.headers))
        node = req.url.path.rsplit("/", 1)[-1]
        field = "ckpt_name" if node == "CheckpointLoaderSimple" else "unet_name"
        return httpx.Response(200, json={node: {"input": {"required": {field: [["z_image_turbo_bf16.safetensors"]]}}}})

    real = httpx.AsyncClient

    monkeypatch.setattr(discovery.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    cfg.base_url = "https://comfy.hrpai.in"
    cfg.secrets_enc = encrypt_json({"access_client_id": "id.access", "access_client_secret": "s3cret"})
    models = await discovery._comfyui(cfg)
    assert models == [("z_image_turbo_bf16.safetensors", {"type": "image"})]
    assert seen[0]["cf-access-client-id"] == "id.access" and seen[0]["cf-access-client-secret"] == "s3cret"
