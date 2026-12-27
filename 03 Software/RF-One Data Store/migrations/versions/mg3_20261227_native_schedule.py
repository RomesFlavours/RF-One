"""Native planned execution dates are independent of deadlines and completion."""
from alembic import op
import sqlalchemy as sa
revision = "mg3_20261227"
down_revision = "mg2_20261227"
branch_labels = None
depends_on = None
TABLES = ("management_activities", "project_task", "training_assignments")
def upgrade():
    for table in TABLES:
        op.add_column(table, sa.Column("scheduled_date", sa.Date(), nullable=True))
def downgrade():
    for table in TABLES:
        op.drop_column(table, "scheduled_date")
