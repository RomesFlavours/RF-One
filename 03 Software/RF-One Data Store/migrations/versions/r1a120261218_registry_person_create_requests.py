"""Registry Add person: one submission creates one card (REGISTRY_ADD_PERSON_001, Product Owner 2026-12-18).

The Add person modal sends a token generated when it opens. The token is inserted, as primary key, in the same
transaction that creates the card, so a repeated or simultaneous submission of the same form waits for the first
one and then finds its card instead of creating a second person (and a second Clover employee).
Additive only: one new table, no existing row or column is changed.
"""
from alembic import op
import sqlalchemy as sa

revision = 'r1a120261218'
down_revision = 'c1r120261217'
branch_labels = None
depends_on = None

TABLE = 'registry_person_create_requests'


def upgrade():
    if TABLE in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        TABLE,
        sa.Column('token', sa.String(64), primary_key=True),
        sa.Column('employee_id', sa.Integer(), sa.ForeignKey('employees.id'), nullable=True),
        sa.Column('account_id', sa.Integer(), sa.ForeignKey('rfone_accounts.id'), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index('ix_registry_person_create_requests_employee_id', TABLE, ['employee_id'])


def downgrade():
    op.drop_index('ix_registry_person_create_requests_employee_id', table_name=TABLE)
    op.drop_table(TABLE)
