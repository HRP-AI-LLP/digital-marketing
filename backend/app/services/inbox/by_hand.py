"""Messages the platforms don't let apps read or send (LinkedIn profile and page messages).

They reach the inbox two ways: pasted by a person ("Add a message") or picked up from LinkedIn's own email alerts
(mail_alerts.py). Either way they are answered by hand: the AI suggests a reply, the person sends it on LinkedIn
and presses "Mark as sent", which records the answer here.

All rows of one conversation share thread_key "dm:<platform>:<sender>", whichever way they arrived.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import SocialAccount, User
from app.models.inbox import InboxItem

PLATFORMS = {"linkedin_person": "LinkedIn profile", "linkedin_org": "LinkedIn company page"}
INBOX_URL = "https://www.linkedin.com/messaging/"
MAX_TEXT = 8000
REASON = ("LinkedIn doesn't let apps send messages. Copy the reply, send it on LinkedIn, then press Mark as sent "
          "so the inbox knows it's answered.")


class ByHandError(ValueError):
    """Shown to the user as is."""


def is_by_hand(item: InboxItem) -> bool:
    return bool((item.raw or {}).get("by_hand"))


def _norm(s: str | None) -> str:
    return re.sub(r"\s+", " ", (s or "").strip()).lower()


def thread_key(platform: str, name: str) -> str:
    return f"dm:{platform}:{_norm(name)}"[:500]


def clean_url(url: str | None) -> str | None:
    """Keep a LinkedIn conversation link without its tracking parameters (which can carry sign-in tokens)."""
    u = (url or "").strip()
    if not u:
        return None
    if not re.match(r"^https?://", u, re.I):
        raise ByHandError("The link must start with https://")
    m = re.search(r"linkedin\.com/(?:comm/)?messaging/thread/([^/?#\s]+)", u)
    if m:
        return f"https://www.linkedin.com/messaging/thread/{m.group(1)}/"
    return u.split("#")[0][:1000]


async def account_for(session: AsyncSession, platform: str, account_id: uuid.UUID | None = None) -> SocialAccount | None:
    q = select(SocialAccount).where(SocialAccount.platform == platform, SocialAccount.status != "removed")
    if account_id:
        q = q.where(SocialAccount.id == account_id)
    return await session.scalar(q.order_by(SocialAccount.created_at).limit(1))


async def same_message(session: AsyncSession, key: str, text: str) -> InboxItem | None:
    """A message already in this conversation with the same text (pasted and also emailed, say)."""
    want = _norm(text)[:300]
    rows = (await session.scalars(select(InboxItem).where(
        InboxItem.thread_key == key, InboxItem.is_own.is_(False)).limit(200))).all()
    for r in rows:
        have = _norm(r.text)[:300]
        if have and (have == want or (len(want) > 40 and (have.startswith(want[:120]) or want.startswith(have[:120])))):
            return r
    return None


async def add(
    session: AsyncSession, org_id: uuid.UUID, *, author_name: str, text: str, platform: str = "linkedin_person",
    headline: str | None = None, author_url: str | None = None, sent_at: datetime | None = None,
    url: str | None = None, account_id: uuid.UUID | None = None, via: str = "paste", dedupe_key: str | None = None,
    extra: dict | None = None,
) -> tuple[InboxItem, bool]:
    """Add one received message. Returns (item, created): an identical message already there is returned instead."""
    if platform not in PLATFORMS:
        raise ByHandError("Messages can be added for a LinkedIn profile or a LinkedIn company page.")
    name = re.sub(r"\s+", " ", (author_name or "").strip())[:300]
    body = (text or "").strip()
    if not name:
        raise ByHandError("Add who sent the message.")
    if not body:
        raise ByHandError("Paste the message.")
    if len(body) > MAX_TEXT:
        raise ByHandError(f"Messages can be at most {MAX_TEXT} characters; this one has {len(body)}.")
    key = thread_key(platform, name)
    existing = await same_message(session, key, body)
    if existing is not None:
        if len(body) > len(existing.text or ""):  # a pasted full text beats an email's preview
            existing.text = body
        return existing, False
    acc = await account_for(session, platform, account_id)
    if account_id and acc is None:
        raise ByHandError("That account isn't connected any more.")
    link = clean_url(url)
    profile = clean_url(author_url) if author_url else None
    item = InboxItem(
        organization_id=org_id, source="account", platform=platform, kind="message",
        dedupe_key=(dedupe_key or f"byhand:{uuid.uuid4()}")[:600], social_account_id=acc.id if acc else None,
        external_id=None, thread_key=key, url=link or INBOX_URL, author_name=name,
        author_url=profile, text=body, published_at=sent_at or datetime.now(UTC), is_own=False, status="new",
        ai_suggestions=[], raw={"by_hand": True, "via": via, **({"headline": headline.strip()[:300]} if headline and headline.strip() else {}),
                                **(extra or {})},
    )
    session.add(item)
    await session.flush()
    return item, True


async def mark_sent(session: AsyncSession, item: InboxItem, text: str, user: User | None) -> InboxItem:
    """Record a reply the person sent on the platform themselves."""
    if not is_by_hand(item):
        raise ByHandError("This one is answered from the inbox: use Send reply.")
    if item.is_own:
        raise ByHandError("This is your own reply.")
    body = (text or "").strip()
    if not body:
        raise ByHandError("Write or paste the reply you sent first.")
    if len(body) > MAX_TEXT:
        raise ByHandError(f"Replies can be at most {MAX_TEXT} characters; this one has {len(body)}.")
    now = datetime.now(UTC)
    acc = await session.get(SocialAccount, item.social_account_id) if item.social_account_id else None
    own = InboxItem(
        organization_id=item.organization_id, source="account", platform=item.platform, kind="message",
        dedupe_key=f"byhand-reply:{uuid.uuid4()}", social_account_id=item.social_account_id, external_id=None,
        thread_key=item.thread_key, parent_id=item.id, url=item.url,
        author_name=acc.name if acc else (user.full_name if user else None), author_avatar_url=acc.avatar_url if acc else None,
        text=body, published_at=now, is_own=True, status="read", replied_by=user.id if user else None,
        ai_suggestions=[], raw={"by_hand": True, "via": "sent_by_hand"},
    )
    session.add(own)
    # Everything they wrote up to now is answered by this reply.
    rows = (await session.scalars(select(InboxItem).where(
        InboxItem.thread_key == item.thread_key, InboxItem.is_own.is_(False),
        InboxItem.status.in_(["new", "read"])))).all() if item.thread_key else []
    for r in {*rows, item}:
        r.status, r.replied_at, r.replied_by = "replied", now, user.id if user else None
    item.reply_text, item.reply_error = body, None
    await session.flush()
    return own
