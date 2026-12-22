"""The monthly "who no longer works here?" email: registry_monthly_staff_checks, 2026-12-22.

One row per month (YYYY-MM, the month that ended). It keeps the turn of the email, so every web worker shares ONE
email a month, its result, and the "still works here" answers. Parent: r9d120261221. On AWS apply exactly
`alembic upgrade m1e120261222`. Additive: one new table. Before it is applied nothing is sent.
"""
from alembic import op
import sqlalchemy as sa

revision = 'm1e120261222'
down_revision = 'r9d120261221'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'registry_monthly_staff_checks',
        sa.Column('month', sa.String(7), primary_key=True),
        sa.Column('tried_day', sa.String(10), nullable=True),
        sa.Column('sent', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('done', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('result', sa.JSON(), nullable=True),
        sa.Column('still_here', sa.JSON(), nullable=False),
    )


def downgrade():
    op.drop_table('registry_monthly_staff_checks')
