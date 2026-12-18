#!/usr/bin/env python
"""HIRE_FLOW_001 — from Send to Training to Confirm hire over HTTP (Training app, throwaway SQLite, simulated Clover).

Scenarios: a new entry at Winter Park, a new entry at Mount Dora, a person already working at Winter Park who
enters Mount Dora, the 2 December case (a Training account not linked to the card of someone already Host at
both sites), an ambiguous identity, a Clover timeout recovered without a second creation, a role already active
on Clover at the same site, a failed invitation resumed alone. Never sends mail, never contacts AWS or Clover.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
import unittest
from datetime import timedelta
from unittest.mock import patch

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.normpath(os.path.join(BASE_DIR, ".."))
DATA_STORE_DIR = os.path.normpath(os.path.join(APP_DIR, "..", "RF-One Data Store"))
for path in (BASE_DIR, APP_DIR, DATA_STORE_DIR):
    if path not in sys.path:
        sys.path.insert(0, path)
_TMP = tempfile.mkdtemp(prefix="rfone_hire_flow_")
os.environ["RFONE_FLASK_SECRET_KEY"] = "hire-flow-test-secret"
os.environ["RFONE_WEB_TEST_SECRET_KEY"] = "hire-flow-test-secret"
os.environ.setdefault("RFONE_DATABASE_URL", "sqlite:///" + os.path.join(_TMP, "import.db").replace(os.sep, "/"))
os.environ.pop("RFONE_PUBLIC_BASE_URL", None)
os.environ.pop("RFONE_UI_LANGUAGE", None)

from sqlalchemy import func, select  # noqa: E402
from rfone_data_store import models as m, hire_flow as hf, access_profiles as profiles  # noqa: E402
from rfone_data_store import people_registry as people  # noqa: E402
from rfone_data_store.database import create_configured_engine, create_session_factory  # noqa: E402
from rfone_data_store.selection import workspace_models as ws  # noqa: E402
from rfone_data_store.technical import account_email  # noqa: E402
from rfone_data_store.training import enrollment as en  # noqa: E402
import hire_flow_fixture as fx  # noqa: E402

CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')
LINK_RE = re.compile(r"/training/activate/([A-Za-z0-9_-]{43})")


class HireFlowHttpTest(unittest.TestCase):
    def setUp(self):
        fd, path = tempfile.mkstemp(suffix=".db", prefix="hire_flow_", dir=_TMP); os.close(fd)
        os.environ["RFONE_DATABASE_URL"] = "sqlite:///" + path.replace(os.sep, "/")
        self.clover_file = path + ".clover.json"
        os.environ["RFONE_CLOVER_EMPLOYEE_CREATE"] = "simulated"
        os.environ["RFONE_CLOVER_SIMULATOR_FILE"] = self.clover_file
        self.engine = create_configured_engine(os.environ["RFONE_DATABASE_URL"])
        self.addCleanup(self.engine.dispose)
        import training_cloud
        import training_workspace_routes  # noqa: F401  (registers every Training model)
        m.Base.metadata.create_all(self.engine)
        self.factory = create_session_factory(self.engine)
        self.app = training_cloud.create_app(SessionFactory=self.factory)
        self.app.config.update(TESTING=True, SESSION_COOKIE_SECURE=False)
        with self.factory() as db:
            self.sites, self.roles, self.areas = fx.seed_sites(db)
            owner = fx.seed_owner(db)
            self.owner_id, self.owner_version = owner.id, owner.session_version
            self.wp_job = fx.add_position(db, title="Server WP", site=self.sites["WP"], role_id=self.roles["Server"],
                                          manager_id=owner.id, location_label="Winter Park").id
            self.md_job = fx.add_position(db, title="Server MD", site=self.sites["MD"], role_id=self.roles["Server"],
                                          manager_id=owner.id, location_label="Mount Dora").id
            db.commit()
        fx.write_simulated_clover(self.clover_file)
        self.mails = []
        mail = patch.object(account_email, "send_email", side_effect=lambda **kw: self.mails.append(kw))
        mail.start(); self.addCleanup(mail.stop)
        import training_hire_confirm as hire
        course = patch.object(hire, "course_status", side_effect=lambda secret, actor, ids: {i: {"signed": True, "complete": True} for i in ids})
        course.start(); self.addCleanup(course.stop)
        self.client = self.app.test_client()
        import auth
        with self.client.session_transaction() as session:
            session[auth.SESSION_ACCOUNT_KEY] = self.owner_id
            session[auth.SESSION_VERSION_KEY] = self.owner_version

    # -- helpers -------------------------------------------------------------------------------------------

    def csrf(self, path="/training/manage/students"):
        return CSRF_RE.search(self.client.get(path).get_data(as_text=True)).group(1)

    def candidate(self, job, name, email, phone="+1 407 555 0100"):
        with self.factory() as db:
            pc = fx.add_candidate(db, db.get(ws.WorkspacePosition, job), name=name, email=email, phone=phone, manager_id=self.owner_id)
            db.commit()
            return pc.id

    def send_to_training(self, pc_id):
        import training_auto_invite as auto
        body = json.dumps({"selection_id": pc_id, "actor_id": self.owner_id, "ts": int(time.time())}).encode()
        response = self.client.post("/training/manage/enrollment/auto", data=body, content_type="application/json",
                                    headers={"X-RFOne-Signature": auto.sign(os.environ["RFONE_FLASK_SECRET_KEY"], body)})
        return response.status_code, response.get_json()

    def activate(self, token, first, last):
        learner = self.app.test_client()
        learner.get("/training/activate/" + token)
        page = learner.get("/training/activate").get_data(as_text=True)
        r = learner.post("/training/activate", data={"csrf_token": CSRF_RE.search(page).group(1), "first_name": first,
                         "last_name": last, "password": "Chosen-Safe-Pass9", "password_confirm": "Chosen-Safe-Pass9"})
        self.assertEqual(r.status_code, 302, r.get_data(as_text=True)[:500])

    def last_token(self):
        return LINK_RE.search(self.mails[-1]["text_body"]).group(1)

    def entry(self, pc_id):
        with self.factory() as db:
            e = hf.entry_for_selection(db, pc_id)
            db.expunge(e)
            return e

    def student_id(self, email):
        with self.factory() as db:
            account = db.scalar(select(m.RFOneAccount).where(m.RFOneAccount.email == email))
            return db.scalar(select(m.RFOneTrainingIdentityLink.training_account_id).where(
                m.RFOneTrainingIdentityLink.rfone_account_id == account.id)), account.id

    def confirm_hire(self, student_id):
        return self.client.post(f"/training/manage/students/{student_id}/confirm-hire", data={"csrf_token": self.csrf()})

    def clover(self):
        with open(self.clover_file, encoding="utf-8") as fh:
            return json.load(fh)

    def clover_roles(self, merchant, employee_id):
        data = self.clover()["merchants"][merchant]
        names = {r["id"]: r["name"] for r in data["roles"]}
        return sorted(names[r] for r in data["employees"][employee_id]["roles"])

    def cards(self, email):
        with self.factory() as db:
            return list(db.scalars(select(m.Employee.id).where(func.lower(m.Employee.email) == email.lower())))

    def open_roles(self, card_id):
        with self.factory() as db:
            rows = db.execute(select(profiles.CompanyMembership.company_id, m.RestaurantRole.name, m.OperationalArea.name)
                              .join(profiles.RoleProfileAssignment, profiles.RoleProfileAssignment.membership_id == profiles.CompanyMembership.id)
                              .join(m.RestaurantRole, m.RestaurantRole.id == profiles.RoleProfileAssignment.role_id)
                              .join(m.OperationalArea, m.OperationalArea.id == profiles.RoleProfileAssignment.area_id)
                              .where(profiles.CompanyMembership.employee_id == card_id, profiles.CompanyMembership.valid_to.is_(None),
                                     profiles.RoleProfileAssignment.valid_to.is_(None))).all()
            return sorted(tuple(r) for r in rows)

    def invitations(self, email):
        with self.factory() as db:
            return list(db.scalars(select(en.EnrollmentInvitation).where(en.EnrollmentInvitation.email == email)))

    def decisions(self, pc_id):
        with self.factory() as db:
            return [d.decision for d in db.scalars(select(ws.WorkspaceDecision).where(ws.WorkspaceDecision.position_candidate_id == pc_id)
                                                   .order_by(ws.WorkspaceDecision.id))]

    # -- the full path for a new entry -----------------------------------------------------------------------

    def _new_entry(self, site_code, job, email, first, last):
        site, merchant = self.sites[site_code], self.sites[site_code]["merchant"]
        pc = self.candidate(job, f"{first} {last}", email)
        status, data = self.send_to_training(pc)
        self.assertEqual(status, 200, data)
        self.assertEqual((data["steps"]["card"], data["steps"]["invitation"], data["steps"]["clover"]), ("DONE", "DONE", "DONE"), data)
        entry = self.entry(pc)
        self.assertEqual((entry.status, entry.restaurant_id, entry.planned_role_id), ("TRAINEE", site["restaurant_id"], self.roles["Server"]))
        clover_id = entry.clover_employee_id
        self.assertEqual(self.clover_roles(merchant, clover_id), ["Trainee"])
        self.assertEqual(self.cards(email), [entry.employee_id])
        self.assertEqual(self.open_roles(entry.employee_id), [])           # Trainee: site membership, no role yet
        with self.factory() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(profiles.CompanyMembership).where(
                profiles.CompanyMembership.employee_id == entry.employee_id, profiles.CompanyMembership.company_id == site["company_id"],
                profiles.CompanyMembership.valid_to.is_(None))), 1)
        # A repeated Send to Training changes nothing.
        status, again = self.send_to_training(pc)
        self.assertEqual((status, again["status"]), (200, "already"))
        self.assertEqual(len(self.invitations(email)), 1)
        self.assertEqual(self.decisions(pc), ["TRAINING"])
        # Activation: the account belongs to the same card.
        self.activate(self.last_token(), first, last)
        student, account_id = self.student_id(email)
        with self.factory() as db:
            self.assertEqual(hf.card_for_account(db, account_id), entry.employee_id)
        page = self.client.get("/training/manage/students").get_data(as_text=True)
        self.assertIn(f'data-entry="{entry.id}"', page)
        # Confirm hire: Hired in Selection, Employee with the planned role at the site, same Clover ID updated.
        r = self.confirm_hire(student)
        self.assertEqual(r.status_code, 302)
        after = self.entry(pc)
        self.assertEqual((after.status, after.clover_hire_state, after.clover_employee_id), ("EMPLOYEE", "DONE", clover_id))
        self.assertEqual(self.decisions(pc), ["TRAINING", "HIRED"])
        self.assertEqual(self.open_roles(entry.employee_id), [(site["company_id"], "Server", "FOH-Front of the House")])
        self.assertEqual(self.clover_roles(merchant, clover_id), ["Server"])
        self.assertEqual(self.cards(email), [entry.employee_id])
        self.assertEqual(len(self.invitations(email)), 1)
        return entry, clover_id

    def test_new_entry_winter_park(self):
        self._new_entry("WP", self.wp_job, "ana.wp@example.invalid", "Ana", "Winter")

    def test_new_entry_mount_dora(self):
        entry, clover_id = self._new_entry("MD", self.md_job, "bea.md@example.invalid", "Bea", "Dora")
        self.assertNotIn(clover_id, self.clover()["merchants"][fx.WP_MERCHANT]["employees"])   # never written to WP

    def test_person_working_at_winter_park_enters_mount_dora(self):
        with self.factory() as db:
            card = fx.add_card(db, name="Carla Both", email="carla@example.invalid", phone="+1 407 555 0111",
                               jobs=[(self.sites["WP"], self.roles["Host"])], clover=[(self.sites["WP"], "WPCARLA01")])
            db.commit(); card_id = card.id
        fx.write_simulated_clover(self.clover_file, [(fx.WP_MERCHANT, "WPCARLA01", "Carla Both", ["Host"])])
        pc = self.candidate(self.md_job, "Carla Both", "carla@example.invalid", "(407) 555-0111")
        status, data = self.send_to_training(pc)
        self.assertEqual(data["steps"]["clover"], "DONE", data)
        entry = self.entry(pc)
        self.assertEqual(entry.employee_id, card_id)                         # the same card, not a second one
        md_id = entry.clover_employee_id
        self.assertNotEqual(md_id, "WPCARLA01")
        self.activate(self.last_token(), "Carla", "Both")
        student, _ = self.student_id("carla@example.invalid")
        self.confirm_hire(student)
        self.assertEqual(self.open_roles(card_id), sorted([(self.sites["WP"]["company_id"], "Host", "FOH-Front of the House"),
                                                           (self.sites["MD"]["company_id"], "Server", "FOH-Front of the House")]))
        self.assertEqual(self.clover_roles(fx.MD_MERCHANT, md_id), ["Server"])
        self.assertEqual(self.clover_roles(fx.WP_MERCHANT, "WPCARLA01"), ["Host"])     # the other restaurant preserved
        with self.factory() as db:
            ids = sorted((l.location_id, l.external_employee_id) for l in db.scalars(select(m.EmployeeCloverLink).where(
                m.EmployeeCloverLink.employee_id == card_id)))
        self.assertEqual(ids, sorted([(self.sites["WP"]["location_id"], "WPCARLA01"), (self.sites["MD"]["location_id"], md_id)]))

    def test_link_training_account_to_existing_card_keeps_both_sites(self):
        # The 2 December case: Host at WP and MD, two Clover IDs, a Training account not linked to the card.
        with self.factory() as db:
            card = fx.add_card(db, name="Dario Host", email="dario@example.invalid",
                               jobs=[(self.sites["WP"], self.roles["Host"]), (self.sites["MD"], self.roles["Host"])],
                               clover=[(self.sites["WP"], "WPDARIO01"), (self.sites["MD"], "MDDARIO01")])
            other = fx.add_card(db, name="Dario Host", jobs=[(self.sites["WP"], self.roles["Cook"])])   # a homonym
            db.commit(); card_id, other_id = card.id, other.id
        before = self.open_roles(card_id)
        r = self.client.post("/training/manage/enrollment", data={"csrf_token": self.csrf("/training/manage/enrollment"),
                             "mode": "direct", "email": "dario.training@example.invalid", "name": "Dario Host",
                             "restaurant_id": str(self.sites["MD"]["restaurant_id"]), "planned_role_id": str(self.roles["Host"])})
        self.assertIn(r.status_code, (200, 400), r.get_data(as_text=True)[:300])
        token = LINK_RE.search(self.mails[-1]["text_body"]).group(1)
        self.activate(token, "Dario", "Host")
        student, account_id = self.student_id("dario.training@example.invalid")
        students = self.client.get("/training/manage/students").get_data(as_text=True)
        self.assertIn(f"/training/manage/students/{student}/registry-card", students)
        page = self.client.get(f"/training/manage/students/{student}/registry-card").get_data(as_text=True)
        self.assertIn("WPDARIO01", page); self.assertIn("MDDARIO01", page)
        self.assertNotIn("checked", page)                                    # two cards: nothing preselected
        refused = self.client.post(f"/training/manage/students/{student}/registry-card", data={"csrf_token": self.csrf(), "choice": ""})
        self.assertEqual(refused.status_code, 302)
        with self.factory() as db:
            self.assertIsNone(hf.card_for_account(db, account_id))
        ok = self.client.post(f"/training/manage/students/{student}/registry-card",
                              data={"csrf_token": self.csrf(), "choice": f"card:{card_id}"})
        self.assertEqual(ok.status_code, 302)
        with self.factory() as db:
            self.assertEqual(hf.card_for_account(db, account_id), card_id)
            clover_ids = sorted(l.external_employee_id for l in db.scalars(select(m.EmployeeCloverLink).where(
                m.EmployeeCloverLink.employee_id == card_id)))
        self.assertEqual(self.open_roles(card_id), before)
        self.assertEqual(clover_ids, ["MDDARIO01", "WPDARIO01"])
        self.assertEqual(self.open_roles(other_id), [(self.sites["WP"]["company_id"], "Cook", "BOH-Back of the House")])

    def test_ambiguous_identity_waits_for_the_choice(self):
        with self.factory() as db:
            a = fx.add_card(db, name="Elisa Rossi", jobs=[(self.sites["WP"], self.roles["Host"])])
            b = fx.add_card(db, name="Elisa Rossi", jobs=[(self.sites["MD"], self.roles["Cook"])])
            db.commit(); a_id = a.id
        pc = self.candidate(self.wp_job, "Elisa Rossi", "elisa.new@example.invalid", "+1 321 555 0199")
        status, data = self.send_to_training(pc)
        self.assertEqual((data["steps"]["card"], data["steps"]["invitation"], data["steps"]["clover"]), ("CHOOSE", "PENDING", "PENDING"))
        self.assertEqual(self.invitations("elisa.new@example.invalid"), [])
        entry = self.entry(pc)
        page = self.client.get(f"/training/manage/entries/{entry.id}").get_data(as_text=True)
        self.assertIn(f'value="card:{a_id}"', page)
        r = self.client.post(f"/training/manage/entries/{entry.id}", data={"csrf_token": self.csrf(f"/training/manage/entries/{entry.id}"),
                             "action": "choose_card", "choice": f"card:{a_id}"})
        self.assertEqual(r.status_code, 302)
        after = self.entry(pc)
        self.assertEqual((after.employee_id, after.status, after.invite_state), (a_id, "TRAINEE", "DONE"))
        # Rule 3 (Product Owner, 2026-12-17): a new Clover employee in Training gets Trainee, its one role.
        self.assertEqual(after.clover_entry_state, "DONE")
        self.assertEqual(self.clover_roles(fx.WP_MERCHANT, after.clover_employee_id), ["Trainee"])
        self.assertEqual(len(self.invitations("elisa.new@example.invalid")), 1)

    def test_clover_timeout_is_verified_before_trying_again(self):
        data = self.clover(); data["faults"].append({"merchant": fx.WP_MERCHANT, "action": "create", "kind": "timeout_after"})
        with open(self.clover_file, "w", encoding="utf-8") as fh: json.dump(data, fh)
        pc = self.candidate(self.wp_job, "Fabio Lento", "fabio@example.invalid")
        status, out = self.send_to_training(pc)
        self.assertEqual((out["steps"]["invitation"], out["steps"]["clover"]), ("DONE", "UNCERTAIN"))
        entry = self.entry(pc)
        self.assertIsNone(entry.clover_employee_id)
        r = self.client.post(f"/training/manage/entries/{entry.id}", data={"csrf_token": self.csrf(f"/training/manage/entries/{entry.id}"),
                             "action": "clover_entry"})
        self.assertEqual(r.status_code, 302)
        after = self.entry(pc)
        employees = self.clover()["merchants"][fx.WP_MERCHANT]["employees"]
        self.assertEqual(after.clover_entry_state, "DONE")
        self.assertEqual(len(employees), 1)                                   # not created twice
        self.assertIn(after.clover_employee_id, employees)
        self.assertEqual(len(self.invitations("fabio@example.invalid")), 1)   # the invitation was not resent

    def test_existing_clover_employee_at_the_same_site_gets_its_registry_roles(self):
        # Registry is the source of roles (2026-12-03): no question, same Clover ID. Rule 3 (2026-12-17): the
        # operational role Host stays during Training; confirming the hire sends the planned role Server, chosen
        # for Clover at WP because Registry then holds Host + Server (rule 2).
        with self.factory() as db:
            card = fx.add_card(db, name="Gina Host", email="gina@example.invalid",
                               jobs=[(self.sites["WP"], self.roles["Host"])], clover=[(self.sites["WP"], "WPGINA01")])
            db.commit(); card_id = card.id
        fx.write_simulated_clover(self.clover_file, [(fx.WP_MERCHANT, "WPGINA01", "Gina Host", ["Host"])])
        pc = self.candidate(self.wp_job, "Gina Host", "gina@example.invalid")
        status, out = self.send_to_training(pc)
        self.assertEqual(out["steps"]["clover"], "DONE", out)
        self.assertEqual(self.clover_roles(fx.WP_MERCHANT, "WPGINA01"), ["Host"])
        self.assertEqual(self.entry(pc).clover_employee_id, "WPGINA01")
        page = self.client.get(f"/training/manage/entries/{self.entry(pc).id}").get_data(as_text=True)
        self.assertNotIn("clover_keep", page); self.assertNotIn("clover_change", page)
        self.activate(self.last_token(), "Gina", "Host")
        student, _ = self.student_id("gina@example.invalid")
        self.confirm_hire(student)
        self.assertEqual(self.clover_roles(fx.WP_MERCHANT, "WPGINA01"), ["Server"])
        with self.factory() as db:
            member = db.scalar(select(profiles.CompanyMembership).where(profiles.CompanyMembership.employee_id == card_id,
                profiles.CompanyMembership.company_id == self.sites["WP"]["company_id"], profiles.CompanyMembership.valid_to.is_(None)))
            self.assertEqual(member.clover_role_id, self.roles["Server"])
            event = db.scalars(select(profiles.ProfileEvent).where(profiles.ProfileEvent.action == "CLOVER_ROLE_CHOICE")).all()[-1]
            self.assertEqual((event.details["role_id"], event.details["source"]), (self.roles["Server"], "confirm_hire"))
        self.assertEqual(self.open_roles(card_id), sorted([(self.sites["WP"]["company_id"], "Host", "FOH-Front of the House"),
                                                           (self.sites["WP"]["company_id"], "Server", "FOH-Front of the House")]))
        self.assertEqual(len(self.clover()["merchants"][fx.WP_MERCHANT]["employees"]), 1)

    def test_uncertain_clover_match_is_reported_and_nothing_is_created(self):
        fx.write_simulated_clover(self.clover_file, [(fx.MD_MERCHANT, "MDLINA01", "Lina Dubbio", ["Host"])])   # on Clover, no card
        pc = self.candidate(self.md_job, "Lina Dubbio", "lina@example.invalid")
        status, out = self.send_to_training(pc)
        self.assertEqual(out["steps"]["clover"], "BLOCKED", out)
        self.assertIn("Lina Dubbio", out["steps"]["clover_message"])
        self.assertEqual(list(self.clover()["merchants"][fx.MD_MERCHANT]["employees"]), ["MDLINA01"])   # no duplicate

    def test_site_sync_person_in_both_sites(self):
        """Pino's case: works at both sites; at MD Host on Clover and only Server in Registry. After the MD
        update: only Server, same Clover ID, no new Clover employee, Winter Park unchanged."""
        import clover_role_sync_cli as cli
        with self.factory() as db:
            card = fx.add_card(db, name="Nora Entrambe", email="nora@example.invalid",
                               jobs=[(self.sites["WP"], self.roles["Host"]), (self.sites["MD"], self.roles["Server"])],
                               clover=[(self.sites["WP"], "WPNORA01"), (self.sites["MD"], "MDNORA01")])
            empty = fx.add_card(db, name="Omar Vuoto", jobs=[(self.sites["WP"], self.roles["Host"])],
                                clover=[(self.sites["MD"], "MDOMAR01")])          # on Clover at MD, no Registry role at MD
            db.commit(); card_id, empty_id = card.id, empty.id
        fx.write_simulated_clover(self.clover_file, [(fx.WP_MERCHANT, "WPNORA01", "Nora Entrambe", ["Host"]),
                                                     (fx.MD_MERCHANT, "MDNORA01", "Nora Entrambe", ["Host"]),
                                                     (fx.MD_MERCHANT, "MDOMAR01", "Omar Vuoto", ["Server"]),
                                                     (fx.MD_MERCHANT, "MDOTHER01", "Senza Scheda", ["Server"])])
        wp_before = json.dumps(self.clover()["merchants"][fx.WP_MERCHANT], sort_keys=True)
        md_count = len(self.clover()["merchants"][fx.MD_MERCHANT]["employees"])
        plan = cli.run(["--site", "Rome's Flavours - MD"])
        self.assertEqual(self.clover_roles(fx.MD_MERCHANT, "MDNORA01"), ["Host"])           # plan writes nothing
        self.assertIn({"action": "RENAME", "registry": "Team Leader", "clover": "Team Leade"}, plan["roles"])
        omar = next(p for p in plan["people"] if p["name"] == "Omar Vuoto")
        self.assertEqual((omar["removed"], omar["state"]), ([], "MISSING_ROLE"))            # no role at MD: reported
        self.assertNotIn("Omar Vuoto", [v["name"] for v in plan["to_verify"]])
        done = cli.run(["--site", "Rome's Flavours - MD", "--apply"])
        self.assertEqual(self.clover_roles(fx.MD_MERCHANT, "MDNORA01"), ["Server"])
        self.assertEqual(len(self.clover()["merchants"][fx.MD_MERCHANT]["employees"]), md_count)
        self.assertEqual(json.dumps(self.clover()["merchants"][fx.WP_MERCHANT], sort_keys=True), wp_before)
        self.assertIn("Senza Scheda", [v["name"] for v in done["to_verify"]])
        self.assertEqual([v["name"] for v in done["to_verify"]], ["Senza Scheda"])            # only uncertain identity
        self.assertEqual(self.clover_roles(fx.MD_MERCHANT, "MDOMAR01"), ["Server"])          # skipped: nothing written
        self.assertEqual(next(p for p in done["people"] if p["name"] == "Omar Vuoto")["state"], "MISSING_ROLE")
        names = sorted(r["name"] for r in self.clover()["merchants"][fx.MD_MERCHANT]["roles"])
        for wanted in ("BOH Manager", "Busser-Runner", "Cook", "Server Assistant", "Team Leader", "Trainee"):
            self.assertIn(wanted, names)
        self.assertNotIn("General Manager", names)                                              # uses Admin, never created
        for gone in ("Line Cook", "Team Leade", "Server Help"):
            self.assertNotIn(gone, names)
        with self.factory() as db:
            self.assertEqual(sorted(l.external_employee_id for l in db.scalars(select(m.EmployeeCloverLink).where(
                m.EmployeeCloverLink.employee_id == card_id))), ["MDNORA01", "WPNORA01"])

    def test_site_sync_creates_registry_person_missing_on_clover(self):
        """Pino, 14 Dec 2026: Sophie was entered directly in Registry (Server at MD) and never got a Clover
        employee. Apply to Clover creates her once; a same-name unlinked Clover employee is reported instead."""
        import clover_role_sync_cli as cli
        with self.factory() as db:
            sophie = fx.add_card(db, name="Sophie Diretta", email="sophie.d@example.invalid", jobs=[(self.sites["MD"], self.roles["Server"])])
            garrett = fx.add_card(db, name="Garrett Doppio", jobs=[(self.sites["MD"], self.roles["Server"])])
            gone = fx.add_card(db, name="Ex Dipendente", jobs=[(self.sites["MD"], self.roles["Host"])])
            db.flush()
            for member in db.scalars(select(profiles.CompanyMembership).where(profiles.CompanyMembership.employee_id == gone.id)):
                member.valid_to = hf.now()                                                     # left: never created
            fired = fx.add_card(db, name="Brandon Licenziato", jobs=[(self.sites["MD"], self.roles["Server"])])
            fired.active = False                                                               # dismissed, role still open
            db.commit(); sophie_id, garrett_id = sophie.id, garrett.id
        fx.write_simulated_clover(self.clover_file, [(fx.MD_MERCHANT, "MDGARR01", "Garrett Doppio", ["Server"])])
        md_count = len(self.clover()["merchants"][fx.MD_MERCHANT]["employees"])
        plan = cli.run(["--site", "Rome's Flavours - MD"])
        self.assertEqual(len(self.clover()["merchants"][fx.MD_MERCHANT]["employees"]), md_count)  # plan writes nothing
        planned = {p["name"]: p for p in plan["people"]}
        self.assertEqual(planned["Sophie Diretta"]["state"], "TO_CREATE")
        self.assertNotIn("Ex Dipendente", planned)
        self.assertNotIn("Brandon Licenziato", planned)
        self.assertNotIn("Garrett Doppio", planned)
        self.assertIn("Garrett Doppio", [v["name"] for v in plan["to_verify"]])
        done = cli.run(["--site", "Rome's Flavours - MD", "--apply"])
        self.assertEqual(next(p for p in done["people"] if p["name"] == "Sophie Diretta")["state"], "CREATED")
        employees = self.clover()["merchants"][fx.MD_MERCHANT]["employees"]
        self.assertEqual(len(employees), md_count + 1)
        new_id, new = next((k, v) for k, v in employees.items() if v["name"] == "Sophie Diretta")
        self.assertEqual(new["customId"], f"RF1-{sophie_id}")
        self.assertEqual(self.clover_roles(fx.MD_MERCHANT, new_id), ["Server"])
        with self.factory() as db:
            self.assertEqual([l.external_employee_id for l in db.scalars(select(m.EmployeeCloverLink).where(
                m.EmployeeCloverLink.employee_id == sophie_id))], [new_id])
            self.assertEqual(db.scalars(select(m.EmployeeCloverLink).where(m.EmployeeCloverLink.employee_id == garrett_id)).all(), [])
        again = cli.run(["--site", "Rome's Flavours - MD", "--apply"])                          # nothing twice
        self.assertEqual(len(self.clover()["merchants"][fx.MD_MERCHANT]["employees"]), md_count + 1)
        self.assertNotIn("TO_CREATE", [p["state"] for p in again["people"]])

    def test_failed_invitation_is_resumed_alone(self):
        with patch.object(account_email, "send_email", side_effect=account_email.EmailSendError("not_configured")):
            pc = self.candidate(self.md_job, "Hugo Mail", "hugo@example.invalid")
            status, out = self.send_to_training(pc)
        self.assertEqual((out["steps"]["invitation"], out["steps"]["clover"]), ("FAILED", "DONE"))
        entry = self.entry(pc)
        clover_id = entry.clover_employee_id
        with self.factory() as db:
            for row in db.scalars(select(en.EnrollmentInvitation).where(en.EnrollmentInvitation.email == "hugo@example.invalid")):
                row.created_at -= timedelta(seconds=61)
            db.commit()
        self.client.post(f"/training/manage/entries/{entry.id}", data={"csrf_token": self.csrf(f"/training/manage/entries/{entry.id}"),
                         "action": "invite"})
        after = self.entry(pc)
        self.assertEqual((after.invite_state, after.clover_entry_state, after.clover_employee_id), ("DONE", "DONE", clover_id))
        live = [i for i in self.invitations("hugo@example.invalid") if not i.revoked_at]
        self.assertEqual(len(live), 1)
        self.assertEqual(len(self.clover()["merchants"][fx.MD_MERCHANT]["employees"]), 1)

    def test_general_manager_uses_admin_and_keeps_it_when_boh_manager_is_aligned(self):
        import clover_role_sync_cli as cli
        both = [(self.sites["WP"], self.roles["General Manager"]), (self.sites["WP"], self.roles["BOH Manager"]),
                (self.sites["MD"], self.roles["General Manager"]), (self.sites["MD"], self.roles["BOH Manager"])]
        with self.factory() as db:
            fx.add_card(db, name="Anthony Example", jobs=both, clover=[(self.sites["WP"], "WPANTH01"), (self.sites["MD"], "MDANTH01")])
            db.commit()
        fx.write_simulated_clover(self.clover_file, [(fx.WP_MERCHANT, "WPANTH01", "Anthony Example", ["Admin"]),
                                                     (fx.MD_MERCHANT, "MDANTH01", "Anthony Example", ["Admin"])])
        for site, merchant, emp in (("Rome's Flavours - WP", fx.WP_MERCHANT, "WPANTH01"), ("Rome's Flavours - MD", fx.MD_MERCHANT, "MDANTH01")):
            plan = cli.run(["--site", site])
            anthony = next(p for p in plan["people"] if p["name"] == "Anthony Example")
            # Rule 1 (2026-12-17): the protected role Admin is kept, whatever the Registry roles.
            self.assertEqual((anthony["state"], anthony["removed"], anthony["added"]), ("KEPT", [], []), site)
            self.assertIn({"action": "MAPPED", "registry": "General Manager", "clover": "Admin"}, plan["roles"])
            self.assertNotIn("General Manager", [r["registry"] for r in plan["roles"] if r["action"] in ("CREATE", "RENAME")])
            cli.run(["--site", site, "--apply"])
            self.assertEqual(self.clover_roles(merchant, emp), ["Admin"])                          # Admin never dropped
            self.assertNotIn("General Manager", [r["name"] for r in self.clover()["merchants"][merchant]["roles"]])

    def test_partial_update_unknown_outcome_and_incomplete_link_check_are_reported(self):
        from rfone_data_store import clover_role_sync as sync
        from rfone_data_store.technical.connectors.clover import employee_writer as ew
        with self.factory() as db:
            card = fx.add_card(db, name="Quinto Doppio", jobs=[(self.sites["MD"], self.roles["Server"])],
                               clover=[(self.sites["MD"], "MDQUIN01")])
            db.commit(); card_id = card.id
        fx.write_simulated_clover(self.clover_file, [(fx.MD_MERCHANT, "MDQUIN01", "Quinto Doppio", ["Bartender"])])

        def fault(kind):
            data = self.clover(); data["faults"] = [{"merchant": fx.MD_MERCHANT, "action": "set_roles", "kind": kind}]
            with open(self.clover_file, "w", encoding="utf-8") as fh: json.dump(data, fh)
        with self.factory() as db:
            site = hf.site(db, self.sites["MD"]["restaurant_id"])
            fault("partial")
            state, detail = sync.sync_person(db, card_id, site, ew.get_writer(fx.MD_MERCHANT))
            self.assertEqual(state, "PARTIAL")
            self.assertEqual(detail["requested"], ["Server"])
            self.assertEqual(detail["after"], ["Bartender"])
            self.assertIn("Server", detail["reason"])
            fault("readback_fail")
            data = self.clover(); data["merchants"][fx.MD_MERCHANT]["employees"]["MDQUIN01"]["roles"] = ["R-MD-BARTENDER"]
            with open(self.clover_file, "w", encoding="utf-8") as fh: json.dump(data, fh)
            state, detail = sync.sync_person(db, card_id, site, ew.get_writer(fx.MD_MERCHANT))
            self.assertEqual(state, "UNKNOWN")
            self.assertTrue("unknown" in detail["reason"].lower() or "sconosciuto" in detail["reason"])

            class NoList:
                def __init__(self, inner): self.inner = inner
                def __getattr__(self, n): return getattr(self.inner, n)
                def list_employees(self): return None
            report = sync.site_report(db, site, NoList(ew.get_writer(fx.MD_MERCHANT)), apply=False)
            self.assertTrue(any("incomplete" in w or "incompleta" in w for w in report.warnings))

    def test_activation_guard_kept_for_a_trainee_with_registry_access_before_activation(self):
        # training_account_routes (live since 2026-12-03): an unactivated student login stays closed without the
        # personal link, also after the account is linked to a card that has Registry roles.
        import training_integration as integration
        from training_account_routes import pending_link_activation
        from rfone_data_store.training import workspace as ws
        with self.factory() as db:
            card = fx.add_card(db, name="Rita Attesa", jobs=[(self.sites["WP"], self.roles["Host"])])
            rf, training = integration.create_student_via_rf_one(db, username="RitaAtt", display_name="Rita Attesa",
                                                                 password="Initial-Pass-77", email="rita@example.invalid")
            ws.profile(db, training.id).must_change_password = True
            db.flush()
            self.assertTrue(pending_link_activation(db, rf))
            hf.link_account_to_card(db, account_id=rf.id, employee_id=card.id, actor_id=self.owner_id)
            db.flush()
            self.assertEqual(hf.card_for_account(db, rf.id), card.id)
            self.assertTrue(pending_link_activation(db, rf))            # still closed until the personal link is used

    def test_trainee_without_registry_role_keeps_active_clover_roles(self):
        # On Clover at MD as Host, no role in Registry at MD, enters MD Training: rule 3 (2026-12-17), the
        # operational role Host is kept during Training; the confirmed hire sends the Registry role.
        with self.factory() as db:
            card = fx.add_card(db, name="Piero Attivo", email="piero@example.invalid", jobs=[(self.sites["WP"], self.roles["Host"])],
                               clover=[(self.sites["MD"], "MDPIERO1")])
            db.commit(); card_id = card.id
        fx.write_simulated_clover(self.clover_file, [(fx.MD_MERCHANT, "MDPIERO1", "Piero Attivo", ["Host"])])
        pc = self.candidate(self.md_job, "Piero Attivo", "piero@example.invalid")
        status, out = self.send_to_training(pc)
        self.assertEqual(out["steps"]["clover"], "DONE", out)
        self.assertEqual(self.clover_roles(fx.MD_MERCHANT, "MDPIERO1"), ["Host"])
        self.activate(self.last_token(), "Piero", "Attivo")
        student, _ = self.student_id("piero@example.invalid")
        self.confirm_hire(student)
        self.assertEqual(self.clover_roles(fx.MD_MERCHANT, "MDPIERO1"), ["Server"])          # Registry MD now has Server
        self.assertEqual(self.entry(pc).clover_employee_id, "MDPIERO1")

    def test_trainee_with_the_generic_employee_role_gets_trainee(self):
        # Rule 4 + rule 3 (2026-12-17): Employee is not protected nor operational, so Trainee replaces it.
        with self.factory() as db:
            fx.add_card(db, name="Remo Generico", email="remo@example.invalid", jobs=[], clover=[(self.sites["MD"], "MDREMO01")])
            db.commit()
        data = self.clover()
        data["merchants"][fx.MD_MERCHANT]["roles"].append({"id": "MDEMPLOYEE", "name": "Employee", "systemRole": "EMPLOYEE"})
        data["merchants"][fx.MD_MERCHANT]["employees"]["MDREMO01"] = {"name": "Remo Generico", "customId": None, "roles": ["MDEMPLOYEE"]}
        with open(self.clover_file, "w", encoding="utf-8") as fh: json.dump(data, fh)
        pc = self.candidate(self.md_job, "Remo Generico", "remo@example.invalid")
        status, out = self.send_to_training(pc)
        self.assertEqual(out["steps"]["clover"], "DONE", out)
        self.assertEqual(self.clover_roles(fx.MD_MERCHANT, "MDREMO01"), ["Trainee"])
        self.assertEqual(len(self.clover()["merchants"][fx.MD_MERCHANT]["employees"]), 1)

    def test_missing_trainee_role_is_created_with_the_registry_name(self):
        pc = self.candidate(self.md_job, "Ivo Block", "ivo@example.invalid")
        status, out = self.send_to_training(pc)
        self.assertEqual(out["steps"]["clover"], "DONE", out)
        roles = [r["name"] for r in self.clover()["merchants"][fx.MD_MERCHANT]["roles"]]
        self.assertEqual(roles.count("Trainee"), 1)


    # -- Pino, 14 Dec 2026: Training direct invitations are Trainees in the Registry; one role list per person --

    def direct_invite(self, email, name, site="MD", role="Server", **extra):
        data = {"csrf_token": self.csrf("/training/manage/enrollment"), "mode": "direct", "email": email, "name": name}
        if site: data["restaurant_id"] = str(self.sites[site]["restaurant_id"])
        if role: data["planned_role_id"] = str(self.roles[role])
        data.update(extra)
        return self.client.post("/training/manage/enrollment", data=data)

    def test_direct_invitation_needs_site_and_role(self):
        before = len(self.mails)
        r = self.direct_invite("nosite@example.invalid", "No Site", site=None, role=None)
        self.assertEqual(r.status_code, 400)
        self.assertIn("Choose the site and the planned role", r.get_data(as_text=True))
        self.assertEqual(len(self.mails), before)
        self.assertEqual(self.invitations("nosite@example.invalid"), [])

    def test_direct_invitation_is_a_trainee_in_the_registry_and_confirm_hire_closes_it(self):
        r = self.direct_invite("garrett.new@example.invalid", "Garrett Newman")
        self.assertIn(r.status_code, (200, 302), r.get_data(as_text=True)[:300])
        with self.factory() as db:
            entry = db.scalar(select(hf.HireFlowEntry).where(hf.HireFlowEntry.email == "garrett.new@example.invalid"))
            self.assertEqual(entry.status, hf.S_TRAINEE)
            self.assertIsNone(entry.selection_id)
            card_id = entry.employee_id
            member = db.scalar(select(profiles.CompanyMembership).where(profiles.CompanyMembership.employee_id == card_id,
                                                                        profiles.CompanyMembership.valid_to.is_(None)))
            self.assertEqual(member.company_id, self.sites["MD"]["company_id"])      # Trainee at the site, no role yet
        self.assertEqual(self.open_roles(card_id), [])
        self.activate(self.last_token(), "Garrett", "Newman")
        student, account_id = self.student_id("garrett.new@example.invalid")
        with self.factory() as db:
            self.assertEqual(hf.card_for_account(db, account_id), card_id)          # the account is the card
            entry = db.scalar(select(hf.HireFlowEntry).where(hf.HireFlowEntry.employee_id == card_id))
            self.assertIsNotNone(entry.person_id)
        students = self.client.get("/training/manage/students").get_data(as_text=True)
        self.assertNotIn(f"/training/manage/students/{student}/hire-record", students)   # already has its record

    def test_linking_merges_the_same_role_instead_of_showing_it_twice(self):
        # Sophie Rao, 14 Dec 2026: Server at MD on her Training account and on her Clover card.
        with self.factory() as db:
            card = fx.add_card(db, name="Sophie Twice", jobs=[(self.sites["MD"], self.roles["Server"])])
            db.commit(); card_id = card.id
        self.direct_invite("sophie.training@example.invalid", "Sophie Twice", site="MD", role="Server")
        with self.factory() as db:   # same name only: the person in charge chooses the card, nothing is guessed
            entry = db.scalar(select(hf.HireFlowEntry).where(hf.HireFlowEntry.email == "sophie.training@example.invalid"))
            self.assertEqual(entry.status, hf.S_IDENTITY)
        self.activate(self.last_token(), "Sophie", "Twice")
        student, account_id = self.student_id("sophie.training@example.invalid")
        md = self.sites["MD"]["company_id"]
        with self.factory() as db:   # the account also holds Server at MD itself, as Sophie's did from 5 Dec
            own = profiles.CompanyMembership(account_id=account_id, company_id=md)
            db.add(own); db.flush()
            db.add(profiles.RoleProfileAssignment(membership_id=own.id, role_id=self.roles["Server"],
                                                  area_id=hf.role_area(db, md, self.roles["Server"])))
            db.commit()
        ok = self.client.post(f"/training/manage/students/{student}/registry-card",
                              data={"csrf_token": self.csrf(), "choice": f"card:{card_id}"})
        self.assertEqual(ok.status_code, 302)
        servers = [r for r in self.open_roles(card_id) if r[0] == md and r[1] == "Server"]
        self.assertEqual(len(servers), 1)                                        # once, not twice
        with self.factory() as db:
            self.assertEqual(db.scalars(select(profiles.CompanyMembership).where(profiles.CompanyMembership.account_id == account_id,
                profiles.CompanyMembership.valid_to.is_(None))).all(), [])           # nothing left on the account side
            entry = db.scalar(select(hf.HireFlowEntry).where(hf.HireFlowEntry.email == "sophie.training@example.invalid"))
            self.assertEqual((entry.status, entry.employee_id), (hf.S_TRAINEE, card_id))   # the waiting record took the card

    def test_start_hire_record_for_a_linked_student_without_one(self):
        with self.factory() as db:
            card = fx.add_card(db, name="Viktor Late", email="viktor@example.invalid", jobs=[])
            db.commit(); card_id = card.id
        self.direct_invite("viktor.t@example.invalid", "Viktor Late", site="WP", role="Server")
        self.activate(self.last_token(), "Viktor", "Late")
        student, account_id = self.student_id("viktor.t@example.invalid")
        with self.factory() as db:      # as before 14 Dec: no hire record for this student
            for e in db.scalars(select(hf.HireFlowEntry).where(hf.HireFlowEntry.email == "viktor.t@example.invalid")):
                db.delete(e)
            db.commit()
        self.client.post(f"/training/manage/students/{student}/registry-card", data={"csrf_token": self.csrf(), "choice": f"card:{card_id}"})
        with self.factory() as db:
            linked = hf.card_for_account(db, account_id)
        self.assertEqual(linked, card_id)
        students = self.client.get("/training/manage/students").get_data(as_text=True)
        self.assertIn(f"/training/manage/students/{student}/hire-record", students)
        page = self.client.get(f"/training/manage/students/{student}/hire-record").get_data(as_text=True)
        self.assertIn("Start hire record", page)
        r = self.client.post(f"/training/manage/students/{student}/hire-record", data={"csrf_token": self.csrf(),
                             "restaurant_id": str(self.sites["WP"]["restaurant_id"]), "planned_role_id": str(self.roles["Server"])})
        self.assertEqual(r.status_code, 302)
        with self.factory() as db:
            entry = hf.entry_for_card(db, linked)
            self.assertEqual(entry.status, hf.S_TRAINEE)
        again = self.client.post(f"/training/manage/students/{student}/hire-record", data={"csrf_token": self.csrf(),
                                 "restaurant_id": str(self.sites["WP"]["restaurant_id"]), "planned_role_id": str(self.roles["Server"])})
        self.assertEqual(again.status_code, 302)
        with self.factory() as db:
            self.assertEqual(len(db.scalars(select(hf.HireFlowEntry).where(hf.HireFlowEntry.employee_id == linked)).all()), 1)


    # -- Pino, 14 Dec 2026: Release from Training, outcome Hire or Archive (with the reason) --

    def _trainee_from_selection(self, email, first, last):
        pc = self.candidate(self.md_job, f"{first} {last}", email)
        status, data = self.send_to_training(pc)
        self.assertEqual(status, 200, data)
        self.activate(self.last_token(), first, last)
        student, account_id = self.student_id(email)
        return pc, student, account_id, self.entry(pc)

    def release(self, student, **data):
        return self.client.post(f"/training/manage/students/{student}/release", data={"csrf_token": self.csrf(), **data})

    def test_release_archive_records_the_reason(self):
        pc, student, account_id, entry = self._trainee_from_selection("rita.out@example.invalid", "Rita", "Out")
        page = self.client.get("/training/manage/students").get_data(as_text=True)
        self.assertIn(f'data-release="{student}"', page)
        self.assertNotIn(">Archive student<", page)                               # one place to release
        self.assertEqual(self.release(student, outcome="archive").status_code, 302)  # no reason: refused
        self.assertEqual(self.entry(pc).status, "TRAINEE")
        self.assertEqual(self.release(student, outcome="archive", reason_code="OTHER", reason="no").status_code, 302)
        self.assertEqual(self.entry(pc).status, "TRAINEE")                         # Other needs a real note
        r = self.release(student, outcome="archive", reason_code="NOT_SUITABLE", reason="Could not keep up at lunch", do_not_rehire="1")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.entry(pc).status, "RELEASED")
        self.assertEqual(self.decisions(pc), ["TRAINING", "NOT_SELECTED"])
        md = self.sites["MD"]["company_id"]
        with self.factory() as db:
            last = db.scalars(select(ws.WorkspaceDecision).where(ws.WorkspaceDecision.position_candidate_id == pc)
                              .order_by(ws.WorkspaceDecision.id.desc())).first()
            self.assertEqual(last.reason_code, "OTHER")
            self.assertIn("Not suitable for the role", last.note); self.assertIn("Do not consider again", last.note)
            self.assertIsNone(db.scalar(select(profiles.CompanyMembership.id).where(profiles.CompanyMembership.employee_id == entry.employee_id,
                profiles.CompanyMembership.company_id == md, profiles.CompanyMembership.valid_to.is_(None))))   # Trainee closed
            self.assertEqual(db.scalar(select(func.count()).select_from(profiles.CompanyMembership).where(
                profiles.CompanyMembership.employee_id == entry.employee_id)), 1)                              # kept, not deleted
            ev = db.scalars(select(profiles.ProfileEvent).where(profiles.ProfileEvent.action == "TRAINING_RELEASED_NOT_HIRED")).all()
            self.assertEqual([(e.details["reason"], e.details["do_not_rehire"]) for e in ev], [("NOT_SUITABLE", True)])
        archived = self.client.get("/training/manage/students?archived=1").get_data(as_text=True)
        self.assertIn("Rita Out", archived)
        self.assertEqual(self.clover_roles(self.sites["MD"]["merchant"], entry.clover_employee_id), ["Trainee"])   # Clover untouched

    def test_release_hire_is_confirm_hire(self):
        pc, student, account_id, entry = self._trainee_from_selection("hugo.in@example.invalid", "Hugo", "In")
        self.assertEqual(self.release(student, outcome="hire").status_code, 302)
        self.assertEqual(self.entry(pc).status, "EMPLOYEE")
        self.assertEqual(self.decisions(pc), ["TRAINING", "HIRED"])

if __name__ == "__main__":
    unittest.main()
