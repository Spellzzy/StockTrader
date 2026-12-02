"""add daily_pick slot and same-day close performance

Revision ID: 9b1e4d2c7f30
Revises: 7c46ac6bf1f6
Create Date: 2026-12-02 17:10:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '9b1e4d2c7f30'
down_revision: Union[str, None] = '7c46ac6bf1f6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 已有记录都是 15:30 收盘版，统一回填为 pm；唯一键随之改为 (pick_date, slot)，
    # 这样同一天 11:30 与 15:30 两期记录可以并存。
    with op.batch_alter_table('daily_picks', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column('slot', sa.String(length=8), nullable=False, server_default='pm')
        )
        batch_op.add_column(sa.Column('avg_same_close_pct', sa.Float(), nullable=True))
        batch_op.drop_constraint('uq_daily_picks_date', type_='unique')
        batch_op.create_unique_constraint(
            'uq_daily_picks_date_slot', ['pick_date', 'slot']
        )


def downgrade() -> None:
    with op.batch_alter_table('daily_picks', schema=None) as batch_op:
        batch_op.drop_constraint('uq_daily_picks_date_slot', type_='unique')
        batch_op.create_unique_constraint('uq_daily_picks_date', ['pick_date'])
        batch_op.drop_column('avg_same_close_pct')
        batch_op.drop_column('slot')
