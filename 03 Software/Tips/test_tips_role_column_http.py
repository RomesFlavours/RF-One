#!/usr/bin/env python
"""TIPS_ROLE_COLUMN_001 (Product Owner, 2026-12-10) — Calculate Tips, column Role.

Proves:

  1. the Role column shows the person's assigned roles for this site and the
     selected period, all of them when there is more than one;
  2. a person with no assignment valid in the period shows "No role assigned"
     ("Ruolo non assegnato" in the local Italian interface);
  3. an assignment that ended before the period is not shown;
  4. the old Host / Service Owner labels no longer appear in the column;
  5. amounts are exactly those of the engine (display-only change);
  6. the page help explains the column in English and Italian.

Throwaway SQLite + Flask test client. Never touches AWS or Clover.

Usage:
    python test_tips_role_column_http.py
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

_TEST_DB_FD, _TEST_DB_PATH = tempfile.mkstemp(suffix=".db", prefix="tips_role_column_http_")
os.close(_TEST_DB_FD)
os.remove(_TEST_DB_PATH)
os.environ["RFONE_DATABASE_URL"] = f"sqlite:///{_TEST_DB_PATH.replace(os.sep, '/')}"
os.environ["RFONE_FLASK_SECRET_KEY"] = "tips-role-column-test-secret"

_DATA_STORE_DIR = os.path.normpath(os.path.join(BASE_DIR, "..", "RF-One Data Store"))
if _DATA_STORE_DIR not in sys.path:
    sys.path.insert(0, _DATA_STORE_DIR)

from rfone_data_store.database import run_migrations_to_head  # noqa: E402
run_migrations_to_head(os.environ["RFONE_DATABASE_URL"])

import app as tips_app  # noqa: E402
from tips_test_session import signed_in_client  # noqa: E402
from rfone_data_store import models as m  # noqa: E402
from rfone_data_store import access_profiles as profiles  # noqa: E402
from rfone_data_store.business_date import resolve_and_persist_order_business_date  # noqa: E402
from rfone_data_store.tips import distribution_engine as engine  # noqa: E402
from rfone_data_store.tips import distribution_rule_service as rule_svc  # noqa: E402

UTC = timezone.utc
NY = ZoneInfo("America/New_York")
DAY = date(2026, 9, 20)


def local(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=NY).astimezone(UTC)


def main() -> int:
    passed: list[str] = []
    failed: list[str] = []

    def check(description: str, condition: bool, detail: str = "") -> None:
        (passed if condition else failed).append(description)
        print(f"  {'PASS' if condition else 'FAIL'}  {description}" + ("" if condition or not detail else f" ({detail})"))

    with tips_app.SessionFactory() as s:
        source = m.SourceSystem(code="CLOVER", name="Clover", active=True)
        s.add(source)
        s.flush()
        merchant = m.Merchant(source_system_id=source.id, source_merchant_id="RC-MERCH", name="RC Merchant")
        s.add(merchant)
        s.flush()
        location = m.Location(
            merchant_id=merchant.id, source_system_id=source.id, source_location_id="RC-LOC",
            name="Role Column Test", currency="USD", timezone="America/New_York", operating_day_cutoff_time=time(4, 0),
        )
        s.add(location)
        s.flush()
        entity = m.LegalEntity(legal_name="RC Test LLC", status="ACTIVE")
        s.add(entity)
        s.flush()
        restaurant = m.Restaurant(name="RC Test Restaurant", default_currency="USD", legal_entity_id=entity.id)
        s.add(restaurant)
        s.flush()
        s.add(m.RestaurantLocation(restaurant_id=restaurant.id, location_id=location.id, is_primary=True))
        company = profiles.CompanyContext(name="RC Test LLC", kind="COMPANY", legal_entity_id=entity.id)
        # Shared Registry roles (restaurant_id NULL), like live.
        area = m.OperationalArea(restaurant_id=None, name="Dining", code="DINING", active=True)
        server_role = m.RestaurantRole(restaurant_id=None, name="Server", code="SERVER", active=True)
        assistant_role = m.RestaurantRole(restaurant_id=None, name="Server Assistant", code="SA", active=True)
        bartender_role = m.RestaurantRole(restaurant_id=None, name="Bartender", code="BARTENDER", active=True)
        old_role = m.RestaurantRole(restaurant_id=None, name="Dishwasher", code="DISH", active=True)
        s.add_all([company, area, server_role, assistant_role, bartender_role, old_role])
        s.flush()

        def employee(source_id, name):
            e = m.Employee(location_id=location.id, source_system_id=source.id, source_employee_id=source_id,
                           display_name=name, system_role="EMPLOYEE")
            s.add(e)
            s.flush()
            return e

        memberships = {}

        def assign(e, role, start, end=None):
            """A Registry role (Roles & Areas / person card) at this site's company."""
            if e.id not in memberships:
                member = profiles.CompanyMembership(employee_id=e.id, company_id=company.id, valid_from=start)
                s.add(member)
                s.flush()
                memberships[e.id] = member.id
            s.add(profiles.RoleProfileAssignment(membership_id=memberships[e.id], role_id=role.id,
                                                 area_id=area.id, valid_from=start, valid_to=end))
            s.flush()

        long_ago = local(DAY, 0) - timedelta(days=300)
        server = employee("RC-SRV", "Michael Imm")
        assign(server, server_role, long_ago)
        assistant = employee("RC-SA", "Jonathan faust")   # spelling kept as saved (TIPS_FULL_NAMES_001)
        assign(assistant, assistant_role, long_ago)
        assign(assistant, old_role, long_ago, local(DAY, 0) - timedelta(days=10))   # ended before the period
        both = employee("RC-BOTH", "Lorrie Dunston")
        assign(both, assistant_role, long_ago)
        assign(both, bartender_role, long_ago)
        unassigned = employee("RC-NONE", "Zachary Macleod")                        # owns an order, no role
        for e in (assistant, both):
            s.add(m.Shift(employee_id=e.id, source_system_id=source.id, location_id=location.id,
                          source_shift_id=f"SH-{e.id}", clock_in=local(DAY, 17), clock_out=local(DAY, 23)))
        rule_svc.create_rule(
            s, restaurant_id=restaurant.id, source_role_id=server_role.id, recipient_role_id=assistant_role.id,
            calculation_base=m.CALC_BASE_VOLUNTARY_TIP, rate=Decimal("10.0000"),
            effective_from=long_ago, created_by="tester",
        )
        s.flush()
        counter = {"n": 0}

        def order(owner, at, tip, total=10000):
            counter["n"] += 1
            o = m.Order(location_id=location.id, source_system_id=source.id, source_order_id=f"RC-O{counter['n']}",
                        employee_id=owner.id, source_employee_id=owner.source_employee_id, created_at=at,
                        state="locked", payment_state="OPEN", currency="USD", total=total)
            s.add(o)
            s.flush()
            p = m.Payment(order_id=o.id, source_system_id=source.id, source_payment_id=f"RC-P{counter['n']}",
                          employee_id=owner.id, source_employee_id=owner.source_employee_id, created_at=at,
                          amount=total, result="SUCCESS", currency="USD")
            s.add(p)
            s.flush()
            s.add(m.PaymentTip(payment_id=p.id, amount=tip, source_present=True))
            s.flush()
            resolve_and_persist_order_business_date(s, o.id)

        order(server, local(DAY, 18), 7000)
        order(server, local(DAY, 19, 30), 6138)
        order(unassigned, local(DAY, 20), 1500)
        s.commit()

        start = datetime.combine(DAY, time(4, 0), tzinfo=NY).astimezone(UTC)
        result = engine.calculate_tips(s, restaurant_id=restaurant.id, period_start=start,
                                       period_end=start + timedelta(days=1))
        engine_rows = {r.employee_id: r for r in engine.build_employee_review(s, result)}
        ids = dict(server=server.id, assistant=assistant.id, both=both.id, unassigned=unassigned.id)
        s.rollback()

    client = signed_in_client(tips_app)
    url = "/calculate-tips?start_at=2026-09-20T04:00&end_at=2026-09-21T04:00"
    html = client.get(url).get_data(as_text=True)

    def row_of(name_fragment: str) -> str:
        for row in re.findall(r"<tr>(.*?)</tr>", html, re.S):
            if name_fragment in row:
                return row
        return ""

    def role_cell(name_fragment: str) -> str:
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row_of(name_fragment), re.S)
        return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", cells[1])).strip() if len(cells) > 1 else ""

    # ---- 1-4. Role column ---------------------------------------------------
    check("1. order owner shows its Registry role (Server)", role_cell("Michael Imm") == "Server", role_cell("Michael Imm"))
    check("1. recipient shows Server Assistant, not Host",
          role_cell("Jonathan faust") == "Server Assistant", role_cell("Jonathan faust"))
    check("1. a person with two valid roles shows both",
          role_cell("Lorrie Dunston") == "Bartender Server Assistant", role_cell("Lorrie Dunston"))
    check("2. a person without an assignment shows No role assigned",
          role_cell("Zachary Macleod") == "No role assigned", role_cell("Zachary Macleod"))
    check("3. an assignment ended before the period is not shown", "Dishwasher" not in html)
    check("4. the Host / Service Owner labels are gone from the table",
          not any(label in role_cell(n) for n in ("Michael Imm", "Jonathan faust", "Lorrie Dunston", "Zachary Macleod")
                  for label in ("Host", "Service Owner")))

    # ---- 5. Amounts are the engine's -----------------------------------------
    money = lambda c: "${:,.2f}".format(c / 100)  # noqa: E731
    for key, fragment in (("server", "Michael Imm"), ("assistant", "Jonathan faust"), ("both", "Lorrie Dunston"),
                          ("unassigned", "Zachary Macleod")):
        r = engine_rows[ids[key]]
        check(f"5. {fragment} entitlement equals the engine ({money(r.final_entitlement_minor)})",
              f"<strong>{money(r.final_entitlement_minor)}</strong>" in row_of(fragment))
    check("5. the two Server Assistants received the 10% split (engine)",
          engine_rows[ids["assistant"]].received_minor + engine_rows[ids["both"]].received_minor == 1314)

    # ---- 6. Help and Italian -------------------------------------------------
    check("6. help explains the Role column (English)", "The Role column shows the roles assigned in Registry" in html)
    os.environ["RFONE_UI_LANGUAGE"] = "it"
    try:
        html_it = client.get(url).get_data(as_text=True)
    finally:
        os.environ.pop("RFONE_UI_LANGUAGE", None)
    check("2. Italian: Ruolo non assegnato", "Ruolo non assegnato" in html_it)
    check("6. help explains the Role column (Italian)", "La colonna Ruolo mostra i ruoli assegnati in Registry" in html_it)

    print(f"\n{len(passed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        try:
            os.remove(_TEST_DB_PATH)
        except OSError:
            pass
