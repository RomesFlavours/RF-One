"""Merge point: pending Mercury migration and the POS prototype (POS_MD_PROTOTYPE_001, 2026-12-03).

AWS rfone-dev runs r5a120261129 -> h1f120261203 -> p1o120261203 (applied 2026-12-03). The Mercury migration
m1e120261120 (child of r5a120261129, not yet applied on AWS) stays unchanged; this empty revision joins the two
branches so the tree has a single head. On AWS, `upgrade head` applies m1e120261120 and then this revision.
No schema change.
"""

revision = 'p1m120261203'
down_revision = ('m1e120261120', 'p1o120261203')
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
