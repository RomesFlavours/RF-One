"""Persist Registry edits pending Clover synchronization."""
import sqlalchemy as sa
from alembic import op

revision = 'r8s120261220'
down_revision = 'r7t120261218'
branch_labels = depends_on = None


def upgrade():
    op.create_table('registry_sync_jobs',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('card', sa.Integer(), nullable=False, index=True),
        sa.Column('actor', sa.Integer(), nullable=False),
        sa.Column('companies', sa.JSON(), nullable=False),
        sa.Column('result', sa.JSON()))


def downgrade():
    op.drop_table('registry_sync_jobs')
