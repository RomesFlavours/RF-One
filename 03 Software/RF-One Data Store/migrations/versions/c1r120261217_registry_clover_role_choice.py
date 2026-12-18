"""Registry -> Clover: the role chosen for Clover per person and company (PR #50, Product Owner 2026-12-17).

Clover keeps one role per employee per merchant. Registry keeps any number of roles per person and site;
when a person has more than one there, the manager chooses which one is synchronized to Clover. The choice
lives on the open company membership (one company = one site/merchant, so WP and MD stay independent):
`clover_role_id`, NULL when no choice was made. Additive only: one nullable column, no row is changed.
"""
from alembic import op
import sqlalchemy as sa

revision = 'c1r120261217'
down_revision = 'p3m120261212'
branch_labels = None
depends_on = None

TABLE = 'rfone_person_company_memberships'


def upgrade():
    if 'clover_role_id' in {c['name'] for c in sa.inspect(op.get_bind()).get_columns(TABLE)}:
        return
    with op.batch_alter_table(TABLE) as batch:
        batch.add_column(sa.Column('clover_role_id', sa.Integer(), nullable=True))
        batch.create_foreign_key('fk_company_membership_clover_role', 'restaurant_roles', ['clover_role_id'], ['id'])


def downgrade():
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_constraint('fk_company_membership_clover_role', type_='foreignkey')
        batch.drop_column('clover_role_id')
