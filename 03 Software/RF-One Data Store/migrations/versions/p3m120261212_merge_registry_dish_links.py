"""Merge point: the Registry/Mercury chain (r2e120261205, then je120261214 Compensation overtime) and the POS branch
(p2d120261212, then p4r120261213), 2026-12-12; je120261214 joined on 2026-12-14 after PR #28 was merged.

p2d120261212 was applied on AWS on top of p1o120261203 before the pending Mercury and Registry revisions.
This empty revision joins the two branches so the tree has a single head. No schema change.
"""

revision = 'p3m120261212'
down_revision = ('je120261214', 'p4r120261213')
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
