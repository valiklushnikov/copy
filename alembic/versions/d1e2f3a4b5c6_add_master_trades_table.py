"""add master_trades table

Revision ID: d1e2f3a4b5c6
Revises: c9e4b5d6a7f8
Create Date: 2026-04-21 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd1e2f3a4b5c6'
down_revision: Union[str, Sequence[str], None] = 'c9e4b5d6a7f8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'master_trades',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('master_id', sa.Integer(), sa.ForeignKey('masters.id'), nullable=False),
        sa.Column('coin', sa.String(20), nullable=False),
        sa.Column('side', sa.String(5), nullable=False),    # "long" | "short"
        sa.Column('status', sa.String(10), nullable=False, server_default='active'),  # "active" | "closed"
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index('idx_master_trades_master_active', 'master_trades', ['master_id', 'status'])
    op.create_index('idx_master_trades_lookup', 'master_trades', ['master_id', 'coin', 'side', 'status'])


def downgrade() -> None:
    op.drop_index('idx_master_trades_lookup', table_name='master_trades')
    op.drop_index('idx_master_trades_master_active', table_name='master_trades')
    op.drop_table('master_trades')
