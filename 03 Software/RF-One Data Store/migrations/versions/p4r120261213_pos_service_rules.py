"""POS rules of service: pos_service_rules (one row per location), 2026-12-13.

Parent: p2d120261212, the revision applied on AWS rfone-dev on 2026-12-12. p3m120261212 now joins this
branch with the pending Registry/Mercury chain so the tree keeps a single head. On AWS apply exactly
`alembic upgrade p4r120261213`. Additive: one new table, nothing existing changes.
"""
from alembic import op
import sqlalchemy as sa

revision = 'p4r120261213'
down_revision = 'p2d120261212'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'pos_service_rules',
        sa.Column('location_id', sa.Integer(), sa.ForeignKey('locations.id'), primary_key=True),
        sa.Column('rules', sa.JSON(), nullable=False),
        sa.Column('updated_by_id', sa.Integer(), sa.ForeignKey('rfone_accounts.id'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table('pos_service_rules')
