"""Privacy (DPDP): settings and checklist, the privacy notice, requests from people whose data we hold, the breach
register, and each user's own data. See services/privacy.py."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select

from app.core import crypto, pii
from app.core.config import get_settings
from app.core.deps import Context, get_context, require
from app.models import AuditLog, Membership, NotificationPref, Organization, RefreshToken
from app.models.privacy import BreachIncident, PrivacyRequest
from app.services import audit, privacy, twofa

router = APIRouter(prefix="/privacy", tags=["privacy"])


def _bad(e: Exception) -> HTTPException:
    return HTTPException(status.HTTP_400_BAD_REQUEST, str(e))


# ----------------------------------------------------------------------------- overview and settings
def _checklist(st: dict, org: Organization | None, counts: dict) -> list[dict]:
    s = get_settings()
    g = st["grievance"]
    items = [
        {"key": "encryption", "ok": True, "title": "Secrets and private data encrypted at rest",
         "detail": "AES-256-GCM, with the key kept outside the database. Covers social account tokens, AI keys, "
                   "sign-in secrets, private messages and replies, IP addresses, notification addresses and privacy "
                   "requests." + ("" if s.encryption_key else " The key is derived from SECRET_KEY: set a separate "
                                  "ENCRYPTION_KEY for production."),
         "rule": "Rule 6(1)(a)"},
        {"key": "mask_ai", "ok": bool(st["mask_ai"]), "title": "Personal identifiers masked before AI",
         "detail": "E-mail addresses, phone numbers, ID, card and account numbers are replaced before text goes to an "
                   "AI provider; addresses are masked in logs and IP addresses on screens.", "rule": "Rule 6(1)(a)"},
        {"key": "access", "ok": twofa.security_settings(org)["require_2fa"], "title": "Two-step sign-in required",
         "detail": "Access is by role and permission, isolated per organization. Turn on 'Require two-step sign-in' in "
                   "Security to complete this.", "rule": "Rule 6(1)(b)"},
        {"key": "logs", "ok": True, "title": "Activity log kept",
         "detail": "Every change is logged with who and when, and kept for at least a year (never swept).",
         "rule": "Rule 6(1)(c), (e)"},
        {"key": "backups", "ok": bool(s.cloud_nightly_backup) or not s.cloud, "title": "Backups", "detail": "Nightly backups are off in the cloud to save cost; Platform → Backups → Back up "
                                       "now makes one. Neon keeps a short restore window.", "rule": "Rule 6(1)(d)"},
        {"key": "notice", "ok": bool(g.get("email") and g.get("name")), "title": "Grievance officer and privacy notice",
         "detail": "Name and e-mail of the person who answers privacy questions, shown with the privacy notice.",
         "rule": "Section 8(9)–(10), rule 9"},
        {"key": "retention", "ok": bool(st["sweep"]), "title": "Retention: old personal data deleted",
         "detail": "Switch on the daily sweep so private messages, comments, mentions and notifications are deleted "
                   "after their retention period (at least a year).", "rule": "Section 8(7), rule 8"},
        {"key": "requests", "ok": counts["requests_overdue"] == 0, "title": "Requests answered in 90 days",
         "detail": f"{counts['requests_open']} open, {counts['requests_overdue']} overdue.", "rule": "Rule 14(3)"},
        {"key": "breaches", "ok": counts["breaches_overdue"] == 0, "title": "Breaches reported in 72 hours",
         "detail": f"{counts['breaches_open']} open, {counts['breaches_overdue']} past the 72-hour report.",
         "rule": "Section 8(6), rule 7"},
    ]
    return items


@router.get("")
async def overview(ctx: Context = Depends(require("privacy.manage"))):
    row = await privacy.settings_row(ctx.session, ctx.org_id)
    st = privacy.merged(row.settings)
    counts = await privacy.open_counts(ctx.session)
    due = await privacy.due_for_erasure(ctx.session, st)
    await ctx.session.commit()
    company = ctx.org.name if ctx.org else ""
    return {
        "settings": {k: v for k, v in st.items() if k != "last_sweep"}, "last_sweep": st.get("last_sweep"),
        "default_notice": privacy.notice_text({"notice": ""}, company), "notice": privacy.notice_text(st, company),
        "checklist": _checklist(st, ctx.org, counts), "counts": counts, "due_for_erasure": due,
        "min_retention_days": privacy.MIN_RETENTION_DAYS, "kinds": privacy.KINDS, "data_types": privacy.DATA_TYPES,
        "key_id": crypto.current_kid(),
        "data_map": [
            {"what": "Team members", "data": "Name, e-mail, sign-in sessions (IP encrypted), activity",
             "protection": "Passwords hashed; 2FA secrets and IPs encrypted", "basis": "Employment (section 7(i))"},
            {"what": "Private messages", "data": "Sender's name, profile link, the messages and our replies",
             "protection": "Encrypted (AES-256-GCM); identifiers masked before AI", "basis": "Replying to the sender"},
            {"what": "Public comments and mentions", "data": "Name, handle, what they posted publicly",
             "protection": "Identifiers masked before AI", "basis": "Made public by the person (section 3(c)(ii))"},
            {"what": "Connected accounts and AI keys", "data": "Access tokens and API keys",
             "protection": "Encrypted (AES-256-GCM)", "basis": "—"},
        ],
    }


class Grievance(BaseModel):
    name: str = Field("", max_length=200)
    email: EmailStr | Literal[""] = ""
    phone: str = Field("", max_length=40)


class SettingsIn(BaseModel):
    grievance: Grievance = Grievance()
    notice: str = Field("", max_length=8000)
    retention: dict[str, int] = Field(default_factory=dict)
    sweep: bool = False
    mask_ai: bool = True


@router.put("/settings")
async def save_settings(body: SettingsIn, ctx: Context = Depends(require("privacy.manage"))):
    try:
        retention = privacy.validate_retention(body.retention)
    except privacy.PrivacyError as e:
        raise _bad(e)
    row = await privacy.settings_row(ctx.session, ctx.org_id)
    before = privacy.merged(row.settings)
    row.settings = {**(row.settings or {}), "grievance": body.grievance.model_dump(), "notice": body.notice.strip(),
                    "retention": retention, "sweep": body.sweep, "mask_ai": body.mask_ai}
    audit.record(ctx.session, action="privacy.settings", organization_id=ctx.org_id, actor=ctx.user,
                 entity_type="privacy", summary="Changed the privacy settings" + (
                     f" (retention sweep {'on' if body.sweep else 'off'})" if before["sweep"] != body.sweep else ""),
                 details={"retention": retention, "sweep": body.sweep, "mask_ai": body.mask_ai}, ip=ctx.ip)
    await ctx.session.commit()
    return await overview(ctx)


@router.get("/notice")
async def notice(ctx: Context = Depends(get_context)):
    """The privacy notice and grievance contact, for everyone in the organization."""
    if ctx.org is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Select an organization first.")
    row = await privacy.settings_row(ctx.session, ctx.org.id)
    st = privacy.merged(row.settings)
    await ctx.session.commit()
    return {"notice": privacy.notice_text(st, ctx.org.name), "grievance": st["grievance"], "company": ctx.org.name}


# ----------------------------------------------------------------------------- requests
class RequestIn(BaseModel):
    kind: Literal["access", "correction", "erasure", "grievance", "nomination", "withdraw"]
    subject: str = Field(..., min_length=1, max_length=300)
    contact: str = Field("", max_length=300)
    details: str = Field("", max_length=8000)
    received_at: datetime | None = None


class RequestUpdate(BaseModel):
    status: Literal["open", "done", "rejected"] | None = None
    outcome: str | None = Field(None, max_length=8000)
    details: str | None = Field(None, max_length=8000)


class SearchIn(BaseModel):
    query: str = Field(..., min_length=3, max_length=300)


class EraseIn(SearchIn):
    confirm: bool = False


async def _req(ctx: Context, rid: uuid.UUID) -> PrivacyRequest:
    r = await ctx.session.get(PrivacyRequest, rid)
    if r is None or r.organization_id != ctx.org_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Request not found")
    return r


@router.get("/requests")
async def list_requests(ctx: Context = Depends(require("privacy.manage"))):
    rows = (await ctx.session.scalars(select(PrivacyRequest).order_by(PrivacyRequest.received_at.desc()).limit(500))).all()
    return {"items": [privacy.request_out(r) for r in rows]}


@router.post("/requests", status_code=201)
async def create_request(body: RequestIn, ctx: Context = Depends(require("privacy.manage"))):
    received = body.received_at or datetime.now(UTC)
    if received.tzinfo is None:
        received = received.replace(tzinfo=UTC)
    r = PrivacyRequest(organization_id=ctx.org_id, kind=body.kind, status="open", subject=body.subject.strip(),
                       contact=body.contact.strip() or None, details=body.details.strip() or None, received_at=received,
                       due_at=received + timedelta(days=privacy.REPLY_DAYS), result={}, handled_by=ctx.user.id)
    ctx.session.add(r)
    await ctx.session.flush()
    audit.record(ctx.session, action="privacy.request", organization_id=ctx.org_id, actor=ctx.user,
                 entity_type="privacy_request", entity_id=r.id, summary=f"Recorded a privacy request: {privacy.KINDS[body.kind]}",
                 ip=ctx.ip)
    await ctx.session.commit()
    return privacy.request_out(r)


@router.put("/requests/{rid}")
async def update_request(rid: uuid.UUID, body: RequestUpdate, ctx: Context = Depends(require("privacy.manage"))):
    r = await _req(ctx, rid)
    if body.details is not None:
        r.details = body.details.strip() or None
    if body.outcome is not None:
        r.outcome = body.outcome.strip() or None
    if body.status and body.status != r.status:
        r.status = body.status
        r.closed_at = datetime.now(UTC) if body.status != "open" else None
        audit.record(ctx.session, action="privacy.request_closed" if body.status != "open" else "privacy.request_reopened",
                     organization_id=ctx.org_id, actor=ctx.user, entity_type="privacy_request", entity_id=r.id,
                     summary=f"Privacy request ({privacy.KINDS.get(r.kind, r.kind)}) marked {body.status}", ip=ctx.ip)
    await ctx.session.commit()
    return privacy.request_out(r)


@router.post("/requests/{rid}/find")
async def find(rid: uuid.UUID, body: SearchIn, ctx: Context = Depends(require("privacy.manage"))):
    await _req(ctx, rid)
    try:
        found = await privacy.find_person(ctx.session, body.query)
    except privacy.PrivacyError as e:
        raise _bad(e)
    return privacy.person_summary(found)


@router.post("/requests/{rid}/export")
async def export(rid: uuid.UUID, body: SearchIn, ctx: Context = Depends(require("privacy.manage"))):
    r = await _req(ctx, rid)
    try:
        found = await privacy.find_person(ctx.session, body.query)
    except privacy.PrivacyError as e:
        raise _bad(e)
    data = privacy.person_export(found)
    r.result = {**(r.result or {}), "exported": privacy.person_summary(found), "exported_at": data["exported_at"]}
    audit.record(ctx.session, action="privacy.export", organization_id=ctx.org_id, actor=ctx.user,
                 entity_type="privacy_request", entity_id=r.id, summary="Exported a person's data for a privacy request",
                 ip=ctx.ip)
    await ctx.session.commit()
    return JSONResponse(data, headers={"Content-Disposition": 'attachment; filename="personal-data.json"'})


@router.post("/requests/{rid}/erase")
async def erase(rid: uuid.UUID, body: EraseIn, ctx: Context = Depends(require("privacy.manage"))):
    r = await _req(ctx, rid)
    if not body.confirm:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Confirm the erasure: it can't be undone.")
    try:
        found = await privacy.find_person(ctx.session, body.query)
    except privacy.PrivacyError as e:
        raise _bad(e)
    counts = await privacy.erase_person(ctx.session, found, ctx.org_id)
    r.result = {**(r.result or {}), "erased": counts, "erased_at": datetime.now(UTC).isoformat()}
    audit.record(ctx.session, action="privacy.erase", organization_id=ctx.org_id, actor=ctx.user,
                 entity_type="privacy_request", entity_id=r.id,
                 summary=f"Erased a person's data: {sum(counts.values())} items", details=counts, ip=ctx.ip)
    await ctx.session.commit()
    return {"erased": counts, "request": privacy.request_out(r)}


# ----------------------------------------------------------------------------- breaches
class BreachIn(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    description: str = Field("", max_length=8000)
    aware_at: datetime | None = None
    people_affected: int | None = Field(None, ge=0)
    data_types: list[str] = Field(default_factory=list, max_length=20)
    actions: str = Field("", max_length=8000)


class BreachUpdate(BaseModel):
    status: Literal["open", "reported", "closed"] | None = None
    description: str | None = Field(None, max_length=8000)
    actions: str | None = Field(None, max_length=8000)
    people_affected: int | None = Field(None, ge=0)
    data_types: list[str] | None = Field(None, max_length=20)
    step: Literal["board_initial", "board_report", "people", "cert_in"] | None = None
    step_done: bool = True


@router.get("/breaches")
async def list_breaches(ctx: Context = Depends(require("privacy.manage"))):
    rows = (await ctx.session.scalars(select(BreachIncident).order_by(BreachIncident.aware_at.desc()).limit(200))).all()
    return {"items": [privacy.breach_out(b) for b in rows]}


@router.post("/breaches", status_code=201)
async def create_breach(body: BreachIn, ctx: Context = Depends(require("privacy.manage"))):
    aware = body.aware_at or datetime.now(UTC)
    if aware.tzinfo is None:
        aware = aware.replace(tzinfo=UTC)
    b = BreachIncident(organization_id=ctx.org_id, title=body.title.strip(), description=body.description.strip(),
                       aware_at=aware, status="open", people_affected=body.people_affected,
                       data_types=[d[:80] for d in body.data_types], steps={}, actions=body.actions.strip() or None,
                       recorded_by=ctx.user.id)
    ctx.session.add(b)
    await ctx.session.flush()
    audit.record(ctx.session, action="privacy.breach", organization_id=ctx.org_id, actor=ctx.user,
                 entity_type="breach", entity_id=b.id, summary=f"Recorded a personal data breach: {b.title}", ip=ctx.ip)
    await ctx.session.commit()
    return privacy.breach_out(b)


@router.put("/breaches/{bid}")
async def update_breach(bid: uuid.UUID, body: BreachUpdate, ctx: Context = Depends(require("privacy.manage"))):
    b = await ctx.session.get(BreachIncident, bid)
    if b is None or b.organization_id != ctx.org_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Breach not found")
    for f in ("description", "actions", "people_affected"):
        v = getattr(body, f)
        if v is not None:
            setattr(b, f, v.strip() if isinstance(v, str) else v)
    if body.data_types is not None:
        b.data_types = [d[:80] for d in body.data_types]
    if body.step:
        steps = dict(b.steps or {})
        if body.step_done:
            steps[body.step] = datetime.now(UTC).isoformat()
        else:
            steps.pop(body.step, None)
        b.steps = steps
    if body.status:
        b.status = body.status
    audit.record(ctx.session, action="privacy.breach_update", organization_id=ctx.org_id, actor=ctx.user,
                 entity_type="breach", entity_id=b.id, summary=f"Updated the breach record: {b.title}",
                 details={"step": body.step, "status": body.status}, ip=ctx.ip)
    await ctx.session.commit()
    return privacy.breach_out(b)


# ----------------------------------------------------------------------------- my own data
@router.get("/my-data")
async def my_data(ctx: Context = Depends(get_context)):
    """Everything the studio holds about the signed-in user (DPDP section 11), as a download."""
    u = ctx.user
    s = ctx.session
    memberships = (await s.scalars(select(Membership).where(Membership.user_id == u.id))).all()
    orgs = {o.id: o.name for o in (await s.scalars(select(Organization).where(
        Organization.id.in_([m.organization_id for m in memberships])))).all()} if memberships else {}
    sessions = (await s.scalars(select(RefreshToken).where(RefreshToken.user_id == u.id)
                                .order_by(RefreshToken.created_at.desc()).limit(200))).all()
    activity = (await s.scalars(select(AuditLog).where(AuditLog.actor_user_id == u.id)
                                .order_by(AuditLog.created_at.desc()).limit(1000))).all()
    prefs = (await s.scalars(select(NotificationPref).where(NotificationPref.user_id == u.id))).all()
    data = {
        "exported_at": datetime.now(UTC).isoformat(),
        "profile": {"name": u.full_name, "email": u.email, "created_at": u.created_at.isoformat(),
                    "two_step_sign_in": u.totp_enabled, "platform_admin": u.is_platform_admin},
        "organizations": [{"organization": orgs.get(m.organization_id), "active": m.is_active,
                           "joined_at": m.created_at.isoformat()} for m in memberships],
        "sign_in_sessions": [{"device": t.device_name, "signed_in_at": (t.signed_in_at or t.created_at).isoformat(),
                              "ip_address": t.ip_address, "ended": bool(t.revoked_at)} for t in sessions],
        "notification_settings": [{"channel": p.channel, "address": p.target, "enabled": p.enabled} for p in prefs],
        "your_activity": [{"when": a.created_at.isoformat(), "action": a.action, "summary": a.summary,
                           "ip_address": pii.mask_ip(a.ip_address)} for a in activity],
        "note": "Your password is stored only as a one-way hash and two-step sign-in secrets are encrypted, so neither "
                "is included.",
    }
    audit.record(s, action="privacy.my_data", organization_id=ctx.org.id if ctx.org else None, actor=u,
                 entity_type="user", entity_id=u.id, summary="Downloaded their own data", ip=ctx.ip)
    await s.commit()
    return JSONResponse(data, headers={"Content-Disposition": 'attachment; filename="my-data.json"'})
