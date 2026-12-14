"""Record who confirmed approving a Compensation snapshot without FINAL Tips, and when.

Product Owner decision 2026-12-13 ("Conferma per Tips assenti e provenienza
Clover dei turni"): only an explicit Yes allows approval without FINAL Tips;
the confirmation is kept on the immutable snapshot. Additive only: existing
snapshots keep NULL — a confirmation is never invented for history.
"""

import sqlalchemy as sa
from alembic import op

revision = "c2u120261213"
down_revision = "c2t120261213"
branch_labels = None
depends_on = None

_TABLE = "approved_compensation_snapshots"
_CHECK = "ck_approved_compensation_snapshot_tips_omission_confirmation"
_FK = "fk_approved_compensation_snapshot_tips_omission_account"


def upgrade():
    with op.batch_alter_table(_TABLE) as batch:
        batch.add_column(sa.Column("tips_omission_confirmed_by", sa.String(255), nullable=True))
        batch.add_column(sa.Column("tips_omission_confirmed_by_account_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("tips_omission_confirmed_at", sa.DateTime(timezone=True), nullable=True))
        batch.create_foreign_key(_FK, "rfone_accounts", ["tips_omission_confirmed_by_account_id"], ["id"])
        batch.create_check_constraint(
            _CHECK,
            "(tips_omission_confirmed_by IS NULL AND tips_omission_confirmed_at IS NULL) OR "
            "(tips_omission_confirmed_by IS NOT NULL AND tips_omission_confirmed_at IS NOT NULL)",
        )


def downgrade():
    connection = op.get_bind()
    table = sa.table(_TABLE, sa.column("tips_omission_confirmed_at", sa.DateTime(timezone=True)))
    if connection.execute(sa.select(sa.literal(1)).select_from(table)
                          .where(table.c.tips_omission_confirmed_at.is_not(None)).limit(1)).first():
        raise RuntimeError(
            "Cannot downgrade: approved snapshots record a confirmation to approve without FINAL Tips, "
            "and dropping it would erase who confirmed."
        )
    with op.batch_alter_table(_TABLE) as batch:
        batch.drop_constraint(_CHECK, type_="check")
        batch.drop_constraint(_FK, type_="foreignkey")
        batch.drop_column("tips_omission_confirmed_at")
        batch.drop_column("tips_omission_confirmed_by_account_id")
        batch.drop_column("tips_omission_confirmed_by")
