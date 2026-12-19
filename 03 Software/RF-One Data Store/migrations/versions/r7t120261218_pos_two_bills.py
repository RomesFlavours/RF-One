"""The "two bills" warning: pos_two_bills, 2026-12-18.

A server can open a second bill for a table in Clover Dining while the tablet already has one there. The tablet
reads today's Clover orders at most once a minute per restaurant and warns every tablet. This small table keeps
that read, shared by every web worker and instance. Parent: q6p120261218 (pos_clover_pace). On AWS apply exactly
`alembic upgrade r7t120261218`. Additive: one new table, nothing existing changes. Before it is applied each
worker keeps its own read (at most once a minute per worker).
"""
from alembic import op
import sqlalchemy as sa

revision = 'r7t120261218'
down_revision = 'q6p120261218'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'pos_two_bills',
        sa.Column('location_id', sa.Integer(), sa.ForeignKey('locations.id'), primary_key=True),
        sa.Column('next_read_at', sa.Float(), nullable=False, server_default='0'),
        sa.Column('read_at', sa.Float(), nullable=False, server_default='0'),
        sa.Column('orders', sa.JSON(), nullable=False),
    )


def downgrade():
    op.drop_table('pos_two_bills')
