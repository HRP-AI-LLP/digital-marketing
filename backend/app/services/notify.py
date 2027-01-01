"""Notifications: in-app, email (SMTP) and Telegram (with approve/reject buttons).

Other modules call `notify_org(...)` or `notify_users(...)`. Delivery to email/Telegram follows
each user's preferences (Settings → Notifications). Telegram button presses are handled by the
worker's polling loop (see app/modules/notifications.py).
"""

import logging
import uuid
from datetime import UTC, datetime
from email.message import EmailMessage
from html import escape
from zoneinfo import ZoneInfo

import aiosmtplib
import httpx
from sqlalchemy import select

from app.core.config import get_settings
from app.core.crypto import decrypt_json
from app.core.db import SessionLocal, platform_session, set_tenant
from app.models import (
    Membership, MembershipRole, Notification, NotificationPref, Organization, ProviderConfig, RolePermission, User,
)

log = logging.getLogger(__name__)

EVENTS: dict[str, str] = {
    "post_review": "Posts waiting for approval",
    "post_published": "Post published",
    "post_failed": "Post failed to publish",
    "catch_up": "Catching up after the laptop was off, asleep or offline",
    "manual_publish": "Post ready to publish by hand",
    "account_issue": "Social account needs reconnecting",
    "intel_ready": "Company intelligence finished",
    "competitor_change": "Competitor changes",
    "seo_ready": "SEO article ready",
    "daily_digest": "Daily summary",
    "job_failed": "Background task failed",
    "ai_issue": "AI model needs attention (credits, key or removed model)",
    "analytics_report": "Marketing report ready",
    "inbox_new": "New comments and mentions (summary)",
    "inbox_urgent": "Urgent or negative comments and mentions",
    "presence_change": "Social presence score changed",
    "aivis_drop": "AI visibility dropped",
    "listening_spike": "Listening: sudden rise in mentions or negative mentions",
    "listening_digest": "Listening: daily or weekly summary",
    "rank_change": "Keyword ranking changes (big drops, new top 3 / top 10)",
    "siteaudit_ready": "Site audit finished",
    "siteaudit_drop": "Website health dropped",
    "webhook_disabled": "A webhook was turned off after repeated failures",
    "mention": "Someone mentioned you in a team comment",
    "post_comment": "New team comment on a post you wrote or review",
    "experiment_done": "A/B test finished",
    "backup_failed": "Database backup failed (platform administrators)",
    "launch_due": "Launch day: listings ready to submit (Product Hunt, Hacker News, directories…)",
    "helper_issue": "The laptop's voice server or ComfyUI stopped answering",
}
DEFAULT_EXTERNAL = ["post_review", "post_failed", "catch_up", "account_issue", "manual_publish", "job_failed", "ai_issue",
                    "inbox_urgent", "listening_spike", "listening_digest", "siteaudit_drop", "webhook_disabled", "backup_failed",
                    "launch_due", "helper_issue"]
# Sent by email (not Telegram) unless the user picked their own events.
DEFAULT_EMAIL_ONLY = ["mention"]
URGENT = {"post_failed", "account_issue", "job_failed", "backup_failed"}


def default_events(channel: str) -> list[str]:
    """Events a channel delivers when the user hasn't chosen any (in-app gets everything)."""
    if channel == "inapp":
        return list(EVENTS)
    return DEFAULT_EXTERNAL + (DEFAULT_EMAIL_ONLY if channel == "email" else [])


async def _users_with_permission(session, permission: str | None) -> list[uuid.UUID]:
    q = select(Membership.user_id).where(Membership.is_active.is_(True))
    if permission:
        q = (
            q.join(MembershipRole, MembershipRole.membership_id == Membership.id)
            .join(RolePermission, RolePermission.role_id == MembershipRole.role_id)
            .where(RolePermission.permission_code == permission)
        )
    return list(set((await session.scalars(q)).all()))


async def notify_org(
    org_id: uuid.UUID, event: str, title: str, body: str | None = None, *, link: str | None = None,
    permission: str | None = None, actions: list[dict] | None = None,
) -> None:
    async with SessionLocal() as s:
        set_tenant(s, org_id)
        users = await _users_with_permission(s, permission)
    await notify_users(org_id, users, event, title, body, link=link, actions=actions)


async def notify_users(
    org_id: uuid.UUID, user_ids: list[uuid.UUID], event: str, title: str, body: str | None = None, *,
    link: str | None = None, actions: list[dict] | None = None,
) -> None:
    """actions: [{"label": "Approve", "data": "ap:<post_id>"}] → Telegram inline buttons."""
    if not user_ids:
        return
    async with SessionLocal() as s:
        set_tenant(s, org_id)
        prefs = (await s.scalars(select(NotificationPref).where(NotificationPref.user_id.in_(user_ids)))).all()
        by_user: dict[uuid.UUID, dict[str, NotificationPref]] = {}
        for p in prefs:
            by_user.setdefault(p.user_id, {})[p.channel] = p
        org = await s.get(Organization, org_id)
        from app.services.mailer import default_sender

        smtp = await default_sender(s, org)
        tg = await s.scalar(select(ProviderConfig).where(ProviderConfig.kind == "telegram", ProviderConfig.enabled.is_(True)))
        users = {u.id: u for u in (await s.scalars(select(User).where(User.id.in_(user_ids)))).all()}

        external: list[tuple[str, NotificationPref | None, User]] = []
        for uid in user_ids:
            up = by_user.get(uid, {})
            inapp = up.get("inapp")
            if inapp is None or (inapp.enabled and (not inapp.events or event in inapp.events)):
                s.add(Notification(organization_id=org_id, user_id=uid, event=event, title=title, body=body, link=link))
            for ch in ("email", "telegram"):
                p = up.get(ch)
                if p and p.enabled and event in (p.events or default_events(ch)) and p.target and (ch == "email" or p.verified):
                    if event not in URGENT and _quiet(p, org.timezone if org else "Asia/Kolkata"):
                        continue
                    external.append((ch, p, users.get(uid)))
        await s.commit()

    for ch, p, user in external:
        try:
            if ch == "email" and smtp:
                await send_email(smtp, p.target, title, body or "", link)
            elif ch == "telegram" and tg:
                await send_telegram(tg, p.target, title, body or "", link, actions)
        except SMTPSendError as e:
            log.warning("email notification to a user failed: %s", e)
        except Exception:  # noqa: BLE001
            log.exception("notification via %s failed", ch)


def _quiet(p: NotificationPref, tz: str) -> bool:
    if not (p.quiet_start and p.quiet_end):
        return False
    now = datetime.now(ZoneInfo(tz)).strftime("%H:%M")
    a, b = p.quiet_start, p.quiet_end
    return (a <= now < b) if a < b else (now >= a or now < b)


def _abs_link(link: str | None) -> str | None:
    if not link:
        return None
    return link if link.startswith("http") else get_settings().web_base_url + link


def smtp_security(sec: dict) -> str:
    """ssl (implicit TLS, port 465), starttls (587) or none. Older setups stored use_tls true/false."""
    v = str(sec.get("security") or "").strip().lower()
    port = int(sec.get("port") or 587)
    if v in ("ssl", "tls", "ssl/tls", "implicit"):
        return "ssl"
    if v in ("starttls", "start_tls"):
        return "starttls"
    if v in ("none", "off", "plain"):
        return "none"
    if port == 465:
        return "ssl"
    return "none" if str(sec.get("use_tls", "true")).lower() == "false" else "starttls"


def sender_address(sec: dict) -> str:
    from email.utils import formataddr

    addr = (sec.get("from_email") or sec.get("username") or "").strip()
    name = (sec.get("from_name") or "").strip()
    return formataddr((name, addr)) if name else addr


async def send_email(cfg: ProviderConfig, to: str | list[str], subject: str, body: str, link: str | None = None, *,
                     attachments: list[tuple[str, bytes, str]] | None = None, html: str | None = None,
                     cc: list[str] | None = None) -> None:
    """Send one email. attachments: [(filename, data, mime type)]; html: optional HTML for the message body
    (already escaped by the caller), shown inside the branded frame instead of the plain body text."""
    sec = decrypt_json(cfg.secrets_enc)
    msg = EmailMessage()
    msg["From"] = sender_address(sec)
    msg["To"] = to if isinstance(to, str) else ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    if (sec.get("reply_to") or "").strip():
        msg["Reply-To"] = sec["reply_to"].strip()
    msg["Subject"] = subject
    url = _abs_link(link)
    msg.set_content(body + (f"\n\nOpen: {url}" if url else ""))
    msg.add_alternative(
        f"""<div style="font-family:Inter,Arial,sans-serif;color:#0f172a;max-width:560px">
<div style="background:#062f59;color:#fff;padding:14px 18px;border-radius:10px 10px 0 0;font-weight:600">
HRP AI Digital Marketing Studio</div>
<div style="border:1px solid #e2e8f0;border-top:0;padding:18px;border-radius:0 0 10px 10px">
<h2 style="margin:0 0 8px;font-size:18px">{escape(subject)}</h2>
{html if html is not None else f'<p style="white-space:pre-line;color:#334155">{escape(body)}</p>'}
{f'<p><a href="{escape(url)}" style="background:linear-gradient(90deg,#1d4ed8,#0891b2);color:#fff;padding:9px 16px;border-radius:8px;text-decoration:none">Open in the app</a></p>' if url else ''}
</div></div>""",
        subtype="html",
    )
    for name, data, mime in attachments or []:
        maintype, _, subtype = (mime or "application/octet-stream").partition("/")
        msg.add_attachment(data, maintype=maintype, subtype=subtype or "octet-stream", filename=name)
    port = int(sec.get("port") or 587)
    mode = smtp_security(sec)
    host = (sec.get("host") or "").strip()
    try:
        await aiosmtplib.send(
            msg, hostname=host, port=port, username=sec.get("username") or None,
            password=sec.get("password") or None, start_tls=mode == "starttls", use_tls=mode == "ssl", timeout=30,
        )
    except Exception as e:
        reason = explain_smtp_error(e, host, port, mode)
        log.warning("email via %s:%s (%s) failed: %s", host, port, mode, reason)
        await _record_sender(cfg, False, f"The last email failed: {reason}")
        raise SMTPSendError(reason) from e
    if cfg.last_test_ok is False and (cfg.last_test_message or "").startswith("The last email failed"):
        await _record_sender(cfg, True, "Emails are going out again.")


class SMTPSendError(Exception):
    """An email couldn't be sent; the message says why in plain words (also shown in Settings → Integrations)."""


def explain_smtp_error(e: Exception, host: str, port: int, mode: str) -> str:
    """Turn an SMTP failure into what to do about it."""
    raw = str(e) or type(e).__name__
    low = raw.lower()
    if isinstance(e, aiosmtplib.SMTPServerDisconnected) or "eof" in low or "unexpectedly closed" in low:
        return ("the mail server hung up while signing in. With GoDaddy this usually means the mailbox password is "
                "wrong or SMTP sign-in is off for the mailbox: re-type it in Settings → Integrations → Email.")
    if isinstance(e, aiosmtplib.SMTPAuthenticationError) or "535" in raw or "authentication" in low:
        return ("the mail server refused the username or password. Check them in Settings → Integrations → Email "
                "(for GoDaddy / Microsoft 365, SMTP sign-in must be allowed for the mailbox).")
    if isinstance(e, (aiosmtplib.SMTPConnectTimeoutError, TimeoutError)) or "timed out" in low or "timeout" in low:
        return (f"couldn't reach {host}:{port} in time. Check the host and port (465 = SSL, 587 = STARTTLS); some "
                "providers block cloud servers, so try the other port.")
    if "wrong version number" in low or "ssl" in low and "record" in low:
        return f"the port and security don't match ({port} with {mode}). Use 465 with SSL, or 587 with STARTTLS."
    if "relay" in low or "550" in raw or "553" in raw or "554" in raw:
        return ("the mail server refused to send for this address (" + raw[:160] + "). The From address usually has "
                "to be the mailbox you sign in with.")
    if "connect" in low or "refused" in low or "name or service" in low or "getaddrinfo" in low:
        return f"couldn't connect to {host}:{port} ({raw[:120]}). Check the host name and port."
    return raw[:240]


async def _record_sender(cfg: ProviderConfig, ok: bool, message: str) -> None:
    """Show the outcome of real sends on the sender's card in Settings → Integrations (best effort)."""
    try:
        async with SessionLocal() as s:
            set_tenant(s, cfg.organization_id)
            row = await s.get(ProviderConfig, cfg.id)
            if row is None:
                return
            row.last_test_ok, row.last_test_at, row.last_test_message = ok, datetime.now(UTC), message[:1000]
            await s.commit()
        cfg.last_test_ok, cfg.last_test_message = ok, message[:1000]
    except Exception as e:  # noqa: BLE001
        log.debug("couldn't record the email result: %s", e)


async def telegram_api(cfg: ProviderConfig, method: str, payload: dict) -> dict:
    token = decrypt_json(cfg.secrets_enc).get("api_key")
    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0)) as http:
        r = await http.post(f"https://api.telegram.org/bot{token}/{method}", json=payload)
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram {method}: {data.get('description')}")
        return data.get("result")


async def send_telegram(cfg: ProviderConfig, chat_id: str, title: str, body: str, link: str | None = None,
                        actions: list[dict] | None = None) -> None:
    text = f"<b>{escape(title)}</b>\n{escape(body)}"
    url = _abs_link(link)
    buttons = [[{"text": a["label"], "callback_data": a["data"][:64]} for a in (actions or [])]]
    if url and url.startswith("https://"):
        buttons.append([{"text": "Open in the app", "url": url}])
    payload = {"chat_id": chat_id, "text": text[:4000], "parse_mode": "HTML", "disable_web_page_preview": True}
    if any(buttons):
        payload["reply_markup"] = {"inline_keyboard": [row for row in buttons if row]}
    await telegram_api(cfg, "sendMessage", payload)


async def platform_admin_ids() -> list[uuid.UUID]:
    async with platform_session() as s:
        return list((await s.scalars(select(User.id).where(User.is_platform_admin.is_(True)))).all())
