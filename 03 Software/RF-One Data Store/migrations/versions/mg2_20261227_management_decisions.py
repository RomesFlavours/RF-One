"""Management decision log: append-only decision and outcome history."""
from alembic import op
import sqlalchemy as sa

revision = "mg2_20261227"
down_revision = "mg1_20261227"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("management_decisions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("author_employee_id", sa.Integer(), sa.ForeignKey("employees.id"), nullable=False),
        sa.Column("author_account_id", sa.Integer(), sa.ForeignKey("rfone_accounts.id"), nullable=False),
        sa.Column("author_identity_id", sa.Integer(), sa.ForeignKey("acting_identities.id"), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("expected_result", sa.Text(), nullable=False),
        sa.Column("reference", sa.Text()),
        sa.Column("decision_date", sa.Date(), nullable=False),
        sa.Column("review_date", sa.Date(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("review_date >= decision_date", name="ck_mgmt_decision_review_date"))
    op.create_index("ix_management_decisions_author_employee_id", "management_decisions", ["author_employee_id"])
    op.create_table("management_decision_reviews",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("decision_id", sa.Integer(), sa.ForeignKey("management_decisions.id"), nullable=False),
        sa.Column("reviewer_account_id", sa.Integer(), sa.ForeignKey("rfone_accounts.id"), nullable=False),
        sa.Column("reviewer_identity_id", sa.Integer(), sa.ForeignKey("acting_identities.id"), nullable=False),
        sa.Column("actual_result", sa.Text(), nullable=False),
        sa.Column("assessment", sa.Text(), nullable=False),
        sa.Column("next_review_date", sa.Date()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    op.create_index("ix_management_decision_reviews_decision_id", "management_decision_reviews", ["decision_id"])


def downgrade():
    op.drop_table("management_decision_reviews")
    op.drop_table("management_decisions")
