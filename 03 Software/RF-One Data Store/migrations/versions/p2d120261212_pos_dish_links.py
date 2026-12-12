"""POS dish cards: which Training dish card goes with a Clover item (POS Mount Dora, Shelbi 2026-12-12).

Parent: r2e120261205, the head of the shared chain. Before release, check the revision applied on AWS and
re-parent onto it if different (MIGRATIONS.md). Additive only: one new empty table. No existing row is
read or changed.
"""
from alembic import op
import sqlalchemy as sa

revision = 'p2d120261212'
down_revision = 'r2e120261205'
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
