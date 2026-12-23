"""add fault_labels

Revision ID: a1c3e5f7b9d2
Revises: dcb66f1d2892
"""
import sqlalchemy as sa
from alembic import op

revision = "a1c3e5f7b9d2"
down_revision = "dcb66f1d2892"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "fault_labels",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("run_id", sa.String(length=32), nullable=False),
        sa.Column("fault_type", sa.String(length=48), nullable=False),
        sa.Column("entity_type", sa.String(length=32), nullable=False),
        sa.Column("entity_id", sa.BigInteger(), nullable=False),
        sa.Column("amount_at_risk_paise", sa.BigInteger(), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_fault_labels_run_type", "fault_labels", ["run_id", "fault_type"])


def downgrade() -> None:
    op.drop_table("fault_labels")