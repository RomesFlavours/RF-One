"""Compensation owns payroll evidence and effective-dated incentive terms."""
from alembic import op
import sqlalchemy as sa

revision = "c0adp20261227"
down_revision = "mg3_20261227"
branch_labels = None
depends_on = None

def upgrade():
    op.create_table(
        "compensation_incentive_terms",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("location_id", sa.Integer(), sa.ForeignKey("locations.id"), nullable=False),
        sa.Column("name", sa.String(180), nullable=False),
        sa.Column("valid_from", sa.Date(), nullable=False),
        sa.Column("valid_to", sa.Date()),
        sa.Column("instruction", sa.Text(), nullable=False),
        sa.Column("spec", sa.JSON(), nullable=False),
        sa.Column("author", sa.Integer(), sa.ForeignKey("rfone_accounts.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("location_id", "name", "valid_from", name="uq_comp_incentive_term_version"),
    )
    op.create_index("ix_compensation_incentive_terms_location_id", "compensation_incentive_terms", ["location_id"])
    op.create_table(
        "compensation_adp_reports",
        sa.Column("digest", sa.String(64), primary_key=True),
        sa.Column("company", sa.Text(), nullable=False),
        sa.Column("first_day", sa.String(10), nullable=False),
        sa.Column("last_day", sa.String(10), nullable=False),
        sa.Column("lines", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("filename", sa.Text()),
        sa.Column("original", sa.LargeBinary()),
        sa.Column("source_imported_at", sa.Text()),
    )
    op.create_table(
        "compensation_adp_allocations",
        sa.Column("id", sa.Integer(), primary_key=True),
        *[sa.Column(x, sa.Text(), nullable=False) for x in (
            "company","beneficiary","start_day","end_day","site","area","actor"
        )],
    )

def downgrade():
    tables = ("compensation_adp_allocations", "compensation_adp_reports", "compensation_incentive_terms")
    for table in tables:
        if op.get_bind().execute(sa.text("SELECT COUNT(*) FROM " + table)).scalar_one():
            raise RuntimeError("Preserve Compensation records before downgrade")
    for table in tables:
        op.drop_table(table)
