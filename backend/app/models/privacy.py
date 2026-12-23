"""DPDP (Digital Personal Data Protection Act, 2023 and Rules, 2025): privacy settings, requests from people whose
data the studio holds, and the breach register. All three tables are tenant-owned (RLS, see TENANT_TABLES_PRIVACY).

PrivacySettings.settings: {"grievance": {"name", "email", "phone"}, "notice": str,
  "retention": {"private_messages_days", "public_items_days", "listening_days", "notifications_days"}, "sweep": bool,
  "mask_ai": bool, "last_sweep": {"at", "deleted": {...}}}
PrivacyRequest: kind access | correction | erasure | grievance | nomination; status open | done | rejected;
  subject: who asked (name, email or handle, kept encrypted); due_at: the 90-day reply deadline.
BreachIncident: aware_at starts the 72-hour clock for the detailed report to the Data Protection Board."""

import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, IdMixin, TenantMixin, TimestampMixin


class PrivacySettings(IdMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "privacy_settings"
    __table_args__ = (UniqueConstraint("organization_id", name="uq_privacy_settings_organization_id"),)

    settings: Mapped[dict] = mapped_column(JSON, default=dict)


class PrivacyRequest(IdMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "privacy_requests"

    kind: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default="open")
    subject: Mapped[str] = mapped_column(Text)  # encrypted
    contact: Mapped[str | None] = mapped_column(Text)  # encrypted: how to reach them
    details: Mapped[str | None] = mapped_column(Text)  # encrypted
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[str | None] = mapped_column(Text)  # encrypted
    result: Mapped[dict] = mapped_column(JSON, default=dict)  # counts found/erased, never the data itself
    handled_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("users.id", ondelete="SET NULL"))


class BreachIncident(IdMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "breach_incidents"

    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text, default="")  # encrypted
    aware_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), default="open")  # open | reported | closed
    people_affected: Mapped[int | None] = mapped_column(Integer)
    data_types: Mapped[list] = mapped_column(JSON, default=list)
    steps: Mapped[dict] = mapped_column(JSON, default=dict)  # {"board_initial": iso, "board_report": iso, "people": iso, "cert_in": iso}
    actions: Mapped[str | None] = mapped_column(Text)  # encrypted: containment and remediation
    recorded_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("users.id", ondelete="SET NULL"))


TENANT_TABLES_PRIVACY = ["privacy_settings", "privacy_requests", "breach_incidents"]
