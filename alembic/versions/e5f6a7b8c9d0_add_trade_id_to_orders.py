"""add trade_id to master_orders and terminal_orders

Revision ID: e5f6a7b8c9d0
Revises: d1e2f3a4b5c6
Create Date: 2026-04-21 00:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = 'e5f6a7b8c9d0'
down_revision: Union[str, Sequence[str], None] = 'd1e2f3a4b5c6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Partial unique index: only one active trade per (master, coin, side)
    op.create_index(
        'uq_master_trades_active',
        'master_trades',
        ['master_id', 'coin', 'side'],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )

    op.add_column(
        'master_orders',
        sa.Column('trade_id', sa.Integer(), sa.ForeignKey('master_trades.id'), nullable=True),
    )
    op.create_index('idx_master_orders_trade_id', 'master_orders', ['trade_id'])

    op.add_column(
        'terminal_orders',
        sa.Column('trade_id', sa.Integer(), sa.ForeignKey('master_trades.id'), nullable=True),
    )
    op.create_index('idx_terminal_orders_trade_id', 'terminal_orders', ['trade_id'])


def downgrade() -> None:
    op.drop_index('idx_terminal_orders_trade_id', table_name='terminal_orders')
    op.drop_column('terminal_orders', 'trade_id')

    op.drop_index('idx_master_orders_trade_id', table_name='master_orders')
    op.drop_column('master_orders', 'trade_id')

    op.drop_index('uq_master_trades_active', table_name='master_trades')
