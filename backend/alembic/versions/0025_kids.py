"""Kids Social: series and episodes of animated stories, rhymes and songs for children (YouTube made-for-kids,
Instagram, Facebook), made with the computer's GPU and local AI models.

Revision ID: 0025_kids
Revises: 0024_voice_engines
"""
import sqlalchemy as sa
from alembic import op

from app.db_rls import enable_tenant_rls

revision = "0025_kids"
down_revision = "0024_voice_engines"
branch_labels = None
depends_on = None


def _common() -> list:
    return [sa.Column("id", sa.Uuid(), nullable=False), sa.Column("organization_id", sa.Uuid(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())]


def upgrade() -> None:
    op.create_table(
        "kids_series", *_common(),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False, server_default="story"),
        sa.Column("age_band", sa.String(10), nullable=False, server_default="4-7"),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("languages", sa.JSON(), nullable=False, server_default='["en", "hi"]'),
        sa.Column("formats", sa.JSON(), nullable=False, server_default='{"video": true, "short": true}'),
        sa.Column("account_ids", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("characters", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("settings", sa.JSON(), nullable=False, server_default="{}"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"],
                                name="fk_kids_series_organization_id_organizations", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_kids_series"),
    )
    op.create_index("ix_kids_series_organization_id", "kids_series", ["organization_id"])
    op.create_table(
        "kids_episodes", *_common(),
        sa.Column("series_id", sa.Uuid(), nullable=False),
        sa.Column("n", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("title", sa.String(200), nullable=False, server_default=""),
        sa.Column("idea", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(20), nullable=False, server_default="idea"),
        sa.Column("scripts", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("safety", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("settings", sa.JSON(), nullable=False, server_default="{}"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"],
                                name="fk_kids_episodes_organization_id_organizations", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["series_id"], ["kids_series.id"], name="fk_kids_episodes_series_id_kids_series",
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_kids_episodes"),
    )
    op.create_index("ix_kids_episodes_organization_id", "kids_episodes", ["organization_id"])
    op.create_index("ix_kids_episodes_series_id", "kids_episodes", ["series_id"])
    enable_tenant_rls("kids_series")
    enable_tenant_rls("kids_episodes")


def downgrade() -> None:
    op.drop_table("kids_episodes")
    op.drop_table("kids_series")
