#!/usr/bin/env python
"""New student and Registry cards (4 December 2026, Brooke Lankford).

A person already on a Registry card (created from her Clover identity) was then added as a New student in
Training. Training's "same person" check looked only at Selection and RF-One logins, so the new login started a
second Brooke. Now New student shows matching Registry cards and links the login to the chosen one, and
Registry > Send to Training opens New student prefilled from the card. Throwaway SQLite, no mail, no Clover.
"""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_hire_flow_http as base  # noqa: E402  (environment, app and fixtures)
from sqlalchemy import func, select  # noqa: E402
from rfone_data_store import models as m, hire_flow as hf  # noqa: E402
import hire_flow_fixture as fx  # noqa: E402


class NewStudentRegistryCardTest(unittest.TestCase):
    setUp = base.HireFlowHttpTest.setUp
    csrf = base.HireFlowHttpTest.csrf
    candidate = base.HireFlowHttpTest.candidate

    def brooke(self):
        with self.factory() as db:
            card = fx.add_card(db, name="Brooke Lankford", clover=[(self.sites["WP"], "3DA32JJ7XCS10")])
            db.commit()
            card_id = card.id
        self.candidate(self.wp_job, "Brooke Lankford", "brooke.forward@indeedemail.com")
        return card_id

    def save(self, **extra):
        data = {"csrf_token": self.csrf(), "action": "save", "id": "", "first_name": "Brooke", "last_name": "Lankford",
                "email": "brooke@example.invalid", "phone": ""}
        data.update(extra)
        return self.client.post("/training/manage/students", data=data)

    def cards(self):
        with self.factory() as db:
            return db.scalar(select(func.count()).select_from(m.Employee).where(m.Employee.display_name == "Brooke Lankford"))

    def account(self):
        with self.factory() as db:
            return db.scalar(select(m.RFOneAccount).where(m.RFOneAccount.display_name == "Brooke Lankford"))

    def test_new_student_must_choose_the_registry_card_and_is_linked_to_it(self):
        card_id = self.brooke()
        first = self.save()
        page = first.get_data(as_text=True)
        self.assertEqual(first.status_code, 400)
        self.assertIn("Already in Registry?", page)
        self.assertIn(f'value="card:{card_id}"', page)
        self.assertIn("3DA32JJ7XCS10", page)
        self.assertIn('value="new"', page)
        self.assertIsNone(self.account())                      # nothing created before the choice
        person_key = next(k for k in ("person:1", "person:2", "person:3") if f'value="{k}"' in page)
        ok = self.save(card=f"card:{card_id}", confirmation=person_key)
        self.assertEqual(ok.status_code, 302, ok.get_data(as_text=True)[:800])
        account = self.account()
        with self.factory() as db:
            self.assertEqual(hf.card_for_account(db, account.id), card_id)
            self.assertEqual(hf.card_for_person(db, int(person_key.split(":")[1])), card_id)
        self.assertEqual(self.cards(), 1)                      # one Brooke, not two
        again = self.client.get("/training/manage/students").get_data(as_text=True)
        self.assertNotIn("Already in Registry?", again)

    def test_a_different_person_with_the_same_name_is_kept_apart_on_explicit_choice(self):
        card_id = self.brooke()
        page = self.save().get_data(as_text=True)
        person_key = next(k for k in ("person:1", "person:2", "person:3") if f'value="{k}"' in page)
        ok = self.save(card="new", confirmation=person_key)
        self.assertEqual(ok.status_code, 302, ok.get_data(as_text=True)[:800])
        with self.factory() as db:
            self.assertIsNone(hf.card_for_account(db, self.account().id))
        self.assertEqual(self.cards(), 1)

    def test_a_card_that_already_has_a_login_is_not_offered(self):
        card_id = self.brooke()
        self.save(card=f"card:{card_id}", confirmation=next(
            k for k in ("person:1", "person:2", "person:3") if f'value="{k}"' in self.save().get_data(as_text=True)))
        with self.factory() as db:
            from training_workspace_routes import card_matches
            self.assertEqual(card_matches(db, "Brooke Lankford", "", ""), [])

    def test_send_to_training_from_registry_prefills_new_student(self):
        card_id = self.brooke()
        page = self.client.get(f"/training/manage/students?from_card={card_id}").get_data(as_text=True)
        self.assertIn("data-reopen", page)
        self.assertIn('value="Brooke"', page)
        self.assertIn('value="Lankford"', page)
        self.assertIn(f'value="card:{card_id}" required checked', page)

    def registry_card(self, name="Peyton Cole Edge", email="peyton@example.invalid", phone="4075550101"):
        from rfone_data_store import access_profiles as profiles
        with self.factory() as db:
            company = db.scalar(select(profiles.CompanyContext.id).order_by(profiles.CompanyContext.id))
            person = profiles.create_profile_person(db, name=name, company_ids=[str(company)], assignments=[],
                                                    email=email, phone=phone)
            db.commit()
            return person.id, hf.placeholder_login(db, person.id).id

    def test_stale_choice_and_unmatched_choice_are_rejected(self):
        from unittest.mock import patch
        card, login = self.registry_card(name="Synthetic Student", email="guard@example.invalid")
        self.assertEqual(self.save(card=f"card:{card}", first_name="Other", last_name="Example",
                                   email="other@example.invalid").status_code, 400)
        with patch("training_hire_flow_routes.may_choose_identity", return_value=False):
            self.assertEqual(self.save(card=f"card:{card}", first_name="Synthetic", last_name="Student",
                                       email="guard@example.invalid").status_code, 400)
        with patch("training_workspace_routes.card_matches", return_value=[]):
            self.assertEqual(self.save(card=f"card:{card}", first_name="Synthetic", last_name="Student",
                                       email="guard@example.invalid").status_code, 400)
        with self.factory() as db:
            self.assertEqual(db.get(m.RFOneAccount, login).status, "INACTIVE")
            self.assertIsNone(db.scalar(select(m.RFOneAccount.id).where(
                m.RFOneAccount.email.in_(["guard@example.invalid", "other@example.invalid"]))))

    def test_new_student_cannot_activate_inherited_access(self):
        from rfone_data_store import access_profiles as profiles
        card, login = self.registry_card(name="Synthetic Student", email="guard@example.invalid")
        with self.factory() as db:
            member = db.scalar(select(profiles.CompanyMembership).where(
                profiles.CompanyMembership.employee_id == card))
            db.add(profiles.RoleProfileAssignment(membership_id=member.id, role_id=self.roles["Host"],
                                                 area_id=self.areas["FOH-Front of the House"]))
            db.add(profiles.RolePermission(role_id=self.roles["Host"], domain_code="BANK"))
            db.commit()
            self.assertIsNone(hf.placeholder_login(db, card))
        form = dict(first_name="Synthetic", last_name="Student", email="guard@example.invalid", phone="4075550101")
        self.save(**form)
        self.assertEqual(self.save(card=f"card:{card}", **form).status_code, 400)
        with self.factory() as db:
            self.assertEqual(db.get(m.RFOneAccount, login).status, "INACTIVE")
            self.assertIsNone(db.scalar(select(m.RFOneAccount.id).where(m.RFOneAccount.email == form["email"])))

    def test_a_card_just_made_in_registry_can_be_sent_to_training(self):
        """16 Dec 2026: Registry makes a never-used login with every new card, and Send to Training refused it."""
        card_id, login_id = self.registry_card()
        page = self.client.get(f"/training/manage/students?from_card={card_id}").get_data(as_text=True)
        self.assertIn(f'value="card:{card_id}" required checked', page)
        self.assertNotIn("already has an RF-One login", page)
        form = dict(first_name="Peyton", last_name="Cole Edge", email="peyton@example.invalid", phone="4075550101")
        asked = self.save(**form)
        self.assertEqual(asked.status_code, 400)
        self.assertNotIn(f'value="account:{login_id}"', asked.get_data(as_text=True))   # not offered as someone else
        ok = self.save(card=f"card:{card_id}", **form)
        self.assertEqual(ok.status_code, 302, ok.get_data(as_text=True)[:800])
        with self.factory() as db:
            accounts = list(db.scalars(select(m.RFOneAccount).where(m.RFOneAccount.display_name == "Peyton Cole Edge")))
            self.assertEqual([(a.id, a.status, a.email) for a in accounts], [(login_id, "ACTIVE", "peyton@example.invalid")])
            self.assertFalse(accounts[0].username.startswith("employee-"))
            self.assertNotEqual(accounts[0].password_hash, "!")
            self.assertEqual(hf.card_for_account(db, login_id), card_id)
            self.assertEqual(db.scalar(select(func.count()).select_from(m.RFOneTrainingIdentityLink).where(
                m.RFOneTrainingIdentityLink.rfone_account_id == login_id)), 1)
            self.assertEqual(db.scalar(select(func.count()).select_from(m.Employee).where(
                m.Employee.display_name == "Peyton Cole Edge")), 1)
            self.assertIsNone(hf.placeholder_login(db, card_id))                        # a real login from now on
        again = self.client.get(f"/training/manage/students?from_card={card_id}").get_data(as_text=True)
        self.assertIn("already has an RF-One login", again)

    def test_a_dismissed_card_says_so(self):
        card_id, _ = self.registry_card(name="Nikita Example", email="nikita@example.invalid", phone="4075550102")
        with self.factory() as db:
            db.get(m.Employee, card_id).active = False
            db.commit()
        page = self.client.get(f"/training/manage/students?from_card={card_id}").get_data(as_text=True)
        self.assertIn("dismissed in Registry", page)

    def test_a_login_with_a_password_is_never_taken_over(self):
        card_id, login_id = self.registry_card()
        with self.factory() as db:
            db.get(m.RFOneAccount, login_id).password_hash = "real"
            db.commit()
            self.assertIsNone(hf.placeholder_login(db, card_id))


if __name__ == "__main__":
    unittest.main()
