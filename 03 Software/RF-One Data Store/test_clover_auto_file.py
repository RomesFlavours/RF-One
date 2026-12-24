"""CLOVER_AUTO_FILE_001 and TIPS_NO_WORK_WITHOUT_PERSON_001 (Shelbi, 14 Dec 2026); disposable SQLite only."""
from datetime import date, datetime, timezone
import unittest

from sqlalchemy import func, select

from rfone_data_store import models as m
from rfone_data_store import kitchen as _kitchen  # noqa: F401  (kitchen tables, so create_all works)
from rfone_data_store import employee_directory as directory
from rfone_data_store import clover_auto_file as auto
from rfone_data_store.technical.connectors.clover.identity_holds import unattributed_work
from rfone_data_store.database import create_configured_engine, create_session_factory


class CloverAutoFileTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_configured_engine("sqlite:///:memory:")
        m.Base.metadata.create_all(self.engine)
        self.db = create_session_factory(self.engine)()
        self.source = m.SourceSystem(code="CLOVER", name="Clover")
        self.db.add(self.source)
        self.db.flush()
        merchant = m.Merchant(name="Test Merchant", source_system_id=self.source.id, source_merchant_id="WP")
        self.db.add(merchant)
        self.db.flush()
        self.wp = m.Location(name="Winter Park", merchant_id=merchant.id, source_system_id=self.source.id,
                             source_location_id="WP", timezone="America/New_York")
        self.md = m.Location(name="Mount Dora", merchant_id=merchant.id, source_system_id=self.source.id,
                             source_location_id="MD", timezone="America/New_York")
        self.db.add_all([self.wp, self.md])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def sync(self, records, location=None, auto_file=True):
        location = location or self.md
        return directory.import_snapshot(self.db, location_id=location.id, merchant_id=location.source_location_id,
                                         records=records, auto_file=auto_file)

    def count(self, model):
        return self.db.scalar(select(func.count()).select_from(model))

    def link(self, external_id):
        return self.db.scalar(select(m.EmployeeCloverLink).where(m.EmployeeCloverLink.external_employee_id == external_id))

    def order(self, number, clover_employee, employee_id=None):
        order = m.Order(location_id=self.md.id, source_system_id=self.source.id, source_order_id=f"O{number}",
                        source_employee_id=clover_employee, employee_id=employee_id,
                        business_date=date(2026, 12, 13), created_at=datetime(2026, 12, 13, 23, tzinfo=timezone.utc))
        self.db.add(order)
        self.db.flush()
        return order

    def test_new_person_in_clover_gets_a_card_and_their_waiting_orders(self):
        waiting = self.order(1, "N1")
        result, pending = self.sync([{"id": "N1", "name": "Garrett Stein"}])
        self.assertEqual(pending, [])
        card = self.db.get(m.Employee, result["N1"])
        self.assertEqual(card.display_name, "Garrett Stein")
        self.assertEqual(self.link("N1").employee_id, card.id)
        self.db.refresh(waiting)
        self.assertEqual(waiting.employee_id, card.id)
        actions = set(self.db.scalars(select(m.EmployeeDirectoryEvent.action)))
        self.assertTrue({"AUTO_FILE_CREATE", "AUTO_LINK", "REATTRIBUTE", "AUTO_FILE"} <= actions)

    def test_verified_name_and_email_at_both_restaurants_keep_one_card(self):
        wp_result, _ = self.sync([{"id": "W1", "name": "Anna Friend", "email": "anna@example.test"}], self.wp)
        md_result, pending = self.sync([{"id": "M1", "name": "friend  ANNA", "email": "ANNA@example.test"}])
        self.assertEqual(pending, [])
        self.assertEqual(md_result["M1"], wp_result["W1"])
        self.assertEqual(self.count(m.Employee), 1)

    def test_name_only_match_across_restaurants_waits_for_review(self):
        wp_result, _ = self.sync([{"id": "W1", "name": "Anna Friend"}], self.wp)
        md_result, pending = self.sync([{"id": "M1", "name": "friend ANNA"}])
        self.assertEqual(md_result, {})
        self.assertEqual(pending, [self.link("M1").id])
        self.assertEqual(self.count(m.Employee), 1)
        self.assertIsNone(self.link("M1").employee_id)
        self.assertEqual(wp_result["W1"], self.link("W1").employee_id)

    def test_same_name_different_emails_never_auto_link(self):
        wp_result, _ = self.sync([{"id": "W1", "name": "Anna Friend", "email": "anna@example.test"}], self.wp)
        md_result, pending = self.sync([{"id": "M1", "name": "Anna Friend", "email": "other@example.test"}])
        self.assertEqual(md_result, {})
        self.assertEqual(pending, [self.link("M1").id])
        self.assertEqual(self.link("W1").employee_id, wp_result["W1"])
        self.assertIsNone(self.link("M1").employee_id)

    def test_email_only_match_never_auto_links_another_name(self):
        wp_result, _ = self.sync([{"id": "W1", "name": "Anna Friend", "email": "shared@example.test"}], self.wp)
        md_result, pending = self.sync([{"id": "M1", "name": "Different Person", "email": "shared@example.test"}])
        self.assertEqual(md_result, {})
        self.assertEqual(pending, [self.link("M1").id])
        self.assertEqual(self.count(m.Employee), 1)

    def test_training_name_only_waits_for_explicit_confirmation(self):
        actor = m.ActingIdentity(kind="HUMAN_USER", display_name="Jessica Hillesheim", is_active=True)
        self.db.add(actor)
        self.db.flush()
        training = m.TrainingAccount(acting_identity_id=actor.id, username="jessicahil", role="student", password_hash="x")
        candidate = m.CandidatePerson(full_name="Jessica Hillesheim", primary_email="jh@example.test")
        self.db.add_all([training, candidate])
        self.db.flush()
        result, pending = self.sync([{"id": "J1", "name": "Jessica Hillesheim", "email": "jh@example.test"}])
        self.assertEqual(result, {})
        self.assertEqual(pending, [self.link("J1").id])
        self.assertIsNone(directory.context_person_id(self.db, "TRAINING", training.id))
        self.assertIsNone(directory.context_person_id(self.db, "CANDIDATE", candidate.id))

    def test_corrobated_selection_person_is_linked_to_new_card(self):
        candidate = m.CandidatePerson(full_name="Jessica Hillesheim", primary_email="jh@example.test")
        self.db.add(candidate)
        self.db.flush()
        resolved, pending = self.sync([{"id": "S1", "name": "Jessica Hillesheim", "email": "jh@example.test"}])
        self.assertEqual(pending, [])
        self.assertEqual(directory.context_person_id(self.db, "CANDIDATE", candidate.id), resolved["S1"])
        self.assertEqual(self.count(m.Employee), 1)

    def test_existing_registry_card_is_used_not_duplicated(self):
        card = directory.create_person(self.db, display_name="Guilaine Saint Louis")
        card.email = "guilaine@example.test"
        result, pending = self.sync([{"id": "G1", "name": "Guilaine Saint Louis", "email": "guilaine@example.test"}], self.wp)
        self.assertEqual((result["G1"], pending), (card.id, []))
        self.assertEqual(self.count(m.Employee), 1)

    def test_two_possible_people_waits_for_registry(self):
        directory.create_person(self.db, display_name="Giulia Pagliaro")
        directory.create_person(self.db, display_name="Giulia Pagliaro")
        result, pending = self.sync([{"id": "P1", "name": "Giulia Pagliaro"}])
        self.assertNotIn("P1", result)
        self.assertEqual(pending, [self.link("P1").id])
        self.assertEqual(self.count(m.Employee), 2)
        self.assertIn("AUTO_FILE_WAIT", set(self.db.scalars(select(m.EmployeeDirectoryEvent.action))))

    def test_similar_name_waits_instead_of_making_a_second_card(self):
        directory.create_person(self.db, display_name="Brooke Lankford")
        result, pending = self.sync([{"id": "B2", "name": "Brooke Lankfort"}])
        self.assertNotIn("B2", result)
        self.assertEqual(len(pending), 1)
        self.assertEqual(self.count(m.Employee), 1)

    def test_clover_trainee_is_a_trainee_without_a_job_role(self):
        self.sync([{"id": "T1", "name": "New Trainee", "roles": {"elements": [{"id": "R1", "name": "Tainee"}]}}])
        event = self.db.scalar(select(m.EmployeeDirectoryEvent).where(m.EmployeeDirectoryEvent.action == "AUTO_FILE"))
        self.assertEqual(event.details["role"], "Trainee")

    def test_manual_path_is_unchanged_when_not_asked(self):
        _, pending = self.sync([{"id": "X1", "name": "Somebody New"}], auto_file=False)
        self.assertEqual(len(pending), 1)
        self.assertEqual(self.count(m.Employee), 0)

    def test_tips_sees_an_order_that_lost_its_person(self):
        result, _ = self.sync([{"id": "K1", "name": "Kitchen Board Case"}])
        self.order(2, "K1", employee_id=None)            # linked Clover employee, but no person on the order
        self.order(3, "K1", employee_id=result["K1"])    # a normal order
        held = unattributed_work(self.db, location_ids=[self.md.id], first_business_date=date(2026, 12, 7),
                                 last_business_date=date(2026, 12, 14))
        self.assertEqual(held["orders"], 1)
        self.assertEqual(held["business_dates"], ["2026-12-13"])
        self.assertEqual(len(held["order_ids"]), 1)


if __name__ == "__main__":
    unittest.main()
