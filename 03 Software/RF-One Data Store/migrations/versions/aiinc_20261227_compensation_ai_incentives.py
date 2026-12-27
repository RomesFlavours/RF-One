"""AI incentive rule versions and staging source evidence."""
from alembic import op
from rfone_data_store.payroll_calculation.ai_incentive_engine import AIIncentiveRule,KitchenEvidence
revision='aiinc_20261227'
down_revision='mb2_20261227'
branch_labels=None
depends_on=None
def upgrade():
    AIIncentiveRule.__table__.create(op.get_bind(),checkfirst=True)
    KitchenEvidence.__table__.create(op.get_bind(),checkfirst=True)
def downgrade():
    KitchenEvidence.__table__.drop(op.get_bind(),checkfirst=True)
    AIIncentiveRule.__table__.drop(op.get_bind(),checkfirst=True)
