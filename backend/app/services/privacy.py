"""DPDP (Digital Personal Data Protection Act, 2023 and Rules, 2025) for the studio.

What the studio holds about people:
- its own users (team members): name, e-mail, sign-in sessions and activity. Lawful basis: employment
  ("legitimate uses", section 7(i)).
- people who write to the company's social accounts: public comments and mentions (made public by the person
  themselves: outside the Act, section 3(c)(ii)) and private messages (inside the Act: encrypted at rest).

This module covers: the privacy notice and grievance contact (rule 3, section 8(10)), retention and erasure (rule 8,
logs and personal data kept at least a year: rule 6(1)(e)), the rights of a person whose data is held (sections 11–14,
answered within 90 days: rule 14), and the breach register (rule 7: the Board and the people affected without delay,
a detailed report within 72 hours; CERT-In within 6 hours).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Notification
from app.models.inbox import InboxItem
from app.models.listening import ListeningMention
from app.models.privacy import BreachIncident, PrivacyRequest, PrivacySettings

MIN_RETENTION_DAYS = 365  # rule 6(1)(e) and 8(3): personal data, traffic data and logs kept at least one year
REPLY_DAYS = 90  # rule 14(3): grievances (and requests) answered within ninety days
BOARD_REPORT_HOURS = 72  # rule 7(2)(b)
CERT_IN_HOURS = 6
KINDS = {"access": "Summary of their data (access)", "correction": "Correction or completion",
         "erasure": "Erasure", "grievance": "Grievance", "nomination": "Nominate someone", "withdraw": "Withdraw consent"}
DATA_TYPES = ["Names and profile links", "Private messages", "Public comments", "E-mail addresses", "Phone numbers",
              "Team members' accounts", "Sign-in records (IP addresses)", "Social account tokens", "Other"]

DEFAULT_NOTICE = (
    "{company} uses this marketing studio to plan and publish its posts and to answer people who write to its social "
    "accounts.\n\n"
    "What we hold: for our team, your name, e-mail address, sign-in sessions and the changes you make; for people who "
    "write to us, your name, profile link and what you wrote to us (comments, mentions and messages).\n\n"
    "Why: to run our marketing and reply to you. Private messages are encrypted when stored, and e-mail addresses, "
    "phone numbers and ID numbers are removed before any text is sent to an AI service to suggest a reply.\n\n"
    "How long: as long as needed to answer and follow up, and at least one year as the law requires; then deleted.\n\n"
    "Your rights: you can ask for a summary of your data, its correction or erasure, nominate someone to act for "
    "you, or raise a grievance with our grievance officer (contact below). We reply within 90 days. If you're not "
    "satisfied, you can complain to the Data Protection Board of India."
)

DEFAULTS = {
    "grievance": {"name": "", "email": "", "phone": ""},
    "notice": "",
    "retention": {"private_messages_days": 730, "public_items_days": 730, "listening_days": 365, "notifications_days": 365},
    "sweep": False,
    "mask_ai": True,
}


class PrivacyError(ValueError):
    """Shown to the user as is."""


# ----------------------------------------------------------------------------- settings
async def settings_row(session: AsyncSession, org_id: uuid.UUID) -> PrivacySettings:
    row = await session.scalar(select(PrivacySettings).where(PrivacySettings.organization_id == org_id))
    if row is None:
        row = PrivacySettings(organization_id=org_id, settings={})
        session.add(row)
        await session.flush()
    return row


def merged(raw: dict | None) -> dict:
    raw = raw or {}
    out = {**DEFAULTS, **{k: v for k, v in raw.items() if k in DEFAULTS or k == "last_sweep"}}
    out["grievance"] = {**DEFAULTS["grievance"], **(raw.get("grievance") or {})}
    out["retention"] = {**DEFAULTS["retention"], **(raw.get("retention") or {})}
    return out


def notice_text(st: dict, company: str) -> str:
    return (st.get("notice") or DEFAULT_NOTICE).replace("{company}", company or "We")


def validate_retention(ret: dict) -> dict:
    out = {}
    for k in DEFAULTS["retention"]:
        try:
            v = int(ret.get(k, DEFAULTS["retention"][k]))
        except (TypeError, ValueError):
            raise PrivacyError("Retention periods are whole numbers of days.") from None
        if v < MIN_RETENTION_DAYS:
            raise PrivacyError(f"Keep personal data at least {MIN_RETENTION_DAYS} days: the DPDP Rules require a year "
                               "(rule 6(1)(e) and 8(3)).")
        if v > 3650:
            raise PrivacyError("Retention periods can be at most ten years.")
        out[k] = v
    return out


# ----------------------------------------------------------------------------- retention
async def due_for_erasure(session: AsyncSession, st: dict, now: datetime | None = None) -> dict[str, int]:
    """How many rows the sweep would delete now (shown before it's switched on)."""
    now = now or datetime.now(UTC)
    r = st["retention"]
    when = func.coalesce(InboxItem.published_at, InboxItem.created_at)
    out = {
        "private_messages": await session.scalar(select(func.count()).select_from(InboxItem).where(
            InboxItem.kind == "message", when < now - timedelta(days=r["private_messages_days"]))) or 0,
        "public_items": await session.scalar(select(func.count()).select_from(InboxItem).where(
            InboxItem.kind != "message", when < now - timedelta(days=r["public_items_days"]))) or 0,
        "listening": await session.scalar(select(func.count()).select_from(ListeningMention).where(
            func.coalesce(ListeningMention.published_at, ListeningMention.created_at)
            < now - timedelta(days=r["listening_days"]))) or 0,
        "notifications": await session.scalar(select(func.count()).select_from(Notification).where(
            Notification.created_at < now - timedelta(days=r["notifications_days"]))) or 0,
    }
    return out


async def sweep(session: AsyncSession, org_id: uuid.UUID, now: datetime | None = None) -> dict | None:
    """Delete personal data past its retention period (when the organization switched the sweep on). The activity
    log is never swept: it is the record the DPDP Rules ask to keep."""
    row = await settings_row(session, org_id)
    st = merged(row.settings)
    if not st["sweep"]:
        return None
    now = now or datetime.now(UTC)
    r = st["retention"]
    when = func.coalesce(InboxItem.published_at, InboxItem.created_at)
    counts = {}
    res = await session.execute(delete(InboxItem).where(
        InboxItem.kind == "message", when < now - timedelta(days=r["private_messages_days"])))
    counts["private_messages"] = res.rowcount or 0
    res = await session.execute(delete(InboxItem).where(
        InboxItem.kind != "message", when < now - timedelta(days=r["public_items_days"])))
    counts["public_items"] = res.rowcount or 0
    res = await session.execute(delete(ListeningMention).where(
        func.coalesce(ListeningMention.published_at, ListeningMention.created_at) < now - timedelta(days=r["listening_days"])))
    counts["listening"] = res.rowcount or 0
    res = await session.execute(delete(Notification).where(Notification.created_at < now - timedelta(days=r["notifications_days"])))
    counts["notifications"] = res.rowcount or 0
    row.settings = {**(row.settings or {}), "last_sweep": {"at": now.isoformat(), "deleted": counts}}
    await session.flush()
    return counts


# ----------------------------------------------------------------------------- a person's data
def _like(q: str) -> str:
    return f"%{q.strip().replace('%', r'\%').replace('_', r'\_')}%"


async def find_person(session: AsyncSession, query: str, limit: int = 500) -> dict:
    """Everything held about one person, found by name, handle or profile link."""
    q = (query or "").strip()
    if len(q) < 3:
        raise PrivacyError("Search with at least 3 characters of their name, handle or profile link.")
    like = _like(q)
    inbox = (await session.scalars(select(InboxItem).where(or_(
        InboxItem.author_name.ilike(like), InboxItem.author_handle.ilike(like), InboxItem.author_url.ilike(like),
        InboxItem.author_external_id == q)).where(InboxItem.is_own.is_(False)).order_by(InboxItem.published_at)
        .limit(limit))).all()
    threads = {i.thread_key for i in inbox if i.thread_key and i.kind == "message"}
    replies = (await session.scalars(select(InboxItem).where(
        InboxItem.thread_key.in_(threads), InboxItem.is_own.is_(True)).limit(limit))).all() if threads else []
    mentions = (await session.scalars(select(ListeningMention).where(or_(
        ListeningMention.author_name.ilike(like), ListeningMention.author_handle.ilike(like),
        ListeningMention.author_url.ilike(like))).limit(limit))).all()
    return {"inbox": list(inbox), "replies": list(replies), "mentions": list(mentions)}


def person_summary(found: dict) -> dict:
    inbox = found["inbox"]
    names = sorted({i.author_name or i.author_handle or "" for i in inbox} |
                   {m.author_name or m.author_handle or "" for m in found["mentions"]} - {""})
    return {
        "names": names[:20],
        "private_messages": sum(1 for i in inbox if i.kind == "message"),
        "comments": sum(1 for i in inbox if i.kind != "message"),
        "our_replies": len(found["replies"]),
        "mentions": len(found["mentions"]),
        "platforms": sorted({i.platform for i in inbox} | {m.source for m in found["mentions"]}),
    }


def person_export(found: dict) -> dict:
    """A copy of their data in plain language (for an access request)."""
    def item(i: InboxItem) -> dict:
        return {"platform": i.platform, "type": i.kind, "when": (i.published_at or i.created_at).isoformat(),
                "from": i.author_name or i.author_handle, "profile": i.author_url, "text": i.text or i.title,
                "our_reply": i.reply_text, "link": i.url}

    return {
        "exported_at": datetime.now(UTC).isoformat(),
        "what_we_hold": "What you wrote to our social accounts or about us publicly, with your name and profile link "
                        "as the platform showed them, and our replies to you.",
        "messages_and_comments": [item(i) for i in found["inbox"]],
        "our_replies": [{"platform": r.platform, "when": (r.published_at or r.created_at).isoformat(), "text": r.text}
                        for r in found["replies"]],
        "public_mentions": [{"platform": m.source, "when": (m.published_at or m.created_at).isoformat(),
                             "from": m.author_name or m.author_handle, "text": m.snippet or m.title, "link": m.url}
                            for m in found["mentions"]],
    }


def person_keys(platform: str | None, *, handle: str | None = None, external_id: str | None = None,
                url: str | None = None, name: str | None = None) -> set[str]:
    """One-way fingerprints of how a person is identified (so erased people aren't collected again, without keeping
    who they were). A bare name only counts with no handle, id or link (LinkedIn messages)."""
    import hashlib

    vals = [v for v in (handle, external_id, url) if v and v.strip()]
    if not vals and name and name.strip():
        vals = ["name:" + " ".join(name.lower().split())]
    return {hashlib.sha256(f"{platform or ''}|{v.strip().lower()}".encode()).hexdigest()[:32] for v in vals}


async def erased_keys(session: AsyncSession) -> set[str]:
    row = await session.scalar(select(PrivacySettings))
    return set((row.settings or {}).get("erased") or []) if row else set()


async def erase_person(session: AsyncSession, found: dict, org_id: uuid.UUID) -> dict:
    """Delete everything held about them: their messages and comments, our replies in their private conversations,
    and their mentions; and stop collecting them again. Returns the counts (the activity log keeps the fact of the
    erasure, not the data)."""
    counts = person_summary(found)
    keys: set[str] = set()
    for i in found["inbox"]:
        keys |= person_keys(i.platform, handle=i.author_handle, external_id=i.author_external_id, url=i.author_url,
                            name=i.author_name)
    for m in found["mentions"]:
        keys |= person_keys(m.source, handle=m.author_handle, url=m.author_url, name=m.author_name)
    for obj in (*found["replies"], *found["inbox"], *found["mentions"]):
        await session.delete(obj)
    row = await settings_row(session, org_id)
    row.settings = {**(row.settings or {}), "erased": sorted(set((row.settings or {}).get("erased") or []) | keys)[-5000:]}
    await session.flush()
    return {k: counts[k] for k in ("private_messages", "comments", "our_replies", "mentions")}


# ----------------------------------------------------------------------------- requests and breaches
def request_out(r: PrivacyRequest) -> dict:
    now = datetime.now(UTC)
    return {"id": str(r.id), "kind": r.kind, "kind_label": KINDS.get(r.kind, r.kind), "status": r.status,
            "subject": r.subject, "contact": r.contact, "details": r.details, "outcome": r.outcome,
            "received_at": r.received_at.isoformat(), "due_at": r.due_at.isoformat(),
            "closed_at": r.closed_at.isoformat() if r.closed_at else None,
            "overdue": r.status == "open" and r.due_at < now,
            "days_left": max(0, (r.due_at - now).days) if r.status == "open" else None, "result": r.result or {}}


def breach_out(b: BreachIncident) -> dict:
    now = datetime.now(UTC)
    report_due = b.aware_at + timedelta(hours=BOARD_REPORT_HOURS)
    cert_due = b.aware_at + timedelta(hours=CERT_IN_HOURS)
    steps = b.steps or {}
    return {"id": str(b.id), "title": b.title, "description": b.description, "aware_at": b.aware_at.isoformat(),
            "status": b.status, "people_affected": b.people_affected, "data_types": b.data_types or [],
            "actions": b.actions, "steps": steps,
            "board_report_due": report_due.isoformat(), "cert_in_due": cert_due.isoformat(),
            "board_report_overdue": not steps.get("board_report") and now > report_due and b.status != "closed",
            "cert_in_overdue": not steps.get("cert_in") and now > cert_due and b.status != "closed",
            "people_pending": not steps.get("people") and b.status != "closed"}


async def open_counts(session: AsyncSession) -> dict:
    now = datetime.now(UTC)
    reqs = (await session.scalars(select(PrivacyRequest).where(PrivacyRequest.status == "open"))).all()
    breaches = (await session.scalars(select(BreachIncident).where(BreachIncident.status != "closed"))).all()
    return {"requests_open": len(reqs), "requests_overdue": sum(1 for r in reqs if r.due_at < now),
            "breaches_open": len(breaches),
            "breaches_overdue": sum(1 for b in breaches if breach_out(b)["board_report_overdue"])}
