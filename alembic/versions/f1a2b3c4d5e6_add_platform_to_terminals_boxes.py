"""add platform fields to terminals and boxes

Revision ID: f1a2b3c4d5e6
Revises: e5f6a7b8c9d0
Create Date: 2026-04-21 00:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "f1a2b3c4d5e6"
down_revision: Union[str, None] = "e5f6a7b8c9d0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # terminals — exchange platform + optional platform-specific config
    op.add_column(
        "terminals",
        sa.Column(
            "platform",
            sa.String(32),
            nullable=False,
            server_default="hyperliquid",
        ),
    )
    op.add_column(
        "terminals",
        sa.Column(
            "platform_config",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )

    # boxes — default platform for new terminals created in this box
    op.add_column(
        "boxes",
        sa.Column(
            "default_platform",
            sa.String(32),
            nullable=False,
            server_default="hyperliquid",
        ),
    )


def downgrade() -> None:
    op.drop_column("terminals", "platform_config")
    op.drop_column("terminals", "platform")
    op.drop_column("boxes", "default_platform")
