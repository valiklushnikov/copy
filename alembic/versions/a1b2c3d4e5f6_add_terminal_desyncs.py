"""add terminal_desyncs table

Revision ID: a1b2c3d4e5f6
Revises: f1a2b3c4d5e6
Create Date: 2026-04-24 00:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "a1b2c3d4e5f6"
down_revision: Union[str, None] = "f1a2b3c4d5e6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "terminal_desyncs",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("terminal_id", sa.Integer(), nullable=False),
        sa.Column("master_id", sa.Integer(), nullable=False),
        sa.Column("desync_type", sa.String(32), nullable=False),
        sa.Column("coin", sa.String(20), nullable=True),
        sa.Column("position_side", sa.String(5), nullable=True),
        sa.Column(
            "detail",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "detected_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "auto_resolved",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.ForeignKeyConstraint(["terminal_id"], ["terminals.id"]),
        sa.ForeignKeyConstraint(["master_id"], ["masters.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_terminal_desyncs_terminal_time",
        "terminal_desyncs",
        ["terminal_id", "detected_at"],
    )
    op.create_index(
        "idx_terminal_desyncs_active",
        "terminal_desyncs",
        ["terminal_id", "master_id"],
        postgresql_where=sa.text("resolved_at IS NULL"),
    )
    op.create_index(
        "uq_terminal_desyncs_open",
        "terminal_desyncs",
        ["terminal_id", "master_id", "desync_type", "coin", "position_side"],
        unique=True,
        postgresql_where=sa.text("resolved_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_terminal_desyncs_open", table_name="terminal_desyncs")
    op.drop_index("idx_terminal_desyncs_active", table_name="terminal_desyncs")
    op.drop_index("idx_terminal_desyncs_terminal_time", table_name="terminal_desyncs")
    op.drop_table("terminal_desyncs")
