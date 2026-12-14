"""Compensation per Location, with expected pay date and overtime hours (COMPENSATION_PER_LOCATION_001).

Product Owner, 2026-12-13 (Conoscenza 204): each Location has its own LLC and payroll;
the hours of one person at two Locations stay apart; each Location may have its own
worked period and pay date.

Additive only:
  * payroll_calculation_runs: location_id, expected_pay_date
  * approved_compensation_snapshots: location_id, expected_pay_date (existing snapshots
    keep NULL: they are preserved exactly as approved)
  * employee_payroll_calculations / approved_employee_compensation_results: overtime_hours
  * payroll_runs: location_id
  * compensation_reconciliations: expected_pay_date, actual_pay_date, pay_date_status

Data: an OPEN or CALCULATED run without a Location gets one only when its Legal Entity
has exactly one Location through an open Restaurant link. Every other run keeps NULL and
asks for an explicit selection. No pay date is ever invented. APPROVED/EXPORTED/CLOSED
runs and their snapshots are not touched.
"""
from alembic import op
import sqlalchemy as sa

revision = 'c2l120261213'
down_revision = 'r2e120261205'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('payroll_calculation_runs') as batch:
        batch.add_column(sa.Column('location_id', sa.Integer(), nullable=True))
        batch.add_column(sa.Column('expected_pay_date', sa.Date(), nullable=True))
        batch.create_foreign_key('fk_payroll_calculation_runs_location_id', 'locations', ['location_id'], ['id'])
        batch.create_index('ix_payroll_calculation_runs_location_id', ['location_id'])

    with op.batch_alter_table('approved_compensation_snapshots') as batch:
        batch.add_column(sa.Column('location_id', sa.Integer(), nullable=True))
        batch.add_column(sa.Column('expected_pay_date', sa.Date(), nullable=True))
        batch.create_foreign_key('fk_approved_compensation_snapshots_location_id', 'locations',
                                 ['location_id'], ['id'])

    with op.batch_alter_table('employee_payroll_calculations') as batch:
        batch.add_column(sa.Column('overtime_hours', sa.Numeric(12, 4), nullable=True))

    with op.batch_alter_table('approved_employee_compensation_results') as batch:
        batch.add_column(sa.Column('overtime_hours', sa.Numeric(12, 4), nullable=True))

    with op.batch_alter_table('payroll_runs') as batch:
        batch.add_column(sa.Column('location_id', sa.Integer(), nullable=True))
        batch.create_foreign_key('fk_payroll_runs_location_id', 'locations', ['location_id'], ['id'])
        batch.create_index('ix_payroll_runs_location_id', ['location_id'])

    with op.batch_alter_table('compensation_reconciliations') as batch:
        batch.add_column(sa.Column('expected_pay_date', sa.Date(), nullable=True))
        batch.add_column(sa.Column('actual_pay_date', sa.Date(), nullable=True))
        batch.add_column(sa.Column('pay_date_status', sa.String(24), nullable=True))

    # Open runs: the Location only where the Legal Entity -> Location relation is unique.
    op.execute(sa.text("""
        UPDATE payroll_calculation_runs
           SET location_id = (
               SELECT MIN(rl.location_id)
                 FROM restaurants r
                 JOIN restaurant_locations rl ON rl.restaurant_id = r.id AND rl.valid_to IS NULL
                WHERE r.legal_entity_id = payroll_calculation_runs.legal_entity_id)
         WHERE location_id IS NULL
           AND status IN ('OPEN', 'CALCULATED')
           AND (SELECT COUNT(DISTINCT rl.location_id)
                  FROM restaurants r
                  JOIN restaurant_locations rl ON rl.restaurant_id = r.id AND rl.valid_to IS NULL
                 WHERE r.legal_entity_id = payroll_calculation_runs.legal_entity_id) = 1
    """))


def downgrade():
    with op.batch_alter_table('compensation_reconciliations') as batch:
        batch.drop_column('pay_date_status')
        batch.drop_column('actual_pay_date')
        batch.drop_column('expected_pay_date')
    with op.batch_alter_table('payroll_runs') as batch:
        batch.drop_index('ix_payroll_runs_location_id')
        batch.drop_constraint('fk_payroll_runs_location_id', type_='foreignkey')
        batch.drop_column('location_id')
    with op.batch_alter_table('approved_employee_compensation_results') as batch:
        batch.drop_column('overtime_hours')
    with op.batch_alter_table('employee_payroll_calculations') as batch:
        batch.drop_column('overtime_hours')
    with op.batch_alter_table('approved_compensation_snapshots') as batch:
        batch.drop_constraint('fk_approved_compensation_snapshots_location_id', type_='foreignkey')
        batch.drop_column('expected_pay_date')
        batch.drop_column('location_id')
    with op.batch_alter_table('payroll_calculation_runs') as batch:
        batch.drop_index('ix_payroll_calculation_runs_location_id')
        batch.drop_constraint('fk_payroll_calculation_runs_location_id', type_='foreignkey')
        batch.drop_column('expected_pay_date')
        batch.drop_column('location_id')
