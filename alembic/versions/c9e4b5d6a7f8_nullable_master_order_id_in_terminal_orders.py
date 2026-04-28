"""nullable master_order_id in terminal_orders

Revision ID: c9e4b5d6a7f8
Revises: b3f2a1c9d8e7
Create Date: 2026-04-19 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c9e4b5d6a7f8'
down_revision: Union[str, Sequence[str], None] = 'b3f2a1c9d8e7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column(
        'terminal_orders',
        'master_order_id',
        existing_type=sa.Integer(),
        nullable=True,
    )


def downgrade() -> None:
    op.alter_column(
        'terminal_orders',
        'master_order_id',
        existing_type=sa.Integer(),
        nullable=False,
    )
