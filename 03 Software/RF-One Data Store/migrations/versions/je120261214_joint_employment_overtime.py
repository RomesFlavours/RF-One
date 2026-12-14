"""Record confirmed joint employment and export approved overtime hours."""

import sqlalchemy as sa
from alembic import op

revision = "je120261214"
down_revision = "r2e120261205"


def upgrade():
    op.create_table(
        "joint_employment_groups",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("employee_id", sa.Integer, sa.ForeignKey("employees.id"), nullable=False),
        sa.Column("effective_from", sa.Date, nullable=False),
        sa.Column("effective_until", sa.Date),
        sa.Column("confirmed_by", sa.String(255), nullable=False),
        sa.UniqueConstraint("employee_id", "effective_from"),
        sa.CheckConstraint("effective_until IS NULL OR effective_until > effective_from",
                           name="ck_joint_employment_effective_dates"),
    )
    op.create_index("ix_joint_employment_groups_employee_id", "joint_employment_groups", ["employee_id"])
    op.create_table(
        "joint_employment_members",
        sa.Column("group_id", sa.Integer, sa.ForeignKey("joint_employment_groups.id"), primary_key=True),
        sa.Column("legal_entity_id", sa.Integer, sa.ForeignKey("legal_entities.id"), primary_key=True),
    )
    op.add_column("approved_employee_compensation_results", sa.Column("overtime_hours", sa.Numeric(12, 4)))
    op.add_column("approved_employee_compensation_results",
                  sa.Column("joint_employment", sa.Boolean, server_default=sa.false(), nullable=False))
    op.add_column("approved_employee_compensation_results", sa.Column("joint_workweeks", sa.JSON))
    op.add_column("approved_employee_compensation_results", sa.Column("straight_time_rates", sa.JSON))


def downgrade():
    connection = op.get_bind()
    groups = sa.table("joint_employment_groups")
    approved = sa.table("approved_employee_compensation_results", sa.column("overtime_hours"))
    if connection.scalar(sa.select(1).select_from(groups).limit(1)) or connection.scalar(
        sa.select(1).select_from(approved).where(approved.c.overtime_hours.is_not(None)).limit(1)
    ):
        raise RuntimeError("Downgrade would discard confirmed joint employment or approved overtime hours.")
    with op.batch_alter_table("approved_employee_compensation_results") as batch:
        batch.drop_column("straight_time_rates")
        batch.drop_column("joint_workweeks")
        batch.drop_column("joint_employment")
        batch.drop_column("overtime_hours")
    op.drop_table("joint_employment_members")
    op.drop_index("ix_joint_employment_groups_employee_id", table_name="joint_employment_groups")
    op.drop_table("joint_employment_groups")
