"""One Clover pace per restaurant, shared by every web worker and instance: pos_clover_pace and
pos_clover_slots, 2026-12-18.

Clover allows 16 requests a second and 5 at the same time per token. Each web worker used to pace itself, so
two workers (or a second App Runner instance) could add up past that. These two small tables let every worker
take its turn from the same line. Parent: p5d120261218 (pos_drafts). On AWS apply exactly
`alembic upgrade q6p120261218`. Additive: two new tables, nothing existing changes. Before it is applied the
tablet paces each worker on its own, as before.
"""
from alembic import op
import sqlalchemy as sa

revision = 'q6p120261218'
down_revision = 'p5d120261218'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'pos_clover_pace',
        sa.Column('merchant_id', sa.String(32), primary_key=True),
        sa.Column('next_at', sa.Float(), nullable=False, server_default='0'),
    )
    op.create_table(
        'pos_clover_slots',
        sa.Column('merchant_id', sa.String(32), primary_key=True),
        sa.Column('slot', sa.Integer(), primary_key=True),
        sa.Column('holder', sa.String(96), nullable=True),
        sa.Column('lease_until', sa.Float(), nullable=False, server_default='0'),
    )


def downgrade():
    op.drop_table('pos_clover_slots')
    op.drop_table('pos_clover_pace')
