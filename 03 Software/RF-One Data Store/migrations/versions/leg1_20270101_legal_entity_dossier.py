"""Add canonical Legal Entity dossier, site opening hours and compliance registry.

Revision ID: leg1_20270101
Revises: mg5_20261228

Additive: four new tables, no existing row/field modified. DDL is applied
explicitly by a migration operator, never at web application startup.
"""
from alembic import op
import sqlalchemy as sa

revision = "leg1_20270101"
down_revision = "mg5_20261228"
branch_labels = None
depends_on = None

def upgrade():
    op.create_table("rfone_legal_entity_profiles",
        sa.Column("legal_entity_id",sa.Integer(),sa.ForeignKey("legal_entities.id",ondelete="CASCADE"),primary_key=True),
        sa.Column("legal_form",sa.String(60)),
        sa.Column("incorporation_state",sa.String(60)),
        sa.Column("incorporation_date",sa.Date()),
        sa.Column("sunbiz_document_number",sa.String(80)),
        sa.Column("ein_ciphertext",sa.String(500)),
        sa.Column("ein_last4",sa.String(4)),
        sa.Column("registered_agent_name",sa.String(160)),
        sa.Column("registered_agent_address",sa.String(400)),
        sa.Column("principal_address",sa.String(400)),
        sa.Column("mailing_address",sa.String(400)),
        sa.Column("phone",sa.String(50)),
        sa.Column("email",sa.String(255)),
        sa.Column("website",sa.String(255)),
        sa.Column("contact_person",sa.String(160)),
        sa.Column("notes",sa.Text()),
        sa.Column("updated_at",sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()))
    op.create_table("rfone_location_profiles",
        sa.Column("location_id",sa.Integer(),sa.ForeignKey("locations.id",ondelete="CASCADE"),primary_key=True),
        sa.Column("trade_name",sa.String(255)),
        sa.Column("street_address",sa.String(255)),
        sa.Column("address_line_2",sa.String(255)),
        sa.Column("city",sa.String(120)),
        sa.Column("state",sa.String(60)),
        sa.Column("postal_code",sa.String(30)),
        sa.Column("country",sa.String(90)),
        sa.Column("phone",sa.String(50)),
        sa.Column("email",sa.String(255)),
        sa.Column("website",sa.String(255)),
        sa.Column("seats_indoor",sa.Integer()),
        sa.Column("seats_outdoor",sa.Integer()),
        sa.Column("public_notes",sa.Text()),
        sa.Column("updated_at",sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()))
    op.create_table("rfone_location_opening_hours",
        sa.Column("location_id",sa.Integer(),sa.ForeignKey("locations.id",ondelete="CASCADE"),primary_key=True),
        sa.Column("weekday",sa.Integer(),primary_key=True),
        sa.Column("closed",sa.Boolean(),nullable=False,server_default=sa.true()),
        sa.Column("opening_time",sa.Time()),
        sa.Column("closing_time",sa.Time()),
        sa.Column("closes_next_day",sa.Boolean(),nullable=False,server_default=sa.false()),
        sa.Column("updated_at",sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.CheckConstraint("weekday >= 0 AND weekday <= 6",name="ck_location_opening_weekday"))
    op.create_table("rfone_legal_compliance_records",
        sa.Column("id",sa.Integer(),primary_key=True),
        sa.Column("legal_entity_id",sa.Integer(),sa.ForeignKey("legal_entities.id",ondelete="CASCADE"),nullable=False),
        sa.Column("location_id",sa.Integer(),sa.ForeignKey("locations.id")),
        sa.Column("kind",sa.String(20),nullable=False),
        sa.Column("name",sa.String(255),nullable=False),
        sa.Column("issuing_authority",sa.String(255)),
        sa.Column("registration_number",sa.String(140)),
        sa.Column("effective_date",sa.Date()),
        sa.Column("expiration_date",sa.Date()),
        sa.Column("status",sa.String(40)),
        sa.Column("contact",sa.String(160)),
        sa.Column("document_url",sa.String(500)),
        sa.Column("notes",sa.Text()),
        sa.Column("updated_at",sa.DateTime(timezone=True),nullable=False,server_default=sa.func.now()),
        sa.CheckConstraint("kind IN ('LICENSE','INSURANCE','CONTRACT','DOCUMENT')",name="ck_legal_record_kind"))
    op.create_index("ix_legal_compliance_by_entity","rfone_legal_compliance_records",["legal_entity_id"])

def downgrade():
    # Never silently delete real administrative records during rollback.
    db=op.get_bind()
    for table in ("rfone_legal_compliance_records","rfone_location_opening_hours",
                  "rfone_location_profiles","rfone_legal_entity_profiles"):
        n=db.execute(sa.text(f"SELECT COUNT(*) FROM {table}")).scalar_one()
        if n:
            raise RuntimeError(f"Cannot downgrade: {table} contains {n} records.")
    op.drop_index("ix_legal_compliance_by_entity",table_name="rfone_legal_compliance_records")
    op.drop_table("rfone_legal_compliance_records")
    op.drop_table("rfone_location_opening_hours")
    op.drop_table("rfone_location_profiles")
    op.drop_table("rfone_legal_entity_profiles")
