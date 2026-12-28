"""Decision provenance and explicit bounded team delegation."""
from alembic import op
import sqlalchemy as sa
revision = "mg5_20261228"
down_revision = "mg4_20261227"
branch_labels = None
depends_on = None

def upgrade():
    with op.batch_alter_table("management_activities") as batch:
        batch.add_column(sa.Column("decision_id",sa.Integer(),nullable=True))
        batch.create_foreign_key("fk_mgmt_activity_decision","management_decisions",["decision_id"],["id"])
    op.create_index("ix_management_activities_decision_id","management_activities",["decision_id"])
    op.add_column("position_temporary_coverages",sa.Column("management_team_delegated",sa.Boolean(),nullable=False,server_default=sa.false()))

def downgrade():
    op.drop_column("position_temporary_coverages","management_team_delegated")
    op.drop_index("ix_management_activities_decision_id",table_name="management_activities")
    with op.batch_alter_table("management_activities") as batch:
        batch.drop_constraint("fk_mgmt_activity_decision",type_="foreignkey")
        batch.drop_column("decision_id")
