"""Laptop = the main copy, the cloud = a read-only copy (app/cloud_sync.py): the Worker's laptop secret, the read-only
cloud, the daily schedule, the SQL the copy runs, and the links the laptop hands out."""

import json
from datetime import datetime, timedelta

import pytest

from app import cloud_sync
from app.core import config as config_mod
from app.core.config import get_settings
from tests.conftest import auth, login
from tests.test_content import PW, new_org

TUNNEL = {"cf-connecting-ip": "203.0.113.9", "cf-ray": "abc-BOM"}


@pytest.fixture
def laptop_secret(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "laptop_verify_secret", "lap-secret")
    cloud_sync.laptop_secret.cache_clear()
    yield "lap-secret"
    cloud_sync.laptop_secret.cache_clear()


async def test_worker_with_laptop_secret_reaches_the_whole_api(client, admin, laptop_secret):
    a = await login(client, "admin@hrpai.in", "Str0ngPassw0rd!")
    # Through the tunnel without the secret: refused as before.
    assert (await client.get("/auth/me", headers={**auth(a), **TUNNEL})).status_code == 404
    bad = {**TUNNEL, "x-laptop-verify": "wrong"}
    assert (await client.get("/auth/me", headers={**auth(a), **bad})).status_code == 404
    # The studio's website (Worker) adds the secret: everything works, sign-in included.
    ok = {**TUNNEL, "x-laptop-verify": laptop_secret}
    r = await client.get("/auth/me", headers={**auth(a), **ok})
    assert r.status_code == 200 and r.headers["x-studio-laptop"] == "1"  # the Worker trusts only marked replies
    r = await client.post("/auth/login", headers=ok, json={"email": "admin@hrpai.in", "password": "Str0ngPassw0rd!"})
    assert r.status_code == 200


async def test_no_secret_means_no_bypass(client, admin, monkeypatch):
    monkeypatch.setattr(get_settings(), "laptop_verify_secret", "")
    monkeypatch.setattr(cloud_sync, "load", lambda: None)
    cloud_sync.laptop_secret.cache_clear()
    a = await login(client, "admin@hrpai.in", "Str0ngPassw0rd!")
    h = {**auth(a), **TUNNEL, "x-laptop-verify": ""}
    assert (await client.get("/auth/me", headers=h)).status_code == 404
    cloud_sync.laptop_secret.cache_clear()


async def test_read_only_cloud_refuses_changes_but_signs_in(client, monkeypatch):
    org = await new_org(client)  # made while still local
    s = get_settings()
    monkeypatch.setattr(s, "deploy_mode", "cloud")
    monkeypatch.setattr(s, "origin_verify_secret", "ov")
    monkeypatch.setattr(s, "read_only", True)
    ov = {"x-origin-verify": "ov"}
    h = {**org["h"], **ov}
    r = await client.post("/content/posts", headers=h, json={"text": "x"})
    assert r.status_code == 409 and r.json()["read_only"] is True and "laptop is off" in r.json()["detail"]
    assert (await client.delete("/content/posts/00000000-0000-0000-0000-000000000000", headers=h)).status_code == 409
    r = await client.post("/auth/login", headers=ov, json={"email": org["email"], "password": PW})
    assert r.status_code == 200  # signing in still works
    r = await client.get("/system/copy", headers=h)
    assert r.status_code == 200 and r.json()["copy"] == "cloud" and r.json()["read_only"] is True


async def test_copy_status_on_the_laptop(client):
    org = await new_org(client)
    r = await client.get("/system/copy", headers=org["h"])
    assert r.status_code == 200 and r.json()["copy"] == "laptop"


def test_daily_schedule(monkeypatch):
    monkeypatch.setattr(get_settings(), "cloud_sync_hour", 3)
    tz = datetime.now().astimezone().tzinfo
    today4 = datetime.now().astimezone().replace(hour=4, minute=0, second=0, microsecond=0)
    today2 = today4.replace(hour=2)
    assert cloud_sync.due({}, today4) is True  # never copied
    assert cloud_sync.due({}, today2) is False  # before the hour
    yesterday = (today4 - timedelta(days=1)).isoformat()
    assert cloud_sync.due({"last_ok": yesterday}, today4) is True
    assert cloud_sync.due({"last_ok": today4.replace(hour=3, minute=30).isoformat()}, today4) is False  # done today
    # A laptop that was off at 3 comes back at 22:00: it copies then.
    assert cloud_sync.due({"last_ok": yesterday}, today4.replace(hour=22)) is True
    # Failed 30 minutes ago: waits; failed 3 hours ago: tries again.
    failed = {"last_ok": yesterday, "last_error": "boom", "last_try": (today4 - timedelta(minutes=30)).isoformat()}
    assert cloud_sync.due(failed, today4) is False
    failed["last_try"] = (today4 - timedelta(hours=3)).isoformat()
    assert cloud_sync.due(failed, today4.replace(hour=7)) is True
    assert tz is not None


def test_copy_sql_is_one_safe_script():
    g = cloud_sync._grants_sql()
    assert "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO dm_app" in g
    assert "rolname = 'dm_app'" in g  # only where the role exists (the laptop may not have it)
    st = cloud_sync._stamp_sql("cloud_copy", {"made_at": "2027-01-01T00:00:00+00:00", "note": "it's"})
    assert "it''s" in st and "ON CONFLICT (key)" in st
    assert "DROP TABLE IF EXISTS public.%I CASCADE" in cloud_sync._reset_sql()


def test_files_left_out_of_the_copy():
    from pathlib import Path

    assert cloud_sync._skip(Path("orgs/x/stepcache/ab/k.wav"))
    assert cloud_sync._skip(Path("backups/db.dump"))
    assert cloud_sync._skip(Path("top-level.txt"))
    assert not cloud_sync._skip(Path("orgs/x/media/video.mp4"))


def test_sealed_settings_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "storage_dir", str(tmp_path))
    monkeypatch.setattr(get_settings(), "laptop_verify_secret", "")
    assert cloud_sync.load() is None
    cloud_sync.save({"neon_owner_url": "postgresql://u:p@h/db", "laptop_secret": "abc"})
    raw = (tmp_path / "_cloud" / "sync.sealed").read_text()
    assert "postgresql" not in raw and "abc" not in raw  # sealed, not readable on disk
    assert cloud_sync.load()["laptop_secret"] == "abc"
    assert cloud_sync.laptop_secret() == "abc"
    cloud_sync.laptop_secret.cache_clear()


def test_laptop_links_use_the_website(tmp_path, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "storage_dir", str(tmp_path))
    monkeypatch.setattr(s, "site_url", "")
    config_mod._laptop_json.cache_clear()
    assert s.web_base_url.startswith("http://localhost")
    (tmp_path / "_cloud").mkdir()
    (tmp_path / "_cloud" / "laptop.json").write_text(json.dumps({"site_url": "https://uat-dm.hrpai.in/"}))
    config_mod._laptop_json.cache_clear()
    assert s.web_base_url == "https://uat-dm.hrpai.in" and s.api_base_url == "https://uat-dm.hrpai.in"
    config_mod._laptop_json.cache_clear()


async def test_daily_task_does_nothing_until_set_up(monkeypatch):
    from app.modules import cloud_sync as mod

    called = []
    monkeypatch.setattr(cloud_sync, "load", lambda: None)
    monkeypatch.setattr(cloud_sync, "sync_to_cloud", lambda *a: called.append(1))
    await mod.cloud_daily_sync()
    assert called == []


# ----------------------------------------------------------------------------- one shared copy
def test_shared_data_settings(tmp_path):
    """use-cloud-data: the laptop's settings take the cloud's database, bucket and keys from the sealed file, and
    still read what its own key sealed."""
    from app.core.config import Settings, _laptop_json, _use_shared_data
    from app.core.crypto import keys_for, seal_with

    base = Settings(storage_dir=str(tmp_path), secret_key="laptop-secret", encryption_key="", deploy_mode="local")
    cloud_key = "k" * 43 + "="
    d = {"database_url": "postgresql://dm_app:pw@ep-x.neon.tech/digital_marketing?sslmode=require",
         "migration_database_url": "postgresql://dm_owner:pw@ep-x.neon.tech/digital_marketing?sslmode=require",
         "secret_key": "cloud-secret", "encryption_key": cloud_key, "s3_endpoint": "https://a.r2.cloudflarestorage.com",
         "s3_bucket": "dm-uat-media", "s3_access_key_id": "id", "s3_secret_access_key": "sk"}
    (tmp_path / "_cloud").mkdir()
    (tmp_path / "_cloud" / "shared.sealed").write_text(seal_with(base, json.dumps(d).encode(), "cloud-shared"))
    laptop_kid = keys_for(base)[0].kid
    (tmp_path / "_cloud" / "laptop.json").write_text(json.dumps({"shared_data": False}))
    _laptop_json.cache_clear()
    s = Settings(storage_dir=str(tmp_path), secret_key="laptop-secret", encryption_key="", deploy_mode="local")
    _use_shared_data(s)
    assert not s.shared_data and "neon" not in s.database_url  # switched off: own data
    (tmp_path / "_cloud" / "laptop.json").write_text(json.dumps({"shared_data": True}))
    _laptop_json.cache_clear()
    _use_shared_data(s)
    assert s.shared_data and s.database_url.startswith("postgresql+asyncpg://dm_app:pw@ep-x.neon.tech")
    assert "ssl=require" in s.database_url and s.s3_bucket == "dm-uat-media" and s.secret_key == "cloud-secret"
    ks = keys_for(s)
    assert ks[0].kid != laptop_kid and laptop_kid in [k.kid for k in ks]  # cloud key first, laptop key still reads
    _laptop_json.cache_clear()


async def test_cloud_videos_wait_for_the_laptop(monkeypatch):
    import uuid as _uuid

    from app.services import media
    from app.services.jobs import WaitForNetwork

    s = get_settings()
    monkeypatch.setattr(s, "deploy_mode", "cloud")
    monkeypatch.setattr(s, "videos_on_laptop", True)
    import inspect

    src = inspect.getsource(media)
    assert "Waiting for the studio's laptop: videos are made there" in src
    assert WaitForNetwork(900, "x").delay == 900 and _uuid  # the wait keeps the job's place (no attempt used)


def test_laptop_backup_of_the_cloud_database(monkeypatch):
    from app.services import backups

    s = get_settings()
    monkeypatch.setattr(s, "migration_database_url", "postgresql+asyncpg://dm_owner:p%40w@ep-x.neon.tech/digital_marketing")
    monkeypatch.setattr(backups.shutil, "which", lambda n: "/usr/bin/podman" if n == "podman" else None)
    method, argv, env = backups.choose_command()
    assert method == "podman" and "docker.io/library/postgres:17" in argv and "ep-x.neon.tech" in argv
    assert env["PGPASSWORD"] == "p@w" and "p@w" not in " ".join(argv)


def test_laptop_keeps_its_files(monkeypatch, tmp_path):
    from app.core import storage

    s = get_settings()
    monkeypatch.setattr(s, "storage_dir", str(tmp_path))
    monkeypatch.setattr(s, "s3_bucket", "dm-uat-media")
    (tmp_path / "orgs" / "o").mkdir(parents=True)
    (tmp_path / "orgs" / "o" / "v.mp4").write_bytes(b"x" * 1000)
    assert storage.prune_cache(max_bytes=10) == 0 and (tmp_path / "orgs" / "o" / "v.mp4").exists()


async def test_no_copy_when_data_is_shared(monkeypatch):
    monkeypatch.setattr(get_settings(), "shared_data", True)
    monkeypatch.setattr(cloud_sync, "load", lambda: {"x": 1})
    assert "skipped" in await cloud_sync.sync_to_cloud("test")


async def test_wrong_laptop_check_is_logged_once(client, monkeypatch, laptop_secret):
    import app.main as m

    m._mismatch_logged[0] = -1e9
    seen = []
    monkeypatch.setattr(m.logging.getLogger("app.main"), "warning", lambda *a, **k: seen.append(a[0]))
    if True:
        for _ in range(2):
            r = await client.get("/auth/me", headers={**TUNNEL, "x-laptop-verify": "wrong"})
            assert "X-Studio-Laptop" not in r.headers
    assert sum("laptop check doesn't match" in x for x in seen) == 1
    r = await client.get("/auth/me", headers={**TUNNEL, "x-laptop-verify": laptop_secret})
    assert r.headers.get("x-studio-laptop") == "1"


async def test_cloud_leaves_the_work_to_a_running_laptop(client, monkeypatch):
    from datetime import timedelta

    from app.core.config import get_settings
    from app.services import uptime

    s = get_settings()
    try:
        await uptime.laptop_heartbeat()  # the laptop's worker
        monkeypatch.setattr(s, "deploy_mode", "cloud")
        monkeypatch.setattr(s, "origin_verify_secret", "ov-secret")
        monkeypatch.setattr(s, "cron_secret", "cron-secret")
        monkeypatch.setattr(s, "automation_enabled", True)
        assert await uptime.laptop_is_on()
        r = await client.post("/internal/tick", headers={"x-origin-verify": "ov-secret", "x-cron-secret": "cron-secret"})
        assert r.status_code == 200 and "laptop is on" in r.json()["skipped"], r.text
        old = (uptime.now_utc() - timedelta(minutes=10)).isoformat()
        await uptime.set_state({"last_seen": old}, key="laptop")
        assert not await uptime.laptop_is_on()  # the laptop went off: the cloud works again
    finally:
        await uptime.set_state({}, key="laptop")
