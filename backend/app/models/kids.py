"""Kids Social: animated stories, rhymes and songs for children under 12, made series by series with the computer's
GPU and local AI models, and published on the kids channels (YouTube marked "made for kids", Instagram, Facebook).
See services/kids.py. Tenant-owned (RLS)."""

from sqlalchemy import JSON, ForeignKey, Integer, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, IdMixin, TenantMixin, TimestampMixin


class KidsSeries(IdMixin, TenantMixin, TimestampMixin, Base):
    """kind: story | rhyme | song | lullaby | learning. age_band: 2-4 | 4-7 | 7-12.
    characters: [{"name", "look", "personality"}] (original recurring characters, never borrowed ones).
    formats: {"video": bool, "short": bool}; account_ids: {"video": [ids], "short": [ids]}.
    settings: voice_profile, auto_publish, motion (ai_clips | stills), music, theme notes."""

    __tablename__ = "kids_series"

    title: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(20), default="story")
    age_band: Mapped[str] = mapped_column(String(10), default="4-7")
    description: Mapped[str] = mapped_column(Text, default="")
    languages: Mapped[list] = mapped_column(JSON, default=lambda: ["en", "hi"])
    formats: Mapped[dict] = mapped_column(JSON, default=lambda: {"video": True, "short": True})
    account_ids: Mapped[dict] = mapped_column(JSON, default=dict)
    characters: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | paused
    settings: Mapped[dict] = mapped_column(JSON, default=dict)


class KidsEpisode(IdMixin, TenantMixin, TimestampMixin, Base):
    """One story / rhyme / song. idea: the logline from planning. scripts: {"en": {...}, "hi": {...}} written per
    language (title, description, scenes[{visual, text, mood, characters}], moral, lyrics for songs).
    safety: {"<lang>": {"ok", "problems", "checked_at"}}. status: idea | writing | scripted | blocked | made."""

    __tablename__ = "kids_episodes"

    series_id: Mapped[object] = mapped_column(Uuid, ForeignKey("kids_series.id", ondelete="CASCADE"), index=True)
    n: Mapped[int] = mapped_column(Integer, default=1)
    title: Mapped[str] = mapped_column(String(200), default="")
    idea: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="idea")
    scripts: Mapped[dict] = mapped_column(JSON, default=dict)
    safety: Mapped[dict] = mapped_column(JSON, default=dict)
    settings: Mapped[dict] = mapped_column(JSON, default=dict)


TENANT_TABLES_KIDS = ["kids_series", "kids_episodes"]
