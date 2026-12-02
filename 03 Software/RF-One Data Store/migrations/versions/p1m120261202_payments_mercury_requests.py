"""payments to registered employees, queued in Mercury for approval

Revision ID: p1m120261202
Revises: m1e120261120
Create Date: 2026-12-02

PAYMENTS_MERCURY_001 (Product Owner approval, 2 Dec 2026).

Additive only: five new tables, no existing table, column or row is changed.
  * payment_execution_sources: the one Mercury account payments leave from
    (one active row per provider, enforced by a partial unique index).
  * payment_request_batches / payment_request_lines: each line pays one
    registered employee for one beneficiary company; paying and beneficiary
    legal entities are both stored; the idempotency key and Mercury's request
    id are unique.
  * supplier_external_payment_accounts: a Supplier's Mercury recipient (the
    vendor counterpart of employee_external_payment_accounts).
  * payment_recipient_link_events: who linked an employee or supplier to a
    Mercury recipient (employee_external_payment_accounts itself is not altered).
A line pays exactly one employee or one supplier (CHECK). A batch may come
from one FINAL Tips calculation run, at most once (unique).
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "p1m120261202"
down_revision: str | None = "m1e120261120"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "payment_execution_sources",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("provider_account_id", sa.String(64), nullable=False),
        sa.Column("label", sa.String(120)),
        sa.Column("paying_legal_entity_id", sa.Integer(), sa.ForeignKey("legal_entities.id"), nullable=False),
        sa.Column("max_line_amount_minor", sa.Integer(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_by_account_id", sa.Integer(), sa.ForeignKey("rfone_accounts.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("deactivated_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("provider IN ('MERCURY')", name="ck_payment_execution_sources_provider"),
        sa.CheckConstraint("max_line_amount_minor > 0", name="ck_payment_execution_sources_max"),
    )
    op.create_index("uq_payment_execution_source_active", "payment_execution_sources", ["provider"], unique=True,
                    postgresql_where=sa.text("active"), sqlite_where=sa.text("active = 1"))
    op.create_table(
        "payment_request_batches",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("source_id", sa.Integer(), sa.ForeignKey("payment_execution_sources.id"), nullable=False),
        sa.Column("paying_legal_entity_id", sa.Integer(), sa.ForeignKey("legal_entities.id"), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("note", sa.String(255)),
        sa.Column("client_token", sa.String(64), nullable=False, unique=True),
        sa.Column("source_tip_run_id", sa.Integer(), sa.ForeignKey("tip_distribution_calculation_runs.id"), unique=True),
        sa.Column("created_by_account_id", sa.Integer(), sa.ForeignKey("rfone_accounts.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "supplier_external_payment_accounts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("supplier_id", sa.Integer(), sa.ForeignKey("suppliers.id"), nullable=False),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("provider_recipient_id", sa.String(64), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("provider IN ('MERCURY')", name="ck_supplier_external_payment_accounts_provider"),
    )
    op.create_index("ix_supplier_external_payment_accounts_supplier_id", "supplier_external_payment_accounts", ["supplier_id"])
    op.create_index("uq_supplier_payment_account_active", "supplier_external_payment_accounts", ["supplier_id", "provider"],
                    unique=True, postgresql_where=sa.text("is_active"), sqlite_where=sa.text("is_active = 1"))
    op.create_table(
        "payment_request_lines",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("batch_id", sa.Integer(), sa.ForeignKey("payment_request_batches.id"), nullable=False),
        sa.Column("employee_id", sa.Integer(), sa.ForeignKey("employees.id")),
        sa.Column("supplier_id", sa.Integer(), sa.ForeignKey("suppliers.id")),
        sa.Column("beneficiary_company_id", sa.Integer(), sa.ForeignKey("rfone_company_contexts.id"), nullable=False),
        sa.Column("beneficiary_legal_entity_id", sa.Integer(), sa.ForeignKey("legal_entities.id"), nullable=False),
        sa.Column("paying_legal_entity_id", sa.Integer(), sa.ForeignKey("legal_entities.id"), nullable=False),
        sa.Column("amount_minor", sa.Integer(), nullable=False),
        sa.Column("description", sa.String(120), nullable=False),
        sa.Column("recipient_link_id", sa.Integer(), sa.ForeignKey("employee_external_payment_accounts.id")),
        sa.Column("supplier_link_id", sa.Integer(), sa.ForeignKey("supplier_external_payment_accounts.id")),
        sa.Column("provider_recipient_id", sa.String(64), nullable=False),
        sa.Column("provider_note", sa.String(255), nullable=False),
        sa.Column("idempotency_key", sa.String(64)),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("message", sa.String(500)),
        sa.Column("provider_request_id", sa.String(64)),
        sa.Column("provider_status", sa.String(64)),
        sa.Column("submitted_by_account_id", sa.Integer(), sa.ForeignKey("rfone_accounts.id")),
        sa.Column("submitted_at", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("amount_minor > 0", name="ck_payment_request_lines_amount"),
        sa.CheckConstraint("status IN ('DRAFT','SUBMITTING','REQUESTED','NEEDS_ATTENTION','FAILED','CANCELLED')",
                           name="ck_payment_request_lines_status"),
        sa.UniqueConstraint("idempotency_key", name="uq_payment_request_lines_idempotency"),
        sa.UniqueConstraint("provider_request_id", name="uq_payment_request_lines_provider_request"),
        sa.CheckConstraint("(employee_id IS NOT NULL AND recipient_link_id IS NOT NULL AND supplier_id IS NULL "
                           "AND supplier_link_id IS NULL) OR (employee_id IS NULL AND recipient_link_id IS NULL "
                           "AND supplier_id IS NOT NULL AND supplier_link_id IS NOT NULL)",
                           name="ck_payment_request_lines_payee"),
    )
    op.create_index("ix_payment_request_lines_batch_id", "payment_request_lines", ["batch_id"])
    op.create_index("ix_payment_request_lines_employee_id", "payment_request_lines", ["employee_id"])
    op.create_index("ix_payment_request_lines_supplier_id", "payment_request_lines", ["supplier_id"])
    op.create_table(
        "payment_recipient_link_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("employee_id", sa.Integer(), sa.ForeignKey("employees.id")),
        sa.Column("link_id", sa.Integer(), sa.ForeignKey("employee_external_payment_accounts.id")),
        sa.Column("supplier_id", sa.Integer(), sa.ForeignKey("suppliers.id")),
        sa.Column("supplier_link_id", sa.Integer(), sa.ForeignKey("supplier_external_payment_accounts.id")),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("account_id", sa.Integer(), sa.ForeignKey("rfone_accounts.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_payment_recipient_link_events_employee_id", "payment_recipient_link_events", ["employee_id"])
    op.create_index("ix_payment_recipient_link_events_supplier_id", "payment_recipient_link_events", ["supplier_id"])


def downgrade() -> None:
    op.drop_index("ix_payment_recipient_link_events_supplier_id", "payment_recipient_link_events")
    op.drop_index("ix_payment_recipient_link_events_employee_id", "payment_recipient_link_events")
    op.drop_table("payment_recipient_link_events")
    op.drop_index("ix_payment_request_lines_supplier_id", "payment_request_lines")
    op.drop_index("ix_payment_request_lines_employee_id", "payment_request_lines")
    op.drop_index("ix_payment_request_lines_batch_id", "payment_request_lines")
    op.drop_table("payment_request_lines")
    op.drop_index("uq_supplier_payment_account_active", "supplier_external_payment_accounts")
    op.drop_index("ix_supplier_external_payment_accounts_supplier_id", "supplier_external_payment_accounts")
    op.drop_table("supplier_external_payment_accounts")
    op.drop_table("payment_request_batches")
    op.drop_index("uq_payment_execution_source_active", "payment_execution_sources")
    op.drop_table("payment_execution_sources")
