"""Management bonus location rules. Additive; staging overlay may have already installed the table."""
from alembic import op
from rfone_data_store.payroll_calculation.management_bonus import ManagementBonusRule
revision = "mb1_20261227"
down_revision = "mg3_20261227"
branch_labels = None
depends_on = None

def upgrade():
    ManagementBonusRule.__table__.create(op.get_bind(), checkfirst=True)

def downgrade():
    ManagementBonusRule.__table__.drop(op.get_bind(), checkfirst=True)
