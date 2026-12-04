"""Hire flow: site and planned role on the Selection position, one entry per person sent to Training
(HIRE_FLOW_001, Product Owner 2026-12-03).

Parent: r5a120261129, the revision of AWS rfone-dev on 2026-12-03. The pending Mercury migration
m1e120261120 is re-parented after this one (r5a120261129 -> h1f120261203 -> m1e120261120), so the history
stays a single line for later releases.

Additive only: two nullable columns on `selection_workspace_positions` and one new empty table. No existing
row is read or changed. Positions without a site or planned role are completed once by the manager before
Send to Training.
"""
from alembic import op
import sqlalchemy as sa

revision = 'h1f120261203'
down_revision = 'r5a120261129'
branch_labels = None
depends_on = None


def _has_table(name):
    # A brand-new database built by this chain alone (SQLite tests) has no Selection workspace tables: they are
    # created by the Selection service. On AWS the table exists and this revision is already applied unchanged.
    return sa.inspect(op.get_bind()).has_table(name)


def upgrade():
    if _has_table('selection_workspace_positions'):
        with op.batch_alter_table('selection_workspace_positions') as batch:
            batch.add_column(sa.Column('restaurant_id', sa.Integer(), sa.ForeignKey('restaurants.id', name='fk_sel_ws_position_restaurant'), nullable=True))
            batch.add_column(sa.Column('planned_role_id', sa.Integer(), sa.ForeignKey('restaurant_roles.id', name='fk_sel_ws_position_planned_role'), nullable=True))
    op.create_table(
        'hire_flow_entries',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('selection_id', sa.Integer(), sa.ForeignKey('selection_workspace_position_candidates.id'), nullable=True, unique=True),
        sa.Column('person_id', sa.Integer(), sa.ForeignKey('candidate_persons.id'), nullable=True),
        sa.Column('employee_id', sa.Integer(), sa.ForeignKey('employees.id'), nullable=True),
        sa.Column('restaurant_id', sa.Integer(), sa.ForeignKey('restaurants.id'), nullable=False),
        sa.Column('planned_role_id', sa.Integer(), sa.ForeignKey('restaurant_roles.id'), nullable=False),
        sa.Column('status', sa.String(24), nullable=False),
        sa.Column('name', sa.String(255), nullable=False, server_default=''),
        sa.Column('email', sa.String(255), nullable=False, server_default=''),
        sa.Column('phone', sa.String(64), nullable=False, server_default=''),
        sa.Column('invitation_id', sa.Integer(), sa.ForeignKey('training_enrollment_invitations.id'), nullable=True),
        sa.Column('invite_state', sa.String(16), nullable=False, server_default='PENDING'),
        sa.Column('invite_message', sa.Text(), nullable=False, server_default=''),
        sa.Column('clover_employee_id', sa.String(128), nullable=True),
        sa.Column('clover_entry_state', sa.String(16), nullable=False, server_default='PENDING'),
        sa.Column('clover_entry_message', sa.Text(), nullable=False, server_default=''),
        sa.Column('clover_entry_roles', sa.JSON(), nullable=True),
        sa.Column('clover_hire_state', sa.String(16), nullable=False, server_default='PENDING'),
        sa.Column('clover_hire_message', sa.Text(), nullable=False, server_default=''),
        sa.Column('created_by_id', sa.Integer(), sa.ForeignKey('rfone_accounts.id'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('hired_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('hired_by_id', sa.Integer(), sa.ForeignKey('rfone_accounts.id'), nullable=True),
    )
    op.create_index('ix_hire_flow_entries_person_id', 'hire_flow_entries', ['person_id'])
    op.create_index('ix_hire_flow_entries_employee_id', 'hire_flow_entries', ['employee_id'])


def downgrade():
    op.drop_index('ix_hire_flow_entries_employee_id', table_name='hire_flow_entries')
    op.drop_index('ix_hire_flow_entries_person_id', table_name='hire_flow_entries')
    op.drop_table('hire_flow_entries')
    if _has_table('selection_workspace_positions'):
        with op.batch_alter_table('selection_workspace_positions') as batch:
            batch.drop_column('planned_role_id')
            batch.drop_column('restaurant_id')
