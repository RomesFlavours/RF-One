"""Rule detail page: only the version in force says "current".

Pino (6 Dec) saved a Mount Dora rule three times with the same Effective From. The
first two became CANCELLED (they never govern anything), but the page still showed
"current" on all three. Throwaway SQLite, never touches AWS.
"""

from __future__ import annotations

import os
import re
import sys
import tempfile

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

_TEST_DB_FD, _TEST_DB_PATH = tempfile.mkstemp(suffix=".db", prefix="tips_rule_status_test_")
os.close(_TEST_DB_FD)
os.remove(_TEST_DB_PATH)
os.environ["RFONE_DATABASE_URL"] = f"sqlite:///{_TEST_DB_PATH.replace(os.sep, '/')}"

_DATA_STORE_DIR = os.path.normpath(os.path.join(BASE_DIR, "..", "RF-One Data Store"))
if _DATA_STORE_DIR not in sys.path:
    sys.path.insert(0, _DATA_STORE_DIR)

from rfone_data_store.database import run_migrations_to_head  # noqa: E402
run_migrations_to_head(os.environ["RFONE_DATABASE_URL"])

import app as tips_app  # noqa: E402
from tips_test_session import signed_in_client  # noqa: E402
from rfone_data_store import models as m  # noqa: E402

CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')  # not used by Tips - no CSRF here; kept for parity


def main() -> int:
    passed, failed = [], []

    def check(description, condition, detail=""):
        (passed if condition else failed).append(description)
        if not condition:
            print(f"FAILED: {description}" + (f" ({detail})" if detail else ""))

    def badges(html):
        row = re.findall(r'<span class="badge[^"]*">([^<]+)</span>', html)
        return [b for b in row if b in ("current", "old", "cancelled (replaced, never applied)")]

    try:
        with tips_app.SessionFactory() as s:
            s.add(m.Restaurant(name="Verification Restaurant", default_currency="USD"))
            s.commit()
        client = signed_in_client(tips_app)
        for name in ("Server", "Bartender"):
            client.post("/roles/new", data={"name": name, "active": "on"})
        from sqlalchemy import select
        with tips_app.SessionFactory() as s:
            roles = {r.name: r.id for r in s.scalars(select(m.RestaurantRole)).all()} if hasattr(m, "RestaurantRole") else {}
            if not roles:
                from rfone_data_store import restaurant_role_service as role_svc
                rid = s.scalars(select(m.Restaurant.id)).first()
                roles = {r.name: r.id for r in role_svc.list_roles(s, rid)}
        form = {"source_role_id": str(roles["Server"]), "recipient_role_id": str(roles["Bartender"]),
                "calculation_base": "VOLUNTARY_TIP", "rate": "12", "effective_from": "2026-11-30", "created_by": "pino"}

        # Pino's case: create, then save again twice with the SAME Effective From.
        client.post("/distribution-rules/new", data=form)
        with tips_app.SessionFactory() as s:
            rule_id = s.scalars(select(m.TipDistributionRule.id)).first()
        for _ in range(2):
            r = client.post(f"/distribution-rules/{rule_id}/versions", data=form)
            check("saving a new version redirects", r.status_code in (302, 303), str(r.status_code))
        with tips_app.SessionFactory() as s:
            st = [v.status for v in s.scalars(select(m.TipDistributionRuleVersion)
                  .where(m.TipDistributionRuleVersion.rule_id == rule_id)
                  .order_by(m.TipDistributionRuleVersion.version_number)).all()]
        check("same start date: the two earlier versions are CANCELLED, the last is ACTIVE",
              st == ["CANCELLED", "CANCELLED", "ACTIVE"], str(st))
        html = client.get(f"/distribution-rules/{rule_id}").get_data(as_text=True)
        b = badges(html)
        check("only ONE version is labelled current (it was three before the fix)", b.count("current") == 1, str(b))
        check("the newest version is the one labelled current (listed first)", b[:1] == ["current"], str(b))
        check("the two replaced versions are labelled cancelled, never applied",
              b.count("cancelled (replaced, never applied)") == 2, str(b))

        # Normal case: a later start date keeps the old version for its own past.
        later = dict(form, effective_from="2026-12-15", rate="15")
        client.post(f"/distribution-rules/{rule_id}/versions", data=later)
        b = badges(client.get(f"/distribution-rules/{rule_id}").get_data(as_text=True))
        check("later start date: new version current, previous one old, cancelled ones unchanged",
              b == ["current", "old", "cancelled (replaced, never applied)", "cancelled (replaced, never applied)"], str(b))
        with tips_app.SessionFactory() as s:
            vs = s.scalars(select(m.TipDistributionRuleVersion).where(m.TipDistributionRuleVersion.rule_id == rule_id)
                           .order_by(m.TipDistributionRuleVersion.version_number)).all()
            check("cancelled versions stay cancelled and get no window back",
                  [v.status for v in vs] == ["CANCELLED", "CANCELLED", "OLD", "ACTIVE"]
                  and vs[0].effective_to is None and vs[1].effective_to is None, str([(v.status, v.effective_to) for v in vs]))
            from datetime import datetime, timezone
            from rfone_data_store.tips import distribution_rule_service as rule_svc
            dec5 = rule_svc.get_version_effective_at(s, rule_id, datetime(2026, 12, 5, 12, tzinfo=timezone.utc))
            dec20 = rule_svc.get_version_effective_at(s, rule_id, datetime(2026, 12, 20, 12, tzinfo=timezone.utc))
            check("5 Dec is governed by version 3 only (12%), 20 Dec by version 4 (15%)",
                  dec5 is not None and dec5.version_number == 3 and dec20 is not None and dec20.version_number == 4,
                  f"{dec5 and dec5.version_number} {dec20 and dec20.version_number}")
    finally:
        for suffix in ("", "-wal", "-shm", "-journal"):
            try:
                os.remove(_TEST_DB_PATH + suffix)
            except OSError:
                pass
    print(f"{len(passed)} passed, {len(failed)} failed.")
    print("ALL CHECKS PASSED" if not failed else "FAILURES")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
