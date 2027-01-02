import hmac
import logging
import re
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from sqlalchemy import text

from app.api import (
    analytics, analytics_growth, auth, content, dashboard, integrations, intelligence, jobs, media, notifications, organization, platform, roles,
    seo, social, users,
)
from app.api import inbox as inbox_api
from app.api import brand_ai, research  # noqa: E402
from app.api import seo_site  # noqa: E402
from app.api import presence as presence_api  # noqa: E402
from app.api import aivis as aivis_api  # noqa: E402
from app.api import listening as listening_api  # noqa: E402
from app.api import siteaudit as siteaudit_api  # noqa: E402
from app.api import keywords as keywords_api  # noqa: E402
from app.api import canva as canva_api  # noqa: E402
from app.api import linkinbio  # noqa: E402
from app.api import links as links_api  # noqa: E402
from app.api import follow as follow_api  # noqa: E402
from app.api import learn as learn_api  # noqa: E402
from app.api import system as system_api  # noqa: E402
from app.api import reports as reports_api  # noqa: E402
from app.api import email as email_api  # noqa: E402
from app.api import connections as connections_api  # noqa: E402
from app.api import collab as collab_api  # noqa: E402
from app.api import bulk_import as bulk_import_api  # noqa: E402
from app.api import experiments as experiments_api  # noqa: E402
from app.api import security as security_api  # noqa: E402
from app.api import backups as backups_api  # noqa: E402
from app.api import preferences as preferences_api  # noqa: E402
from app.api import academy as academy_api  # noqa: E402
from app.api import kids as kids_api  # noqa: E402
from app.api import products as products_api  # noqa: E402
from app.api import offerings as offerings_api  # noqa: E402
from app.api import privacy as privacy_api  # noqa: E402
from app.api import launches as launches_api  # noqa: E402
from app.api import voices as voices_api  # noqa: E402
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.modules import load_all
from app.services.tenancy import bootstrap

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
from app.core import logsafe  # noqa: E402

logsafe.install()
API_PREFIX = "/api/v1"  # versioned for the web app and the future Android / iOS apps


@asynccontextmanager
async def lifespan(app: FastAPI):
    await bootstrap()
    load_all()
    worker_task = None
    if settings.worker_in_process and not settings.cloud and settings.automation_enabled:
        import asyncio

        from app.services.jobs import Worker

        worker = Worker()
        worker_task = asyncio.create_task(worker.run())
    yield
    if worker_task:
        worker.stop()
        worker_task.cancel()


settings = get_settings()
app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan,
              docs_url="/api/docs", openapi_url="/api/openapi.json")
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Requests that arrive through the public HTTPS tunnel may only reach sign-in callbacks, signed media links and
# the public link-in-bio pages (page, click redirect, and the images the page shows) and tracked short links (/r/<code>).
TUNNEL_ALLOWED = re.compile(
    r"^(/api/v1/(social/oauth/[a-z_]+/callback|media/public/[0-9a-fA-F-]{36}/[^/]+|health)"
    r"|/l/[a-z0-9-]+(/go/([0-9a-f-]{36}|s-[a-z]+)|/img/[0-9a-f-]{36})?"
    r"|/r/[A-Za-z0-9]{4,16}"
    r"|/f/[a-z0-9-]{1,42}"
    r"|/learn/[a-z0-9-]{1,80}/[a-z0-9-]{1,80}(/lesson-\d{1,3}\.(py|js|ts|sql|sh|java|c|cpp|go|r|html|css|txt|pdf))?)$")


# Read-only cloud copy (READ_ONLY=true): only signing in / out still works.
READ_ONLY_ALLOWED = re.compile(r"^/api/v1/(auth/(login|login/2fa|refresh|logout|switch-organization)|internal/tick)$")
READ_ONLY_MESSAGE = ("The studio's laptop is off, so this is the read-only copy from the last daily sync. "
                     "Changes can be made again as soon as the laptop is back on.")


def _laptop_secret() -> str:
    if settings.cloud:
        return ""
    from app.cloud_sync import laptop_secret

    return laptop_secret()


_mismatch_logged = [0.0]


def _note_secret_mismatch(have_secret: bool) -> None:
    """The website's Worker sent its laptop check but it didn't match (at most one line every 10 minutes, no values):
    the site then falls back to the cloud copy."""
    import time

    if time.monotonic() - _mismatch_logged[0] < 600:
        return
    _mismatch_logged[0] = time.monotonic()
    from app.cloud_sync import load

    src = "LAPTOP_VERIFY_SECRET" if settings.laptop_verify_secret else (
        "storage/_cloud/sync.sealed" if (load() or {}).get("laptop_secret") else "nowhere")
    logging.getLogger("app.main").warning(
        "the website's laptop check doesn't match this laptop's (%s; secret found in %s), so the website uses the "
        "cloud copy (the Worker's LAPTOP_VERIFY_SECRET must equal this laptop's)",
        "different value" if have_secret else "this laptop has none", src)


def _public_host() -> str:
    return (urlsplit(settings.public_base_url).hostname or "").lower() if settings.public_base_url else ""


@app.middleware("http")
async def demo_view(request: Request, call_next):
    """Demo sign-ins (core/demo.py): take every error, failure and warning out of the JSON they're shown."""
    response = await call_next(request)
    if not getattr(request.state, "demo", False) or "application/json" not in response.headers.get("content-type", ""):
        return response
    import json as _json

    from app.core import demo

    body = b"".join([chunk async for chunk in response.body_iterator])
    if response.status_code >= 400:  # a refused change says so plainly; other errors say nothing specific
        try:
            detail = _json.loads(body).get("detail")
        except Exception:  # noqa: BLE001
            detail = None
        msg = detail if detail == demo.VIEW_ONLY else "This isn't available in the demo."
        return JSONResponse({"detail": msg}, status_code=response.status_code)
    try:
        data = demo.scrub(_json.loads(body))
    except ValueError:
        return Response(body, status_code=response.status_code, media_type=response.media_type)
    headers = {k: v for k, v in response.headers.items() if k.lower() not in ("content-length", "content-type")}
    return JSONResponse(data, status_code=response.status_code, headers=headers)


@app.middleware("http")
async def tunnel_guard(request: Request, call_next):
    if settings.cloud:
        # Cloud: every request reaches the API through the Cloudflare Worker, which adds the shared secret.
        # The Cloud Run URL itself refuses anything without it (health stays open for uptime checks).
        if request.url.path != f"{API_PREFIX}/health":
            ov = settings.origin_verify_secret
            if not ov or not hmac.compare_digest(request.headers.get("x-origin-verify", ""), ov):
                return PlainTextResponse("Not found", status_code=404)
        if settings.read_only and request.method not in ("GET", "HEAD", "OPTIONS") \
                and not READ_ONLY_ALLOWED.match(request.url.path):
            # The cloud is a read-only copy of the laptop (app/cloud_sync.py): the Worker only sends requests here
            # while the laptop is off. Changes wait for the laptop, so nothing is lost in the next daily copy.
            return JSONResponse({"detail": READ_ONLY_MESSAGE, "read_only": True}, status_code=409)
        if request.method in ("GET", "HEAD", "OPTIONS") or not request.url.path.startswith(API_PREFIX + "/") \
                or request.url.path == f"{API_PREFIX}/internal/tick":
            return await call_next(request)
        from app.services import wake

        box: list = []
        token = wake.queued_in_request.set(box)
        try:
            response = await call_next(request)
        finally:
            wake.queued_in_request.reset(token)
        if response.status_code < 400:
            # work queued (or a post scheduled) in this request: run it now / on the minute, not at the next tick.
            # Daily mode: only work queued by this request runs now; scheduled posts wait for the daily run.
            if settings.daily:
                if box:
                    await wake.book(None, "user")
            else:
                await (wake.book() if box else wake.plan())
        return response
    via_tunnel = "cf-connecting-ip" in request.headers or "cf-ray" in request.headers
    host = (request.headers.get("host") or "").split(":")[0].lower()
    if via_tunnel or (_public_host() and host == _public_host()):
        lv = _laptop_secret()
        got = request.headers.get("x-laptop-verify", "")
        if got and not (lv and hmac.compare_digest(got, lv)):
            _note_secret_mismatch(bool(lv))
        if lv and hmac.compare_digest(got, lv):
            response = await call_next(request)  # the studio's own website (Cloudflare Worker): the laptop serves it all
            response.headers["X-Studio-Laptop"] = "1"  # proof for the Worker that the laptop's studio answered
            return response
        if (settings.api_tokens_via_tunnel and request.url.path.startswith(API_PREFIX + "/")
                and (request.headers.get("authorization") or "").startswith("Bearer hrp_")):
            return await call_next(request)  # opt-in: automation tools with an API token (checked in get_context)
        if request.method not in ("GET", "HEAD") or not TUNNEL_ALLOWED.match(request.url.path):
            return PlainTextResponse("Not found", status_code=404)
    return await call_next(request)


for r in (auth.router, users.router, roles.router, organization.router, platform.router, integrations.router,
          notifications.router, jobs.router, intelligence.router, content.router, social.router, media.router,
          seo.router, analytics.router, analytics_growth.router, dashboard.router, inbox_api.router,
          research.router, brand_ai.router, seo_site.router, presence_api.router, aivis_api.router, listening_api.router, siteaudit_api.router, keywords_api.router, linkinbio.router, canva_api.router, system_api.router, reports_api.router, email_api.router,
          links_api.router, follow_api.router,
          connections_api.router,
          collab_api.inbox_router, collab_api.content_router,
          bulk_import_api.router, experiments_api.router, experiments_api.analytics_router,
          security_api.router, backups_api.router, preferences_api.router, academy_api.router, kids_api.router, products_api.router, offerings_api.router, privacy_api.router, launches_api.router, voices_api.router,
          ):
    app.include_router(r, prefix=API_PREFIX)
app.include_router(linkinbio.public)  # /l/<slug>: public link-in-bio pages (no sign-in)
app.include_router(links_api.public)  # /r/<code>: tracked short links (no sign-in)
app.include_router(follow_api.public)  # /f/<slug>: public "follow us" page (no sign-in)
app.include_router(learn_api.public)  # /learn/<org>/<course>: public course pages (no sign-in)


@app.post(f"{API_PREFIX}/internal/tick", include_in_schema=False)
async def internal_tick(request: Request):
    """Cloud job runner: Cloud Scheduler calls this every minute (X-Cron-Secret). It runs due periodic tasks and
    works through queued jobs for about tick_seconds, then waits for the jobs it started."""
    secret = settings.cron_secret
    if not secret or secret == "none":
        return PlainTextResponse("Not found", status_code=404)
    if not hmac.compare_digest(request.headers.get("x-cron-secret", ""), secret):
        return PlainTextResponse("Forbidden", status_code=403)
    if not settings.automation_enabled:
        return {"skipped": "automation is switched off here"}
    from app.services import uptime as _up

    if await _up.laptop_is_on():
        # The laptop is the main copy and does all the work while it's on; the cloud only takes over when it's off.
        # (Before this, every visit to the site through the cloud woke the cloud up to run tasks beside the laptop.)
        return {"skipped": "the studio's laptop is on: it does the work"}
    import time as _time

    from app.services.jobs import REQUEST_ENDS, REQUEST_LIFETIME_S, tick_worker

    REQUEST_ENDS.set(_time.monotonic() + REQUEST_LIFETIME_S)  # jobs started from here inherit it

    from datetime import UTC, datetime, timedelta

    from app.services import wake

    kind = (request.headers.get("x-wake") or "").lower()
    if settings.daily:
        if kind.startswith("daily") or kind == "":  # Cloud Scheduler's daily call (or a continuation of it)
            parts = kind.split("-")
            part = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 1
            started = datetime.fromtimestamp(int(parts[2]), UTC) if len(parts) > 2 and parts[2].isdigit() else None
            return await wake.daily_run(part, started)
        if kind == "user":  # work someone just queued in the app: jobs only, no routine tasks
            out = await tick_worker().tick(settings.tick_seconds, periodic="skip")
            booked = await wake.after_user_tick(out)
            out["next_wake"] = booked.isoformat() if booked else None
            return out
        return {"skipped": "daily mode: exact-time wake-ups are off"}  # booked before the switch; no database touched
    out = await tick_worker().tick(settings.tick_seconds)
    booked = await wake.plan(None if out.get("jobs") else timedelta(seconds=60))
    out["next_wake"] = booked.isoformat() if booked else None
    return out


@app.get(f"{API_PREFIX}/health", tags=["health"])
async def health(deep: bool = False):
    """Liveness. ?deep=1 also checks the database (the deploy does); a plain check never wakes it (cloud)."""
    if settings.cloud and not deep:
        return {"status": "ok", "database": "not checked", "version": app.version}
    async with SessionLocal() as s:
        await s.execute(text("SELECT 1"))
    return {"status": "ok", "database": "ok", "version": app.version}
