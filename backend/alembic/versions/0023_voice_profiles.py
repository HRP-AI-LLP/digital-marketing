"""Custom voices cloned from a person's recordings (with their consent).

Revision ID: 0023_voice_profiles
Revises: 0022_launches
"""
import sqlalchemy as sa
from alembic import op

from app.db_rls import enable_tenant_rls

revision = "0023_voice_profiles"
down_revision = "0022_launches"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "voice_profiles",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("speaker_name", sa.String(120), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="recording"),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("when_offline", sa.String(20), nullable=False, server_default="wait"),
        sa.Column("consent_by", sa.Uuid()),
        sa.Column("consent_at", sa.DateTime(timezone=True)),
        sa.Column("consent_text", sa.Text()),
        sa.Column("samples", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("reference_path", sa.Text()),
        sa.Column("reference_hash", sa.String(64)),
        sa.Column("analysis", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("created_by", sa.Uuid()),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"],
                                name="fk_voice_profiles_organization_id_organizations", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["consent_by"], ["users.id"], name="fk_voice_profiles_consent_by_users", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], name="fk_voice_profiles_created_by_users", ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name="pk_voice_profiles"),
    )
    op.create_index("ix_voice_profiles_organization_id", "voice_profiles", ["organization_id"])
    enable_tenant_rls("voice_profiles")


def downgrade() -> None:
    op.drop_table("voice_profiles")
