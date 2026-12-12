"""Merge point: the Registry/Mercury chain (r2e120261205) and POS dish cards (p2d120261212), 2026-12-12.

p2d120261212 was applied on AWS on top of p1o120261203 before the pending Mercury and Registry revisions.
This empty revision joins the two branches so the tree has a single head. No schema change.
"""

revision = 'p3m120261212'
down_revision = ('r2e120261205', 'p2d120261212')
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
