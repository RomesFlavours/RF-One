"""POS prototype for Mount Dora: table assignments and orders sent to Clover (POS_MD_PROTOTYPE_001,
Product Owner 2026-12-03).

Parent: h1f120261203, the revision of AWS rfone-dev on 2026-12-03. Additive only: two new empty tables. No
existing row is read or changed. The pending Mercury migration m1e120261120 (not on AWS) must be re-parented
after this one when Mercury is released, to keep a single head.
"""
from alembic import op
import sqlalchemy as sa

revision = 'p1o120261203'
down_revision = 'h1f120261203'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'pos_table_assignments',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('location_id', sa.Integer(), sa.ForeignKey('locations.id'), nullable=False),
        sa.Column('physical_table_id', sa.Integer(), sa.ForeignKey('physical_tables.id'), nullable=False),
        sa.Column('table_service_id', sa.Integer(), sa.ForeignKey('table_services.id'), nullable=True),
        sa.Column('account_id', sa.Integer(), sa.ForeignKey('rfone_accounts.id'), nullable=False),
        sa.Column('guest_count', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('opened_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index('ix_pos_table_assignments_physical_table_id', 'pos_table_assignments', ['physical_table_id'])
    op.create_index('ix_pos_table_assignments_account_id', 'pos_table_assignments', ['account_id'])
    op.create_index('uq_pos_table_assignments_open_table', 'pos_table_assignments', ['physical_table_id'],
                    unique=True, postgresql_where=sa.text("status = 'OPEN'"), sqlite_where=sa.text("status = 'OPEN'"))
    op.create_table(
        'pos_orders',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('assignment_id', sa.Integer(), sa.ForeignKey('pos_table_assignments.id'), nullable=False, unique=True),
        sa.Column('account_id', sa.Integer(), sa.ForeignKey('rfone_accounts.id'), nullable=False),
        sa.Column('merchant_id', sa.String(64), nullable=False),
        sa.Column('submission_key', sa.String(64), nullable=False),
        sa.Column('marker', sa.String(64), nullable=False, unique=True),
        sa.Column('payload', sa.JSON(), nullable=False),
        sa.Column('order_state', sa.String(16), nullable=False),
        sa.Column('order_message', sa.Text(), nullable=False, server_default=''),
        sa.Column('attempt_started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('attempts', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('clover_order_id', sa.String(64), nullable=True, unique=True),
        sa.Column('clover_employee_id', sa.String(64), nullable=True),
        sa.Column('employee_state', sa.String(24), nullable=False, server_default=''),
        sa.Column('print_state', sa.String(16), nullable=False, server_default='NONE'),
        sa.Column('print_event_id', sa.String(64), nullable=True),
        sa.Column('print_device_id', sa.String(64), nullable=True),
        sa.Column('print_message', sa.Text(), nullable=False, server_default=''),
        sa.Column('print_requested_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table('pos_orders')
    op.drop_index('uq_pos_table_assignments_open_table', table_name='pos_table_assignments')
    op.drop_index('ix_pos_table_assignments_account_id', table_name='pos_table_assignments')
    op.drop_index('ix_pos_table_assignments_physical_table_id', table_name='pos_table_assignments')
    op.drop_table('pos_table_assignments')
