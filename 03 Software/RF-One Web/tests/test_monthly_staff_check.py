"""MONTHLY_STAFF_CHECK_001 (22 Dec 2026): the monthly "who no longer works here?" email, its page, and dismissed
people off the server tablets. Disposable SQLite only, no Clover, no SMTP."""
from datetime import datetime, timezone
from pathlib import Path
import os, sys, unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'RF-One Data Store'), str(ROOT / 'RF-One Web'), str(ROOT / 'RF-One Web/tests')]
from rfone_data_store import models as m, access_profiles as P, people_registry  # noqa: F401
from rfone_data_store import monthly_staff_check as check, rfone_account_service as accounts
from rfone_data_store.pos import service
import test_registry_duplicate_watch as base

Sender, NY = base.Sender, base.NY
OLD = datetime(2026, 11, 1, tzinfo=timezone.utc)


def at(year, month, day, hour=10):
    return datetime(year, month, day, hour, tzinfo=NY).timestamp()


JAN1 = at(2027, 1, 1)


class MonthlyStaffCheckTest(unittest.TestCase):
    app_as = base.DuplicateWatchHttpTest.app_as

    def setUp(self):
        base.DuplicateWatchTest.setUp(self)
        check.reset_for_tests(); self.addCleanup(check.reset_for_tests)
        with self.factory() as db:
            area = m.OperationalArea(name='FOH'); wp, md = P.CompanyContext(name='WP'), P.CompanyContext(name='MD')
            roles = {n: m.RestaurantRole(name=n) for n in ('Server', 'Cook', 'Manager')}
            gio = m.RFOneAccount(username='gio', display_name='Gio', password_hash='!', status='ACTIVE', session_version=1, email='gio@example.invalid')
            db.add_all([area, wp, md, gio, *roles.values()]); db.commit()
            self.area, self.company, self.gio = area.id, {'WP': wp.id, 'MD': md.id}, gio.id
            self.roles = {n: r.id for n, r in roles.items()}
            # Giovanna's access: administrator of Employees only. Staff may have Employees without administering it.
            accounts.set_domain_access(db, account_id=self.gio, domain_code='EMPLOYEES', enabled=True, role_code='ADMIN')
            accounts.set_domain_access(db, account_id=self.staff, domain_code='EMPLOYEES', enabled=True, role_code='EMPLOYEE')
            db.commit()
        self.worker = self.person('Wendy Works', {'MD': 'Server'}, shifts=[(2026, 12, 31), (2026, 12, 5)])
        self.other = self.person('Oscar Other', {'WP': 'Cook'}, shifts=[(2026, 12, 31)], site='WP')
        self.gone = self.person('Gina Gone', {'MD': 'Server', 'WP': 'Server'}, shifts=[(2026, 11, 13)])

    def person(self, name, roles, shifts=(), site='MD', added=OLD, active=None):
        loc = self.md if site == 'MD' else self.wp
        with self.factory() as db:
            card = m.Employee(display_name=name, active=active); db.add(card); db.flush()
            for company, role in roles.items():
                member = P.CompanyMembership(employee_id=card.id, company_id=self.company[company]); db.add(member); db.flush()
                db.add(P.RoleProfileAssignment(membership_id=member.id, role_id=self.roles[role], area_id=self.area, recorded_at=added))
            db.add_all([m.Shift(employee_id=card.id, location_id=loc, clock_in=datetime(*d, 20, tzinfo=timezone.utc)) for d in shifts])
            db.add(m.EmployeeCloverLink(employee_id=card.id, location_id=loc, merchant_id=site, external_employee_id=f'C{card.id}',
                                        state='PRESENT', snapshot={'name': name}))
            db.commit(); return card.id

    def names(self, month='2026-12'):
        with self.factory() as db:
            return [x['name'] for x in check.no_shift(db, month)]

    def look(self, now=JAN1, sender=None):
        return check.look(self.factory, base='https://x.invalid', now_ts=now, sender=sender or self.sender)

    sender = property(lambda self: self.__dict__.setdefault('_sender', Sender()))

    def test_who_is_listed(self):
        self.person('Mona Manager', {'MD': 'Manager'})
        self.person('Nora New', {'MD': 'Server'}, added=datetime(2026, 12, 20, tzinfo=timezone.utc))
        self.person('Dan Dismissed', {'MD': 'Server'}, active=False)
        self.person('Rita Returned', {'MD': 'Server'}, shifts=[(2027, 1, 1)])
        self.person('No Role', {})
        self.person('Never In', {'WP': 'Cook'})
        # Worked at the other restaurant only: still working with us.
        self.person('Lonnie', {'MD': 'Server'}, shifts=[(2026, 12, 9)], site='WP')
        self.assertEqual(self.names(), ['Gina Gone', 'Never In'])

    def test_owner_is_never_listed(self):
        with self.factory() as db:
            db.add(m.EmployeeContextLink(employee_id=self.gone, rfone_account_id=self.owner)); db.commit()
        self.assertEqual(self.names(), [])

    def test_one_email_a_month_to_the_people_in_charge_only(self):
        self.assertEqual(self.look(at(2026, 12, 22)), 'not_yet')
        self.assertEqual(self.look(at(2027, 1, 1, 8)), 'not_yet')
        self.assertEqual(self.look(), 'sent')
        self.assertEqual(sorted(x[0] for x in self.sender.sent), ['admin@example.invalid', 'gio@example.invalid', 'owner@example.invalid'])
        _, subject, body = self.sender.sent[0]
        self.assertEqual(subject, 'RF-One: who no longer works with us? (December 2026)')
        self.assertIn('Gina Gone, Server (MD), Server (WP): last shift 2026-11-13', body)
        self.assertIn('https://x.invalid/staff-check', body); self.assertNotIn('Wendy', body); self.assertNotIn('\u2014', body)
        self.assertEqual([self.look(), self.look(at(2027, 1, 2))], ['taken', 'taken'])
        self.assertEqual(len(self.sender.sent), 3)
        self.person('Fresh', {'MD': 'Server'}, shifts=[(2027, 1, 31)]); self.person('Fresh2', {'WP': 'Cook'}, shifts=[(2027, 1, 31)], site='WP')
        self.assertEqual(self.look(at(2027, 2, 1)), 'sent')

    def test_waits_when_shifts_stopped_arriving(self):
        self.assertEqual(self.look(at(2027, 1, 6)), 'waiting')
        self.assertEqual(self.sender.sent, [])

    def test_failed_email_is_tried_the_next_day_not_the_same_day(self):
        broken = Sender(fail={'admin@example.invalid', 'gio@example.invalid', 'owner@example.invalid'})
        self.assertEqual([self.look(sender=broken), self.look()], ['failed', 'taken'])
        self.assertEqual(self.look(at(2027, 1, 2)), 'sent')

    def test_no_email_when_nobody_is_missing_or_switched_off(self):
        with mock.patch.dict(os.environ, {check.ENV: '0'}):
            self.assertEqual(self.look(), 'off')
        self.person('x', {})
        with self.factory() as db:
            db.get(m.Employee, self.gone).active = False; db.commit()
        self.assertEqual(self.look(), 'nobody'); self.assertEqual(self.sender.sent, [])

    def client(self, who):
        patch = mock.patch('monthly_staff_check_routes.time.time', lambda: JAN1); patch.start(); self.addCleanup(patch.stop)
        client = self.app_as(who)
        client.application.add_url_rule('/login', 'login', lambda: 'login')
        return client

    def test_page_access(self):
        for who, status in ((self.gio, 200), (self.owner, 200), (self.admin_id, 200), (self.staff, 403), (None, 302)):
            self.assertEqual(self.client(who).get('/staff-check').status_code, status, who)

    def test_answers(self):
        client = self.client(self.gio)
        class Clock(datetime):                                     # the dismissal date is checked against today
            @classmethod
            def now(cls, tz=None): return datetime.fromtimestamp(JAN1, tz)
        clock = mock.patch.object(P, 'datetime', Clock); clock.start(); self.addCleanup(clock.stop)
        stays = self.person('Sam Stays', {'WP': 'Cook'})
        page = client.get('/staff-check').get_data(as_text=True)
        self.assertIn('Gina Gone', page); self.assertIn('Sam Stays', page); self.assertNotIn('Wendy', page)
        post = lambda card, answer, token='token': client.post('/staff-check', data={'csrf_token': token, 'card_id': str(card), 'answer': answer}).status_code
        self.assertEqual([post(self.gone, 'gone', 'bad'), post(self.gone, 'x')], [400, 400])
        self.assertEqual(self.names(), ['Gina Gone', 'Sam Stays'])
        self.assertEqual([post(stays, 'works'), post(self.gone, 'gone')], [302, 302])
        self.assertEqual(self.names(), [])
        self.assertEqual(self.names('2027-01'), ['Oscar Other', 'Sam Stays', 'Wendy Works'])     # asked again next month
        post(self.worker, 'gone')                                          # not on the list: refused
        with self.factory() as db:
            self.assertIs(db.get(m.Employee, self.gone).active, False)
            self.assertIsNone(db.get(m.Employee, stays).active); self.assertIsNone(db.get(m.Employee, self.worker).active)

    def test_dismissed_people_are_off_the_tablets_and_nobody_else(self):
        with self.factory() as db:
            self.assertEqual([x['name'] for x in service.pos_servers(db, 'MD')], ['Gina Gone', 'Wendy Works'])
            P.dismiss_profile_person(db, f'employee:{self.gone}', dismissal_date='2026-12-04', actor=self.owner); db.commit()
            self.assertEqual([x['name'] for x in service.pos_servers(db, 'MD')], ['Wendy Works'])


if __name__ == '__main__':
    unittest.main()
