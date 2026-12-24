"""Launches: getting products and offerings listed on launch sites, communities, directories and review sites
(Product Hunt, Hacker News, Reddit, Indie Hackers, BetaList, Peerlist, DevHunt, AI directories, G2, Trustpilot,
Crunchbase…). Most of these sites have no API for posting, so the studio writes each listing to the site's rules,
plans the dates, reminds you on the day, and tracks the listing once you've submitted it (services/launches.py).

ReviewInvite: a review request sent to a real customer (name and e-mail are encrypted, see core/field_crypto.py)."""

import uuid
from datetime import date, datetime

from sqlalchemy import JSON, Date, DateTime, ForeignKey, Index, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, IdMixin, TenantMixin, TimestampMixin


class Launch(IdMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "launches"
    __table_args__ = (Index("ix_launches_org_date", "organization_id", "planned_for"),)

    platform: Mapped[str] = mapped_column(String(40))
    subject_kind: Mapped[str] = mapped_column(String(20))  # product | offering | company
    subject: Mapped[str] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(20), default="planned")  # planned | writing | ready | submitted | skipped
    planned_for: Mapped[date | None] = mapped_column(Date)
    copy: Mapped[dict] = mapped_column(JSON, default=dict)  # the listing's fields, per the platform's rules
    link: Mapped[str | None] = mapped_column(Text)  # the page to send people to (with UTM tags)
    listing_url: Mapped[str | None] = mapped_column(Text)  # where it's live, once submitted
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)  # {"score", "comments", "checked_at", "history": [...]}
    notes: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)  # {"reminded": iso, "campaign": id}
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("users.id", ondelete="SET NULL"))


class ReviewInvite(IdMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "review_invites"

    platform: Mapped[str] = mapped_column(String(20))  # g2 | trustpilot
    name: Mapped[str | None] = mapped_column(Text)  # encrypted
    email: Mapped[str] = mapped_column(Text)  # encrypted
    email_hash: Mapped[str] = mapped_column(String(64), index=True)  # to avoid asking the same person twice
    subject: Mapped[str | None] = mapped_column(String(300))  # the product or offering it's about
    status: Mapped[str] = mapped_column(String(20), default="sent")  # sent | failed | reviewed
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)
    sent_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("users.id", ondelete="SET NULL"))


TENANT_TABLES_LAUNCHES = ["launches", "review_invites"]
