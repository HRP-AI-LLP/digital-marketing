"""Laptop = the main copy; the cloud (Cloud Run + Neon + R2) = a read-only copy refreshed once a day.

Everything runs on the laptop: the studio's API and jobs (videos, voices, posting). People who work elsewhere (Nishant)
open the usual address (uat-dm.hrpai.in): the Cloudflare Worker sends their requests through the tunnel to this
laptop. When the laptop is off, the Worker falls back to the cloud copy, which is read-only (READ_ONLY=true) and runs
no jobs (AUTOMATION_ENABLED=false), so nothing is ever done twice.

  python -m app.cli cloud-setup       once: Neon and R2 access (hidden prompts) + the Worker's laptop secret
  python -m app.cli back-to-laptop    once: copy the cloud's database and media files to this laptop (backs it up first)
  python -m app.cli sync-to-cloud     now: copy this laptop's database and new files to the cloud (also runs daily)
  python -m app.cli cloud-status      when the last copy ran and how it went

The access values are kept sealed (AES-256-GCM, ENCRYPTION_KEY) in storage/_cloud/sync.sealed; nothing secret is
printed or put on a command line (connection strings go to psql on stdin).
"""

from __future__ import annotations

import asyncio
import getpass
import json
import logging
import secrets
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path

from app.core.config import get_settings

log = logging.getLogger(__name__)

STATE_KEY = "cloud_sync"  # system_state on the laptop: the last copy to the cloud
COPY_KEY = "cloud_copy"  # system_state in the cloud copy: when it was made
# Not copied to R2: caches, backups, logs, updates, the finished-pieces cache (kept 3 days, rebuilt on demand).
SKIP_PARTS = {"backups", "logs", "cache", "tmp", "_updates", "_cloud", "stepcache"}
# pg_dump's script empties search_path; the statements added after the copy name plain tables, so put it back.
AFTER_COPY = "SET search_path = public, pg_catalog;\n"
PG_CLOUD_IMAGE = "docker.io/library/postgres:17"  # Neon runs PostgreSQL 17: its pg_dump reads it


class SyncError(RuntimeError):
    pass


# ------------------------------------------------------------------ sealed settings
def cloud_dir() -> Path:
    return Path(get_settings().storage_dir) / "_cloud"


def _sealed_path() -> Path:
    return cloud_dir() / "sync.sealed"


def _public_path() -> Path:
    return cloud_dir() / "laptop.json"  # not secret: the laptop's tunnel address, read by deploy.ps1


def load() -> dict | None:
    from app.core.crypto import open_sealed

    p = _sealed_path()
    if not p.exists():
        return None
    token = p.read_text().strip()
    try:
        # save() seals with the laptop's own key (_laptop_settings); with shared data the running settings carry the
        # cloud's key, which can't open it. Try the laptop's keys first, then the current ones.
        from app.core.crypto import open_sealed_with

        return json.loads(open_sealed_with(_laptop_settings(), token, "cloud-sync"))
    except Exception:  # noqa: BLE001
        pass
    try:
        return json.loads(open_sealed(token, "cloud-sync"))
    except (ValueError, OSError):
        log.warning("storage/_cloud/sync.sealed can't be opened with this ENCRYPTION_KEY")
        return None


def _laptop_settings():
    """This laptop's own settings from .env, without the shared cloud keys: files in storage/_cloud are sealed with
    its own key, so they open before (and whether or not) the cloud's keys are in use."""
    from app.core.config import Settings

    return Settings()


def save(cfg: dict) -> None:
    from app.core.crypto import seal_with

    cloud_dir().mkdir(parents=True, exist_ok=True)
    _sealed_path().write_text(seal_with(_laptop_settings(), json.dumps(cfg).encode(), "cloud-sync"))
    laptop_secret.cache_clear()


@lru_cache
def laptop_secret() -> str:
    """The Worker's X-Laptop-Verify value: from LAPTOP_VERIFY_SECRET, else from the sealed settings."""
    s = get_settings()
    if s.laptop_verify_secret:
        return s.laptop_verify_secret
    return (load() or {}).get("laptop_secret", "") if not s.cloud else ""


# ------------------------------------------------------------------ helpers
def _podman(args: list[str], stdin: str | None = None, check: bool = True, timeout: int = 3600,
            stdout=None) -> subprocess.CompletedProcess:
    kw = {"stdout": stdout} if stdout is not None else {"stdout": subprocess.PIPE}
    r = subprocess.run(["podman", *args], input=stdin, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout, **kw)
    if check and r.returncode != 0:
        raise SyncError(f"podman {args[0]} failed: {(r.stderr or r.stdout or '')[-1200:]}")
    return r


def ensure_podman() -> None:
    """The laptop's database runs in Podman: start the Podman machine and the database container when they're
    stopped (as start.ps1 does), so the copy commands work before the studio itself is started."""
    def ok(args: list[str]) -> bool:
        try:
            return subprocess.run(["podman", *args], capture_output=True, timeout=60).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    if not ok(["info"]):
        _say("    starting the Podman machine…")
        subprocess.run(["podman", "machine", "start"], capture_output=True, timeout=300)
        if not ok(["info"]):
            raise SyncError("Podman isn't running and couldn't be started: open Podman Desktop, start the machine, "
                            "and run this again.")
    container = _local_db()[0]
    r = subprocess.run(["podman", "inspect", "-f", "{{.State.Running}}", container], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60)
    if r.stdout.strip() != "true":
        _say(f"    starting the database container {container}…")
        if not ok(["start", container]):
            raise SyncError(f"The database container {container} couldn't be started: run start.ps1 once, then again.")
        user, db = _local_db()[1:]
        for _ in range(30):  # wait until Postgres accepts connections
            if ok(["exec", container, "pg_isready", "-U", user, "-d", db]):
                break
            time.sleep(2)


def _local_db() -> tuple[str, str, str]:
    from app.move_to_cloud import CONTAINER, local_db

    user, db = local_db()
    return CONTAINER, user, db


def _reset_sql() -> str:
    """Empties the public schema (tables, sequences, enum types, own functions): the same as move_to_cloud."""
    return """DO $$ DECLARE r record; BEGIN
  FOR r IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
    EXECUTE format('DROP TABLE IF EXISTS public.%I CASCADE', r.tablename); END LOOP;
  FOR r IN SELECT sequence_name FROM information_schema.sequences WHERE sequence_schema = 'public' LOOP
    EXECUTE format('DROP SEQUENCE IF EXISTS public.%I CASCADE', r.sequence_name); END LOOP;
  FOR r IN SELECT t.typname FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
           WHERE n.nspname = 'public' AND t.typtype = 'e' LOOP
    EXECUTE format('DROP TYPE IF EXISTS public.%I CASCADE', r.typname); END LOOP;
  FOR r IN SELECT p.oid::regprocedure AS sig FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
           LEFT JOIN pg_depend d ON d.objid = p.oid AND d.deptype = 'e'
           WHERE n.nspname = 'public' AND d.objid IS NULL LOOP
    EXECUTE 'DROP FUNCTION IF EXISTS ' || r.sig || ' CASCADE'; END LOOP;
END $$;
"""


def _grants_sql() -> str:
    """Access for the runtime role dm_app, when the server has it (the cloud always; the laptop maybe)."""
    from app.cli import grant_statements

    out = []
    for q in grant_statements():
        if q.lstrip().upper().startswith("DO "):
            out.append(q.rstrip(";") + ";")
        else:
            out.append("DO $g$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dm_app') THEN "
                       f"EXECUTE $q${q}$q$; END IF; END $g$;")
    return "\n".join(out) + "\n"


def _stamp_sql(key: str, value: dict) -> str:
    v = json.dumps(value).replace("'", "''")
    return (f"INSERT INTO system_state (key, value, updated_at) VALUES ('{key}', '{v}'::json, now()) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now();\n")


def _restore_in_container(container: str, target: str | None, body_cmd: str, pre: str, post: str,
                          local_user: str = "", local_db: str = "") -> None:
    """Builds one SQL script (reset + the copy + grants + stamp) inside the Postgres container, then runs it with
    psql in ONE transaction: if anything fails, the target stays exactly as it was. `target` is a connection string
    (passed on stdin, never on a command line); None = the laptop's own database."""
    _podman(["exec", "-i", container, "sh", "-c", "cat > /tmp/dm-sync-pre.sql"], stdin=pre)
    _podman(["exec", "-i", container, "sh", "-c", "cat > /tmp/dm-sync-post.sql"], stdin=post)
    r = _podman(["exec", container, "sh", "-c",
                 f"{body_cmd} > /tmp/dm-sync-body.sql && cat /tmp/dm-sync-pre.sql /tmp/dm-sync-body.sql "
                 "/tmp/dm-sync-post.sql > /tmp/dm-sync.sql && rm -f /tmp/dm-sync-body.sql"], check=False)
    if r.returncode != 0:
        _podman(["exec", container, "sh", "-c", "rm -f /tmp/dm-sync*"], check=False)
        raise SyncError("Couldn't prepare the copy: " + (r.stderr or "")[-800:])
    psql = "psql -X -q -v ON_ERROR_STOP=1 --single-transaction"
    if target:
        cmd = ['sh', '-c', f'read -r U; U=$(printf %s "$U" | tr -d "\\r"); {psql} -d "$U" -f /tmp/dm-sync.sql']
        r = _podman(["exec", "-i", container, *cmd], stdin=target + "\n", check=False)
    else:
        r = _podman(["exec", container, "sh", "-c", f"{psql} -U {local_user} -d {local_db} -f /tmp/dm-sync.sql"],
                    check=False)
    _podman(["exec", container, "sh", "-c", "rm -f /tmp/dm-sync* /tmp/dm-local.dump"], check=False)
    if r.returncode != 0:
        raise SyncError("The copy failed and was rolled back (nothing changed): " + (r.stderr or r.stdout or "")[-1200:])


def _s3(cfg: dict):
    import boto3
    from botocore.config import Config

    return boto3.client("s3", endpoint_url=f"https://{cfg['r2_account']}.r2.cloudflarestorage.com", region_name="auto",
                        aws_access_key_id=cfg["r2_key_id"], aws_secret_access_key=cfg["r2_secret"],
                        config=Config(retries={"max_attempts": 6, "mode": "standard"}, signature_version="s3v4",
                                      max_pool_connections=16))


def _skip(rel: Path) -> bool:
    return len(rel.parts) < 2 or rel.name.startswith(".") or any(p in SKIP_PARTS for p in rel.parts)


# ------------------------------------------------------------------ laptop -> cloud (daily)
def push_database(cfg: dict) -> dict:
    container, user, db = _local_db()
    _podman(["exec", container, "pg_dump", "-U", user, "-d", db, "-Fc", "--no-owner", "--no-privileges",
             "-f", "/tmp/dm-local.dump"])
    _podman(["exec", container, "sh", "-c",
             "pg_restore -l /tmp/dm-local.dump | grep -v -e 'COMMENT - EXTENSION' > /tmp/dm-local.list"])
    made = datetime.now(UTC).isoformat()
    _restore_in_container(
        container, cfg["neon_owner_url"],
        "pg_restore --no-owner --no-privileges -L /tmp/dm-local.list -f - /tmp/dm-local.dump",
        pre="SET client_min_messages = warning;\n" + _reset_sql(),
        post=AFTER_COPY + _grants_sql() + _stamp_sql(COPY_KEY, {"made_at": made, "from": "laptop"}))
    _podman(["exec", container, "rm", "-f", "/tmp/dm-local.list"], check=False)
    return {"made_at": made}


def push_files(cfg: dict, since: datetime | None) -> dict:
    """New and changed media files to R2. After the first full copy only files changed since the last copy are
    looked at, so a daily run lists nothing in the bucket (fewer R2 operations)."""
    from app.core.storage import guess_mime

    root = Path(get_settings().storage_dir)
    cutoff = (since - timedelta(hours=2)).timestamp() if since else 0
    files = [p for p in root.rglob("*") if p.is_file() and not _skip(p.relative_to(root)) and p.stat().st_mtime >= cutoff]
    s3 = _s3(cfg)
    have: dict[str, int] = {}
    if not since:
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=cfg["r2_bucket"]):
            for o in page.get("Contents", []) or []:
                have[o["Key"]] = o["Size"]
    todo = [p for p in files if have.get(p.relative_to(root).as_posix()) != p.stat().st_size]
    sent = {"files": 0, "bytes": 0, "errors": 0}

    def put(p: Path) -> None:
        key = p.relative_to(root).as_posix()
        try:
            s3.upload_file(str(p), cfg["r2_bucket"], key, ExtraArgs={"ContentType": guess_mime(key)})
            sent["files"] += 1
            sent["bytes"] += p.stat().st_size
        except Exception as e:  # noqa: BLE001
            sent["errors"] += 1
            log.warning("couldn't upload %s: %s", key, str(e)[:200])

    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(8) as ex:
        list(ex.map(put, todo))
    return sent


async def _state() -> dict:
    from sqlalchemy import text

    from app.core.db import platform_session

    async with platform_session() as s:
        v = (await s.execute(text("SELECT value FROM system_state WHERE key = :k"), {"k": STATE_KEY})).scalar()
    return dict(v or {})


async def _set_state(value: dict) -> None:
    from sqlalchemy import text

    from app.core.db import platform_session

    async with platform_session() as s:
        await s.execute(text(
            "INSERT INTO system_state (key, value, updated_at) VALUES (:k, CAST(:v AS json), now()) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()"),
            {"k": STATE_KEY, "v": json.dumps(value)})
        await s.commit()


_running = asyncio.Lock()


async def sync_to_cloud(reason: str = "daily") -> dict:
    """One copy laptop -> cloud: the whole database (one transaction) and the new files. Safe to call any time:
    a second call while one runs waits for it and does nothing."""
    cfg = load()
    if not cfg:
        raise SyncError("Not set up yet: run python -m app.cli cloud-setup on the laptop.")
    if get_settings().cloud:
        raise SyncError("This runs on the laptop only.")
    if get_settings().shared_data:
        return {"skipped": "the laptop works on the cloud's own database and files: nothing to copy"}
    if _running.locked():
        return {"skipped": "a copy is already running"}
    async with _running:
        await asyncio.to_thread(ensure_podman)
        st = await _state()
        t0 = time.monotonic()
        st.update({"last_try": datetime.now(UTC).isoformat(), "reason": reason})
        try:
            since = datetime.fromisoformat(st["files_ok"]) if st.get("files_ok") else None
            started = datetime.now(UTC)
            files = await asyncio.to_thread(push_files, cfg, since)
            if not files["errors"]:
                st["files_ok"] = started.isoformat()
            db = await asyncio.to_thread(push_database, cfg)
            st.update({"last_ok": db["made_at"], "last_error": None, "files": files,
                       "seconds": round(time.monotonic() - t0)})
        except Exception as e:  # noqa: BLE001
            st.update({"last_error": str(e)[:1500], "seconds": round(time.monotonic() - t0)})
            await _set_state(st)
            raise
        await _set_state(st)
        return st


def due(st: dict, now: datetime | None = None) -> bool:
    """Once per local day, from cloud_sync_hour on (a laptop that was off at that hour copies when it's back).
    After a failure it tries again 2 hours later, not every half hour."""
    now = (now or datetime.now(UTC)).astimezone()
    if now.hour < get_settings().cloud_sync_hour:
        return False
    if st.get("last_error") and st.get("last_try") and \
            datetime.fromisoformat(st["last_try"]) > now.astimezone(UTC) - timedelta(hours=2):
        return False
    if not st.get("last_ok"):
        return True
    return datetime.fromisoformat(st["last_ok"]).astimezone(now.tzinfo).date() < now.date()


# ------------------------------------------------------------------ cloud -> laptop (once)
def backup_local() -> Path:
    container, user, db = _local_db()
    out = Path(get_settings().storage_dir) / "backups"
    out.mkdir(parents=True, exist_ok=True)
    dest = out / f"before-back-to-laptop-{datetime.now().strftime('%Y%m%d-%H%M')}.dump"
    with dest.open("wb") as f:
        r = subprocess.run(["podman", "exec", container, "pg_dump", "-U", user, "-d", db, "-Fc"], stdout=f,
                           stderr=subprocess.PIPE, timeout=3600)
    if r.returncode != 0:
        raise SyncError("Couldn't back up the laptop's database first: " + r.stderr.decode()[-800:])
    return dest


def pull_database(cfg: dict) -> None:
    """Neon -> the laptop's database, in one transaction. Neon runs PostgreSQL 17, so its dump is taken with a
    PostgreSQL 17 client (a throwaway container) as plain SQL, minus the one setting PostgreSQL 16 doesn't know."""
    container, user, db = _local_db()
    tmp = cloud_dir() / "neon.sql"
    cloud_dir().mkdir(parents=True, exist_ok=True)
    try:
        with tmp.open("w", encoding="utf-8") as f:
            _podman(["run", "--rm", "-i", PG_CLOUD_IMAGE, "bash", "-c",
                     'set -o pipefail; read -r U; U=$(printf %s "$U" | tr -d "\\r"); pg_dump -d "$U" -Fp --no-owner --no-privileges '
                     '--extension=vector | grep -v -e "^SET transaction_timeout" -e "^COMMENT ON EXTENSION" -e "^.restrict " -e "^.unrestrict "'],
                    stdin=cfg["neon_owner_url"] + "\n", stdout=f, timeout=3600)
        if tmp.stat().st_size < 1000:
            raise SyncError("The cloud database dump came back empty.")
        _podman(["cp", str(tmp), f"{container}:/tmp/dm-neon.sql"])
        _restore_in_container(container, None, "cat /tmp/dm-neon.sql",
                              pre="SET client_min_messages = warning;\n" + _reset_sql(),
                              post=AFTER_COPY + _grants_sql() + f"DELETE FROM system_state WHERE key = '{COPY_KEY}';\n",
                              local_user=user, local_db=db)
    finally:
        tmp.unlink(missing_ok=True)
        _podman(["exec", container, "rm", "-f", "/tmp/dm-neon.sql"], check=False)


def pull_files(cfg: dict) -> dict:
    root = Path(get_settings().storage_dir)
    s3 = _s3(cfg)
    got = {"files": 0, "bytes": 0, "errors": 0}
    todo = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=cfg["r2_bucket"]):
        for o in page.get("Contents", []) or []:
            rel = Path(o["Key"])
            if rel.is_absolute() or ".." in rel.parts or _skip(rel):
                continue
            dest = root / rel
            if not dest.exists() or dest.stat().st_size != o["Size"]:
                todo.append((o["Key"], dest, o["Size"]))

    def get(item) -> None:
        key, dest, size = item
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            s3.download_file(cfg["r2_bucket"], key, str(dest))
            got["files"] += 1
            got["bytes"] += size
            if got["files"] % 200 == 0:
                _say(f"    {got['files']:,}/{len(todo):,} files, {got['bytes'] / 1e9:.2f} GB")
        except Exception as e:  # noqa: BLE001
            got["errors"] += 1
            log.warning("couldn't download %s: %s", key, str(e)[:200])

    from concurrent.futures import ThreadPoolExecutor

    _say(f"    {len(todo):,} files to download")
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(get, todo))
    return got


async def decrypts_ok() -> tuple[int, int]:
    """(readable, total) of a sample of sealed values: the laptop must use the same ENCRYPTION_KEY as the cloud."""
    from sqlalchemy import text

    from app.core.crypto import open_sealed
    from app.core.db import platform_session

    ok = total = 0
    async with platform_session() as s:
        for q in ("SELECT tokens_enc FROM social_accounts WHERE tokens_enc IS NOT NULL LIMIT 20",
                  "SELECT secrets_enc FROM organizations WHERE secrets_enc IS NOT NULL LIMIT 20"):
            try:
                rows = (await s.execute(text(q))).scalars().all()
            except Exception:  # noqa: BLE001
                await s.rollback()
                continue
            for v in rows:
                if not str(v).startswith("v2."):
                    continue
                total += 1
                try:
                    open_sealed(v)
                    ok += 1
                except ValueError:
                    pass
    return ok, total


# ------------------------------------------------------------------ commands
def _say(msg: str = "") -> None:
    print(msg, flush=True)


def setup_main(worker_only: bool = False) -> None:
    from app.move_to_cloud import libpq_url

    s = get_settings()
    cfg = load() or {}
    if not worker_only:
        _say(__doc__)
        _say("\n==> Neon (the cloud database)")
        _say("    Neon console → project dm-uat → Connect → role dm_owner, database digital_marketing, Connection")
        _say("    pooling OFF → copy the connection string. Press Enter to keep the one saved before.")
        raw = getpass.getpass("    Paste it here (hidden): ").strip()
        if raw:
            cfg["neon_owner_url"] = libpq_url(raw)
        _say("\n==> Cloudflare R2 (the cloud's media files)")
        cfg["r2_account"] = input(f"    Cloudflare account ID [{cfg.get('r2_account', '')}]: ").strip() or cfg.get("r2_account", "")
        cfg["r2_bucket"] = input(f"    Bucket [{cfg.get('r2_bucket', 'dm-uat-media')}]: ").strip() or cfg.get("r2_bucket", "dm-uat-media")
        kid = getpass.getpass("    R2 Access Key ID (hidden, Enter = keep): ").strip()
        sk = getpass.getpass("    R2 Secret Access Key (hidden, Enter = keep): ").strip()
        if kid:
            cfg["r2_key_id"] = kid
        if sk:
            cfg["r2_secret"] = sk
        missing = [k for k in ("neon_owner_url", "r2_account", "r2_bucket", "r2_key_id", "r2_secret") if not cfg.get(k)]
        if missing:
            raise SystemExit("Missing: " + ", ".join(missing) + ". Nothing was saved.")
    cfg.setdefault("laptop_secret", secrets.token_urlsafe(36))
    origin = (s.public_base_url or "").rstrip("/").removesuffix("/api/v1")
    if not origin:
        raise SystemExit("PUBLIC_BASE_URL (the laptop's tunnel address, e.g. https://studio.hrpai.in) isn't set in .env.")
    old_site = ""
    try:
        old_site = json.loads(_public_path().read_text()).get("site_url", "")
    except (OSError, ValueError):
        pass
    site = old_site or "https://uat-dm.hrpai.in"
    if not worker_only:
        site = (input(f"\n    The studio's website [{site}]: ").strip() or site).rstrip("/")
    save(cfg)
    _public_path().write_text(json.dumps({"laptop_origin": origin, "site_url": site}, indent=1))
    from app.core.config import _laptop_json

    _laptop_json.cache_clear()
    _say(f"\n    Saved (sealed) in {_sealed_path()}")

    _say("\n==> Telling the website (Cloudflare Worker) to send the studio's requests to this laptop")
    frontend = Path(__file__).resolve().parents[2] / "frontend"
    for env in ("uat",):
        r = subprocess.run(["npx", "--yes", "wrangler@4", "secret", "put", "LAPTOP_VERIFY_SECRET", "--env", env],
                           input=cfg["laptop_secret"] + "\n", capture_output=True, text=True, encoding="utf-8",
                           errors="replace", cwd=frontend, shell=True)
        _say(f"    {env}: {'done' if r.returncode == 0 else 'not done: ' + (r.stderr or r.stdout)[-400:]}")
    _say(f"    Then deploy the website once (.\\deploy.ps1 -SkipBackend): it points the Worker at {origin}.")
    _say("    Restart the studio (stop.ps1, start.ps1) so it answers the website's requests.")


def back_to_laptop_main() -> None:
    cfg = load()
    if not cfg:
        raise SystemExit("Run python -m app.cli cloud-setup first.")
    if get_settings().shared_data:
        raise SystemExit("The laptop already works on the cloud's database and files (use-cloud-data): nothing to copy.")
    _say("This replaces the laptop's database with the cloud's (UAT) and downloads the media files the laptop lacks.")
    _say("The laptop's current database is backed up first (storage/backups).")
    if input("Type PULL to start: ").strip() != "PULL":
        raise SystemExit("Nothing was changed.")
    _say("\n==> Podman (the laptop's database)")
    ensure_podman()
    _say("\n==> Backing up the laptop's database")
    _say(f"    {backup_local()}")
    _say("\n==> Copying the cloud database to the laptop (one transaction)")
    pull_database(cfg)
    _say("    done")
    _say("\n==> Database version")
    r = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=Path(__file__).resolve().parents[1],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    _say("    up to date" if r.returncode == 0 else "    [!] alembic: " + (r.stderr or r.stdout)[-600:])
    _say("\n==> Media files from R2 (only the ones the laptop lacks)")
    got = pull_files(cfg)
    _say(f"    {got['files']:,} files, {got['bytes'] / 1e9:.2f} GB" + (f", {got['errors']} failed (run again)" if got["errors"] else ""))
    ok, total = asyncio.run(decrypts_ok())
    if total and ok < total:
        _say(f"\n[!] Only {ok} of {total} saved connections can be read with this laptop's ENCRYPTION_KEY.")
        _say("    Put the cloud's key in .env (ENCRYPTION_KEY, from Secret Manager dm-uat-encryption-key), or reconnect those accounts.")
    _say("\nDone. Set AUTOMATION_ENABLED=true in .env and run start.ps1: this laptop now runs everything.")


def sync_main() -> None:
    st = asyncio.run(sync_to_cloud("by hand"))
    _say(json.dumps(st, indent=1, default=str))


def status_main() -> None:
    st = asyncio.run(_state())
    _say(json.dumps({"set_up": bool(load()), **st}, indent=1, default=str))


# ------------------------------------------------------------------ one shared copy (laptop and cloud)
SECRETS = {  # Secret Manager name (dm-<env>-...) -> key in shared.sealed
    "database-url": "database_url", "migrator-url": "migration_database_url", "secret-key": "secret_key",
    "encryption-key": "encryption_key", "r2-access-key-id": "s3_access_key_id",
    "r2-secret-access-key": "s3_secret_access_key",
}


def _shared_path() -> Path:
    return cloud_dir() / "shared.sealed"


def _set_public(**values) -> None:
    try:
        info = json.loads(_public_path().read_text())
    except (OSError, ValueError):
        info = {}
    info.update(values)
    cloud_dir().mkdir(parents=True, exist_ok=True)
    _public_path().write_text(json.dumps(info, indent=1))
    from app.core.config import _laptop_json

    _laptop_json.cache_clear()


def _from_secret_manager(env: str) -> dict:
    from app.move_to_cloud import gcloud

    gc = gcloud()
    out: dict = {}
    if not gc:
        return out
    for name, key in SECRETS.items():
        r = subprocess.run([gc, "secrets", "versions", "access", "latest", "--secret", f"dm-{env}-{name}",
                            "--project", "hrp-digital-marketing"], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", shell=sys.platform == "win32")
        if r.returncode == 0 and r.stdout.strip():
            out[key] = r.stdout.strip()
    return out


async def _check_shared(d: dict) -> tuple[int, int, int]:
    """(users, readable, total sealed values) in the cloud database, read with the cloud's key."""
    from types import SimpleNamespace

    from app.core.crypto import keys_for
    from app.move_to_cloud import sql

    rows = await sql(d["database_url"], ["SELECT count(*) AS n FROM users"])
    users = rows[0][0]["n"]
    sample = await sql(d["migration_database_url"], [
        "SELECT tokens_enc AS v FROM social_accounts WHERE tokens_enc LIKE 'v2.%' LIMIT 20"])
    keys = keys_for(SimpleNamespace(encryption_key=d.get("encryption_key", ""), secret_key=d.get("secret_key", ""),
                                    encryption_keys_old=""))
    ok = 0
    for r in sample[0]:
        _, kid, body = r["v"].split(".", 2)
        import base64

        blob = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        for k in keys:
            try:
                k.gcm.decrypt(blob[:12], blob[12:], None)
                ok += 1
                break
            except Exception:  # noqa: BLE001
                continue
    return users, ok, len(sample[0])


def use_cloud_data_main(off: bool = False, env: str = "uat") -> None:
    """Laptop and cloud on one copy: the laptop uses the cloud's database (Neon), media bucket (R2) and keys."""
    if off:
        _set_public(shared_data=False)
        _say("The laptop uses its own database and files again (restart the studio). Nothing was deleted.")
        return
    cfg = load()
    if not cfg:
        raise SystemExit("Run python -m app.cli cloud-setup first.")
    _say("The laptop will work on the cloud's database (Neon) and media files (R2): laptop and cloud share one copy,")
    _say("so whatever is made in the cloud while the laptop is off is there when it's back, and the other way round.")
    _say("\n==> Reading the cloud's settings from Google Secret Manager (gcloud)")
    d = _from_secret_manager(env)
    d.setdefault("migration_database_url", cfg.get("neon_owner_url", ""))
    d.setdefault("s3_access_key_id", cfg.get("r2_key_id", ""))
    d.setdefault("s3_secret_access_key", cfg.get("r2_secret", ""))
    for key, label in (("database_url", f"dm-{env}-database-url (the dm_app connection string)"),
                       ("secret_key", f"dm-{env}-secret-key"), ("encryption_key", f"dm-{env}-encryption-key")):
        if not d.get(key):
            d[key] = getpass.getpass(f"    {label} (hidden): ").strip()
    missing = [k for k in ("database_url", "migration_database_url", "secret_key", "encryption_key",
                           "s3_access_key_id", "s3_secret_access_key") if not d.get(k)]
    if missing:
        raise SystemExit("Missing: " + ", ".join(missing) + ". Nothing was changed.")
    d.update(s3_endpoint=f"https://{cfg['r2_account']}.r2.cloudflarestorage.com", s3_bucket=cfg["r2_bucket"])
    _say("    got them")
    _say("\n==> Checking the cloud database with them")
    users, ok, total = asyncio.run(_check_shared(d))
    _say(f"    {users} users; {ok} of {total} saved connections readable")
    if total and ok < total:
        raise SystemExit("The cloud's key doesn't open its saved connections. Nothing was changed.")
    from app.core.crypto import seal_with

    _shared_path().write_text(seal_with(_laptop_settings(), json.dumps(d).encode(), "cloud-shared"))
    _set_public(shared_data=True)
    _say("\nDone. Restart the studio (.\\stop.ps1, .\\start.ps1): it now works on the cloud's data.")
    _say("The daily copy is no longer needed and stops by itself. To go back: python -m app.cli use-cloud-data off")
