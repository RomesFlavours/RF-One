"""The daily duplicate check: registry_duplicate_watch, 2026-12-21.

Once a day, after 07:00 New York (after the nightly Clover download), RF-One Web lists Registry cards and Clover
profiles that may be the same person, and emails the owner and administrators when something is unresolved. This
one-row table keeps the day's turn (taken by one UPDATE, so every web worker and instance shares ONE run a day),
the "Run check now" pace and the last result. Parent: r8s120261220 (registry_sync_jobs). On AWS apply exactly
`alembic upgrade r9d120261221`. Additive: one new table, nothing existing changes. Before it is applied the check
does nothing and Registry shows no banner.
"""
from alembic import op
import sqlalchemy as sa

revision = 'r9d120261221'
down_revision = 'r8s120261220'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'registry_duplicate_watch',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('claimed_day', sa.String(10), nullable=True),
        sa.Column('claimed_at', sa.Float(), nullable=False, server_default='0'),
        sa.Column('run_now_at', sa.Float(), nullable=False, server_default='0'),
        sa.Column('checked_at', sa.Float(), nullable=False, server_default='0'),
        sa.Column('unresolved', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('people', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('total', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('found', sa.JSON(), nullable=False),
        sa.Column('emailed_day', sa.String(10), nullable=True),
        sa.Column('email_result', sa.JSON(), nullable=True),
    )


def downgrade():
    op.drop_table('registry_duplicate_watch')
