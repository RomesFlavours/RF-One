"""POS drafts kept on the server: pos_drafts (one row per table assignment), 2026-12-18.

What a server tapped in for a table but did not send yet (dishes, and items set to wait for the kitchen to
release the food) used to live only on the tablet. This table keeps it on the server so a dead tablet loses
nothing. Parent: c1r120261217, the revision applied on AWS rfone-dev on 17 Dec 2026 (PR #50). On AWS
apply exactly `alembic upgrade p5d120261218`. Additive: one new table, nothing existing changes.
"""
from alembic import op
import sqlalchemy as sa

revision = 'p5d120261218'
down_revision = 'c1r120261217'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'pos_drafts',
        sa.Column('assignment_id', sa.Integer(), sa.ForeignKey('pos_table_assignments.id'), primary_key=True),
        sa.Column('draft', sa.JSON(), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table('pos_drafts')
