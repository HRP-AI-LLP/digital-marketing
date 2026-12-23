"""DPDP: privacy settings, data requests and the breach register; wider columns for values now stored encrypted
(IP addresses, notification addresses).

Revision ID: 0021_privacy
Revises: 0020_courses
"""
import sqlalchemy as sa
from alembic import op

from app.db_rls import enable_tenant_rls

revision = "0021_privacy"
down_revision = "0020_courses"
branch_labels = None
depends_on = None


def _common() -> list:
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    ]


def _fk(table: str) -> list:
    return [
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], name=f"fk_{table}_organization_id_organizations",
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=f"pk_{table}"),
    ]


def upgrade() -> None:
    op.alter_column("audit_logs", "ip_address", type_=sa.Text(), existing_type=sa.String(64))
    op.alter_column("refresh_tokens", "ip_address", type_=sa.Text(), existing_type=sa.String(64))
    op.alter_column("notification_prefs", "target", type_=sa.Text(), existing_type=sa.String(254))

    op.create_table("privacy_settings", *_common(),
                    sa.Column("settings", sa.JSON(), nullable=False, server_default="{}"), *_fk("privacy_settings"),
                    sa.UniqueConstraint("organization_id", name="uq_privacy_settings_organization_id"))
    enable_tenant_rls("privacy_settings")

    op.create_table(
        "privacy_requests", *_common(),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="open"),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("contact", sa.Text()),
        sa.Column("details", sa.Text()),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True)),
        sa.Column("outcome", sa.Text()),
        sa.Column("result", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("handled_by", sa.Uuid()),
        sa.ForeignKeyConstraint(["handled_by"], ["users.id"], name="fk_privacy_requests_handled_by_users", ondelete="SET NULL"),
        *_fk("privacy_requests"),
    )
    op.create_index("ix_privacy_requests_organization_id", "privacy_requests", ["organization_id"])
    enable_tenant_rls("privacy_requests")

    op.create_table(
        "breach_incidents", *_common(),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("aware_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="open"),
        sa.Column("people_affected", sa.Integer()),
        sa.Column("data_types", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("steps", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("actions", sa.Text()),
        sa.Column("recorded_by", sa.Uuid()),
        sa.ForeignKeyConstraint(["recorded_by"], ["users.id"], name="fk_breach_incidents_recorded_by_users", ondelete="SET NULL"),
        *_fk("breach_incidents"),
    )
    op.create_index("ix_breach_incidents_organization_id", "breach_incidents", ["organization_id"])
    enable_tenant_rls("breach_incidents")


def downgrade() -> None:
    op.drop_table("breach_incidents")
    op.drop_table("privacy_requests")
    op.drop_table("privacy_settings")
