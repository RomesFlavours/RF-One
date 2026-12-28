"""Selective verification and explicit unresolved recurring occurrences."""
from alembic import op
import sqlalchemy as sa
revision = "mg4_20261227"
down_revision = "c0adp20261227"
branch_labels = None
depends_on = None

def upgrade():
    for table in ("management_activities", "management_routines"):
        op.add_column(table, sa.Column("verification_required", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.create_table("management_routine_gaps",
        sa.Column("routine_id", sa.Integer(), sa.ForeignKey("management_routines.id"), primary_key=True),
        sa.Column("due_date", sa.Date(), primary_key=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.Column("resolved_by_account_id", sa.Integer(), sa.ForeignKey("rfone_accounts.id")))

def downgrade():
    op.drop_table("management_routine_gaps")
    for table in ("management_activities", "management_routines"):
        op.drop_column(table, "verification_required")
