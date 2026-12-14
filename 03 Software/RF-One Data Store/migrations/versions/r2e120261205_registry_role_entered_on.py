"""Registry roles: entered-on date separate from the effective date (REGISTRY_EFFECTIVE_DATE_001).

`valid_from` on a role assignment and on a company membership stays the EFFECTIVE start,
which a manager can now set in the past and correct. `recorded_at` is new: the moment the
row was entered, never changed. Existing rows are backfilled from `valid_from`, which until
now was always the moment of entry. Additive only: nothing is deleted or rewritten.
"""
from alembic import op
import sqlalchemy as sa

revision = 'r2e120261205'
down_revision = 'p1m120261203'
branch_labels = None
depends_on = None

TABLES = ('rfone_person_company_memberships', 'rfone_role_profile_assignments')


def upgrade():
    # Idempotent: on AWS the column was added directly on 5 Dec 2026, ahead of the
    # release (the Mercury migration m1e120261120 in the same chain is not applied
    # there yet). A table that already has the column is left as it is.
    existing = sa.inspect(op.get_bind())
    for table in TABLES:
        if 'recorded_at' in {c['name'] for c in existing.get_columns(table)}:
            continue
        with op.batch_alter_table(table) as batch:
            batch.add_column(sa.Column('recorded_at', sa.DateTime(timezone=True), nullable=True))
        op.execute(sa.text(f'UPDATE {table} SET recorded_at = valid_from WHERE recorded_at IS NULL'))
        with op.batch_alter_table(table) as batch:
            batch.alter_column('recorded_at', existing_type=sa.DateTime(timezone=True), nullable=False,
                               server_default=sa.func.now())


def downgrade():
    for table in TABLES:
        with op.batch_alter_table(table) as batch:
            batch.drop_column('recorded_at')
