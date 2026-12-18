"""HIRE_FLOW_001 — Registry › Roles on Clover over HTTP on the real cases of 2026-12-03 (disposable SQLite,
simulated Clover). The cases come from a local, uncommitted read-only snapshot (RFONE_HIRE_SNAPSHOT); without it
the test is skipped. Checks: the 11 people with no Registry role at the site are listed as «Role missing in
Registry» and keep their Clover roles after Apply; Anthony keeps the Admin role of each merchant and, since
Clover keeps one role per employee (production test C1, 2026-12-17), BOH Manager is not written; General Manager is never created on Clover; Host -> Server only on the Mount Dora card of a person
working at both sites.
"""
import json
import os
import sys
import tempfile
import unittest
from functools import wraps
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "RF-One Data Store"), str(ROOT / "RF-One Web"), str(Path(__file__).resolve().parent)]
from flask import Flask, abort, request  # noqa: E402
from jinja2 import ChoiceLoader, DictLoader  # noqa: E402
from rfone_data_store import models as m, access_profiles as profiles, hire_flow as hf  # noqa: E402,F401
from rfone_data_store.database import create_configured_engine, create_session_factory  # noqa: E402
try:
    from rfone_data_store import kitchen  # noqa: F401  (registers kitchen_recipes, a foreign key target)
except ImportError:
    pass

SNAPSHOT = os.environ.get("RFONE_HIRE_SNAPSHOT", "")
ELEVEN = {"WP": ["Alyssa Long", "Anna Friend", "Emilia", "Emily Garcia", "Employee Test", "GIUSEPPE MIRAGLIA",
                 "Giulia Pagliaro", "Pino Miraglia"], "MD": ["Brandon Rose", "Dylan Bange", "Giulia Pagliaro"]}


@unittest.skipUnless(SNAPSHOT and os.path.isfile(SNAPSHOT), "real-case snapshot not available")
class RegistryCloverSyncRealCases(unittest.TestCase):
    def setUp(self):
        import hire_flow_fixture as fx
        self.fx = fx
        self.tmp = tempfile.TemporaryDirectory(prefix="hire-real-")
        self.addCleanup(self.tmp.cleanup)
        self.clover_file = os.path.join(self.tmp.name, "clover.json")
        os.environ.update(RFONE_CLOVER_EMPLOYEE_CREATE="simulated", RFONE_CLOVER_SIMULATOR_FILE=self.clover_file,
                          RFONE_DATABASE_URL="sqlite:///" + os.path.join(self.tmp.name, "t.db").replace(os.sep, "/"))
        os.environ.pop("RFONE_UI_LANGUAGE", None)
        self.engine = create_configured_engine(os.environ["RFONE_DATABASE_URL"])
        self.addCleanup(self.engine.dispose)
        m.Base.metadata.create_all(self.engine)
        self.factory = create_session_factory(self.engine)
        snap = json.loads(Path(SNAPSHOT).read_text(encoding="utf-8"))
        employees = [(fx.WP_MERCHANT, "WPNORA0001", "Nora Entrambe", ["Host"]), (fx.MD_MERCHANT, "MDNORA0001", "Nora Entrambe", ["Host"])]
        with self.factory() as db:
            sites, roles, _ = fx.seed_sites(db)
            self.sites = sites
            admin = m.RFOneAccount(username="admin", display_name="Admin", password_hash="!", status="ACTIVE", is_owner=True, is_admin=True, session_version=1)
            db.add(admin); db.flush(); self.admin = admin.id
            fx.add_card(db, name="Nora Entrambe", jobs=[(sites["WP"], roles["Host"]), (sites["MD"], roles["Server"])],
                        clover=[(sites["WP"], "WPNORA0001"), (sites["MD"], "MDNORA0001")])
            cards = {}
            for row in snap["people"]:
                card = cards.get(row["name"]) or fx.add_card(db, name=row["name"])
                cards[row["name"]] = card
                site = sites[row["site"]]
                for role in row["registry"]:
                    member = profiles.membership(db, f"employee:{card.id}", site["company_id"])
                    profiles.assign_role(db, membership_id=member.id, role_id=roles[role], area_id=hf.role_area(db, site["company_id"], roles[role]))
                db.add(m.EmployeeCloverLink(employee_id=card.id, location_id=site["location_id"], merchant_id=site["merchant"],
                                            external_employee_id=row["clover_id"], state="PRESENT", snapshot={"id": row["clover_id"]}))
                employees.append(({"WP": fx.WP_MERCHANT, "MD": fx.MD_MERCHANT}[row["site"]], row["clover_id"], row["name"], row["clover_now"]))
            db.commit()
        fx.write_simulated_clover(self.clover_file, employees)
        app = Flask(__name__, template_folder=str(ROOT / "RF-One Web/templates")); app.secret_key = "test"; app.testing = True
        app.jinja_loader = ChoiceLoader([DictLoader({"base.html": "{% block content %}{% endblock %}",
                                                     "_nav_macros.html": "{% macro breadcrumb(items) %}{% endmacro %}"}), app.jinja_loader])
        app.jinja_env.globals["csrf_token"] = lambda: "token"

        def load(db): return db.get(m.RFOneAccount, self.admin)

        def admin_required(fn):
            @wraps(fn)
            def wrapper(*a, **kw): return fn(*a, **kw)
            return wrapper

        def csrf():
            if request.form.get("csrf_token") != "token": abort(400)
        for rule, endpoint in (("/", "home"), ("/account/<int:account_id>", "admin_account_access"), ("/account/<int:account_id>/edit", "admin_account_edit")):
            app.add_url_rule(rule, endpoint, lambda **kw: "x")
        from role_profile_routes import register_role_profile_routes
        register_role_profile_routes(app, SessionFactory=self.factory, require_admin=admin_required, load_current_account=load,
                                     require_csrf=csrf, domains=[])
        self.client = app.test_client()

    def clover(self):
        return json.loads(Path(self.clover_file).read_text(encoding="utf-8"))

    def roles(self, data, merchant, emp):
        names = {r["id"]: r["name"] for r in data["merchants"][merchant]["roles"]}
        return sorted(names[r] for r in data["merchants"][merchant]["employees"][emp]["roles"])

    def test_preview_and_apply_on_the_real_cases(self):
        import re
        fx = self.fx
        before = self.clover()
        admin_id = {mer: next(r["id"] for r in before["merchants"][mer]["roles"] if r["name"] == "Admin") for mer in (fx.WP_MERCHANT, fx.MD_MERCHANT)}
        for code, merchant in (("WP", fx.WP_MERCHANT), ("MD", fx.MD_MERCHANT)):
            page = self.client.get(f"/admin/roles/clover-sync?site={self.sites[code]['restaurant_id']}").get_data(as_text=True)
            missing = sorted(re.findall(r'data-missing="([^"]+)"', page))
            self.assertEqual(missing, sorted(ELEVEN[code]), code)
            row = re.search(r'<tr data-person="Anthony Watler">(.*?)</tr>', page, re.S).group(1)
            cells = [re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<td>(.*?)</td>", row, re.S)]
            self.assertEqual((cells[4], cells[5]), ("—", "—"), code)                      # Admin not removed, one role only
            self.assertIn("Uses the existing role", page)
            r = self.client.post("/admin/roles/clover-sync", data={"csrf_token": "token", "site": self.sites[code]["restaurant_id"]})
            self.assertEqual(r.status_code, 200)
        after = self.clover()
        for code, merchant in (("WP", fx.WP_MERCHANT), ("MD", fx.MD_MERCHANT)):
            names = {e["name"]: i for i, e in before["merchants"][merchant]["employees"].items()}
            for name in ELEVEN[code]:
                emp = [i for i, e in before["merchants"][merchant]["employees"].items() if e["name"] == name]
                for i in emp:
                    self.assertEqual(self.roles(after, merchant, i), self.roles(before, merchant, i), f"{code} {name}")
            anthony = after["merchants"][merchant]["employees"]["85HZ72QQXYT52"]["roles"]
            self.assertIn(admin_id[merchant], anthony)                                       # the Admin ID of this merchant
            self.assertEqual(self.roles(after, merchant, "85HZ72QQXYT52"), ["Admin"])
            self.assertNotIn("General Manager", [r["name"] for r in after["merchants"][merchant]["roles"]])
            self.assertEqual(len(after["merchants"][merchant]["employees"]), len(before["merchants"][merchant]["employees"]))
        self.assertEqual(self.roles(after, fx.MD_MERCHANT, "MDNORA0001"), ["Server"])
        self.assertEqual(self.roles(after, fx.WP_MERCHANT, "WPNORA0001"), ["Host"])


if __name__ == "__main__":
    unittest.main()
