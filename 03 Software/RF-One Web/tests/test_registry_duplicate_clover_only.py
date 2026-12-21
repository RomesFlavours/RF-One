"""REGISTRY_DUPLICATE_CLOVER_ONLY_001 (18 Dec 2026): a manager added Alexus Beyer on the Winter Park Clover device,
the nightly auto-filing made her a card with a Clover link and no company membership, then Add person with
"create in Clover" made a second card and a second Clover employee with no warning (also Isabelle Kopp and
Giulia Pagliaro). Add person must list such cards, and no Clover employee is created for a person who already
has one at that merchant. Emails are compared without case. Disposable SQLite only, no Clover."""
from pathlib import Path
import sys, tempfile, unittest
from sqlalchemy import select, func
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'RF-One Data Store'), str(ROOT / 'RF-One Web')]
from rfone_data_store import models as m, access_profiles as profiles, clover_role_sync as sync
from rfone_data_store import kitchen  # noqa: F401  (tables)
from rfone_data_store.training import workspace as training_ws  # noqa: F401  (tables)
from rfone_data_store.hire_flow import Site
from rfone_data_store.technical.connectors.clover import employee_writer as writer_module
from rfone_data_store.database import create_configured_engine, create_session_factory


class NoCreateWriter:
    """Clover that answers reads with nothing and fails the test if asked to create an employee."""
    def __init__(self):
        self.created = 0

    def find_by_custom_id(self, custom_id):
        return writer_module.FindResult(ok=True, employee_ids=[])

    def list_employees(self):
        return []

    def create_employee(self, **kwargs):
        self.created += 1
        raise AssertionError('A second Clover employee was requested')


class DuplicateCloverOnlyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='registry-dup-clover-only-')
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
            self.site = Site(1, 'Winter Park', company.id, loc.id, 'WP')

            def clover(name, ext, email=None, state='PRESENT'):
                # As the nightly auto-filing makes it: a card with a Clover link, no company membership.
                e = m.Employee(display_name=name, location_id=loc.id, source_system_id=source.id, source_employee_id=ext)
                if email is not None:e.email = email
                db.add(e); db.flush()
                db.add(m.EmployeeCloverLink(employee_id=e.id, location_id=loc.id, merchant_id='WP', external_employee_id=ext,
                                            state=state, snapshot={'name': name, 'roles': [{'name': 'Server'}]}))
                db.flush(); return e.id
            self.alexus = clover('Alexus Beyer', 'CLV-ALEXUS', email='AlexusBeyer@icloud.com')
            self.isabelle = clover('Isabelle Kopp', 'CLV-ISABELLE', email='Isabelle.Kopp@Example.invalid')
            self.gone = clover('Old Leaver', 'CLV-GONE', state='MISSING_REVIEW')
            db.commit()

    # -- Root cause 1: registry_duplicates ------------------------------------------------------------------------
    def duplicates(self, **kwargs):
        with self.factory() as db:
            return profiles.registry_duplicates(db, **kwargs)

    def test_clover_only_card_is_listed_by_name_with_its_clover_site(self):
        [match] = self.duplicates(name='beyer  ALEXUS')
        self.assertEqual(match['id'], self.alexus)
        self.assertEqual(match['matched'], ['name'])
        self.assertEqual(match['sites'], [{'site': 'Winter Park (Clover)', 'roles': ['Server'], 'clover_only': True}])

    def test_email_is_compared_without_case(self):
        [match] = self.duplicates(name='Someone Else', email=' alexusbeyer@ICLOUD.com ')
        self.assertEqual((match['id'], match['matched']), (self.alexus, ['email']))
        [both] = self.duplicates(name='Alexus Beyer', email='alexusbeyer@icloud.com')
        self.assertTrue(profiles.same_name_and_contact(both['matched']))

    def test_card_without_present_link_is_listed_with_no_site(self):
        [match] = self.duplicates(name='Old Leaver')
        self.assertEqual((match['id'], match['sites']), (self.gone, []))

    def test_merged_and_excluded_cards_are_not_listed(self):
        with self.factory() as db:
            db.add(m.EmployeeIdentityAlias(employee_id=self.isabelle, canonical_employee_id=self.alexus)); db.commit()
        self.assertEqual(self.duplicates(name='Isabelle Kopp'), [])
        self.assertEqual(self.duplicates(name='Alexus Beyer', exclude={self.alexus}), [])

    def test_carded_person_keeps_company_sites(self):
        with self.factory() as db:
            db.add(profiles.CompanyMembership(employee_id=self.alexus, company_id=self.company, valid_from=func.now())); db.commit()
        [match] = self.duplicates(name='Alexus Beyer')
        self.assertEqual(match['sites'], [{'site': 'WP', 'roles': []}])

    # -- Add person (create_profile_person) -------------------------------------------------------------------------
    def create(self, name, email=None, **kwargs):
        with self.factory() as db:
            extra = {'email': email} if email is not None else {}
            person = profiles.create_profile_person(db, name=name, company_ids=[str(self.company)], assignments=[], actor=self.admin, **extra, **kwargs)
            db.commit()
            return person.id

    def employees(self):
        with self.factory() as db:
            return db.scalar(select(func.count(m.Employee.id)))

    def test_incident_same_name_and_email_asks_same_person_and_yes_reuses_the_card(self):
        before = self.employees()
        with self.assertRaises(profiles.SameCloverRecordQuestion):
            self.create('Alexus Beyer', email='alexusbeyer@icloud.com')
        self.assertEqual(self.employees(), before)
        self.assertEqual(self.create('Alexus Beyer', email='alexusbeyer@icloud.com', same_clover_record='yes'), self.alexus)
        self.assertEqual(self.employees(), before)

    def test_incident_answer_no_is_still_blocked_when_name_and_email_match(self):
        with self.assertRaises(profiles.RegistryDuplicateQuestion) as caught:
            self.create('Alexus Beyer', email='alexusbeyer@icloud.com', same_clover_record='no', duplicate_decision='different')
        self.assertEqual([(x['id'], x['blocked']) for x in caught.exception.matches], [(self.alexus, True)])

    def test_same_email_on_a_clover_only_card_asks_before_creating(self):
        before = self.employees()
        with self.assertRaises(profiles.RegistryDuplicateQuestion) as caught:
            self.create('Isa Kopp', email='isabelle.kopp@example.invalid')
        [match] = caught.exception.matches
        self.assertEqual((match['id'], match['matched'], match['sites'][0]['site']), (self.isabelle, ['email'], 'Winter Park (Clover)'))
        self.assertEqual(self.employees(), before)

    def test_no_to_the_clover_record_is_not_asked_twice(self):
        pid = self.create('Alexus Beyer', same_clover_record='no')
        self.assertNotEqual(pid, self.alexus)

    # -- Root cause 2: no second Clover employee ------------------------------------------------------------------
    def second_card(self, name, email=None):
        with self.factory() as db:
            card = m.Employee(display_name=name, location_id=self.loc)
            if email is not None:card.email = email
            db.add(card); db.commit()
            return card.id

    def test_existing_clover_profile_found_by_name_or_email_without_case(self):
        for name, email, expected in [('alexus beyer', None, ['name']), ('A. B.', 'ALEXUSBEYER@icloud.com', ['email'])]:
            card_id = self.second_card(name, email)
            with self.factory() as db:
                [found] = sync.existing_clover_profiles(db, db.get(m.Employee, card_id), self.site)
            self.assertEqual((found['registry_id'], found['clover_id'], found['matched'], found['case']),
                             (self.alexus, 'CLV-ALEXUS', expected, sync.CLOVER_PROFILE_EXISTS))

    def test_not_present_link_and_explicit_answer_do_not_block(self):
        leaver, namesake = self.second_card('Old Leaver'), self.second_card('Alexus Beyer')
        with self.factory() as db:
            self.assertEqual(sync.existing_clover_profiles(db, db.get(m.Employee, leaver), self.site), [])
            card = db.get(m.Employee, namesake)
            self.assertEqual(sync.existing_clover_profiles(db, card, self.site, registry_ids={self.alexus}), [])
            self.assertEqual(sync.existing_clover_profiles(db, db.get(m.Employee, self.alexus), self.site), [])   # its own link

    def test_create_on_clover_stops_with_a_clear_message(self):
        card_id = self.second_card('Alexus Beyer', 'alexusbeyer@icloud.com')
        writer = NoCreateWriter()
        with self.factory() as db:
            state, detail = sync._create_now(db, db.get(m.Employee, card_id), self.site, writer, ['Server'], f'RF1-{card_id}',
                                             sync_name=False, actor_id=self.admin)
            db.commit()
        self.assertEqual(state, 'VERIFY')
        self.assertEqual(writer.created, 0)
        self.assertIn('already has a Clover profile at Winter Park', detail['reason'])
        self.assertIn(f'Registry card {self.alexus} Alexus Beyer (Clover ID CLV-ALEXUS)', detail['reason'])
        self.assertIn('Open the existing card instead', detail['reason'])
        with self.factory() as db:
            row = db.scalar(select(sync.RegistryCloverCreation).where(sync.RegistryCloverCreation.employee_id == card_id))
            self.assertEqual(row.state, sync.C_REVIEW)
            self.assertEqual([x['case'] for x in row.matches], [sync.CLOVER_PROFILE_EXISTS])
            with self.assertRaises(ValueError):            # not a namesake to confirm: open the existing card
                sync.confirm_namesake(db, row.id, sync.matches_digest(row.matches), self.admin)
            links = db.scalars(select(m.EmployeeCloverLink).where(m.EmployeeCloverLink.merchant_id == 'WP')).all()
            self.assertEqual(sorted((l.external_employee_id, l.employee_id) for l in links),
                             sorted([('CLV-ALEXUS', self.alexus), ('CLV-ISABELLE', self.isabelle), ('CLV-GONE', self.gone)]))

    def test_message_in_italian(self):
        import os
        card_id = self.second_card('Isabelle Kopp')
        os.environ['RFONE_UI_LANGUAGE'] = 'it'
        self.addCleanup(os.environ.pop, 'RFONE_UI_LANGUAGE', None)
        with self.factory() as db:
            found = sync.existing_clover_profiles(db, db.get(m.Employee, card_id), self.site)
            reason = sync._existing_profile_reason(found)
        self.assertIn('ha già un profilo Clover a Winter Park', reason)
        self.assertIn('Apri la scheda esistente', reason)


if __name__ == '__main__':
    unittest.main()
