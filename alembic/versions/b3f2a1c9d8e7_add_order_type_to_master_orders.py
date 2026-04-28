"""add order_type to master_orders

Revision ID: b3f2a1c9d8e7
Revises: c44bc2280b9b
Create Date: 2026-04-19 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b3f2a1c9d8e7'
down_revision: Union[str, Sequence[str], None] = 'c44bc2280b9b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'master_orders',
        sa.Column('order_type', sa.String(20), nullable=True),
    )


def downgrade() -> None:
    op.drop_column('master_orders', 'order_type')
