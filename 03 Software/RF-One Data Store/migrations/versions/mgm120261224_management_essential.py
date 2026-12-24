"""Management Essential: additive commitment, routine and history tables."""
from alembic import op
import sqlalchemy as sa

revision = "mgm120261224"
down_revision = "r3b120261216"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("management_routines",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("ownership_id", sa.Integer(), sa.ForeignKey("process_ownerships.id"), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("expected_result", sa.Text(), nullable=False),
        sa.Column("verification", sa.Text(), nullable=False),
        sa.Column("reference", sa.Text()),
        sa.Column("interval_days", sa.Integer(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("next_due_date", sa.Date(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("paused_at", sa.DateTime(timezone=True)),
        sa.Column("paused_by_account_id", sa.Integer(), sa.ForeignKey("rfone_accounts.id")),
        sa.Column("created_by_account_id", sa.Integer(), sa.ForeignKey("rfone_accounts.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("interval_days IN (1, 7)", name="ck_mgmt_routine_interval"))
    op.create_table("management_activities",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_employee_id", sa.Integer(), sa.ForeignKey("employees.id"), nullable=False),
        sa.Column("routine_id", sa.Integer(), sa.ForeignKey("management_routines.id")),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("expected_result", sa.Text(), nullable=False),
        sa.Column("verification", sa.Text(), nullable=False),
        sa.Column("reference", sa.Text()),
        sa.Column("priority", sa.String(16), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column("checkpoint_date", sa.Date()),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("next_action", sa.Text(), nullable=False),
        sa.Column("followup_date", sa.Date()),
        sa.Column("evidence", sa.Text()),
        sa.Column("accepted_at", sa.DateTime(timezone=True)),
        sa.Column("blocked_at", sa.DateTime(timezone=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("verified_at", sa.DateTime(timezone=True)),
        sa.Column("verified_by_account_id", sa.Integer(), sa.ForeignKey("rfone_accounts.id")),
        sa.Column("created_by_account_id", sa.Integer(), sa.ForeignKey("rfone_accounts.id")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("routine_id", "due_date", name="uq_mgmt_routine_occurrence"),
        sa.CheckConstraint("status IN ('ASSIGNED','IN_PROGRESS','WAITING','BLOCKED','DONE','CANCELLED')", name="ck_mgmt_status"),
        sa.CheckConstraint("priority IN ('HIGH','NORMAL','LOW')", name="ck_mgmt_priority"))
    op.create_index("ix_management_activities_owner_employee_id", "management_activities", ["owner_employee_id"])
    op.create_table("management_activity_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("activity_id", sa.Integer(), sa.ForeignKey("management_activities.id"), nullable=False),
        sa.Column("actor_account_id", sa.Integer(), sa.ForeignKey("rfone_accounts.id")),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    op.create_index("ix_management_activity_events_activity_id", "management_activity_events", ["activity_id"])


def downgrade():
    op.drop_table("management_activity_events")
    op.drop_table("management_activities")
    op.drop_table("management_routines")
