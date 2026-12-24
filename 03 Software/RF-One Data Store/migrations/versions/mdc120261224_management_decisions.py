"""Management decision log: append-only decision and outcome history."""
from alembic import op
import sqlalchemy as sa

revision = "mdc120261224"
down_revision = "mgm120261224"
branch_labels = None
depends_on = None


def _already_present_and_compatible():
    """The staging DB may already have these tables before the canonical revision."""
    inspector = sa.inspect(op.get_bind())
    names = ("management_decisions", "management_decision_reviews")
    present = [name for name in names if inspector.has_table(name)]
    if not present:
        return False
    if len(present) != len(names):
        raise RuntimeError("Partial Decision Log schema; refusing migration")
    required = {
        "management_decisions": {
            "id", "author_employee_id", "author_account_id",
            "author_identity_id", "title", "rationale",
            "expected_result", "reference", "decision_date",
            "review_date", "created_at",
        },
        "management_decision_reviews": {
            "id", "decision_id", "reviewer_account_id",
            "reviewer_identity_id", "actual_result", "assessment",
            "next_review_date", "created_at",
        },
    }
    for table, columns in required.items():
        actual = {c["name"] for c in inspector.get_columns(table)}
        if not columns.issubset(actual):
            raise RuntimeError("Unexpected Decision Log columns: " + table)
    checks = {c.get("name") for c in inspector.get_check_constraints("management_decisions")}
    if "ck_mgmt_decision_review_date" not in checks:
        raise RuntimeError("Decision review date constraint is missing")
    for table, index in {
        "management_decisions": "ix_management_decisions_author_employee_id",
        "management_decision_reviews": "ix_management_decision_reviews_decision_id",
    }.items():
        if index not in {c.get("name") for c in inspector.get_indexes(table)}:
            raise RuntimeError("Decision Log index missing: " + index)
    return True


def upgrade():
    if _already_present_and_compatible():
        return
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
