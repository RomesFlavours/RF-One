"""Optional encrypted Registry banking details; no employee data backfill."""
from alembic import op
import sqlalchemy as sa

revision = "r3b120261216"
down_revision = "p3m120261212"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "employee_banking_information",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("employee_id", sa.Integer(), sa.ForeignKey("employees.id"), nullable=False),
        sa.Column("record_key", sa.String(36), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.UniqueConstraint("employee_id", name="uq_employee_banking_information_employee"),
        sa.UniqueConstraint("record_key"),
    )


def downgrade():
    # A rollback must never silently discard configured banking details.
    count = op.get_bind().execute(sa.text("SELECT COUNT(*) FROM employee_banking_information")).scalar_one()
    if count:
        raise RuntimeError("Banking information exists; preserve it before downgrading.")
    op.drop_table("employee_banking_information")
