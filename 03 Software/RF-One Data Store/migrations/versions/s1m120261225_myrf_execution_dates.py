"""MyRF: execution dates independent of deadlines and completion.

Nullable additions preserve all existing Management, Project and Training records.
Revision follows the Management Essential migration on the MyRF staging line.
"""
from alembic import op
import sqlalchemy as sa

revision = "s1m120261225"
down_revision = "m1e120261222"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("management_activities", sa.Column("scheduled_date", sa.Date(), nullable=True))
    op.add_column("project_task", sa.Column("scheduled_date", sa.Date(), nullable=True))
    op.add_column("training_assignments", sa.Column("scheduled_date", sa.Date(), nullable=True))


def downgrade():
    op.drop_column("training_assignments", "scheduled_date")
    op.drop_column("project_task", "scheduled_date")
    op.drop_column("management_activities", "scheduled_date")
