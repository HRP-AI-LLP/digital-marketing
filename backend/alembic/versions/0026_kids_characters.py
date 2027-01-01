"""Kids Social: a library of recurring characters (look, reference picture, own voice), reusable in any series.

Revision ID: 0026_kids_characters
Revises: 0025_kids
"""
import sqlalchemy as sa
from alembic import op

from app.db_rls import enable_tenant_rls

revision = "0026_kids_characters"
down_revision = "0025_kids"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "kids_characters",
        sa.Column("id", sa.Uuid(), nullable=False), sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False, server_default="animal"),
        sa.Column("look", sa.Text(), nullable=False, server_default=""),
        sa.Column("personality", sa.Text(), nullable=False, server_default=""),
        sa.Column("voice_type", sa.String(30), nullable=False, server_default=""),
        sa.Column("pitch", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("voice_profile", sa.String(60), nullable=True),
        sa.Column("ref_asset_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("settings", sa.JSON(), nullable=False, server_default="{}"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"],
                                name="fk_kids_characters_organization_id_organizations", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_kids_characters"),
    )
    op.create_index("ix_kids_characters_organization_id", "kids_characters", ["organization_id"])
    enable_tenant_rls("kids_characters")


def downgrade() -> None:
    op.drop_table("kids_characters")
