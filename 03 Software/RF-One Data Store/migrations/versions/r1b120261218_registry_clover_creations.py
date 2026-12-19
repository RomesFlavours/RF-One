"""Registry -> Clover: one durable creation state per card and merchant (REGISTRY_CLOVER_DUPLICATION_FIX_001,
Product Owner 2026-12-18).

Every Registry path that may create a Clover employee (Add person, Edit person > Save, the immediate sync,
«Apply to Clover», a retry) first moves this row to WORKING with a single conditional update and commits it,
so a second request (another worker, another window, a retry after a timeout) never creates the same person
twice. The row keeps UNCERTAIN until an unconfirmed creation is reconciled, the Clover ID as soon as Clover
confirms it, the possible duplicates to review, and the explicit "different person" answer for a namesake.
Additive only: one new table, no existing row or column is changed.
"""
from alembic import op
import sqlalchemy as sa

revision = 'r1b120261218'
down_revision = 'r1a120261218'
branch_labels = None
depends_on = None

TABLE = 'registry_clover_creations'


def upgrade():
    if TABLE in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        TABLE,
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('employee_id', sa.Integer(), sa.ForeignKey('employees.id'), nullable=False),
        sa.Column('merchant_id', sa.String(64), nullable=False),
        sa.Column('state', sa.String(16), nullable=False),
        sa.Column('custom_id', sa.String(64), nullable=True),
        sa.Column('clover_employee_id', sa.String(64), nullable=True),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('account_id', sa.Integer(), sa.ForeignKey('rfone_accounts.id'), nullable=True),
        sa.Column('reason', sa.String(1000), nullable=True),
        sa.Column('matches', sa.JSON(), nullable=True),
        sa.Column('confirmed', sa.JSON(), nullable=True),
        sa.UniqueConstraint('employee_id', 'merchant_id', name='uq_registry_clover_creation'),
    )


def downgrade():
    op.drop_table(TABLE)
