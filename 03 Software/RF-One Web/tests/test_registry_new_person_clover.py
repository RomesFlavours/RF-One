"""Registry > New person uses the person's existing Clover record instead of creating a second one
(Giulia Pagliaro, 10 Dec 2026: the second record had the roles, the Clover one had the shifts, Tips stopped),
but only when the manager confirms it is the same person: a name alone never decides (HIRE_FLOW_001).
Disposable SQLite only."""
from pathlib import Path
import sys, tempfile, unittest
from sqlalchemy import select, func
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'RF-One Data Store'), str(ROOT / 'RF-One Web')]
from rfone_data_store import models as m, access_profiles as profiles
from rfone_data_store import kitchen  # noqa: F401  (tables)
from rfone_data_store.training import workspace as training_ws  # noqa: F401  (tables)
from rfone_data_store.database import create_configured_engine, create_session_factory


class NewPersonUsesCloverRecordTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='registry-new-person-')
        self.engine = create_configured_engine('sqlite:///' + str(Path(self.tmp.name) / 'test.db'))
        m.Base.metadata.create_all(self.engine)
        self.factory = create_session_factory(self.engine)
        self.addCleanup(self.tmp.cleanup); self.addCleanup(self.engine.dispose)
        with self.factory() as db:
            source = m.SourceSystem(code='CLOVER', name='Clover'); db.add(source); db.flush()
            merchant = m.Merchant(name='WP', source_system_id=source.id, source_merchant_id='WP'); db.add(merchant); db.flush()
            loc = m.Location(name='Winter Park', merchant_id=merchant.id, source_system_id=source.id, source_location_id='WP', timezone='America/New_York'); db.add(loc); db.flush()
            admin = m.RFOneAccount(username='admin', display_name='Admin', password_hash='!', status='ACTIVE', is_owner=True, is_admin=True, session_version=1)
            company = profiles.CompanyContext(name='WP', kind='COMPANY')
            db.add_all([admin, company]); db.flush()
            self.admin, self.company, self.loc = admin.id, company.id, loc.id

            def clover(name, ext, clover_name=None):
                e = m.Employee(display_name=name, location_id=loc.id, source_system_id=source.id, source_employee_id=ext)
                db.add(e); db.flush()
                db.add(m.EmployeeCloverLink(employee_id=e.id, location_id=loc.id, merchant_id='WP', external_employee_id=ext,
                                            state='PRESENT', snapshot={'name': clover_name or name}))
                db.flush(); return e.id
            self.giulia = clover('Giulia Pagliaro', 'G1')
            self.reversed = clover('Rossi Marco', 'R1')
            self.twin_a = clover('Sam Lee', 'S1'); self.twin_b = clover('Sam Lee', 'S2')
            self.carded = clover('Anna Friend', 'A1')
            db.add(profiles.CompanyMembership(employee_id=self.carded, company_id=company.id,
                                              valid_from=func.now()))
            db.commit()

    def create(self, name, answer='yes', duplicate_decision=None):
        with self.factory() as db:
            person = profiles.create_profile_person(db, name=name, company_ids=[str(self.company)], assignments=[], actor=self.admin,
                                                    same_clover_record=answer, duplicate_decision=duplicate_decision)
            db.commit()
            return person.id, list(getattr(person, 'registry_notices', []) or [])

    def employees(self):
        with self.factory() as db:
            return db.scalar(select(func.count(m.Employee.id)))

    def test_card_goes_on_the_clover_record(self):
        before = self.employees()
        pid, notices = self.create('  giulia   PAGLIARO ')
        self.assertEqual(pid, self.giulia)
        self.assertEqual(self.employees(), before)
        self.assertTrue(any('already in Clover' in n for n in notices))
        with self.factory() as db:
            self.assertEqual(db.scalar(select(profiles.CompanyMembership.employee_id).where(
                profiles.CompanyMembership.company_id == self.company, profiles.CompanyMembership.employee_id == self.giulia)), self.giulia)
            self.assertEqual(db.scalar(select(func.count(m.EmployeeContextLink.id)).where(m.EmployeeContextLink.employee_id == self.giulia)), 1)

    def test_same_name_asks_and_saves_nothing(self):
        before = self.employees()
        with self.assertRaisesRegex(profiles.SameCloverRecordQuestion, 'Is this the same person'):
            self.create('Giulia Pagliaro', answer=None)
        self.assertEqual(self.employees(), before)
        with self.factory() as db:
            self.assertIsNone(db.scalar(select(profiles.CompanyMembership.employee_id).where(
                profiles.CompanyMembership.employee_id == self.giulia)))

    def test_manager_says_different_person_creates_new(self):
        before = self.employees()
        pid, notices = self.create('Giulia Pagliaro', answer='no')
        self.assertNotEqual(pid, self.giulia)
        self.assertEqual(self.employees(), before + 1)
        self.assertFalse(any('already in Clover' in n for n in notices))

    def test_name_in_other_order_matches(self):
        pid, _ = self.create('Marco Rossi')
        self.assertEqual(pid, self.reversed)

    def test_two_clover_records_same_name_is_refused(self):
        before = self.employees()
        with self.assertRaisesRegex(ValueError, 'More than one Clover record'):
            self.create('Sam Lee')
        self.assertEqual(self.employees(), before)

    def test_person_who_already_has_a_card_is_not_reused(self):
        # REGISTRY_ADD_PERSON_001: the existing card is a possible duplicate; a new card only on explicit confirmation.
        before = self.employees()
        with self.assertRaises(profiles.RegistryDuplicateQuestion):
            self.create('Anna Friend')
        self.assertEqual(self.employees(), before)
        pid, _ = self.create('Anna Friend', duplicate_decision='different')
        self.assertNotEqual(pid, self.carded)

    def test_new_name_still_creates_a_new_person(self):
        before = self.employees()
        pid, notices = self.create('Brand New', answer=None)   # nobody to ask about
        self.assertNotIn(pid, (self.giulia, self.reversed, self.twin_a, self.twin_b, self.carded))
        self.assertEqual(self.employees(), before + 1)
        self.assertFalse(any('already in Clover' in n for n in notices))


if __name__ == '__main__':
    unittest.main()
