"""Allow intentionally omitted Tips in Compensation calculations and snapshots."""

import sqlalchemy as sa
from alembic import op

revision = "c2t120261213"
down_revision = "c2l120261213"
branch_labels = None
depends_on = None

_TABLES = ("employee_payroll_calculations", "approved_employee_compensation_results")


def upgrade():
    for name in _TABLES:
        with op.batch_alter_table(name) as batch:
            batch.alter_column("tips_amount", existing_type=sa.Numeric(12, 2), nullable=True)


def downgrade():
    connection = op.get_bind()
    for name in _TABLES:
        table = sa.table(name, sa.column("tips_amount", sa.Numeric(12, 2)))
        if connection.execute(sa.select(sa.literal(1)).select_from(table)
                              .where(table.c.tips_amount.is_(None)).limit(1)).first():
            raise RuntimeError("Cannot downgrade while Compensation contains intentionally omitted Tips.")
    for name in reversed(_TABLES):
        with op.batch_alter_table(name) as batch:
            batch.alter_column("tips_amount", existing_type=sa.Numeric(12, 2), nullable=False)
