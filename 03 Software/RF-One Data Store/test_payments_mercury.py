#!/usr/bin/env python
"""PAYMENTS_MERCURY_001: payments to registered employees, queued in Mercury
for approval. Throwaway SQLite migrated to head, fake Mercury client, no
network, no token. Usage: python test_payments_mercury.py"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

_FD, _PATH = tempfile.mkstemp(suffix=".db", prefix="rfone_payments_mercury_test_")
os.close(_FD)
os.remove(_PATH)
URL = f"sqlite:///{_PATH.replace(os.sep, '/')}"

from sqlalchemy import select  # noqa: E402

from rfone_data_store.database import create_configured_engine, create_session_factory, run_migrations_to_head  # noqa: E402
from rfone_data_store import models as m  # noqa: E402
from rfone_data_store import rfone_account_service as account_service  # noqa: E402
from rfone_data_store.access_profiles import CompanyContext, CompanyMembership  # noqa: E402
from rfone_data_store.payments import mercury_requests as pay  # noqa: E402
from rfone_data_store.technical.connectors.mercury import client as mercury  # noqa: E402

PASSED, FAILED = [], []


def check(name, condition, detail=""):
    (PASSED if condition else FAILED).append(name)
    if not condition:
        print(f"FAILED: {name} {detail}")


class FakeResponse:
    def __init__(self, status, body):
        self.status_code, self._body, self.ok = status, body, 200 <= status < 300

    def json(self):
        return self._body


_REQUEST_COUNTER = [0]


class FakeMercury(mercury.MercuryClient):
    """Records every POST; answers like Mercury's request-send-money."""

    def __init__(self, fail_with=None):
        super().__init__(base_url="https://example.invalid/api/v1/", token="test-token")
        self.posts, self.fail_with = [], fail_with

    def _post(self, path, *, json_body):
        self.posts.append((path, json_body))
        if self.fail_with:
            raise self.fail_with
        _REQUEST_COUNTER[0] += 1
        return {"requestId": f"req-{_REQUEST_COUNTER[0]}", "accountId": path.split("/")[1],
                "recipientId": json_body["recipientId"], "amount": json_body["amount"],
                "reviews": [], "requesterMayApprove": False}


def seed(db):
    gelati = m.LegalEntity(legal_name="RF Gelati LLC", status="ACTIVE")
    wp_entity = m.LegalEntity(legal_name="RF-Winter Park", status="ACTIVE")
    md_entity = m.LegalEntity(legal_name="RF-Mount Dora", status="ACTIVE")
    db.add_all([gelati, wp_entity, md_entity])
    db.flush()
    wp = db.scalar(select(CompanyContext).where(CompanyContext.legal_entity_id == wp_entity.id))
    if wp is None:
        wp = CompanyContext(name="WP", kind="COMPANY", legal_entity_id=wp_entity.id, active=True)
        md = CompanyContext(name="MD", kind="COMPANY", legal_entity_id=md_entity.id, active=True)
        db.add_all([wp, md])
        db.flush()
    else:
        md = db.scalar(select(CompanyContext).where(CompanyContext.legal_entity_id == md_entity.id))
    jane = m.Employee(display_name="Jane Doe")
    mark = m.Employee(display_name="Mark Roe")
    nolink = m.Employee(display_name="No Link")
    outsider = m.Employee(display_name="Not In Registry")
    db.add_all([jane, mark, nolink, outsider])
    db.flush()
    db.add_all([CompanyMembership(employee_id=jane.id, company_id=md.id),
                CompanyMembership(employee_id=mark.id, company_id=wp.id),
                CompanyMembership(employee_id=nolink.id, company_id=md.id)])
    md_restaurant = m.Restaurant(name="Rome's Flavours - MD", legal_entity_id=md_entity.id)
    db.add(md_restaurant)
    db.flush()
    sysco = m.Supplier(name="Sysco Orlando", restaurant_id=md_restaurant.id, status="ACTIVE")
    old = m.Supplier(name="Closed Vendor", restaurant_id=md_restaurant.id, status="INACTIVE")
    db.add_all([sysco, old])
    db.flush()
    admin = account_service.create_account(db, username="owner", display_name="Owner", password="OwnerPass123!",
                                           status="ACTIVE", is_admin=True)
    db.flush()
    return dict(md_restaurant=md_restaurant, sysco=sysco, gelati=gelati, wp=wp, md=md, jane=jane, mark=mark, nolink=nolink, outsider=outsider, admin=admin)


def main() -> int:
    run_migrations_to_head(URL)
    engine = create_configured_engine(URL)
    Session = create_session_factory(engine)
    try:
        with Session() as db:
            s = seed(db)
            actor = s["admin"].id
            recipients = {"rcp-jane", "rcp-mark", "rcp-new"}

            # Source: only a Mercury-listed account; no source means refusal.
            try:
                pay.create_batch(db, actor_id=actor, client_token="t0", period_start=date(2026, 11, 24),
                                 period_end=date(2026, 11, 30), lines=[pay.LineInput("x", "1", "Tips")])
                check("no source configured is refused", False)
            except pay.PaymentError as exc:
                check("no source configured is refused", "No Mercury account" in str(exc))
            try:
                pay.set_source(db, actor_id=actor, provider_account_id="acct-unknown",
                               paying_legal_entity_id=s["gelati"].id, max_line_amount_minor=100,
                               label=None, known_account_ids={"acct-1"})
                check("source must be a Mercury-listed account", False)
            except pay.PaymentError:
                check("source must be a Mercury-listed account", True)
            source = pay.set_source(db, actor_id=actor, provider_account_id="acct-1",
                                    paying_legal_entity_id=s["gelati"].id, max_line_amount_minor=100,
                                    label="RF Gelati checking", known_account_ids={"acct-1"})
            check("source pays as RF Gelati", source.paying_legal_entity_id == s["gelati"].id)

            # Recipients: only from Mercury's list; relinking keeps history.
            try:
                pay.link_recipient(db, actor_id=actor, employee_id=s["jane"].id,
                                   provider_recipient_id="typed-by-hand", known_recipient_ids=recipients)
                check("recipient must come from Mercury's list", False)
            except pay.PaymentError:
                check("recipient must come from Mercury's list", True)
            jane_link = pay.link_recipient(db, actor_id=actor, employee_id=s["jane"].id,
                                           provider_recipient_id="rcp-jane", known_recipient_ids=recipients)
            pay.link_recipient(db, actor_id=actor, employee_id=s["mark"].id,
                               provider_recipient_id="rcp-mark", known_recipient_ids=recipients)
            db.commit()

            keys = {p.name: p.key for p in pay.payees(db)}
            check("payees come from open Registry memberships and active suppliers",
                  set(keys) == {"Jane Doe", "Mark Roe", "No Link", "Sysco Orlando"}, str(keys))
            period = dict(period_start=date(2026, 11, 24), period_end=date(2026, 11, 30))

            # Validation: cap, missing link, slash, all-or-nothing.
            for label, line, needle in (
                ("over the per-payment maximum is refused", pay.LineInput(keys["Jane Doe"], "1.01", "Tips"), "maximum"),
                ("a person without a Mercury link is refused", pay.LineInput(keys["No Link"], "1", "Tips"), "not linked"),
                ("a description with '/' is refused", pay.LineInput(keys["Jane Doe"], "1", "Tips/extra"), "without '/'"),
                ("a bad amount is refused", pay.LineInput(keys["Jane Doe"], "abc", "Tips"), "not an amount"),
                ("someone outside the Registry is refused", pay.LineInput(f"E-{s['outsider'].id}-{s['md'].id}", "1", "Tips"), "open membership in the Registry"),
            ):
                try:
                    pay.create_batch(db, actor_id=actor, client_token=f"bad-{label[:20]}",
                                     lines=[pay.LineInput(keys["Mark Roe"], "0.50", "Training"), line], **period)
                    check(label, False)
                except pay.PaymentError as exc:
                    check(label, needle in str(exc), str(exc))
            check("a refused batch creates nothing", db.scalar(select(pay.PaymentRequestBatch.id)) is None)

            batch = pay.create_batch(db, actor_id=actor, client_token="tok-1", lines=[
                pay.LineInput(keys["Jane Doe"], "1.00", "Tips"),
                pay.LineInput(keys["Mark Roe"], "0.50", "Training hours")], **period)
            db.commit()
            again = pay.create_batch(db, actor_id=actor, client_token="tok-1", lines=[
                pay.LineInput(keys["Jane Doe"], "1.00", "Tips")], **period)
            check("a double click (same form token) makes one batch", again.id == batch.id)
            try:
                pay.create_batch(db, actor_id=actor, client_token="tok-2", lines=[
                    pay.LineInput(keys["Jane Doe"], "1", "tips")], **period)
                check("the same person, amount, description and period cannot be entered twice", False)
            except pay.PaymentError as exc:
                check("the same person, amount, description and period cannot be entered twice", "already entered" in str(exc))

            lines = pay.batch_lines(db, batch.id)
            jane_line = next(l for l in lines if l.employee_id == s["jane"].id)
            check("beneficiary and paying entities are both recorded",
                  jane_line.beneficiary_legal_entity_id == s["md"].legal_entity_id
                  and jane_line.paying_legal_entity_id == s["gelati"].id)
            check("idempotency key is fixed from line and link",
                  jane_line.idempotency_key == f"RFONE-PAY-L{jane_line.id}-R{jane_link.id}")
            check("note says who / what / period / RF-One line",
                  jane_line.provider_note.startswith("Jane Doe / Tips / 11/24/2026-11/30/2026 / RF-One L"))

            # Sending: exactly one Mercury call per line, approval queue endpoint only.
            fake = FakeMercury()
            counts = pay.send_batch(db, batch_id=batch.id, actor_id=actor, client=fake)
            check("both lines queued in Mercury", counts["requested"] == 2, str(counts))
            check("only the approval endpoint is used",
                  all(p.endswith("/request-send-money") and p.startswith("account/acct-1/") for p, _ in fake.posts))
            body = fake.posts[0][1]
            check("Mercury gets the linked recipient, amount and key",
                  body["recipientId"] == "rcp-jane" and body["amount"] == 1.0
                  and body["idempotencyKey"] == jane_line.idempotency_key and body["paymentMethod"] == "ach")
            db.refresh(jane_line)
            check("requester is the logged-in account", jane_line.submitted_by_account_id == actor)
            counts = pay.send_batch(db, batch_id=batch.id, actor_id=actor, client=fake)
            check("sending again never calls Mercury twice", len(fake.posts) == 2 and counts["skipped"] == 2)

            # Unknown outcome: stays retryable with the SAME key.
            batch2 = pay.create_batch(db, actor_id=actor, client_token="tok-3", lines=[
                pay.LineInput(keys["Jane Doe"], "0.75", "Opening")], **period)
            db.commit()
            down = FakeMercury(fail_with=mercury.MercuryUnavailableError("timeout"))
            pay.send_batch(db, batch_id=batch2.id, actor_id=actor, client=down)
            line2 = pay.batch_lines(db, batch2.id)[0]
            check("Mercury down leaves the line needing attention", line2.status == "NEEDS_ATTENTION")
            up = FakeMercury()
            pay.send_batch(db, batch_id=batch2.id, actor_id=actor, client=up)
            db.refresh(line2)
            check("retry uses the same key", up.posts[0][1]["idempotencyKey"] == down.posts[0][1]["idempotencyKey"]
                  and line2.status == "REQUESTED")

            # Duplicate protection from Mercury is never retried blindly.
            batch3 = pay.create_batch(db, actor_id=actor, client_token="tok-4", lines=[
                pay.LineInput(keys["Mark Roe"], "0.25", "Uniform refund")], **period)
            db.commit()
            pay.send_batch(db, batch_id=batch3.id, actor_id=actor,
                           client=FakeMercury(fail_with=mercury.MercuryDuplicateProtectionError("duplicate", http_status=409)))
            line3 = pay.batch_lines(db, batch3.id)[0]
            check("Mercury duplicate warning stops for a person to check",
                  line3.status == "NEEDS_ATTENTION" and "may already exist" in (line3.message or ""))

            # A validation refusal means nothing was created: FAILED, cancellable.
            batch4 = pay.create_batch(db, actor_id=actor, client_token="tok-5", lines=[
                pay.LineInput(keys["Mark Roe"], "0.30", "Bonus")], **period)
            db.commit()
            pay.send_batch(db, batch_id=batch4.id, actor_id=actor,
                           client=FakeMercury(fail_with=mercury.MercuryValidationError("recipient has no ACH", http_status=400)))
            line4 = pay.batch_lines(db, batch4.id)[0]
            check("a Mercury refusal is FAILED", line4.status == "FAILED")
            pay.cancel_line(db, line_id=line4.id)
            check("a failed line can be cancelled", line4.status == "CANCELLED")
            try:
                pay.cancel_line(db, line_id=jane_line.id)
                check("a payment queued in Mercury cannot be cancelled here", False)
            except pay.PaymentError:
                check("a payment queued in Mercury cannot be cancelled here", True)

            # Recipient changed after entry: never switched automatically.
            batch5 = pay.create_batch(db, actor_id=actor, client_token="tok-6", lines=[
                pay.LineInput(keys["Jane Doe"], "0.40", "Training")], **period)
            db.commit()
            pay.link_recipient(db, actor_id=actor, employee_id=s["jane"].id,
                               provider_recipient_id="rcp-new", known_recipient_ids=recipients)
            db.commit()
            watch = FakeMercury()
            pay.send_batch(db, batch_id=batch5.id, actor_id=actor, client=watch)
            line5 = pay.batch_lines(db, batch5.id)[0]
            check("a changed recipient blocks the payment", not watch.posts and line5.status == "NEEDS_ATTENTION"
                  and "recipient changed" in (line5.message or ""))
            events = list(db.scalars(select(pay.PaymentRecipientLinkEvent.action)))
            check("link history is kept", events.count("LINKED") == 3 and events.count("UNLINKED") == 1, str(events))

            # A crashed send (left in SUBMITTING) is retried only when stale, with the same key.
            batch6 = pay.create_batch(db, actor_id=actor, client_token="tok-7", lines=[
                pay.LineInput(keys["Mark Roe"], "0.20", "Opening")], **period)
            db.commit()
            line6 = pay.batch_lines(db, batch6.id)[0]
            line6.status, line6.updated_at = "SUBMITTING", datetime.now(timezone.utc)
            db.commit()
            fresh = FakeMercury()
            pay.send_batch(db, batch_id=batch6.id, actor_id=actor, client=fresh)
            check("a send in progress is not sent again", not fresh.posts)
            line6.updated_at = datetime.now(timezone.utc) - timedelta(minutes=30)
            db.commit()
            pay.send_batch(db, batch_id=batch6.id, actor_id=actor, client=fresh)
            db.refresh(line6)
            check("an interrupted send is retried once with its key", len(fresh.posts) == 1 and line6.status == "REQUESTED")


            # Vendors: linked like employees, beneficiary from the supplier's restaurant.
            pay.link_supplier_recipient(db, actor_id=actor, supplier_id=s["sysco"].id,
                                        provider_recipient_id="rcp-sysco", known_recipient_ids=recipients | {"rcp-sysco"})
            db.commit()
            vkey = next(p.key for p in pay.payees(db) if p.name == "Sysco Orlando")
            vb = pay.create_batch(db, actor_id=actor, client_token="tok-v", lines=[
                pay.LineInput(vkey, "0.90", "Invoice 4512")], **period)
            db.commit()
            vline = pay.batch_lines(db, vb.id)[0]
            check("a vendor line pays the supplier for its restaurant's company",
                  vline.supplier_id == s["sysco"].id and vline.employee_id is None
                  and vline.beneficiary_legal_entity_id == s["md"].legal_entity_id
                  and vline.idempotency_key.startswith(f"RFONE-PAY-L{vline.id}-S"))
            vfake = FakeMercury()
            pay.send_batch(db, batch_id=vb.id, actor_id=actor, client=vfake)
            db.refresh(vline)
            check("a vendor payment is queued without the employee purpose",
                  vline.status == "REQUESTED" and vfake.posts[0][1]["recipientId"] == "rcp-sysco"
                  and "purpose" not in vfake.posts[0][1])
            check("an inactive supplier is not offered", "Closed Vendor" not in {p.name for p in pay.payees(db)})

            # From a FINAL Tips calculation: one line per positive payable, once per run.
            from datetime import time as _time
            run = m.TipDistributionCalculationRun(restaurant_id=s["md_restaurant"].id,
                period_start=datetime(2026, 11, 24, 9, tzinfo=timezone.utc), period_end=datetime(2026, 12, 1, 9, tzinfo=timezone.utc),
                status="COMPLETE", state=m.TIPS_RUN_STATE_FINAL, first_business_date=date(2026, 11, 24),
                last_business_date=date(2026, 11, 30), timezone_name="America/New_York",
                operating_day_cutoff_time=_time(4, 0), control_difference_minor=0, finalized_at=datetime.now(timezone.utc))
            db.add(run)
            db.flush()
            for emp, payable in ((s["jane"], 60), (s["nolink"], 50), (s["mark"], 40), (s["outsider"], 0)):
                db.add(m.TipEntitlement(calculation_run_id=run.id, restaurant_id=s["md_restaurant"].id, employee_id=emp.id,
                                        gross_amount_minor=payable, outbound_amount_minor=0, inbound_amount_minor=0,
                                        payable_amount_minor=payable))
            db.commit()
            check("a final Tips run is offered", run.id in {r.id for r in pay.tip_runs_ready(db)})
            tb, skipped = pay.prepare_from_tip_run(db, actor_id=actor, client_token="tok-tips", run_id=run.id)
            db.commit()
            tlines = pay.batch_lines(db, tb.id)
            check("Tips run gives one line for each payable, linked MD employee",
                  [(l.employee_id, l.amount_minor, l.description) for l in tlines] == [(s["jane"].id, 60, "Tips")], str(skipped))
            check("people left out are listed with the reason",
                  any("No Link" in x and "not linked" in x for x in skipped) and any("Mark Roe" in x and "MD" in x for x in skipped), str(skipped))
            check("the batch covers the run's business dates",
                  (tb.period_start, tb.period_end) == (date(2026, 11, 24), date(2026, 11, 30)) and tb.source_tip_run_id == run.id)
            check("a run already prepared is not offered again", run.id not in {r.id for r in pay.tip_runs_ready(db)})
            try:
                pay.prepare_from_tip_run(db, actor_id=actor, client_token="tok-tips-2", run_id=run.id)
                check("a run cannot be prepared twice", False)
            except pay.PaymentError:
                check("a run cannot be prepared twice", True)

            # The payments client never falls back to another token.
            saved = os.environ.pop(mercury.PAYMENTS_TOKEN_ENV, None)
            os.environ["MERCURY_SANDBOX_API_TOKEN"] = "sandbox-token"
            try:
                mercury.payments_client()
                check("no payments token means not connected", False)
            except mercury.MercuryNotConfiguredError:
                check("no payments token means not connected", True)
            finally:
                os.environ.pop("MERCURY_SANDBOX_API_TOKEN", None)
                if saved is not None:
                    os.environ[mercury.PAYMENTS_TOKEN_ENV] = saved
            check("money shows as dollars", pay.money(12345) == "$123.45")
            check("amounts take at most 2 decimals", pay.parse_amount_minor("$1,234.5") == 123450)
    finally:
        engine.dispose()
        try:
            os.remove(_PATH)
        except OSError:
            pass
    print(f"Payments (Mercury) tests: {'SUCCESS' if not FAILED else 'FAILURE'} ({len(PASSED)}/{len(PASSED) + len(FAILED)} checks passed)")
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
