"""Background tasks: the history of every attempt (start, end, how long, how it ended).

Revision ID: 0027_job_history
Revises: 0026_kids_characters
"""
import sqlalchemy as sa
from alembic import op

revision = "0027_job_history"
down_revision = "0026_kids_characters"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("history", sa.JSON(), nullable=False, server_default="[]"))


def downgrade() -> None:
    op.drop_column("jobs", "history")
