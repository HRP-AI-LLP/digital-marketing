"""Launches (launch sites, communities, directories, review sites) and review invitations.

Revision ID: 0022_launches
Revises: 0021_privacy
"""
import sqlalchemy as sa
from alembic import op

from app.db_rls import enable_tenant_rls

revision = "0022_launches"
down_revision = "0021_privacy"
branch_labels = None
depends_on = None


def _base(table: str) -> list:
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], name=f"fk_{table}_organization_id_organizations",
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=f"pk_{table}"),
    ]


def upgrade() -> None:
    op.create_table(
        "launches", *_base("launches"),
        sa.Column("platform", sa.String(40), nullable=False),
        sa.Column("subject_kind", sa.String(20), nullable=False),
        sa.Column("subject", sa.String(300), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="planned"),
        sa.Column("planned_for", sa.Date()),
        sa.Column("copy", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("link", sa.Text()),
        sa.Column("listing_url", sa.Text()),
        sa.Column("submitted_at", sa.DateTime(timezone=True)),
        sa.Column("metrics", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("notes", sa.Text()),
        sa.Column("error", sa.Text()),
        sa.Column("meta", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("created_by", sa.Uuid()),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], name="fk_launches_created_by_users", ondelete="SET NULL"),
    )
    op.create_index("ix_launches_org_date", "launches", ["organization_id", "planned_for"])
    op.create_index("ix_launches_organization_id", "launches", ["organization_id"])
    enable_tenant_rls("launches")
    op.create_table(
        "review_invites", *_base("review_invites"),
        sa.Column("platform", sa.String(20), nullable=False),
        sa.Column("name", sa.Text()),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("email_hash", sa.String(64), nullable=False),
        sa.Column("subject", sa.String(300)),
        sa.Column("status", sa.String(20), nullable=False, server_default="sent"),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
        sa.Column("error", sa.Text()),
        sa.Column("sent_by", sa.Uuid()),
        sa.ForeignKeyConstraint(["sent_by"], ["users.id"], name="fk_review_invites_sent_by_users", ondelete="SET NULL"),
    )
    op.create_index("ix_review_invites_email_hash", "review_invites", ["email_hash"])
    op.create_index("ix_review_invites_organization_id", "review_invites", ["organization_id"])
    enable_tenant_rls("review_invites")


def downgrade() -> None:
    op.drop_table("review_invites")
    op.drop_table("launches")
