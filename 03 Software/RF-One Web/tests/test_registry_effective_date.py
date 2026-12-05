"""Registry role effective date vs entered-on date (REGISTRY_EFFECTIVE_DATE_001). Disposable SQLite only."""
import json, unittest
from datetime import date, datetime, timedelta, timezone
from sqlalchemy import select
import test_registry_clover_confirmation as fixture
from test_registry_clover_confirmation import m, profiles
from rfone_data_store.tips import registry_roles


def day(value):
    return value.isoformat()


class EffectiveDateTest(unittest.TestCase):
    setUp = fixture.RegistryCloverTest.setUp
    tearDown = fixture.RegistryCloverTest.tearDown

    def seed(self):
        with self.factory() as db:
            entity = m.LegalEntity(legal_name='MD Test LLC', status='ACTIVE'); db.add(entity); db.flush()
            restaurant = m.Restaurant(name='MD Test', default_currency='USD', legal_entity_id=entity.id); db.add(restaurant); db.flush()
            foh = m.OperationalArea(name='FOH', active=True); md = profiles.CompanyContext(name='MD', legal_entity_id=entity.id)
            db.add_all([foh, md]); db.flush()
            bartender = m.RestaurantRole(name='Bartender', active=True); server = m.RestaurantRole(name='Server', active=True)
            db.add_all([bartender, server]); db.flush()
            db.add_all([m.OperationalAreaRole(operational_area_id=foh.id, restaurant_role_id=bartender.id),
                        m.OperationalAreaRole(operational_area_id=foh.id, restaurant_role_id=server.id),
                        profiles.CompanyRoleArea(company_id=md.id, restaurant_role_id=bartender.id, operational_area_id=foh.id),
                        profiles.CompanyRoleArea(company_id=md.id, restaurant_role_id=server.id, operational_area_id=foh.id)])
            db.commit()
            self.md, self.bartender, self.server, self.restaurant = md.id, bartender.id, server.id, restaurant.id

    def save(self, roles):
        return self.client.post('/admin/roles', data={
            'csrf_token': 'token', 'tab': 'people', 'action': 'person_save',
            'person': f'employee:{self.person}', 'name': 'Existing person', 'company_ids': [str(self.md)],
            'person_roles': json.dumps([{'company_id': self.md, **r} for r in roles])})

    def open_role(self, db, role_id):
        return db.scalar(select(profiles.RoleProfileAssignment).where(
            profiles.RoleProfileAssignment.role_id == role_id, profiles.RoleProfileAssignment.valid_to.is_(None)))

    def today(self):
        return datetime.now(profiles._zone()).date()

    def test_new_role_backdated_keeps_entered_on_and_backdates_membership(self):
        self.seed()
        start = self.today() - timedelta(days=10)
        self.assertEqual(self.save([{'role_id': self.bartender, 'effective_from': day(start)}]).status_code, 302)
        with self.factory() as db:
            row = self.open_role(db, self.bartender)
            member = db.get(profiles.CompanyMembership, row.membership_id)
            self.assertEqual(profiles.local_day(row.valid_from), start)
            self.assertEqual(profiles.local_day(row.recorded_at), self.today())
            self.assertLessEqual(member.valid_from.replace(tzinfo=timezone.utc) if member.valid_from.tzinfo is None else member.valid_from,
                                 row.valid_from.replace(tzinfo=timezone.utc) if row.valid_from.tzinfo is None else row.valid_from)
            self.assertEqual(profiles.local_day(member.valid_from), start)

    def test_empty_effective_date_means_today(self):
        self.seed()
        self.save([{'role_id': self.bartender, 'effective_from': ''}])
        with self.factory() as db:
            self.assertEqual(profiles.local_day(self.open_role(db, self.bartender).valid_from), self.today())

    def test_correction_is_logged_with_old_and_new_day(self):
        self.seed()
        self.save([{'role_id': self.bartender}])
        start = self.today() - timedelta(days=10)
        self.assertEqual(self.save([{'role_id': self.bartender, 'effective_from': day(start)}]).status_code, 302)
        with self.factory() as db:
            row = self.open_role(db, self.bartender)
            self.assertEqual(profiles.local_day(row.valid_from), start)
            self.assertEqual(profiles.local_day(row.recorded_at), self.today())
            ev = db.scalar(select(profiles.ProfileEvent).where(profiles.ProfileEvent.action == 'ROLE_EFFECTIVE_CHANGE'))
            self.assertEqual((ev.details['before'], ev.details['after']), (day(self.today()), day(start)))
            self.assertEqual(ev.account_id, self.admin)
            self.assertIsNotNone(db.scalar(select(profiles.ProfileEvent).where(profiles.ProfileEvent.action == 'MEMBERSHIP_EFFECTIVE_CHANGE')))
            # Only one open row: a correction, not a second assignment.
            self.assertEqual(len(list(db.scalars(select(profiles.RoleProfileAssignment)))), 1)

    def test_resaving_same_date_changes_nothing(self):
        self.seed()
        start = self.today() - timedelta(days=3)
        self.save([{'role_id': self.bartender, 'effective_from': day(start)}])
        self.save([{'role_id': self.bartender, 'effective_from': day(start)}])
        with self.factory() as db:
            self.assertIsNone(db.scalar(select(profiles.ProfileEvent).where(profiles.ProfileEvent.action == 'ROLE_EFFECTIVE_CHANGE')))

    def test_future_date_refused(self):
        self.seed()
        response = self.save([{'role_id': self.bartender, 'effective_from': day(self.today() + timedelta(days=1))}])
        self.assertEqual(response.status_code, 422)
        self.assertIn(b'cannot be in the future', response.data)

    def test_cannot_reach_into_an_earlier_ended_period_of_the_same_role(self):
        self.seed()
        with self.factory() as db:
            member = profiles.membership(db, f'employee:{self.person}', self.md)
            member.valid_from = datetime.now(timezone.utc) - timedelta(days=60)
            old = profiles.RoleProfileAssignment(membership_id=member.id, role_id=self.bartender, area_id=db.scalar(select(m.OperationalArea.id)),
                valid_from=datetime.now(timezone.utc) - timedelta(days=60), valid_to=datetime.now(timezone.utc) - timedelta(days=20))
            db.add(old); db.commit()
        response = self.save([{'role_id': self.bartender, 'effective_from': day(self.today() - timedelta(days=30))}])
        self.assertEqual(response.status_code, 422)
        self.assertIn(b'earlier period', response.data)
        self.assertEqual(self.save([{'role_id': self.bartender, 'effective_from': day(self.today() - timedelta(days=19))}]).status_code, 302)

    def test_tips_read_the_effective_date(self):
        self.seed()
        start = self.today() - timedelta(days=10)
        self.save([{'role_id': self.bartender, 'effective_from': day(start)}])
        with self.factory() as db:
            rows = registry_roles.registry_assignments(db, self.restaurant)
            self.assertEqual([(r.employee_id, r.restaurant_role_id) for r in rows], [(self.person, self.bartender)])
            self.assertEqual(profiles.local_day(rows[0].valid_from), start)

    def test_closed_tips_period_gives_a_notice_and_is_not_touched(self):
        self.seed()
        first = self.today() - timedelta(days=14); last = self.today() - timedelta(days=8)
        with self.factory() as db:
            run = m.TipDistributionCalculationRun(restaurant_id=self.restaurant, status='COMPLETE', state=m.TIPS_RUN_STATE_FINAL,
                period_start=datetime.combine(first, datetime.min.time(), tzinfo=timezone.utc),
                period_end=datetime.combine(last, datetime.max.time(), tzinfo=timezone.utc),
                first_business_date=first, last_business_date=last, voluntary_total_minor=12345)
            db.add(run); db.commit(); run_id = run.id
        response = self.save([{'role_id': self.bartender, 'effective_from': day(self.today() - timedelta(days=10))}])
        self.assertEqual(response.status_code, 302)
        with self.client.session_transaction() as session:
            flashes = [text for _, text in session.get('_flashes', [])]
        self.assertTrue(any('closed Tips periods' in text for text in flashes), flashes)
        with self.factory() as db:
            run = db.get(m.TipDistributionCalculationRun, run_id)
            self.assertEqual((run.state, run.voluntary_total_minor), (m.TIPS_RUN_STATE_FINAL, 12345))

    def test_no_notice_when_date_is_after_closed_periods(self):
        self.seed()
        with self.factory() as db:
            first = self.today() - timedelta(days=30); last = self.today() - timedelta(days=20)
            db.add(m.TipDistributionCalculationRun(restaurant_id=self.restaurant, status='COMPLETE', state=m.TIPS_RUN_STATE_FINAL,
                period_start=datetime.combine(first, datetime.min.time(), tzinfo=timezone.utc),
                period_end=datetime.combine(last, datetime.max.time(), tzinfo=timezone.utc)))
            db.commit()
        self.save([{'role_id': self.bartender, 'effective_from': day(self.today() - timedelta(days=5))}])
        with self.client.session_transaction() as session:
            self.assertFalse(any('closed Tips' in t for _, t in session.get('_flashes', [])))

    def test_area_move_keeps_the_original_effective_date(self):
        self.seed()
        start = self.today() - timedelta(days=10)
        self.save([{'role_id': self.bartender, 'effective_from': day(start)}])
        with self.factory() as db:
            bar = m.OperationalArea(name='Bar', active=True); db.add(bar); db.flush()
            db.add(m.OperationalAreaRole(operational_area_id=bar.id, restaurant_role_id=self.bartender))
            db.get(profiles.CompanyRoleArea, (self.md, self.bartender)) if False else None
            pair = db.scalar(select(profiles.CompanyRoleArea).where(profiles.CompanyRoleArea.company_id == self.md, profiles.CompanyRoleArea.restaurant_role_id == self.bartender))
            pair.operational_area_id = bar.id; db.commit()
        # The editor sends back the effective date it showed.
        self.assertEqual(self.save([{'role_id': self.bartender, 'effective_from': day(start)}]).status_code, 302)
        page = self.client.get(f'/admin/roles?tab=people')
        with self.factory() as db:
            row = self.open_role(db, self.bartender)
            self.assertEqual(profiles.local_day(profiles.role_chain(db, row)[0].valid_from), start)
        self.assertIn(day(start).encode(), page.data)

    def test_editor_shows_effective_and_entered_on(self):
        self.seed()
        start = self.today() - timedelta(days=10)
        self.save([{'role_id': self.bartender, 'effective_from': day(start)}])
        page = self.client.get('/admin/roles?tab=people')
        self.assertIn(b'"effective_from": "' + day(start).encode(), page.data.replace(b'&#34;', b'"').replace(b'\\u0022', b'"'))


if __name__ == '__main__':
    unittest.main()
