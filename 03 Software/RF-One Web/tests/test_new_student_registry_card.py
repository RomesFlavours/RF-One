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
        self.assertIn("Send to Training", page)
        self.assertIn("Brooke Lankford", page)
        self.assertNotIn("Already in Registry?", page)
        self.assertIn(f'type="hidden" name="card" value="card:{card_id}"', page)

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
        self.assertIn(f'type="hidden" name="card" value="card:{card_id}"', page)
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
        self.assertIn("already has a Training account", again)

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



    def post_card(self, cid, **extra):
        data = dict(card=f'card:{cid}', csrf_token=self.csrf(), action='invite_card',
                    original_name='Peyton Cole Edge', original_email='peyton@example.invalid')
        data.update(extra)
        return self.client.post(f'/training/manage/students?from_card={cid}', data=data)

    def real_login(self, email='peyton@example.invalid'):
        from rfone_data_store import rfone_account_service as accounts
        with self.factory() as db:
            login = accounts.create_account(db, username='existingdemo', display_name='Peyton Cole Edge',
                email=email, password='SyntheticPass!87')
            db.commit()
            return login.id, login.password_hash

    def test_from_card_reuse_login(self):
        cid, stub = self.registry_card()
        aid, password = self.real_login()
        page = self.client.get(f'/training/manage/students?from_card={cid}').text
        self.assertIn('existingdemo', page)
        self.assertIn('type="checkbox" name="confirmation"', page)
        self.assertNotIn('type="radio"', page)
        self.assertEqual(self.post_card(cid).status_code, 400)
        self.assertEqual(self.post_card(cid, confirmation=f'account:{stub}').status_code, 400)
        self.assertFalse(self.mails)
        response = self.post_card(cid, confirmation=f'account:{aid}')
        self.assertEqual(response.status_code, 302, response.text[:1500])
        with self.factory() as db:
            self.assertEqual(hf.card_for_account(db, aid), cid)
            self.assertIsNone(hf.card_for_account(db, stub))
            self.assertEqual(db.get(m.RFOneAccount, stub).status, 'INACTIVE')
            self.assertEqual(db.get(m.RFOneAccount, aid).password_hash, password)
            self.assertEqual(db.scalar(select(func.count()).select_from(m.RFOneTrainingIdentityLink).where(
                m.RFOneTrainingIdentityLink.rfone_account_id == aid)),1)
        self.assertEqual(self.post_card(cid, confirmation=f'account:{aid}').status_code,400)
        self.assertEqual(len(self.mails),1)

    def test_from_card_only_stub(self):
        cid, stub = self.registry_card()
        self.assertEqual(self.post_card(cid, original_email='old@example.invalid').status_code,400)
        self.assertEqual(self.post_card(cid, card='new').status_code,400)
        self.assertEqual(self.post_card(cid).status_code,302)
        with self.factory() as db:
            self.assertEqual(hf.card_for_account(db,stub),cid)
            self.assertEqual(db.get(m.RFOneAccount,stub).email,'peyton@example.invalid')
        self.assertEqual(len(self.mails),1)

    def test_from_card_reject_same_name_and_different_email(self):
        cid, stub = self.registry_card()
        aid, _ = self.real_login('other@example.invalid')
        r = self.post_card(cid,confirmation=f'account:{aid}')
        self.assertEqual(r.status_code,400)
        self.assertIn('different email',r.text)
        self.assertNotIn('Send invitation',r.text)
        self.assertFalse(self.mails)
        with self.factory() as db:
            self.assertEqual(hf.placeholder_login(db,cid).id,stub)

    def test_from_card_reject_changed_access(self):
        cid, stub = self.registry_card()
        aid, _ = self.real_login()
        with self.factory() as db:
            db.get(m.RFOneAccount,aid).is_admin=True
            db.commit()
        self.assertEqual(self.post_card(cid,confirmation=f'account:{aid}').status_code,400)
        self.assertFalse(self.mails)

    def test_from_card_foreign_login_and_permission(self):
        from unittest.mock import patch
        cid, stub = self.registry_card()
        aid, _ = self.real_login()
        path = f'/training/manage/students?from_card={cid}'
        with patch('training_registry_invitation.may_choose_identity', return_value=False):
            self.assertEqual(self.client.get(path).status_code, 403)
            self.assertEqual(self.post_card(cid).status_code, 403)
        self.assertIn(self.client.post(path).status_code, (400,403))
        with self.factory() as db:
            other = fx.add_card(db, name='Other Person', jobs=[])
            hf.link_account_to_card(db,account_id=aid,employee_id=other.id,actor_id=self.owner_id)
            db.commit()
        response = self.post_card(cid, confirmation=f'account:{aid}')
        self.assertEqual(response.status_code,400)
        self.assertIn('belongs to Registry card', response.text)
        self.assertFalse(self.mails)
        with self.factory() as db:
            self.assertEqual(hf.placeholder_login(db,cid).id,stub)

    def legacy_duplicate_card(self):
        # Reproduce a historical pair predating Registry duplicate prevention.
        # Only fixture creation is exempt. All invitation checks run unpatched.
        from unittest.mock import patch
        with patch("rfone_data_store.access_profiles.registry_duplicates", return_value=[]):
            return self.registry_card()

    def test_dismissed_unused_duplicate(self):
        cid, stub = self.registry_card()
        old, unused = self.legacy_duplicate_card()
        key = f'dismissed:{old}:{unused}'
        self.assertEqual(self.post_card(cid, confirmation=key).status_code, 400)
        with self.factory() as db:
            db.get(m.Employee, old).active = False
            db.commit()
        page = self.client.get(f'/training/manage/students?from_card={cid}')
        self.assertIn(f'using active card #{cid}', page.text)
        self.assertEqual(self.post_card(cid).status_code, 400)
        self.assertEqual(self.post_card(cid, confirmation=f'account:{unused}').status_code, 400)
        self.assertFalse(self.mails)
        response = self.post_card(cid, confirmation=key)
        self.assertEqual(response.status_code, 302, response.text)
        with self.factory() as db:
            self.assertEqual(hf.placeholder_login(db, old).id, unused)
            self.assertFalse(db.get(m.Employee, old).active)
            self.assertEqual(db.get(m.RFOneAccount, stub).status, 'ACTIVE')
            self.assertEqual(hf.card_for_account(db, stub), cid)
        self.assertEqual(len(self.mails), 1)

    def dismiss_in_registry(self, old):
        from datetime import date
        from rfone_data_store import access_profiles as profiles
        with self.factory() as db:
            profiles.dismiss_profile_person(db, f'employee:{old}', dismissal_date=date(2026, 1, 1).isoformat(),
                                            actor=self.owner_id)
            db.commit()

    def test_registry_dismissal_invalidates_sessions_without_using_login(self):
        cid, stub = self.registry_card()
        old, unused = self.legacy_duplicate_card()
        self.dismiss_in_registry(old)
        path = f'/training/manage/students?from_card={cid}'
        with self.factory() as db:
            self.assertEqual(db.get(m.RFOneAccount, unused).session_version, 2)
            self.assertIsNone(hf.placeholder_login(db, old))
            count = db.scalar(select(func.count()).select_from(m.RFOneAccount))
        self.assertIn(f'using active card #{cid}', self.client.get(path).text)
        self.assertEqual(self.post_card(cid).status_code, 400)
        key = f'dismissed:{old}:{unused}'
        self.assertEqual(self.post_card(cid, confirmation=key).status_code, 302)
        self.assertEqual(self.post_card(cid, confirmation=key).status_code, 400)
        self.assertEqual(len(self.mails), 1)
        with self.factory() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(m.RFOneAccount)), count)
            self.assertEqual(hf.card_for_account(db, stub), cid)
            self.assertEqual(hf.card_for_account(db, unused), old)
            self.assertFalse(db.get(m.Employee, old).active)
            account = db.get(m.RFOneAccount, unused)
            self.assertEqual((account.session_version, account.status, account.password_hash), (2, 'INACTIVE', '!'))
            links = list(db.scalars(select(m.RFOneTrainingIdentityLink.rfone_account_id).where(
                m.RFOneTrainingIdentityLink.rfone_account_id.in_([stub, unused]))))
            self.assertEqual(links, [stub])

    def test_unexplained_version_or_changed_credentials_block_invite(self):
        cid, stub = self.registry_card()
        old, unused = self.legacy_duplicate_card()
        key = f'dismissed:{old}:{unused}'
        with self.factory() as db:
            db.get(m.Employee, old).active = False
            db.get(m.RFOneAccount, unused).session_version = 2
            db.commit()
        self.assertEqual(self.post_card(cid, confirmation=key).status_code, 400)
        # Restore the synthetic active state before exercising the real Registry action.
        with self.factory() as db:
            db.get(m.Employee, old).active = True
            db.commit()
        self.dismiss_in_registry(old)
        self.assertEqual(self.post_card(cid, confirmation=key).status_code, 400)
        with self.factory() as db:
            db.get(m.RFOneAccount, unused).session_version = 2
            db.get(m.RFOneAccount, unused).password_hash = 'real'
            db.commit()
        self.assertEqual(self.post_card(cid, confirmation=key).status_code, 400)
        self.assertFalse(self.mails)

    def test_dismissed_login_with_credentials_stays_blocked(self):
        cid, stub = self.registry_card()
        old, unused = self.legacy_duplicate_card()
        with self.factory() as db:
            db.get(m.Employee, old).active = False
            db.get(m.RFOneAccount, unused).password_hash = 'real'
            db.commit()
        response = self.post_card(cid, confirmation=f'dismissed:{old}:{unused}')
        self.assertEqual(response.status_code, 400)
        self.assertIn('dismissed Registry card', response.text)
        self.assertFalse(self.mails)

    def test_from_card_failed_link_rolls_back(self):
        from unittest.mock import patch
        cid, stub = self.registry_card()
        aid, _ = self.real_login()
        with patch.object(hf,'link_account_to_card',side_effect=ValueError('Link changed')):
            self.assertEqual(self.post_card(cid, confirmation=f'account:{aid}').status_code,400)
        with self.factory() as db:
            self.assertEqual(hf.placeholder_login(db,cid).id,stub)
            self.assertIsNone(hf.card_for_account(db,aid))
            self.assertIsNone(db.scalar(select(m.RFOneTrainingIdentityLink.training_account_id).where(
                m.RFOneTrainingIdentityLink.rfone_account_id==aid)))
        self.assertFalse(self.mails)


if __name__ == "__main__":
    unittest.main()
