"""Custom voices: which voice model speaks each voice (Chatterbox, IndicF5, ElevenLabs) and its settings.

Revision ID: 0024_voice_engines
Revises: 0023_voice_profiles
"""
import sqlalchemy as sa
from alembic import op

revision = "0024_voice_engines"
down_revision = "0023_voice_profiles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("voice_profiles", sa.Column("engine", sa.String(20), nullable=False, server_default="chatterbox"))
    op.add_column("voice_profiles", sa.Column("engine_settings", sa.JSON(), nullable=False, server_default="{}"))


def downgrade() -> None:
    op.drop_column("voice_profiles", "engine_settings")
    op.drop_column("voice_profiles", "engine")
