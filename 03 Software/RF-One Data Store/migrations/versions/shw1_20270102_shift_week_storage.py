"""Shift centralized drafts, consolidated snapshots and immutable history.

Revision ID: shw1_20270102
Revises: leg1_20270101
Additive and isolated: does not touch employee shifts, Clover, tips or payroll.
"""
from alembic import op
import sqlalchemy as sa
revision="shw1_20270102"
down_revision="leg1_20270101"
branch_labels=None
depends_on=None

def upgrade():
    op.create_table(
        "rfone_shift_weeks",
        sa.Column("id",sa.Integer(),primary_key=True),
        sa.Column("location_id",sa.Integer(),sa.ForeignKey("locations.id",ondelete="CASCADE"),nullable=False),
        sa.Column("area",sa.String(3),nullable=False),
        sa.Column("week_start",sa.Date(),nullable=False),
        sa.Column("version",sa.Integer(),nullable=False),
        sa.Column("status",sa.String(20),nullable=False),
        sa.Column("snapshot",sa.JSON(),nullable=False),
        sa.Column("updated_by",sa.Integer(),sa.ForeignKey("rfone_accounts.id"),nullable=False),
        sa.Column("updated_at",sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.UniqueConstraint("location_id","area","week_start",name="uq_rfone_shift_week_location_area_start"),
        sa.CheckConstraint("area IN ('FOH','BOH')",name="ck_rfone_shift_week_area"),
        sa.CheckConstraint("version >= 1",name="ck_rfone_shift_week_version"),
    )
    op.create_table(
        "rfone_shift_week_revisions",
        sa.Column("id",sa.Integer(),primary_key=True),
        sa.Column("week_id",sa.Integer(),sa.ForeignKey("rfone_shift_weeks.id",ondelete="CASCADE"),nullable=False),
        sa.Column("version",sa.Integer(),nullable=False),
        sa.Column("action",sa.String(20),nullable=False),
        sa.Column("snapshot",sa.JSON(),nullable=False),
        sa.Column("actor_id",sa.Integer(),sa.ForeignKey("rfone_accounts.id"),nullable=False),
        sa.Column("created_at",sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.UniqueConstraint("week_id","version",name="uq_rfone_shift_week_revision"),
        sa.CheckConstraint("action IN ('SAVE_DRAFT','CONSOLIDATE')",name="ck_rfone_shift_revision_action"),
    )
    op.create_index("ix_rfone_shift_revision_week", "rfone_shift_week_revisions",["week_id","created_at"])

def downgrade():
    op.drop_index("ix_rfone_shift_revision_week",table_name="rfone_shift_week_revisions")
    op.drop_table("rfone_shift_week_revisions")
    op.drop_table("rfone_shift_weeks")
