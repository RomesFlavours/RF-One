"""Management Essential: additive commitment, routine and history tables."""
from alembic import op
import sqlalchemy as sa

revision = "mgm120261224"
down_revision = "r3b120261216"
branch_labels = None
depends_on = None


def _preexisting_management_schema():
    """Adopt an existing identical staging schema without losing prior activity.

    Staging created these tables before recording a Management Alembic head.
    Do not accept partial tables or a schema lacking its constraints.
    """
    inspector = sa.inspect(op.get_bind())
    required = {
        "management_routines": {
            "id", "ownership_id", "title", "expected_result", "verification",
            "reference", "interval_days", "start_date", "next_due_date",
            "active", "paused_at", "paused_by_account_id",
            "created_by_account_id", "created_at",
        },
        "management_activities": {
            "id", "owner_employee_id", "routine_id", "title",
            "expected_result", "verification", "reference", "priority",
            "due_date", "checkpoint_date", "status", "next_action",
            "followup_date", "evidence", "accepted_at", "blocked_at",
            "completed_at", "verified_at", "verified_by_account_id",
            "created_by_account_id", "created_at",
        },
        "management_activity_events": {
            "id", "activity_id", "actor_account_id", "action", "detail",
            "created_at",
        },
    }
    existing = {name for name in required if inspector.has_table(name)}
    if not existing:
        return False
    if existing != set(required):
        raise RuntimeError("Partial Management tables: refusing staging migration")
    for table, fields in required.items():
        actual = {col["name"] for col in inspector.get_columns(table)}
        if not fields.issubset(actual):
            raise RuntimeError("Management schema mismatch for " + table)
    for table, names in {
        "management_routines": {"ck_mgmt_routine_interval"},
        "management_activities": {"ck_mgmt_status", "ck_mgmt_priority"},
    }.items():
        found = {c.get("name") for c in inspector.get_check_constraints(table)}
        if not names.issubset(found):
            raise RuntimeError("Management check constraint mismatch: " + table)
    unique = {c.get("name") for c in inspector.get_unique_constraints("management_activities")}
    if "uq_mgmt_routine_occurrence" not in unique:
        raise RuntimeError("Management routine uniqueness missing")
    for table, name in {
        "management_activities": "ix_management_activities_owner_employee_id",
        "management_activity_events": "ix_management_activity_events_activity_id",
    }.items():
        if name not in {i.get("name") for i in inspector.get_indexes(table)}:
            raise RuntimeError("Management index missing: " + name)
    return True


def upgrade():
    if _preexisting_management_schema():
        return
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
