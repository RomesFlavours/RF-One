"""Payments to registered employees, queued in Mercury for a person's approval
(PAYMENTS_MERCURY_001, Product Owner approval 2 Dec 2026).

What it does:
* One central Mercury account (owned by the paying legal entity, RF Gelati LLC
  today) is the only source. It is configured explicitly; there is no
  fallback account of any kind.
* A batch holds one or more lines. Each line pays one registered employee an
  amount, with a description and a period, for one beneficiary company
  (Winter Park or Mount Dora). The paying entity and the beneficiary are both
  recorded, as the Intercompany Funding & Settlement domain requires.
* "Send to Mercury" queues each line with Mercury's request-to-send-money call.
  Nothing leaves the account until a Mercury user approves it in Mercury.

Safety rules (each one is tested in payments_mercury_validation.py):
* A line is sent at most once: its idempotency key is fixed from the line id
  and the recipient link id, the status moves to SUBMITTING and is committed
  before Mercury is called, and only DRAFT / NEEDS_ATTENTION lines (or a
  SUBMITTING line left over by a crash) can be sent again, always with the
  same key.
* A line only goes to the Mercury recipient linked to that employee when the
  line was created. If the link changed since, the line stops in
  NEEDS_ATTENTION; it is never switched to another recipient automatically.
* The same employee, amount, description and period cannot be entered twice
  (outside cancelled or failed lines).
* Every line respects the source's per-line maximum (the first real run uses
  $1.00 as maximum).
* The requester is always the logged-in account, never a form value.
Also (Product Owner, 2 Dec 2026, "flexibility ... including paying vendors" and
"automatization in calculate Tips"):
* A line can pay a Supplier (vendor) instead of an employee. The supplier's
  Restaurant gives the beneficiary company; the supplier is linked to its
  Mercury recipient the same way an employee is.
* A batch can be prepared from a FINAL Tips calculation run: one line per
  employee with a positive payable amount. Entitlements already in a Tips
  payment cycle are left out, and a run is prepared at most once.
No money moves from this module except through Mercury's approval queue.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import (Boolean, CheckConstraint, Column, Date, DateTime, ForeignKey, Index, Integer,
                        String, UniqueConstraint, func, select, text, update)

from .. import models as m
from ..access_profiles import CompanyContext, CompanyMembership
from ..technical.connectors.mercury import client as mercury

PROVIDER = "MERCURY"
UTC = timezone.utc
STATUSES = ("DRAFT", "SUBMITTING", "REQUESTED", "NEEDS_ATTENTION", "FAILED", "CANCELLED")
SENDABLE = ("DRAFT", "NEEDS_ATTENTION")
# A line left in SUBMITTING this long ago was interrupted (crash, timeout):
# it may be sent again with the SAME key, which Mercury treats as the same request.
STALE_SUBMITTING = timedelta(minutes=10)
DESCRIPTION_MAX = 120


class PaymentExecutionSource(m.Base):
    """The one account payments leave from. Exactly one active row per provider."""
    __tablename__ = "payment_execution_sources"
    __table_args__ = (
        CheckConstraint("provider IN ('MERCURY')", name="ck_payment_execution_sources_provider"),
        CheckConstraint("max_line_amount_minor > 0", name="ck_payment_execution_sources_max"),
        Index("uq_payment_execution_source_active", "provider", unique=True,
              postgresql_where=text("active"), sqlite_where=text("active = 1")),
    )
    id = Column(Integer, primary_key=True)
    provider = Column(String(16), nullable=False)
    provider_account_id = Column(String(64), nullable=False)
    label = Column(String(120))
    paying_legal_entity_id = Column(ForeignKey("legal_entities.id"), nullable=False)
    max_line_amount_minor = Column(Integer, nullable=False)
    active = Column(Boolean, nullable=False, default=True)
    created_by_account_id = Column(ForeignKey("rfone_accounts.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    deactivated_at = Column(DateTime(timezone=True))


class PaymentRequestBatch(m.Base):
    __tablename__ = "payment_request_batches"
    id = Column(Integer, primary_key=True)
    source_id = Column(ForeignKey("payment_execution_sources.id"), nullable=False)
    paying_legal_entity_id = Column(ForeignKey("legal_entities.id"), nullable=False)
    period_start = Column(Date, nullable=False)
    period_end = Column(Date, nullable=False)
    note = Column(String(255))
    # A hidden one-time token in the form, so a double click makes one batch.
    client_token = Column(String(64), nullable=False, unique=True)
    # Set when the batch was prepared from a Tips calculation run (once per run).
    source_tip_run_id = Column(ForeignKey("tip_distribution_calculation_runs.id"), unique=True)
    created_by_account_id = Column(ForeignKey("rfone_accounts.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class SupplierExternalPaymentAccount(m.Base):
    """A Supplier's Mercury recipient: the vendor counterpart of
    EmployeeExternalPaymentAccount. One active link per supplier and provider."""
    __tablename__ = "supplier_external_payment_accounts"
    __table_args__ = (
        CheckConstraint("provider IN ('MERCURY')", name="ck_supplier_external_payment_accounts_provider"),
        Index("uq_supplier_payment_account_active", "supplier_id", "provider", unique=True,
              postgresql_where=text("is_active"), sqlite_where=text("is_active = 1")),
    )
    id = Column(Integer, primary_key=True)
    supplier_id = Column(ForeignKey("suppliers.id"), nullable=False, index=True)
    provider = Column(String(16), nullable=False)
    provider_recipient_id = Column(String(64), nullable=False)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class PaymentRequestLine(m.Base):
    __tablename__ = "payment_request_lines"
    __table_args__ = (
        CheckConstraint("amount_minor > 0", name="ck_payment_request_lines_amount"),
        CheckConstraint("status IN ('DRAFT','SUBMITTING','REQUESTED','NEEDS_ATTENTION','FAILED','CANCELLED')",
                        name="ck_payment_request_lines_status"),
        UniqueConstraint("idempotency_key", name="uq_payment_request_lines_idempotency"),
        UniqueConstraint("provider_request_id", name="uq_payment_request_lines_provider_request"),
        CheckConstraint("(employee_id IS NOT NULL AND recipient_link_id IS NOT NULL AND supplier_id IS NULL "
                        "AND supplier_link_id IS NULL) OR (employee_id IS NULL AND recipient_link_id IS NULL "
                        "AND supplier_id IS NOT NULL AND supplier_link_id IS NOT NULL)",
                        name="ck_payment_request_lines_payee"),
    )
    id = Column(Integer, primary_key=True)
    batch_id = Column(ForeignKey("payment_request_batches.id"), nullable=False, index=True)
    employee_id = Column(ForeignKey("employees.id"), index=True)
    supplier_id = Column(ForeignKey("suppliers.id"), index=True)
    beneficiary_company_id = Column(ForeignKey("rfone_company_contexts.id"), nullable=False)
    beneficiary_legal_entity_id = Column(ForeignKey("legal_entities.id"), nullable=False)
    paying_legal_entity_id = Column(ForeignKey("legal_entities.id"), nullable=False)
    amount_minor = Column(Integer, nullable=False)
    description = Column(String(DESCRIPTION_MAX), nullable=False)
    recipient_link_id = Column(ForeignKey("employee_external_payment_accounts.id"))
    supplier_link_id = Column(ForeignKey("supplier_external_payment_accounts.id"))
    provider_recipient_id = Column(String(64), nullable=False)
    provider_note = Column(String(255), nullable=False)
    idempotency_key = Column(String(64))
    status = Column(String(24), nullable=False, default="DRAFT")
    message = Column(String(500))
    provider_request_id = Column(String(64))
    provider_status = Column(String(64))
    submitted_by_account_id = Column(ForeignKey("rfone_accounts.id"))
    submitted_at = Column(DateTime(timezone=True))
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class PaymentRecipientLinkEvent(m.Base):
    """Who linked which employee or supplier to which Mercury recipient, and when."""
    __tablename__ = "payment_recipient_link_events"
    id = Column(Integer, primary_key=True)
    employee_id = Column(ForeignKey("employees.id"), index=True)
    link_id = Column(ForeignKey("employee_external_payment_accounts.id"))
    supplier_id = Column(ForeignKey("suppliers.id"), index=True)
    supplier_link_id = Column(ForeignKey("supplier_external_payment_accounts.id"))
    action = Column(String(16), nullable=False)
    account_id = Column(ForeignKey("rfone_accounts.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class PaymentError(ValueError):
    """A rule refused the action; the message is shown to the person."""


def _now() -> datetime:
    return datetime.now(UTC)


def parse_amount_minor(value: str) -> int:
    text_value = (value or "").strip().replace("$", "").replace(",", "")
    try:
        amount = Decimal(text_value)
    except InvalidOperation:
        raise PaymentError(f"'{value}' is not an amount.")
    if amount <= 0 or amount != amount.quantize(Decimal("0.01")):
        raise PaymentError(f"'{value}' must be a positive amount with at most 2 decimals.")
    return int(amount * 100)


def money(minor: int | None) -> str:
    return "" if minor is None else f"${Decimal(minor) / 100:,.2f}"


# -- Source ------------------------------------------------------------------

def active_source(db) -> PaymentExecutionSource | None:
    return db.scalar(select(PaymentExecutionSource).where(
        PaymentExecutionSource.provider == PROVIDER, PaymentExecutionSource.active.is_(True)))


def set_source(db, *, actor_id: int, provider_account_id: str, paying_legal_entity_id: int,
               max_line_amount_minor: int, label: str | None, known_account_ids: set[str]) -> PaymentExecutionSource:
    """Replaces the active source. The account id must be one Mercury itself listed."""
    if provider_account_id not in known_account_ids:
        raise PaymentError("Choose a Mercury account from the list.")
    entity = db.get(m.LegalEntity, paying_legal_entity_id)
    if entity is None or entity.status != "ACTIVE":
        raise PaymentError("Choose the active legal entity that owns the Mercury account.")
    if max_line_amount_minor <= 0:
        raise PaymentError("The maximum per payment must be positive.")
    current = active_source(db)
    if current is not None:
        current.active = False
        current.deactivated_at = _now()
        db.flush()
    source = PaymentExecutionSource(provider=PROVIDER, provider_account_id=provider_account_id,
        paying_legal_entity_id=entity.id, max_line_amount_minor=max_line_amount_minor,
        label=(label or "").strip()[:120] or None, created_by_account_id=actor_id, active=True)
    db.add(source)
    db.flush()
    return source


# -- Who can be paid ---------------------------------------------------------

@dataclass(frozen=True)
class Payee:
    kind: str  # "E" employee, "S" supplier
    party_id: int
    company_id: int
    legal_entity_id: int
    name: str
    company: str
    link: object | None  # the one active Mercury link, or None

    @property
    def key(self) -> str:
        return f"{self.kind}-{self.party_id}-{self.company_id}"

    @property
    def is_supplier(self) -> bool:
        return self.kind == "S"


def active_links(db, employee_id: int) -> list[m.EmployeeExternalPaymentAccount]:
    return list(db.scalars(select(m.EmployeeExternalPaymentAccount).where(
        m.EmployeeExternalPaymentAccount.employee_id == employee_id,
        m.EmployeeExternalPaymentAccount.provider == PROVIDER,
        m.EmployeeExternalPaymentAccount.is_active.is_(True)).order_by(m.EmployeeExternalPaymentAccount.id)))


def active_supplier_links(db, supplier_id: int) -> list[SupplierExternalPaymentAccount]:
    return list(db.scalars(select(SupplierExternalPaymentAccount).where(
        SupplierExternalPaymentAccount.supplier_id == supplier_id,
        SupplierExternalPaymentAccount.provider == PROVIDER,
        SupplierExternalPaymentAccount.is_active.is_(True)).order_by(SupplierExternalPaymentAccount.id)))


def _companies_by_entity(db) -> dict[int, CompanyContext]:
    return {c.legal_entity_id: c for c in db.scalars(select(CompanyContext).where(
        CompanyContext.kind == "COMPANY", CompanyContext.active.is_not(False),
        CompanyContext.legal_entity_id.is_not(None)))}


def employee_payees(db) -> list[Payee]:
    """Every employee with an open Registry membership in an active company
    that has a legal entity, one row per (employee, company)."""
    rows = db.execute(select(CompanyMembership, CompanyContext, m.Employee)
        .join(CompanyContext, CompanyContext.id == CompanyMembership.company_id)
        .join(m.Employee, m.Employee.id == CompanyMembership.employee_id)
        .where(CompanyMembership.valid_to.is_(None), CompanyMembership.employee_id.is_not(None),
               CompanyContext.kind == "COMPANY", CompanyContext.active.is_not(False),
               CompanyContext.legal_entity_id.is_not(None))).all()
    result = []
    for _membership, company, employee in rows:
        links = active_links(db, employee.id)
        result.append(Payee("E", employee.id, company.id, company.legal_entity_id,
                            employee.display_name or f"Employee {employee.id}", company.name,
                            links[0] if len(links) == 1 else None))
    return sorted(result, key=lambda p: (p.name.casefold(), p.company))


def supplier_payees(db) -> list[Payee]:
    """Active suppliers whose Restaurant belongs to a company with a legal entity."""
    companies = _companies_by_entity(db)
    rows = db.execute(select(m.Supplier, m.Restaurant).join(m.Restaurant, m.Restaurant.id == m.Supplier.restaurant_id)
                      .where(func.coalesce(m.Supplier.status, "ACTIVE") != "INACTIVE")).all()
    result = []
    for supplier, restaurant in rows:
        company = companies.get(restaurant.legal_entity_id)
        if company is None:
            continue
        links = active_supplier_links(db, supplier.id)
        result.append(Payee("S", supplier.id, company.id, company.legal_entity_id, supplier.name, company.name,
                            links[0] if len(links) == 1 else None))
    return sorted(result, key=lambda p: (p.name.casefold(), p.company))


def payees(db) -> list[Payee]:
    return employee_payees(db) + supplier_payees(db)


def _payee(db, key: str) -> Payee:
    for payee in payees(db):
        if payee.key == key:
            return payee
    raise PaymentError("choose who is paid (a person with an open membership in the Registry, or an active supplier).")


def _swap_link(db, *, actor_id, current, new_link, event_kwargs) -> None:
    for link in current:
        link.is_active = False
    db.flush()
    db.add(new_link)
    db.flush()
    for link in current:
        db.add(PaymentRecipientLinkEvent(action="UNLINKED", account_id=actor_id, **event_kwargs(link)))
    db.add(PaymentRecipientLinkEvent(action="LINKED", account_id=actor_id, **event_kwargs(new_link)))
    db.flush()


def link_recipient(db, *, actor_id: int, employee_id: int, provider_recipient_id: str,
                   known_recipient_ids: set[str]) -> m.EmployeeExternalPaymentAccount:
    """Links an employee to a Mercury recipient chosen from Mercury's own list.
    The previous link, if any, is switched off (kept for history)."""
    if provider_recipient_id not in known_recipient_ids:
        raise PaymentError("Choose a recipient from Mercury's list.")
    if db.get(m.Employee, employee_id) is None:
        raise PaymentError("Employee not found.")
    current = active_links(db, employee_id)
    if len(current) == 1 and current[0].provider_recipient_id == provider_recipient_id:
        return current[0]
    link = m.EmployeeExternalPaymentAccount(employee_id=employee_id, provider=PROVIDER,
                                            provider_recipient_id=provider_recipient_id, is_active=True)
    _swap_link(db, actor_id=actor_id, current=current, new_link=link,
               event_kwargs=lambda l: {"employee_id": employee_id, "link_id": l.id})
    return link


def link_supplier_recipient(db, *, actor_id: int, supplier_id: int, provider_recipient_id: str,
                            known_recipient_ids: set[str]) -> SupplierExternalPaymentAccount:
    if provider_recipient_id not in known_recipient_ids:
        raise PaymentError("Choose a recipient from Mercury's list.")
    if db.get(m.Supplier, supplier_id) is None:
        raise PaymentError("Supplier not found.")
    current = active_supplier_links(db, supplier_id)
    if len(current) == 1 and current[0].provider_recipient_id == provider_recipient_id:
        return current[0]
    link = SupplierExternalPaymentAccount(supplier_id=supplier_id, provider=PROVIDER,
                                          provider_recipient_id=provider_recipient_id, is_active=True)
    _swap_link(db, actor_id=actor_id, current=current, new_link=link,
               event_kwargs=lambda l: {"supplier_id": supplier_id, "supplier_link_id": l.id})
    return link


# -- Batches -----------------------------------------------------------------

@dataclass
class LineInput:
    payee_key: str
    amount: str
    description: str


def _note(name: str, description: str, period_start: date, period_end: date, line_id: int) -> str:
    period = f"{period_start:%m/%d/%Y}-{period_end:%m/%d/%Y}"
    return f"{name} / {description} / {period} / RF-One L{line_id}"[:255]


def _is_duplicate(db, *, payee: Payee, amount_minor: int, description: str,
                  period_start: date, period_end: date) -> bool:
    party = (PaymentRequestLine.supplier_id == payee.party_id) if payee.is_supplier \
        else (PaymentRequestLine.employee_id == payee.party_id)
    return db.scalar(select(PaymentRequestLine.id).join(PaymentRequestBatch,
            PaymentRequestBatch.id == PaymentRequestLine.batch_id).where(
        party, PaymentRequestLine.amount_minor == amount_minor,
        func.lower(PaymentRequestLine.description) == description.casefold(),
        PaymentRequestBatch.period_start == period_start, PaymentRequestBatch.period_end == period_end,
        PaymentRequestLine.status.not_in(("CANCELLED", "FAILED"))).limit(1)) is not None


def _prepare_line(db, source, payee: Payee, amount_minor: int, description: str, period_start, period_end, seen):
    if payee.link is None:
        raise PaymentError(f"{payee.name} is not linked to a Mercury recipient yet (Recipients).")
    if amount_minor > source.max_line_amount_minor:
        raise PaymentError(f"{money(amount_minor)} is over the maximum per payment ({money(source.max_line_amount_minor)}).")
    description = " ".join((description or "").split())
    if not description or len(description) > DESCRIPTION_MAX or "/" in description:
        raise PaymentError(f"enter a description of up to {DESCRIPTION_MAX} characters, without '/'.")
    key = (payee.kind, payee.party_id, amount_minor, description.casefold())
    if key in seen or _is_duplicate(db, payee=payee, amount_minor=amount_minor, description=description,
                                    period_start=period_start, period_end=period_end):
        raise PaymentError(f"{payee.name}, {money(amount_minor)}, '{description}' for this period is already entered.")
    seen.add(key)
    return payee, amount_minor, description


def _write_batch(db, *, source, actor_id, client_token, period_start, period_end, note, prepared, tip_run_id=None):
    batch = PaymentRequestBatch(source_id=source.id, paying_legal_entity_id=source.paying_legal_entity_id,
        period_start=period_start, period_end=period_end, note=(note or "").strip()[:255] or None,
        client_token=client_token, created_by_account_id=actor_id, source_tip_run_id=tip_run_id)
    db.add(batch)
    db.flush()
    for payee, amount_minor, description in prepared:
        line = PaymentRequestLine(batch_id=batch.id,
            employee_id=None if payee.is_supplier else payee.party_id,
            supplier_id=payee.party_id if payee.is_supplier else None,
            recipient_link_id=None if payee.is_supplier else payee.link.id,
            supplier_link_id=payee.link.id if payee.is_supplier else None,
            beneficiary_company_id=payee.company_id, beneficiary_legal_entity_id=payee.legal_entity_id,
            paying_legal_entity_id=source.paying_legal_entity_id, amount_minor=amount_minor,
            description=description, provider_recipient_id=payee.link.provider_recipient_id,
            provider_note="pending", status="DRAFT")
        db.add(line)
        db.flush()
        line.provider_note = _note(payee.name, description, period_start, period_end, line.id)
        line.idempotency_key = f"RFONE-PAY-L{line.id}-{'S' if payee.is_supplier else 'R'}{payee.link.id}"
    db.flush()
    return batch


def _check_token(db, client_token):
    client_token = (client_token or "").strip()
    if not client_token or len(client_token) > 64:
        raise PaymentError("The form expired. Open the page again.")
    return client_token, db.scalar(select(PaymentRequestBatch).where(PaymentRequestBatch.client_token == client_token))


def _require_source(db):
    source = active_source(db)
    if source is None:
        raise PaymentError("No Mercury account is set up for payments yet (Payments settings).")
    return source


def create_batch(db, *, actor_id: int, client_token: str, period_start: date, period_end: date,
                 lines: list[LineInput], note: str | None = None) -> PaymentRequestBatch:
    """Validates every line first; creates nothing unless all of them pass."""
    client_token, existing = _check_token(db, client_token)
    if existing is not None:
        return existing
    source = _require_source(db)
    if period_start is None or period_end is None or period_end < period_start:
        raise PaymentError("Enter a period with the end on or after the start.")
    lines = [l for l in lines if (l.payee_key or l.amount or l.description).strip()]
    if not lines:
        raise PaymentError("Add at least one payment.")
    prepared, seen, errors = [], set(), []
    for number, line in enumerate(lines, start=1):
        try:
            payee = _payee(db, (line.payee_key or "").strip())
            prepared.append(_prepare_line(db, source, payee, parse_amount_minor(line.amount), line.description,
                                          period_start, period_end, seen))
        except PaymentError as exc:
            errors.append(f"Line {number}: {exc}")
    if errors:
        raise PaymentError(" ".join(errors))
    return _write_batch(db, source=source, actor_id=actor_id, client_token=client_token, period_start=period_start,
                        period_end=period_end, note=note, prepared=prepared)


# -- From a Tips calculation -------------------------------------------------

def tip_runs_ready(db, limit: int = 20) -> list[m.TipDistributionCalculationRun]:
    """FINAL Tips runs not yet prepared as a batch, newest first."""
    used = select(PaymentRequestBatch.source_tip_run_id).where(PaymentRequestBatch.source_tip_run_id.is_not(None))
    return list(db.scalars(select(m.TipDistributionCalculationRun).where(
        m.TipDistributionCalculationRun.state == m.TIPS_RUN_STATE_FINAL,
        m.TipDistributionCalculationRun.id.not_in(used))
        .order_by(m.TipDistributionCalculationRun.last_business_date.desc().nulls_last(),
                  m.TipDistributionCalculationRun.id.desc()).limit(limit)))


def prepare_from_tip_run(db, *, actor_id: int, client_token: str, run_id: int,
                         description: str = "Tips") -> tuple[PaymentRequestBatch, list[str]]:
    """One DRAFT line per employee with a positive payable amount in a FINAL run.
    Returns the batch and the people left out, each with the reason."""
    client_token, existing = _check_token(db, client_token)
    if existing is not None:
        return existing, []
    source = _require_source(db)
    run = db.get(m.TipDistributionCalculationRun, run_id)
    if run is None or run.state != m.TIPS_RUN_STATE_FINAL:
        raise PaymentError("Choose a final Tips calculation.")
    if db.scalar(select(PaymentRequestBatch.id).where(PaymentRequestBatch.source_tip_run_id == run.id)) is not None:
        raise PaymentError("This Tips calculation was already prepared for payment.")
    if run.first_business_date is None or run.last_business_date is None:
        raise PaymentError("This Tips calculation has no business dates.")
    restaurant = db.get(m.Restaurant, run.restaurant_id)
    company = _companies_by_entity(db).get(restaurant.legal_entity_id if restaurant else None)
    if company is None:
        raise PaymentError("This restaurant has no company with a legal entity in the Registry.")
    payees_by_employee = {p.party_id: p for p in employee_payees(db) if p.company_id == company.id}
    prepared, skipped, seen = [], [], set()
    for entitlement in db.scalars(select(m.TipEntitlement).where(m.TipEntitlement.calculation_run_id == run.id)
                                  .order_by(m.TipEntitlement.employee_id)):
        if entitlement.payable_amount_minor <= 0:
            continue
        employee = db.get(m.Employee, entitlement.employee_id)
        name = (employee.display_name if employee else None) or f"Employee {entitlement.employee_id}"
        if entitlement.tip_payment_instruction_id is not None:
            skipped.append(f"{name}: already in a Tips payment cycle.")
            continue
        payee = payees_by_employee.get(entitlement.employee_id)
        if payee is None:
            skipped.append(f"{name}: no open membership in {company.name} in the Registry.")
            continue
        try:
            prepared.append(_prepare_line(db, source, payee, entitlement.payable_amount_minor, description,
                                          run.first_business_date, run.last_business_date, seen))
        except PaymentError as exc:
            skipped.append(f"{name}: {exc}")
    if not prepared:
        raise PaymentError("Nobody in this Tips calculation can be paid yet. " + " ".join(skipped))
    batch = _write_batch(db, source=source, actor_id=actor_id, client_token=client_token,
                         period_start=run.first_business_date, period_end=run.last_business_date,
                         note=f"Tips calculation {run.id}", prepared=prepared, tip_run_id=run.id)
    return batch, skipped


def batch_lines(db, batch_id: int) -> list[PaymentRequestLine]:
    return list(db.scalars(select(PaymentRequestLine).where(PaymentRequestLine.batch_id == batch_id)
                           .order_by(PaymentRequestLine.id)))


def cancel_line(db, *, line_id: int) -> None:
    line = db.get(PaymentRequestLine, line_id)
    if line is None or line.status not in ("DRAFT", "FAILED"):
        raise PaymentError("Only a payment not yet sent to Mercury can be cancelled here.")
    line.status, line.updated_at = "CANCELLED", _now()
    db.flush()


# -- Sending -----------------------------------------------------------------

def _claim(db, line: PaymentRequestLine, actor_id: int) -> bool:
    """Moves the line to SUBMITTING in one conditional UPDATE, so two clicks
    (or two browsers) can never both send it. Caller commits right after."""
    stale = _now() - STALE_SUBMITTING
    claimed = db.execute(update(PaymentRequestLine).where(
        PaymentRequestLine.id == line.id,
        (PaymentRequestLine.status.in_(SENDABLE)) |
        ((PaymentRequestLine.status == "SUBMITTING") & (PaymentRequestLine.updated_at < stale)),
    ).values(status="SUBMITTING", submitted_by_account_id=actor_id, updated_at=_now())
     .execution_options(synchronize_session=False)).rowcount
    return claimed == 1


def _recheck(db, line: PaymentRequestLine, source: PaymentExecutionSource | None) -> str | None:
    """Why the line must not be sent now, or None."""
    if source is None or source.id != db.get(PaymentRequestBatch, line.batch_id).source_id:
        return "The Mercury account for payments changed since this batch was made. Cancel it and make a new one."
    if line.amount_minor > source.max_line_amount_minor:
        return f"Over the maximum per payment ({money(source.max_line_amount_minor)})."
    if line.supplier_id is not None:
        links = active_supplier_links(db, line.supplier_id)
        if len(links) != 1 or links[0].id != line.supplier_link_id or links[0].provider_recipient_id != line.provider_recipient_id:
            return "This supplier's Mercury recipient changed after the payment was entered. Check it, then cancel and enter it again."
        supplier = db.get(m.Supplier, line.supplier_id)
        if supplier is None or (supplier.status or "ACTIVE") == "INACTIVE":
            return "This supplier is no longer active."
        return None
    links = active_links(db, line.employee_id)
    if len(links) != 1 or links[0].id != line.recipient_link_id or links[0].provider_recipient_id != line.provider_recipient_id:
        return "This person's Mercury recipient changed after the payment was entered. Check it, then cancel and enter it again."
    if db.scalar(select(CompanyMembership.id).where(CompanyMembership.employee_id == line.employee_id,
            CompanyMembership.company_id == line.beneficiary_company_id, CompanyMembership.valid_to.is_(None))) is None:
        return "This person no longer has an open membership in that company in the Registry."
    return None


def send_batch(db, *, batch_id: int, actor_id: int, client) -> dict:
    """Queues every sendable line of the batch in Mercury. Commits per line."""
    counts = {"requested": 0, "attention": 0, "failed": 0, "skipped": 0}
    for line in batch_lines(db, batch_id):
        if not _claim(db, line, actor_id):
            counts["skipped"] += 1
            continue
        db.commit()
        db.refresh(line)
        reason = _recheck(db, line, active_source(db))
        if reason:
            line.status, line.message, line.updated_at = "NEEDS_ATTENTION", reason, _now()
            db.commit()
            counts["attention"] += 1
            continue
        source = active_source(db)
        try:
            result = mercury.request_send_money(client, account_id=source.provider_account_id,
                recipient_id=line.provider_recipient_id, amount=Decimal(line.amount_minor) / 100,
                idempotency_key=line.idempotency_key, note=line.provider_note,
                external_memo=line.description[:60], is_employee=line.employee_id is not None)
        except mercury.MercuryDuplicateProtectionError as exc:
            line.status = "NEEDS_ATTENTION"
            line.message = ("Mercury says this payment may already exist. Check Mercury's approval list "
                            f"before doing anything else. ({exc})")[:500]
            counts["attention"] += 1
        except (mercury.MercuryAuthError, mercury.MercuryUnavailableError, mercury.MercuryNotConfiguredError) as exc:
            line.status = "NEEDS_ATTENTION"
            line.message = ("Mercury could not be reached or refused the connection. Sending again later "
                            f"uses the same key, so it cannot be paid twice. ({exc})")[:500]
            counts["attention"] += 1
        except mercury.MercuryValidationError as exc:
            line.status, line.message = "FAILED", f"Mercury refused it, nothing was created: {exc}"[:500]
            counts["failed"] += 1
        except Exception as exc:  # unknown outcome: never guess
            line.status = "NEEDS_ATTENTION"
            line.message = f"Unexpected error; check Mercury before sending again. ({type(exc).__name__})"[:500]
            counts["attention"] += 1
        else:
            if not result.request_id:
                line.status = "NEEDS_ATTENTION"
                line.message = "Mercury answered without a request id; check Mercury's approval list."
                counts["attention"] += 1
            else:
                line.status, line.message = "REQUESTED", None
                line.provider_request_id, line.provider_status = result.request_id, (result.status or "")[:64]
                line.submitted_at = _now()
                counts["requested"] += 1
        line.updated_at = _now()
        db.commit()
    return counts

