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


if __name__ == "__main__":
    unittest.main()
