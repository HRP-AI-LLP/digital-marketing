"""Custom voices: a real person's voice, cloned from recordings they made reading the studio's script.

A voice is biometric personal data. It is only made from recordings in which the speaker reads a consent statement
(the first paragraph of the script), the recordings are encrypted at rest, and deleting the profile deletes them.
The voice itself is produced by the voice server on your own computer (voice-server, open-source Chatterbox
Multilingual), see services/voice_clone.py."""

import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, IdMixin, TenantMixin, TimestampMixin


class VoiceProfile(IdMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "voice_profiles"

    name: Mapped[str] = mapped_column(String(120))  # e.g. "Priya's voice"
    speaker_name: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(20), default="recording")  # recording | ready | disabled
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)  # used for every voice-over
    when_offline: Mapped[str] = mapped_column(String(20), default="wait")  # wait | standard
    # chatterbox (free, your computer) | indicf5 (free, your computer; Hindi) | elevenlabs (paid, cloud)
    engine: Mapped[str] = mapped_column(String(20), default="chatterbox")
    engine_settings: Mapped[dict] = mapped_column(JSON, default=dict)  # e.g. ElevenLabs voice id, expressiveness
    consent_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("users.id", ondelete="SET NULL"))
    consent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consent_text: Mapped[str | None] = mapped_column(Text)
    samples: Mapped[list] = mapped_column(JSON, default=list)  # [{id, path, seconds, speech_seconds, analysis, added_at}]
    reference_path: Mapped[str | None] = mapped_column(Text)  # the cleaned clip the voice server clones from
    reference_hash: Mapped[str | None] = mapped_column(String(64))
    analysis: Mapped[dict] = mapped_column(JSON, default=dict)  # overall: speech seconds, quality, tips
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("users.id", ondelete="SET NULL"))


TENANT_TABLES_VOICE = ["voice_profiles"]
