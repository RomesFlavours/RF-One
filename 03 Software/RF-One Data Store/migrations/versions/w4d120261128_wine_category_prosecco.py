"""Wines: Prosecco wine category (Product Owner 2026-11-28).

Widens the allowed values of restaurant_wines.category from RED/WHITE/ROSE
to RED/WHITE/ROSE/PROSECCO. No row changes; existing wines keep their
category.
"""
from alembic import op

revision = "w4d120261128"
down_revision = "w3c120261127"
branch_labels = None
depends_on = None

NEW = "category IN ('RED', 'WHITE', 'ROSE', 'PROSECCO')"


def upgrade():
    if op.get_bind().dialect.name == "sqlite":
        # Throwaway SQLite test databases cannot ALTER a constraint: the table
        # is copied with the new rule instead.
        with op.batch_alter_table("restaurant_wines", recreate="always") as batch:
            batch.drop_constraint("ck_restaurant_wines_category", type_="check")
            batch.create_check_constraint("ck_restaurant_wines_category", NEW)
        return
    op.drop_constraint("ck_restaurant_wines_category", "restaurant_wines", type_="check")
    op.create_check_constraint("ck_restaurant_wines_category", "restaurant_wines", NEW)


def downgrade():
    raise RuntimeError('Wines may already use the Prosecco category; roll back the service image only.')
