"""Registry Roles & Areas: the area of each role, per company (REGISTRY_ROLE_AREA_001).

Additive only: one new empty table. No existing row is read or changed. Until a
company has a row for a role, the role's area is read from the existing catalog
link (`operational_area_roles`) when that link names exactly one active area, so
every current value is preserved.
"""
from alembic import op
import sqlalchemy as sa

revision = 'r5a120261129'
down_revision = 'w4d120261128'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'registry_company_role_areas',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('company_id', sa.Integer(), sa.ForeignKey('rfone_company_contexts.id'), nullable=False),
        sa.Column('restaurant_role_id', sa.Integer(), sa.ForeignKey('restaurant_roles.id'), nullable=False),
        sa.Column('operational_area_id', sa.Integer(), sa.ForeignKey('operational_areas.id'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('updated_by_account_id', sa.Integer(), sa.ForeignKey('rfone_accounts.id'), nullable=True),
        sa.UniqueConstraint('company_id', 'restaurant_role_id', name='uq_registry_company_role_area'),
    )
    op.create_index('ix_registry_company_role_areas_company_id', 'registry_company_role_areas', ['company_id'])


def downgrade():
    op.drop_index('ix_registry_company_role_areas_company_id', table_name='registry_company_role_areas')
    op.drop_table('registry_company_role_areas')
