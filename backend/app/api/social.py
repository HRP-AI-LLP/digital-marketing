"""Social accounts: connect (OAuth / app password / token / manual), list, settings, refresh, remove.

OAuth callbacks arrive without our auth header: the `state` row (looked up through a platform
session) says which organization and user started the flow; the work then runs in a session
scoped to that organization.
"""

import re
import uuid
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Body, Depends, HTTPException, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, field_validator, Field
from sqlalchemy import delete, select, update

from app.core.config import ROOT_DIR, get_settings
from app.core.db import SessionLocal, platform_session, set_tenant
from app.core.deps import Context, require
from app.models import OAuthState, Post, ProviderConfig, Schedule, SocialAccount, User
from app.services import audit, publishing
from app.services.llm.catalog import BY_ID
from app.services.platforms import PLATFORMS, is_offered, offered_platforms, unavailable_note
from app.services.social import common
from app.services.social.common import OAUTH_PROVIDERS, PublishError

router = APIRouter(prefix="/social", tags=["social"])

STATE_TTL = timedelta(minutes=20)
HIDDEN_PLATFORMS = {"google"}  # token holder for Google; not something you post to

# How each connector is set up in the UI. Platforms map to exactly one connector.
CONNECTORS: list[dict] = [
    {"id": "meta", "label": "Facebook and Instagram", "method": "oauth", "platforms": ["facebook_page", "instagram"],
     "blurb": "Connect your Facebook pages and the Instagram professional accounts linked to them."},
    {"id": "linkedin", "label": "LinkedIn", "method": "oauth", "platforms": ["linkedin_person", "linkedin_org"],
     "blurb": "Post on your LinkedIn profile and, once LinkedIn approves your app, on company pages you administer."},
    {"id": "threads", "label": "Threads", "method": "oauth", "platforms": ["threads"],
     "blurb": "Post to your Threads profile."},
    {"id": "pinterest", "label": "Pinterest", "method": "oauth", "platforms": ["pinterest"],
     "blurb": "Create image, carousel and video pins on a board you choose."},
    {"id": "google", "label": "Google Business Profile and YouTube", "method": "oauth", "platforms": ["gbp", "youtube"],
     "blurb": "One Google connection for Business Profile posts, YouTube Shorts, Google Analytics and Search Console."},
    {"id": "x", "label": "X (Twitter)", "method": "oauth", "platforms": ["x"],
     "blurb": "Post text, images, GIFs, videos and threads. X's free API tier allows only a few posts a day; "
              "paid plans allow more."},
    {"id": "tiktok", "label": "TikTok", "method": "oauth", "platforms": ["tiktok"],
     "blurb": "Post videos and photo carousels. Until TikTok audits your app, posts are visible only to you."},
    {"id": "bluesky", "label": "Bluesky", "method": "app_password", "platforms": ["bluesky"],
     "blurb": "Sign in with your handle and an app password."},
    {"id": "mastodon", "label": "Mastodon", "method": "token", "platforms": ["mastodon"],
     "blurb": "Use an access token from your Mastodon server."},
    {"id": "telegram", "label": "Telegram channel", "method": "bot_token", "platforms": ["telegram"],
     "blurb": "Post text, photos, albums, videos and PDFs to your Telegram channel through a free bot you make "
              "with @BotFather and add as a channel admin."},
    {"id": "discord", "label": "Discord channel", "method": "webhook", "platforms": ["discord"],
     "blurb": "Post announcements, images, videos and files to a channel in your Discord server through a channel "
              "webhook. No bot or developer app needed."},
    {"id": "reddit", "label": "Reddit", "method": "oauth", "platforms": ["reddit"],
     "blurb": "Post text, link and image posts to your Reddit profile or a subreddit you choose, with a free Reddit app."},
    {"id": "whatsapp", "label": "WhatsApp channel (post by hand)", "method": "manual", "platforms": ["whatsapp"],
     "blurb": "WhatsApp has no API for posting to Channels, so the app writes WhatsApp-ready updates and gives you "
              "an Open WhatsApp button and copy buttons to post them yourself."},
    {"id": "manual", "label": "Other platforms (publish by hand)", "method": "manual", "platforms": ["manual"],
     "blurb": "No API connection: posts are prepared for you to publish by hand. You can also add X this way if "
              "you don't use the X API."},
]
PLATFORM_CONNECTOR = {p: c["id"] for c in CONNECTORS for p in c["platforms"]}


def offered_connectors() -> list[dict]:
    """Connectors with at least one platform that is switched on (TikTok is off by default: banned in India)."""
    out = []
    for c in CONNECTORS:
        plats = [p for p in c["platforms"] if is_offered(p)]
        if plats:
            out.append({**c, "platforms": plats})
    return out


def _offered_provider(provider: str) -> bool:
    plats = [p for c in CONNECTORS if c["id"] == provider for p in c["platforms"]]
    return not plats or any(is_offered(p) for p in plats)


# ------------------------------------------------------------------ guide
def _guide_sections() -> dict[str, str]:
    """Guide sections from docs/SETUP_SOCIAL.md, re-read whenever the file changes (no restart needed)."""
    path = ROOT_DIR / "docs" / "SETUP_SOCIAL.md"
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    return _parse_guide(str(path), mtime)


@lru_cache(maxsize=4)
def _parse_guide(path: str, mtime: float) -> dict[str, str]:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return {}
    parts = re.split(r"<!--\s*guide:([a-z_]+)\s*-->", text)
    out = {"intro": parts[0].strip()}
    for i in range(1, len(parts) - 1, 2):
        out[parts[i]] = parts[i + 1].strip()
    return out


def guide(section: str) -> str:
    return _guide_sections().get(section, "")


# ------------------------------------------------------------------ helpers
def _out(a: SocialAccount) -> dict:
    s = a.settings or {}
    spec = PLATFORMS.get(a.platform)
    return {
        "id": a.id, "platform": a.platform, "platform_note": unavailable_note(a.platform),
        "platform_label": spec.label if spec else ("Google connection" if a.platform == "google" else a.platform),
        "name": a.name, "handle": a.handle, "avatar_url": a.avatar_url, "profile_url": a.profile_url,
        "status": a.status, "status_message": a.status_message, "token_expires_at": a.token_expires_at,
        "settings": {k: v for k, v in s.items() if not k.startswith("_")},
        "last_checked_at": s.get("_last_checked_at"), "created_at": a.created_at,
        "can_delete_posts": publishing.can_delete(a),
        # short-lived access (X, Google: 1-2 hours) that the studio renews by itself: not a reason to reconnect
        "auto_renews": bool(common.account_tokens(a).get("refresh_token")) if a.tokens_enc else False,
    }


def _err(e: PublishError) -> HTTPException:
    return HTTPException(status.HTTP_502_BAD_GATEWAY if e.retryable else status.HTTP_400_BAD_REQUEST, e.message)


async def _get(ctx: Context, aid: uuid.UUID) -> SocialAccount:
    a = await ctx.session.scalar(select(SocialAccount).where(SocialAccount.id == aid, SocialAccount.status != "removed"))
    if a is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Account not found.")
    return a


def _audit(ctx: Context, action: str, acc: SocialAccount | None, summary: str, details: dict | None = None) -> None:
    audit.record(ctx.session, action=action, organization_id=ctx.org_id, actor=ctx.user, entity_type="social_account",
                 entity_id=acc.id if acc else None, summary=summary, details=details, ip=ctx.ip)


# ------------------------------------------------------------------ platforms & accounts
@router.get("/platforms")
async def platforms(ctx: Context = Depends(require("integration.view"))):
    configured = {p: bool(await common.app_credentials(ctx.session, p)) for p in OAUTH_PROVIDERS}
    media_host = await ctx.session.scalar(
        select(ProviderConfig.id).where(ProviderConfig.kind == "media_host", ProviderConfig.enabled.is_(True)).limit(1))
    connectors = []
    for c in offered_connectors():
        oauth = c["method"] == "oauth"
        app = OAUTH_PROVIDERS[c["id"]]["app"] if oauth else None
        connectors.append({
            **c, "app_provider": app, "app_label": BY_ID[app].label if app in BY_ID else None,
            "app_configured": configured.get(c["id"], True) if oauth else True,
            "redirect_uri": common.redirect_uri(c["id"]) if oauth else None,
            "needs_public_media": any(PLATFORMS[p].needs_public_media for p in c["platforms"]),
            "guide": guide(c["id"]),
            "options": ([{"name": "company_pages", "label": "Include company pages (needs the Community Management API)",
                          "default": False},
                         {"name": "include_profile", "label": "Also sign in with OpenID Connect (profile)", "default": True},
                         {"name": "profile_activity", "default": False,
                          "label": "Also count comments and reactions on my profile's posts in the Inbox (with company "
                                   "pages; first check r_member_postAnalytics is in the company-pages app's Auth tab)"}]
                        if c["id"] == "linkedin" else
                        [{"name": "include_instagram",
                          "label": "Include Instagram (needs the Instagram use case with Facebook Login on your Meta app)",
                          "default": False}, REPLY_OPTION["meta"], MESSAGES_OPTION]
                        if c["id"] == "meta" else [REPLY_OPTION[c["id"]]] if c["id"] in REPLY_OPTION else []),
        })
    return {
        "platforms": [
            {"id": p.id, "label": p.label, "max_chars": p.max_chars, "post_types": list(p.post_types),
             "max_images": p.max_images, "needs_public_media": p.needs_public_media, "notes": p.notes,
             "connector": PLATFORM_CONNECTOR.get(p.id), "method": next(
                 (c["method"] for c in CONNECTORS if p.id in c["platforms"]), "manual"),
             "app_provider": p.oauth_app,
             "app_configured": configured.get(PLATFORM_CONNECTOR.get(p.id, ""), True),
             "redirect_uri": common.redirect_uri(PLATFORM_CONNECTOR[p.id])
             if PLATFORM_CONNECTOR.get(p.id) in OAUTH_PROVIDERS else None,
             "guide": guide(PLATFORM_CONNECTOR.get(p.id, "manual"))}
            for p in offered_platforms()
        ],
        "connectors": connectors,
        "media_host_configured": bool(media_host or get_settings().public_base_url),
        "media_guide": guide("media"),
        "intro": guide("intro"),
        "redirect_base": common.base_url(),
    }


@router.get("/accounts")
async def list_accounts(all: bool = False, ctx: Context = Depends(require("integration.view"))):
    q = select(SocialAccount).where(SocialAccount.status != "removed").order_by(SocialAccount.platform, SocialAccount.name)
    if not all:
        q = q.where(SocialAccount.platform.not_in(HIDDEN_PLATFORMS))
    return [_out(a) for a in (await ctx.session.scalars(q)).all()]


# ------------------------------------------------------------------ OAuth
REPLY_OPTION = {
    "meta": {"name": "enable_replies", "default": False,
             "label": "Allow replying to comments from the Inbox (first add pages_manage_engagement, and "
                      "instagram_manage_comments for Instagram, to your Meta app)"},
    "threads": {"name": "enable_replies", "default": False,
                "label": "Allow reading and answering replies in the Inbox (first add threads_read_replies and "
                         "threads_manage_replies to your Meta app)"},
    "google": {"name": "enable_replies", "default": False,
               "label": "Allow reading and replying to YouTube comments in the Inbox (first add the youtube.force-ssl "
                        "scope in Google Cloud)"},
}


MESSAGES_OPTION = {"name": "enable_messages", "default": False,
                   "label": "Read and answer direct messages in the Inbox (Meta must first approve pages_messaging, and "
                            "instagram_manage_messages for Instagram, for your app in App Review)"}


class ConnectIn(BaseModel):
    company_pages: bool = False
    include_profile: bool = True
    include_instagram: bool = False
    enable_replies: bool = False
    enable_messages: bool = False
    profile_activity: bool = False


@router.post("/connect/{provider}")
async def connect(provider: str, body: ConnectIn | None = None, ctx: Context = Depends(require("integration.manage"))):
    if provider == "canva":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Connect Canva from Media studio → From Canva.")
    return await start_oauth(ctx, provider, (body or ConnectIn()).model_dump())


_RETURN_PATH = re.compile(r"^/[A-Za-z0-9/_-]{0,200}$")


async def start_oauth(ctx: Context, provider: str, options: dict, return_to: str | None = None) -> dict:
    """Store a single-use state (with the PKCE verifier) and build the provider's sign-in URL."""
    spec = OAUTH_PROVIDERS.get(provider)
    if spec is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Unknown provider: {provider}")
    if not _offered_provider(provider):
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            unavailable_note(provider) or f"{spec['label']} is switched off for this studio.")
    variant = "pages" if provider == "linkedin" and options.get("company_pages") else None
    creds = await common.app_credentials(ctx.session, provider, variant)
    if not creds:
        label = BY_ID[spec["app"]].label if spec["app"] in BY_ID else spec["app"]
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            f"Add the {label} credentials under Settings → Integrations first.")
    options["app_variant"] = creds.get("variant")
    state = common.new_state()
    mod = common.adapter(spec["module"])
    verifier, challenge = common.pkce_pair() if provider in common.PKCE_PROVIDERS else (None, None)
    if verifier and hasattr(mod, "pkce_challenge"):
        challenge = mod.pkce_challenge(verifier)
    redirect = common.redirect_uri(provider)
    data = {"options": options, "redirect_uri": redirect, "code_verifier": verifier}
    if return_to and _RETURN_PATH.match(return_to) and not return_to.startswith("//"):
        data["return_to"] = return_to
    async with platform_session() as ps:
        await ps.execute(delete(OAuthState).where(OAuthState.created_at < datetime.now(UTC) - timedelta(hours=2)))
        ps.add(OAuthState(state=state, organization_id=ctx.org_id, user_id=ctx.user.id, platform=provider, data=data))
        await ps.commit()
    try:
        url = mod.authorize_url(creds, redirect, state, options, challenge)
    except PublishError as e:  # e.g. X app keys that can't be right: say so instead of X's "Something went wrong"
        raise _err(e) from None
    return {"authorize_url": url, "redirect_uri": redirect}


def _back(path: str | None = None, **params) -> RedirectResponse:
    path = path if path and _RETURN_PATH.match(path) and not path.startswith("//") else "/settings/accounts"
    url = f"{get_settings().web_base_url}{path}?{urlencode({k: v for k, v in params.items() if v is not None})}"
    return RedirectResponse(url, status_code=status.HTTP_302_FOUND)


@router.get("/oauth/{provider}/callback", include_in_schema=False)
async def oauth_callback(provider: str, code: str | None = None, state: str | None = None, error: str | None = None,
                         error_description: str | None = None, error_reason: str | None = None):
    spec = OAUTH_PROVIDERS.get(provider)
    if spec is None:
        return _back(error=f"Unknown provider: {provider}")
    if not state:
        return _back(error="The sign-in response was missing its state. Start again from this page.")
    async with platform_session() as ps:
        st = await ps.get(OAuthState, state)
        if st is not None:
            await ps.delete(st)  # single use
            await ps.commit()
    if st is None or st.platform != provider:
        return _back(error="This sign-in has expired or was already used. Press Connect again.")
    back_to = (st.data or {}).get("return_to")
    created = st.created_at if st.created_at.tzinfo else st.created_at.replace(tzinfo=UTC)
    if datetime.now(UTC) - created > STATE_TTL:
        return _back(back_to, error="The sign-in took too long. Press Connect again.")
    if error:
        msg = None
        if provider == "linkedin":
            from app.services.social.linkedin import oauth_error_message

            msg = oauth_error_message(error, error_description)
        return _back(back_to, error=msg or f"{spec['label']} sign-in was cancelled or refused: "
                     f"{error_description or error_reason or error}")
    if not code:
        return _back(back_to, error="The sign-in response had no authorization code. Press Connect again.")

    data = st.data or {}
    async with SessionLocal() as s:
        set_tenant(s, st.organization_id)
        creds = await common.app_credentials(s, provider, (data.get("options") or {}).get("app_variant"))
        if not creds:
            return _back(back_to, error="The app credentials were removed from Integrations. Add them and connect again.")
        try:
            accounts = await common.adapter(spec["module"]).complete(
                s, st.organization_id, st.user_id, creds, data.get("redirect_uri") or common.redirect_uri(provider),
                code, data)
        except PublishError as e:
            await s.rollback()
            return _back(back_to, error=e.message)
        except httpx.HTTPError as e:
            await s.rollback()
            return _back(back_to, error=f"Couldn't reach {spec['label']} ({type(e).__name__}). Try again.")
        if (data.get("options") or {}).get("kids"):  # connected from Kids Social: these are the kids channels
            from app.services import kids as _kids

            _kids.mark_kids_accounts(accounts)
            for a in accounts:
                if a.platform == "google":  # a kids Google account never becomes the studio's main one
                    a.settings = {k: v for k, v in (a.settings or {}).items() if k != "primary"}
        user = await s.get(User, st.user_id)
        await _recheck_inbox(s, st.organization_id, accounts)
        visible = [a for a in accounts if a.platform not in HIDDEN_PLATFORMS]
        summary = s.info.pop("connect_summary", None)
        audit.record(s, action="social.connected", organization_id=st.organization_id, actor=user,
                     entity_type="social_account" if accounts or not summary else "design_connection",
                     summary=summary or f"Connected {spec['label']}: "
                     + (", ".join(a.name for a in accounts)[:400] or "no accounts"),
                     details={"provider": provider, "accounts": [str(a.id) for a in accounts]})
        await s.commit()
        warning = s.info.pop("connect_warning", None)
    return _back(back_to, connected=provider, count=str(len(visible)), warning=warning)


async def _recheck_inbox(session, org_id, accounts: list[SocialAccount]) -> None:
    """After a sign-in, check the inbox for those accounts straight away, so an old "needs permission" warning
    clears (or a new problem shows) without waiting for the next daily run."""
    from app.services.inbox.base import SYNC_PLATFORMS
    from app.services.jobs import enqueue

    stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    for a in accounts:
        if a.platform in SYNC_PLATFORMS:
            await enqueue(session, "inbox.sync", org_id, {"account_id": str(a.id)},
                          dedupe_key=f"inbox.sync:{a.id}:{stamp}", max_attempts=1, priority=7)


# ------------------------------------------------------------------ non-OAuth accounts
class BlueskyIn(BaseModel):
    handle: str = Field(min_length=3, max_length=200)
    app_password: str = Field(min_length=4, max_length=100)
    service: str | None = Field(None, max_length=300)


class MastodonIn(BaseModel):
    instance_url: str = Field(min_length=4, max_length=300)
    access_token: str = Field(min_length=8, max_length=500)


class TelegramIn(BaseModel):
    bot_token: str = Field(min_length=20, max_length=200)
    channel: str = Field(min_length=2, max_length=300)


class DiscordIn(BaseModel):
    webhook_url: str = Field(min_length=30, max_length=500)
    name: str | None = Field(None, max_length=200)


class ManualIn(BaseModel):
    platform: str = "manual"
    name: str = Field(min_length=1, max_length=200)
    handle: str | None = Field(None, max_length=200)
    profile_url: str | None = Field(None, max_length=1000)

    @field_validator("profile_url")
    @classmethod
    def _http_only(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        if not v:
            return None
        if not v.lower().startswith(("http://", "https://")):
            raise ValueError("Profile link must start with http:// or https://")
        return v


@router.post("/accounts/bluesky", status_code=201)
async def add_bluesky(body: BlueskyIn, ctx: Context = Depends(require("integration.manage"))):
    from app.services.social import bluesky

    try:
        acc = await bluesky.connect(ctx.session, ctx.org_id, ctx.user.id, body.handle, body.app_password, body.service)
    except PublishError as e:
        raise _err(e)
    except httpx.HTTPError:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Couldn't reach the Bluesky server. Check the address and try again.")
    _audit(ctx, "social.connected", acc, f"Connected Bluesky {acc.handle}")
    await _recheck_inbox(ctx.session, ctx.org_id, [acc])
    await ctx.session.commit()
    return _out(acc)


@router.post("/accounts/mastodon", status_code=201)
async def add_mastodon(body: MastodonIn, ctx: Context = Depends(require("integration.manage"))):
    from app.services.social import mastodon

    try:
        acc = await mastodon.connect(ctx.session, ctx.org_id, ctx.user.id, body.instance_url, body.access_token)
    except PublishError as e:
        raise _err(e)
    except httpx.HTTPError:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Couldn't reach that Mastodon server. Check the address and try again.")
    _audit(ctx, "social.connected", acc, f"Connected Mastodon {acc.handle}")
    await _recheck_inbox(ctx.session, ctx.org_id, [acc])
    await ctx.session.commit()
    return _out(acc)


@router.post("/accounts/telegram", status_code=201)
async def add_telegram(body: TelegramIn, ctx: Context = Depends(require("integration.manage"))):
    from app.services.social import telegram

    try:
        acc = await telegram.connect(ctx.session, ctx.org_id, ctx.user.id, body.bot_token, body.channel)
    except PublishError as e:
        raise _err(e)
    except httpx.HTTPError:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Couldn't reach Telegram. Check the internet connection and try again.")
    _audit(ctx, "social.connected", acc, f"Connected Telegram channel {acc.handle or acc.name}")
    await ctx.session.commit()
    return _out(acc)


@router.post("/accounts/discord", status_code=201)
async def add_discord(body: DiscordIn, ctx: Context = Depends(require("integration.manage"))):
    from app.services.social import discord

    try:
        acc = await discord.connect(ctx.session, ctx.org_id, ctx.user.id, body.webhook_url, body.name)
    except PublishError as e:
        raise _err(e)
    except httpx.HTTPError:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Couldn't reach Discord. Check the internet connection and try again.")
    _audit(ctx, "social.connected", acc, f"Connected Discord webhook {acc.name}")
    await ctx.session.commit()
    return _out(acc)


MANUAL_KINDS = ("manual", "x", "whatsapp")  # X by hand when the X API isn't used; WhatsApp has no posting API


@router.post("/accounts/manual", status_code=201)
async def add_manual(body: ManualIn, ctx: Context = Depends(require("integration.manage"))):
    if body.platform not in MANUAL_KINDS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Manual accounts can be Other, X or a WhatsApp channel.")
    acc = SocialAccount(organization_id=ctx.org_id, platform=body.platform, external_id=f"manual:{uuid.uuid4()}",
                        name=body.name.strip(), handle=(body.handle or "").strip() or None,
                        profile_url=(body.profile_url or "").strip() or None, status="manual", settings={},
                        connected_by=ctx.user.id)
    ctx.session.add(acc)
    await ctx.session.flush()
    _audit(ctx, "social.connected", acc, f"Added manual account {acc.name} ({PLATFORMS[body.platform].label})")
    await ctx.session.commit()
    return _out(acc)


# ------------------------------------------------------------------ account management
TIKTOK_PRIVACY = ("PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "SELF_ONLY")


class AccountPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    settings: dict | None = None


@router.patch("/accounts/{aid}")
async def update_account(aid: uuid.UUID, body: AccountPatch, ctx: Context = Depends(require("integration.manage"))):
    acc = await _get(ctx, aid)
    if body.name is not None:
        acc.name = body.name.strip()
    if body.settings is not None:
        new = dict(acc.settings or {})
        for k, v in body.settings.items():
            if k.startswith("_"):
                continue
            if k == "privacy" and v not in ("public", "unlisted", "private"):
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "Privacy must be public, unlisted or private.")
            if k == "privacy_level" and v is not None and v not in TIKTOK_PRIVACY:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "Choose Everyone, Friends, Followers or Only me.")
            if k == "monthly_post_limit":
                try:
                    v = max(0, min(1000, int(v or 0)))
                except (TypeError, ValueError):
                    raise HTTPException(status.HTTP_400_BAD_REQUEST, "The monthly post limit must be a whole number.")
            if k == "allow_links":
                v = bool(v)
            if k == "video_source" and v not in ("upload", "url"):
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "Video source must be upload or url.")
            if k == "subreddit" and v is not None:
                v = str(v).strip().removeprefix("https://www.reddit.com/").strip("/").removeprefix("r/")
                if v.startswith(("u/", "user/")):
                    v = "u_" + v.split("/", 1)[1]
                if not re.fullmatch(r"(u_)?[A-Za-z0-9_-]{2,30}", v):
                    raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                        "Enter a subreddit name like HRTech (without r/), or u_yourname for your profile.")
            if k in ("flair_id", "flair_text") and v is not None:
                v = str(v).strip()[:64] or None
            if k == "max_file_mb" and v is not None:
                try:
                    v = max(1, min(500, int(v)))
                except (TypeError, ValueError):
                    raise HTTPException(status.HTTP_400_BAD_REQUEST, "The file size limit must be a whole number of MB.")
            if k in ("audited", "long_posts", "collect_metrics", "disable_comment", "disable_duet", "disable_stitch",
                     "is_aigc", "sandbox") and v is not None:
                v = bool(v)
            if v is None:
                new.pop(k, None)
            else:
                new[k] = v
        acc.settings = new
    _audit(ctx, "social.updated", acc, f"Updated {acc.name}", {"fields": list(body.model_dump(exclude_unset=True))})
    await ctx.session.commit()
    return _out(acc)


@router.get("/accounts/{aid}/boards")
async def pinterest_boards(aid: uuid.UUID, ctx: Context = Depends(require("integration.view"))):
    acc = await _get(ctx, aid)
    if acc.platform != "pinterest":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Boards exist only for Pinterest accounts.")
    from app.services.social import pinterest

    try:
        return {"boards": await pinterest.list_boards(acc)}
    except PublishError as e:
        raise _err(e)
    except httpx.HTTPError:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Couldn't reach Pinterest. Try again.")


@router.post("/accounts/{aid}/refresh")
async def refresh(aid: uuid.UUID, ctx: Context = Depends(require("integration.manage"))):
    acc = await _get(ctx, aid)
    await publishing.refresh_account(ctx.session, acc)
    if acc.status == "connected":
        acc.settings = {k: v for k, v in (acc.settings or {}).items() if k != "_issue_notified"}
    _audit(ctx, "social.checked", acc, f"Checked {acc.name}: {acc.status}")
    await ctx.session.commit()
    return _out(acc)


# Platforms reconnected by entering a password / token / webhook again (no sign-in page).
FORM_RECONNECT = {"bluesky", "mastodon", "telegram", "discord"}


class ReconnectIn(BaseModel):
    return_to: str | None = Field(None, max_length=200)  # where the sign-in comes back to (default: Social accounts)
    # Facebook / Instagram: also ask for the direct-message permissions ("Turn on messages" in the Inbox). Asking for
    # a permission the Meta app doesn't have makes Meta's sign-in show an error, so it's only asked when pressed.
    enable_messages: bool = False


REPLY_GRANTS = {"pages_manage_engagement", "instagram_manage_comments", "threads_manage_replies", "youtube.force-ssl",
                "https://www.googleapis.com/auth/youtube.force-ssl"}
MESSAGE_GRANTS = {"pages_messaging", "instagram_manage_messages"}


async def reconnect_options(ctx: Context, acc: SocialAccount) -> dict:
    """Sign-in options that keep what this connection already does: Instagram alongside the Facebook pages, LinkedIn
    company pages, inbox replies and direct messages. Looks at every account behind the same sign-in (the Google
    connection and its YouTube channel, a Facebook page and its Instagram account), so reconnecting one of them never
    drops a permission another one uses."""
    from app.models import InboxItem
    from app.services.inbox.sync import get_settings as inbox_settings

    module = common.PLATFORM_MODULE.get(acc.platform)
    same = [p for p, m in common.PLATFORM_MODULE.items() if m == module]
    siblings = list((await ctx.session.scalars(select(SocialAccount).where(
        SocialAccount.platform.in_(same), SocialAccount.status != "removed"))).all())
    if acc not in siblings:
        siblings.append(acc)
    have = {a.platform for a in siblings}
    state = ((await inbox_settings(ctx.session, ctx.org_id)).state or {}).get("accounts") or {}
    states = [state.get(str(a.id)) or {} for a in siblings]
    granted: set[str] = set()
    for a, st in zip(siblings, states):
        granted |= set(st.get("granted") or [])
        scope = common.account_tokens(a).get("scope")
        granted |= set((scope if isinstance(scope, str) else " ".join(scope or [])).replace(",", " ").split())
    replied = await ctx.session.scalar(select(InboxItem.id).where(
        InboxItem.social_account_id.in_([a.id for a in siblings]), InboxItem.is_own.is_(True)).limit(1))
    wants_replies = any(st.get("missing_permission") or st.get("reply_missing_permission") for st in states)
    # LinkedIn: a personal profile signs in again through the profile app with profile permissions, a company page
    # through the company-pages app.
    pages = acc.platform == "linkedin_org" or (acc.settings or {}).get("app_variant") == "pages"
    return {"include_instagram": "instagram" in have, "company_pages": pages, "include_profile": acc.platform != "linkedin_org",
            "enable_replies": bool(replied or wants_replies or granted & REPLY_GRANTS),
            # only when Meta already granted it: asking for an unapproved permission fails the whole sign-in
            "enable_messages": bool(granted & MESSAGE_GRANTS),
            # LinkedIn profile post counts: kept when LinkedIn already granted it (same rule as messages)
            "profile_activity": "r_member_postAnalytics" in granted}


@router.post("/accounts/{aid}/reconnect")
async def reconnect(aid: uuid.UUID, body: ReconnectIn | None = None, ctx: Context = Depends(require("integration.manage"))):
    """Start reconnecting one account. Sign-in platforms return {"authorize_url"}; platforms that use a password,
    token or webhook return {"form": <platform>} so the app asks for it again (the account is updated, not duplicated)."""
    acc = await _get(ctx, aid)
    if common.is_manual(acc):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This account is published by hand: there's nothing to reconnect.")
    module = common.PLATFORM_MODULE.get(acc.platform)
    if module in FORM_RECONNECT:
        return {"form": module}
    if module not in OAUTH_PROVIDERS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"{acc.platform} can't be reconnected from here.")
    opts = await reconnect_options(ctx, acc)
    if body is not None and body.enable_messages and module == "meta":
        opts = {**opts, "enable_messages": True}
    out = await start_oauth(ctx, module, opts, (body.return_to if body else None))
    _audit(ctx, "social.reconnect", acc, f"Started reconnecting {acc.name}")
    await ctx.session.commit()
    return out


@router.post("/accounts/{aid}/profile-counts")
async def profile_counts(aid: uuid.UUID, body: ReconnectIn | None = None,
                         ctx: Context = Depends(require("integration.manage"))):
    """LinkedIn profile: turn on comment / reaction counts in the Inbox. LinkedIn gives them (r_member_postAnalytics)
    only to the company-pages app (Community Management API), so this signs in there, keeping the company page's
    permissions, and adds the counts permission. Sign in as the LinkedIn user of this profile."""
    acc = await _get(ctx, aid)
    if acc.platform != "linkedin_person":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Post counts are for LinkedIn profiles.")
    opts = {"company_pages": True, "include_profile": False, "profile_activity": True}
    page = await ctx.session.scalar(select(SocialAccount).where(SocialAccount.platform == "linkedin_org",
                                                                SocialAccount.status != "disconnected").limit(1))
    if page is not None:
        opts = {**(await reconnect_options(ctx, page)), **opts}
    out = await start_oauth(ctx, "linkedin", opts, (body.return_to if body else None))
    _audit(ctx, "social.reconnect", acc, f"Started turning on LinkedIn post counts for {acc.name}")
    await ctx.session.commit()
    return out


@router.delete("/accounts/{aid}", status_code=204)
async def remove_account(aid: uuid.UUID, ctx: Context = Depends(require("integration.manage"))):
    acc = await _get(ctx, aid)
    now = datetime.now(UTC).isoformat()
    acc.tokens_enc, acc.token_expires_at = None, None
    acc.status, acc.status_message = "removed", None
    acc.settings = {**(acc.settings or {}), "_removed_at": now}
    # Its posts stay; its schedules stop so nothing new is planned for a removed account.
    await ctx.session.execute(update(Schedule).where(Schedule.social_account_id == acc.id).values(active=False))
    if acc.platform == "google":
        await ctx.session.execute(
            update(SocialAccount).where(SocialAccount.platform.in_(["gbp", "youtube"]), SocialAccount.status != "removed")
            .values(status="expired", status_message="Google was disconnected. Connect Google again."))
    _audit(ctx, "social.removed", acc, f"Removed {acc.name} ({acc.platform})")
    await ctx.session.commit()


# ------------------------------------------------------------------ deleting a published post on the platform
@router.post("/posts/{pid}/delete-remote")
async def delete_remote(pid: uuid.UUID, ctx: Context = Depends(require("content.publish"))):
    """Delete a published post on X or Pinterest. The post stays in the app with status 'removed'."""
    from app.services import content as content_svc

    post = await ctx.session.scalar(select(Post).where(Post.id == pid))
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Post not found.")
    if post.status != "published":
        raise HTTPException(status.HTTP_409_CONFLICT, "Only published posts can be deleted on the platform.")
    acc = await ctx.session.get(SocialAccount, post.social_account_id) if post.social_account_id else None
    if acc is None or acc.status == "removed":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The account for this post was removed. Delete it on the platform.")
    try:
        await publishing.delete_remote(ctx.session, post, acc)
    except PublishError as e:
        await ctx.session.commit()  # keep rotated tokens
        raise _err(e)
    old_url = post.external_url
    post.status = "removed"
    post.meta = {**(post.meta or {}), "removed_at": datetime.now(UTC).isoformat(), "removed_url": old_url}
    content_svc.add_activity(ctx.session, post, "removed_remote", f"Deleted on {acc.name}", user=ctx.user)
    audit.record(ctx.session, action="post.deleted_remote", organization_id=ctx.org_id, actor=ctx.user, entity_type="post",
                 entity_id=post.id, summary=f"Deleted a {post.platform} post on the platform", ip=ctx.ip)
    await ctx.session.commit()
    return {"status": post.status}


# ------------------------------------------------------------------ Google helpers
class LocationsIn(BaseModel):
    locations: list[str]


@router.get("/google/locations")
async def google_locations(ctx: Context = Depends(require("integration.view"))):
    from app.services.social import google

    try:
        locs = await google.list_locations(ctx.session)
    except PublishError as e:
        await ctx.session.commit()
        raise _err(e)
    connected = set((await ctx.session.scalars(select(SocialAccount.external_id).where(
        SocialAccount.platform == "gbp", SocialAccount.status != "removed"))).all())
    await ctx.session.commit()  # a refreshed Google token is saved
    return {"locations": [{**loc, "connected": loc["name"] in connected} for loc in locs]}


@router.post("/google/locations")
async def add_google_locations(body: list[str] | LocationsIn = Body(...), ctx: Context = Depends(require("integration.manage"))):
    from app.services.social import google

    names = body.locations if isinstance(body, LocationsIn) else body
    if not names:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Choose at least one location.")
    try:
        accounts = await google.add_locations(ctx.session, ctx.org_id, ctx.user.id, names)
    except PublishError as e:
        raise _err(e)
    for a in accounts:
        _audit(ctx, "social.connected", a, f"Added Business Profile location {a.name}")
    await ctx.session.commit()
    return [_out(a) for a in accounts]


@router.get("/google/ga4-properties")
async def ga4_properties(ctx: Context = Depends(require("integration.view"))):
    from app.services.social import google

    try:
        props = await google.list_ga4_properties(ctx.session)
    except PublishError as e:
        await ctx.session.commit()
        raise _err(e)
    await ctx.session.commit()
    return {"properties": props}


@router.get("/google/gsc-sites")
async def gsc_sites(ctx: Context = Depends(require("integration.view"))):
    from app.services.social import google

    try:
        sites = await google.list_gsc_sites(ctx.session)
    except PublishError as e:
        await ctx.session.commit()
        raise _err(e)
    await ctx.session.commit()
    return {"sites": sites}
