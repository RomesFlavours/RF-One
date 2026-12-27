"""Separate incentive pools and individual rules, preserving legacy configurations."""
from alembic import op
from sqlalchemy.orm import Session
from rfone_data_store.payroll_calculation import incentive_rules as svc
revision = "mb2_20261227"
down_revision = "mb1_20261227"
branch_labels = None
depends_on = None

def upgrade():
    conn = op.get_bind()
    svc.IncentivePool.__table__.create(conn, checkfirst=True)
    svc.IncentiveRule.__table__.create(conn, checkfirst=True)
    with Session(bind=conn) as db:
        svc.migrate_legacy(db)
        db.flush()

def downgrade():
    svc.IncentiveRule.__table__.drop(op.get_bind(), checkfirst=True)
    svc.IncentivePool.__table__.drop(op.get_bind(), checkfirst=True)
