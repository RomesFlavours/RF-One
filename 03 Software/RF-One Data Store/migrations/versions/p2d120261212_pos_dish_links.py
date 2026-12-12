"""POS dish cards: pos_dish_links (Training card <-> Mount Dora Clover item), 2026-12-12.

Parent: p1o120261203, the revision applied on AWS rfone-dev (read on 2026-12-12). The pending Mercury
(m1e120261120 via p1m120261203) and Registry (r2e120261205) revisions are not applied on AWS and are not
needed here; p3m120261212 joins this branch with them so the tree keeps a single head. On AWS apply exactly
`alembic upgrade p2d120261212`. Additive: one new table, nothing existing changes.
"""
from alembic import op
import sqlalchemy as sa

revision = 'p2d120261212'
down_revision = 'p1o120261203'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'pos_dish_links',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('merchant_id', sa.String(64), nullable=False),
        sa.Column('clover_item_id', sa.String(64), nullable=False),
        sa.Column('recipe_id', sa.Integer(), sa.ForeignKey('kitchen_recipes.id'), nullable=False),
        sa.Column('confirmed_by_id', sa.Integer(), sa.ForeignKey('rfone_accounts.id'), nullable=False),
        sa.Column('confirmed_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index('uq_pos_dish_links_item', 'pos_dish_links', ['merchant_id', 'clover_item_id'], unique=True)
    op.create_index('ix_pos_dish_links_recipe_id', 'pos_dish_links', ['recipe_id'])


def downgrade():
    op.drop_index('ix_pos_dish_links_recipe_id', table_name='pos_dish_links')
    op.drop_index('uq_pos_dish_links_item', table_name='pos_dish_links')
    op.drop_table('pos_dish_links')
