from functools import lru_cache
from pathlib import Path

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def asyncpg_url(url: str) -> str:
    """Accept a plain libpq URL (postgresql://…?sslmode=require&channel_binding=require) and turn it into
    the SQLAlchemy asyncpg form (postgresql+asyncpg://…?ssl=require)."""
    url = (url or "").strip()
    if not url:
        return url
    parts = urlsplit(url)
    scheme = parts.scheme
    if scheme in ("postgres", "postgresql"):
        scheme = "postgresql+asyncpg"
    q = []
    for k, v in parse_qsl(parts.query, keep_blank_values=True):
        if k == "sslmode":
            q.append(("ssl", "require" if v in ("require", "verify-ca", "verify-full", "prefer") else v))
        elif k in ("channel_binding", "options", "application_name") and scheme == "postgresql+asyncpg":
            continue
        else:
            q.append((k, v))
    return urlunsplit((scheme, parts.netloc, parts.path, urlencode(q), parts.fragment))

ROOT_DIR = Path(__file__).resolve().parents[3]  # .../Digital Marketing


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT_DIR / ".env"), env_file_encoding="utf-8", extra="ignore"
    )

    app_name: str = "HRP Digital Marketing Studio"
    environment: str = "local"

    # App connects as a NON-superuser role so PostgreSQL row-level security is enforced.
    database_url: str = "postgresql+asyncpg://dm_app:dm_app@localhost:5433/digital_marketing"
    # Migrations run as the schema owner.
    migration_database_url: str = (
        "postgresql+asyncpg://dm_owner:dm_owner@localhost:5433/digital_marketing"
    )

    db_null_pool: bool = False  # tests: no pooled connections across event loops
    db_pool_size: int = 5

    @field_validator("database_url", "migration_database_url")
    @classmethod
    def _asyncpg(cls, v: str) -> str:
        return asyncpg_url(v)

    secret_key: str = "change-me"
    encryption_key: str = ""  # optional Fernet key; derived from SECRET_KEY when empty
    encryption_keys_old: str = ""  # earlier ENCRYPTION_KEYs during a rotation (comma separated, read only)
    access_token_minutes: int = 30
    refresh_token_days: int = 30
    single_session: bool = True  # a new sign-in signs the same user out everywhere else

    platform_admin_email: str = "admin@hrpai.in"
    platform_admin_name: str = "Prashant"
    platform_admin_password: str = ""  # used only on first boot

    bootstrap_org: bool = True  # empty database: also create the first tenant (off in production: admin only)
    default_org_name: str = "HRP AI LLP"
    default_org_slug: str = "hrp-ai"
    default_timezone: str = "Asia/Kolkata"

    cors_origins: str = "http://localhost:5180,http://127.0.0.1:5180"

    api_port: int = 8600
    web_port: int = 5180
    # Where people sign in to the studio (put in welcome emails). Defaults to http://localhost:<web_port>.
    app_url: str = ""
    # Public HTTPS address that external services can reach (a Cloudflare Tunnel, e.g. https://studio.hrpai.in).
    # Only OAuth callbacks and signed media links are served through it; everything else is refused.
    public_base_url: str = ""
    # SanchalanOS (HRP CRM) base URL — the showcase products are pulled from its public API.
    sanchalan_base_url: str = "https://sanchalan.hrpai.in"
    # Sign-in callbacks that must use the public HTTPS address (Meta refuses http://localhost once an app is Live).
    # Google, LinkedIn and Reddit accept http://localhost, so they keep using it. X and Canva refuse "localhost"
    # callbacks (TikTok needs HTTPS too: add "tiktok" here if you switch it back on). Use "*" for all.
    oauth_https_providers: str = "meta,threads,pinterest,x,canva"
    # Platforms switched off for this studio (comma separated). TikTok is banned in India, so it is off by default:
    # it isn't offered for new accounts, posts or media, but existing accounts keep working. Set to "" to turn it on.
    disabled_platforms: str = "tiktok"
    storage_dir: str = str(ROOT_DIR / "storage")
    crawl_max_pages: int = 150
    worker_in_process: bool = False  # run the job worker inside the API process
    # Tasks the worker runs at once besides publishing (0 = 6 on the laptop, 3 in the cloud). A video waiting for its
    # turn gives its slot back, so this is about text posts, checks and analyses running beside the videos.
    worker_concurrency: int = 0
    heavy_slots: int = 0  # videos rendered at once (0 = 2 on the laptop, 1 in the cloud); HEAVY_SLOTS env wins
    # Laptop: encode videos on the NVIDIA graphics card (NVENC) when it works: auto | off. The cloud never does.
    gpu_encoding: str = "off"  # "auto" tries NVENC; off by default: it sometimes stalls on Windows and encoding is a small share
    keep_awake: bool = True
    voice_check: bool = True
    link_check: bool = True  # open every link in a post before publishing; dead links hold the post  # laptop: listen to each voice-over (faster-whisper) and compare it with the script  # laptop: Windows doesn't sleep while tasks are queued or running
    # Job kinds this machine doesn't take (comma separated, e.g. "post.generate" on a machine without a GPU), or the
    # only kinds it takes. Other machines on the same database take the rest (see "Extra machines" in the README).
    worker_skip_kinds: str = ""
    worker_only_kinds: str = ""
    playwright_chromium_path: str = ""  # optional explicit Chromium path for media rendering
    # Webhooks: allow http://localhost / 127.0.0.1 addresses (for testing a local n8n). Private and internal
    # addresses are always refused.
    webhooks_allow_localhost: bool = False
    # API tokens: let requests that carry an API token (Authorization: Bearer hrp_...) through the public tunnel,
    # so cloud tools (Zapier, Make) can drive the studio. Off by default: only the local network can use tokens.
    api_tokens_via_tunnel: bool = False

    # ---- cloud (UAT / production on Cloudflare + Cloud Run + Neon Postgres + R2). Locally all of these stay empty.
    # "cloud": no tunnel guard (requests come through the Cloudflare Worker, which adds X-Origin-Verify), jobs run on
    # the scheduler's /internal/tick calls instead of a long-running worker, and laptop-only features are off.
    deploy_mode: str = "local"  # local | cloud
    origin_verify_secret: str = ""  # shared with the Worker; requests without it are refused in the cloud
    cron_secret: str = ""  # header X-Cron-Secret on POST /api/v1/internal/tick
    tick_seconds: int = 50  # how long one tick keeps claiming new jobs
    # The regular Cloud Scheduler tick (deploy.yml: hourly in the day, none at night) runs the routine work. Scheduled
    # posts and work queued in the app don't wait for it: they book their own exact-time wake-up (services/wake.py).
    # Every tick wakes the database, and Neon bills every hour it is awake, so this is kept rare on purpose.
    tick_every_minutes: int = 60
    tick_max_gap_minutes: int = 0  # longest silence between ticks (the night); 0 = tick_every_minutes
    # WAKE_MODE (cloud): "daily" = the app wakes on its own once a day (the Cloud Scheduler run), does everything due
    # (plans and writes posts, publishes everything planned for the next 24 hours, syncs inbox and metrics) and then
    # sleeps; otherwise it runs only while someone uses it. "exact" = hourly ticks plus a wake-up at each post's time.
    # "manual" = like daily, but the daily Cloud Scheduler job is paused: nothing runs unless someone uses the app.
    wake_mode: str = "exact"
    # Demo sign-ins (comma-separated emails): password only, read-only, every module, problems hidden (core/demo.py)
    demo_emails: str = "demo@hrpai.in"
    # daily/manual: housekeeping (cleanup of old webhook deliveries and temp files, AI model / price list refresh)
    # is off unless this is true. Turned off, not removed.
    cloud_housekeeping: bool = False
    daily_run_time: str = "10:07"  # HH:MM local (org time zone): when the daily run happens; every post is planned for it
    cloud_video_max_side: int = 1280  # cloud: render videos with the long side capped (0 = full size)
    daily_run_minutes: int = 25  # one daily-run request (Cloud Scheduler / Cloud Tasks allow 30 minutes)
    daily_run_max_minutes: int = 120  # the whole daily run, continuations included
    tasks_queue: str = ""  # Cloud Tasks queue for exact-time wake-ups (cloud); empty = regular ticks only
    tick_url: str = ""  # optional: this service's URL for wake-ups (default: worked out from Cloud Run)
    gcp_project: str = ""
    gcp_region: str = ""
    # S3-compatible storage for media (Cloudflare R2). When set, the local folder becomes a cache.
    s3_endpoint: str = ""
    s3_bucket: str = ""
    s3_region: str = "auto"
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    # Stops every automatic action (posting, replies, metrics, crawls) on this copy of the app. Set to false on the
    # laptop once the cloud environment has taken over, so the same accounts are never driven twice.
    automation_enabled: bool = True
    cloud_nightly_backup: bool = False  # cloud: nightly pg_dump to R2 (off for now; Back up now still works)
    # ---- laptop = the main copy, the cloud = a read-only copy refreshed once a day (app/cloud_sync.py).
    # READ_ONLY (cloud): refuse every change except signing in; the banner says the laptop is off. Nothing is removed.
    read_only: bool = False
    # Laptop: the secret the Cloudflare Worker adds (X-Laptop-Verify) when it sends the studio's requests through the
    # tunnel to this laptop. Usually kept sealed in storage/_cloud by "python -m app.cli cloud-setup" instead.
    laptop_verify_secret: str = ""
    cloud_sync_hour: int = 3  # laptop local time: the daily copy to the cloud runs once a day from this hour on
    # Cloud: videos are made only on the laptop (its GPU); in the cloud a video waits in the queue until the laptop
    # is back. Posts, pictures and everything else still work in the cloud.
    videos_on_laptop: bool = True
    # Laptop: true once "python -m app.cli use-cloud-data" was run: the laptop works on the cloud's database (Neon)
    # and files (R2), so laptop and cloud share one copy of everything (set from storage/_cloud, not .env).
    shared_data: bool = False
    # Laptop as the main copy: the studio's website (e.g. https://uat-dm.hrpai.in), used for sign-in callbacks and
    # links instead of localhost, so people working elsewhere get working links. Defaults to storage/_cloud/laptop.json.
    site_url: str = ""

    @property
    def laptop_site(self) -> str:
        """The website that fronts this laptop (laptop = main copy), or "" (cloud, or not set up)."""
        if self.cloud:
            return ""
        if self.site_url:
            return self.site_url.rstrip("/")
        return _laptop_json(self.storage_dir).get("site_url", "").rstrip("/")

    @property
    def daily(self) -> bool:
        """Daily or manual: no exact-time wake-ups, no hourly ticks (see WAKE_MODE)."""
        return self.wake_mode in ("daily", "manual")

    @property
    def cloud(self) -> bool:
        return self.deploy_mode.strip().lower() == "cloud"

    @property
    def api_base_url(self) -> str:
        if self.cloud and self.public_base_url:
            return self.public_base_url.rstrip("/").removesuffix("/api/v1")
        return self.laptop_site or f"http://localhost:{self.api_port}"

    @property
    def web_base_url(self) -> str:
        if self.cloud and (self.app_url or self.public_base_url):
            return (self.app_url or self.public_base_url).rstrip("/")
        return self.laptop_site or f"http://localhost:{self.web_port}"

    @property
    def sign_in_url(self) -> str:
        return (self.app_url or self.web_base_url).rstrip("/")

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def _laptop_json(storage_dir: str) -> dict:
    import json

    try:
        return json.loads((Path(storage_dir) / "_cloud" / "laptop.json").read_text())
    except (OSError, ValueError):
        return {}


def _use_shared_data(s: Settings) -> None:
    """Laptop with shared data (storage/_cloud/laptop.json "shared_data": true): use the cloud's database, media
    bucket and keys, kept sealed in storage/_cloud/shared.sealed (sealed with this laptop's own key)."""
    import json
    import logging

    if s.cloud or not _laptop_json(s.storage_dir).get("shared_data"):
        return
    try:
        from app.core.crypto import current_key_text, open_sealed_with

        token = (Path(s.storage_dir) / "_cloud" / "shared.sealed").read_text().strip()
        d = json.loads(open_sealed_with(s, token, "cloud-shared"))
    except Exception as e:  # noqa: BLE001
        logging.getLogger(__name__).warning("shared cloud data is switched on but can't be opened: %s", e)
        return
    laptop_key = current_key_text(s)
    if d.get("encryption_key"):
        s.encryption_keys_old = ",".join(k for k in (laptop_key, s.encryption_keys_old) if k)
        s.encryption_key = d["encryption_key"]
    if d.get("secret_key"):
        s.secret_key = d["secret_key"]  # sign-ins made in the cloud stay valid on the laptop and the other way round
    s.database_url = asyncpg_url(d["database_url"])
    s.migration_database_url = asyncpg_url(d.get("migration_database_url") or d["database_url"])
    s.s3_endpoint, s.s3_bucket = d["s3_endpoint"], d["s3_bucket"]
    s.s3_access_key_id, s.s3_secret_access_key = d["s3_access_key_id"], d["s3_secret_access_key"]
    s.s3_region = "auto"
    s.shared_data = True


OPS_KEYS = {"heavy_slots": int, "worker_concurrency": int, "gpu_encoding": str, "voice_check": bool,
            "link_check": bool, "keep_awake": bool}


def _ops_overrides(s: Settings) -> None:
    """Laptop: a few tuning settings can be set in storage/_ops/settings.json (read at start-up) without editing
    .env, e.g. {"heavy_slots": 1}. Only the keys in OPS_KEYS; anything else is ignored."""
    import json

    if s.cloud:
        return
    try:
        data = json.loads((Path(s.storage_dir) / "_ops" / "settings.json").read_text())
    except (OSError, ValueError):
        return
    for k, typ in OPS_KEYS.items():
        if k in data:
            try:
                setattr(s, k, typ(data[k]))
            except (TypeError, ValueError):
                pass


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    _use_shared_data(s)
    _ops_overrides(s)
    return s
