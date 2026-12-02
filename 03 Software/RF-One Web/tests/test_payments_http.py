#!/usr/bin/env python
"""HTTP test for Payments (PAYMENTS_MERCURY_001). Throwaway SQLite migrated
to head, Werkzeug test client, fake Mercury (no network, no token)."""
from __future__ import annotations

import os
import re
import sys
import tempfile

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.normpath(os.path.join(BASE_DIR, ".."))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

_FD, _PATH = tempfile.mkstemp(suffix=".db", prefix="rfoneweb_payments_http_test_")
os.close(_FD)
os.remove(_PATH)
os.environ["RFONE_DATABASE_URL"] = f"sqlite:///{_PATH.replace(os.sep, '/')}"
os.environ["RFONE_WEB_TEST_SECRET_KEY"] = "http-test-secret"
_DATA_STORE_DIR = os.path.normpath(os.path.join(APP_DIR, "..", "RF-One Data Store"))
if _DATA_STORE_DIR not in sys.path:
    sys.path.insert(0, _DATA_STORE_DIR)

from rfone_data_store.database import run_migrations_to_head  # noqa: E402
run_migrations_to_head(os.environ["RFONE_DATABASE_URL"])

import app as web_app  # noqa: E402
import payments_routes  # noqa: E402
from db import SessionFactory  # noqa: E402
from sqlalchemy import select  # noqa: E402
from rfone_data_store import models as m  # noqa: E402
from rfone_data_store import rfone_account_service as account_service  # noqa: E402
from rfone_data_store.access_profiles import CompanyContext, CompanyMembership  # noqa: E402
from rfone_data_store.payments import mercury_requests as pay  # noqa: E402
from rfone_data_store.technical.connectors.mercury import client as mercury  # noqa: E402

CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')
TOKEN_RE = re.compile(r'name="client_token" value="([^"]+)"')


class FakeMercury(mercury.MercuryClient):
    posts = []

    def __init__(self):
        super().__init__(base_url="https://example.invalid/api/v1/", token="t")

    def get_accounts(self):
        return [mercury.MercuryAccount(id="acct-gelati", status="active", type="mercury", kind="checking",
                                       available_balance=__import__("decimal").Decimal("500.00"),
                                       current_balance=__import__("decimal").Decimal("500.00"), name="Checking 6667")]

    def get_recipients(self, *, limit=1000):
        return [mercury.MercuryRecipient(id="rcp-jane", name="Jane Doe", status="active", default_payment_method="ach")]

    def _post(self, path, *, json_body):
        FakeMercury.posts.append((path, json_body))
        return {"requestId": f"req-{len(FakeMercury.posts)}", "amount": json_body["amount"], "reviews": []}


def main() -> int:
    passed, failed = [], []

    def check(name, condition, detail=""):
        (passed if condition else failed).append(name)
        if not condition:
            print(f"FAILED: {name} {detail}")

    try:
        with SessionFactory() as s:
            gelati = m.LegalEntity(legal_name="RF Gelati LLC", status="ACTIVE")
            md_entity = m.LegalEntity(legal_name="RF-Mount Dora", status="ACTIVE")
            s.add_all([gelati, md_entity])
            s.flush()
            md = s.scalar(select(CompanyContext).where(CompanyContext.legal_entity_id == md_entity.id))
            if md is None:
                md = CompanyContext(name="MD", kind="COMPANY", legal_entity_id=md_entity.id, active=True)
                s.add(md)
                s.flush()
            jane = m.Employee(display_name="Jane Doe")
            s.add(jane)
            s.flush()
            s.add(CompanyMembership(employee_id=jane.id, company_id=md.id))
            admin = account_service.create_account(s, username="RFone", display_name="Owner",
                                                   password="AdminPass123!", status="ACTIVE", is_admin=True)
            clerk = account_service.create_account(s, username="clerk", display_name="Clerk",
                                                   password="ClerkPass123!", status="ACTIVE", is_admin=False)
            s.commit()
            admin_id, clerk_id, jane_id, gelati_id = admin.id, clerk.id, jane.id, gelati.id

        def login(client, user, password):
            csrf = CSRF_RE.search(client.get("/login").data.decode()).group(1)
            client.post("/login", data={"username": user, "password": password, "csrf_token": csrf})
            return client

        owner = login(web_app.app.test_client(), "RFone", "AdminPass123!")
        check("without PAYMENTS access the page is closed", owner.get("/payments").status_code == 403)
        csrf = CSRF_RE.search(owner.get(f"/admin/accounts/{admin_id}/access").data.decode()).group(1)
        owner.post(f"/admin/accounts/{admin_id}/access", data={"enabled_PAYMENTS": "on", "csrf_token": csrf})
        check("with access the page opens", owner.get("/payments").status_code == 200)
        check("Home shows Payments", b"/payments" in owner.get("/").data)

        # Not connected: pages render, nothing can be sent.
        os.environ.pop(mercury.PAYMENTS_TOKEN_ENV, None)
        page = owner.get("/payments/recipients")
        check("without a token the page says Mercury is not connected", b"not connected" in page.data)

        payments_routes.mercury.payments_client = lambda: FakeMercury()
        page = owner.get("/payments/settings").data.decode()
        check("settings lists Mercury's accounts", "Checking 6667" in page)
        csrf = CSRF_RE.search(page).group(1)
        check("a POST without CSRF is refused", owner.post("/payments/settings", data={
            "provider_account_id": "acct-gelati", "paying_legal_entity_id": gelati_id, "max_amount": "1.00"}).status_code == 400)
        owner.post("/payments/settings", data={"provider_account_id": "acct-gelati", "paying_legal_entity_id": gelati_id,
                                               "max_amount": "1.00", "label": "RF Gelati checking", "csrf_token": csrf})
        with SessionFactory() as s:
            source = pay.active_source(s)
            check("settings saved the RF Gelati source with $1 maximum",
                  source and source.paying_legal_entity_id == gelati_id and source.max_line_amount_minor == 100)

        page = owner.get("/payments/recipients").data.decode()
        csrf = CSRF_RE.search(page).group(1)
        owner.post("/payments/recipients/link", data={"employee_id": jane_id, "recipient_id": "rcp-jane", "csrf_token": csrf})
        page = owner.get("/payments/new").data.decode()
        check("the linked person can be chosen", f'value="E-{jane_id}-' in page and "(no Mercury recipient)" not in page)
        csrf, token = CSRF_RE.search(page).group(1), TOKEN_RE.search(page).group(1)
        key = re.search(rf'value="(E-{jane_id}-\d+)"', page).group(1)
        form = {"csrf_token": csrf, "client_token": token, "period_start": "2026-11-24", "period_end": "2026-11-30",
                "payee_0": key, "amount_0": "1.00", "description_0": "Tips",
                # The form never decides who is asking.
                "submitted_by_account_id": str(clerk_id), "created_by_account_id": str(clerk_id)}
        response = owner.post("/payments/new", data=form)
        check("saving goes to the batch page", response.status_code == 302 and "/payments/" in response.headers["Location"])
        again = owner.post("/payments/new", data=form)
        with SessionFactory() as s:
            batches = list(s.scalars(select(pay.PaymentRequestBatch)))
            check("a double submit makes one batch", len(batches) == 1 and again.status_code == 302)
            check("requester is the logged-in account", batches[0].created_by_account_id == admin_id)
            batch_id = batches[0].id
        page = owner.get(f"/payments/{batch_id}").data.decode()
        check("batch page shows the Mercury balance and the send button",
              "$500.00" in page and "Send 1 to Mercury for approval" in page)
        csrf = CSRF_RE.search(page).group(1)
        owner.post(f"/payments/{batch_id}/send", data={"csrf_token": csrf})
        owner.post(f"/payments/{batch_id}/send", data={"csrf_token": csrf})
        page = owner.get(f"/payments/{batch_id}").data.decode()
        check("one payment queued, once", len(FakeMercury.posts) == 1 and "Waiting for approval in Mercury" in page)
        check("it went to the approval endpoint of the RF Gelati account",
              FakeMercury.posts[0][0] == "account/acct-gelati/request-send-money")

        over = owner.get("/payments/new").data.decode()
        response = owner.post("/payments/new", data={**form, "client_token": TOKEN_RE.search(over).group(1),
                                                    "amount_0": "2.00", "csrf_token": CSRF_RE.search(over).group(1)})
        check("over the maximum is refused with a message", response.status_code == 200 and b"over the maximum" in response.data)

        check("Payments links to the Tips preparation page", b"/payments/from-tips" in owner.get("/payments").data)
        check("the Tips preparation page opens", b"No final Tips calculation" in owner.get("/payments/from-tips").data)
        check("Recipients shows the vendor section", b"Vendors" in owner.get("/payments/recipients").data)

        clerk_client = login(web_app.app.test_client(), "clerk", "ClerkPass123!")
        csrf = CSRF_RE.search(owner.get(f"/admin/accounts/{clerk_id}/access").data.decode()).group(1)
        owner.post(f"/admin/accounts/{clerk_id}/access", data={"enabled_PAYMENTS": "on", "csrf_token": csrf})
        check("a non-administrator can open Payments", clerk_client.get("/payments").status_code == 200)
        check("only an administrator opens Settings", clerk_client.get("/payments/settings").status_code == 403)
    finally:
        try:
            os.remove(_PATH)
        except OSError:
            pass
    print(f"Payments HTTP tests: {'SUCCESS' if not failed else 'FAILURE'} ({len(passed)}/{len(passed) + len(failed)} checks passed)")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
