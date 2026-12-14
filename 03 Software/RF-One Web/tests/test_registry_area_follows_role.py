"""Edit person: saving gives a kept role its current area in the company. Disposable SQLite only."""
import json, unittest
from sqlalchemy import select
import test_registry_clover_confirmation as fixture
from test_registry_clover_confirmation import m, profiles


class AreaFollowsRoleTest(unittest.TestCase):
    setUp = fixture.RegistryCloverTest.setUp
    tearDown = fixture.RegistryCloverTest.tearDown

    def seed(self):
        with self.factory() as db:
            ops = m.OperationalArea(name='Restaurant Operations', active=True)
            foh = m.OperationalArea(name='FOH-Front of the House', active=True)
            md = profiles.CompanyContext(name='MD'); wp = profiles.CompanyContext(name='WP')
            db.add_all([ops, foh, md, wp]); db.flush()
            server = m.RestaurantRole(name='Server', active=True); db.add(server); db.flush()
            db.add_all([m.OperationalAreaRole(operational_area_id=ops.id, restaurant_role_id=server.id),
                        m.OperationalAreaRole(operational_area_id=foh.id, restaurant_role_id=server.id)]); db.flush()
            mm = profiles.membership(db, f'employee:{self.person}', md.id)
            mw = profiles.membership(db, f'employee:{self.person}', wp.id)
            # Stale situation seen on AWS: assignments recorded in Restaurant Operations,
            # while the role's area in the company is FOH.
            db.add_all([profiles.RoleProfileAssignment(membership_id=mm.id, role_id=server.id, area_id=ops.id),
                        profiles.RoleProfileAssignment(membership_id=mw.id, role_id=server.id, area_id=ops.id)])
            db.add_all([profiles.CompanyRoleArea(company_id=md.id, restaurant_role_id=server.id, operational_area_id=foh.id),
                        profiles.CompanyRoleArea(company_id=wp.id, restaurant_role_id=server.id, operational_area_id=ops.id)])
            db.commit()
            self.ops, self.foh, self.md, self.wp, self.server = ops.id, foh.id, md.id, wp.id, server.id

    def open_rows(self):
        with self.factory() as db:
            return sorted((mem.company_id, r.area_id) for r, mem in db.execute(select(profiles.RoleProfileAssignment, profiles.CompanyMembership).join(
                profiles.CompanyMembership, profiles.CompanyMembership.id == profiles.RoleProfileAssignment.membership_id).where(
                profiles.RoleProfileAssignment.valid_to.is_(None), profiles.CompanyMembership.valid_to.is_(None))))

    def save_person(self, **fields):
        return self.client.post('/admin/roles', data={
            'csrf_token': 'token', 'tab': 'people', 'action': 'person_save',
            'person': f'employee:{self.person}', 'name': 'Existing person',
            'company_ids': [str(self.md), str(self.wp)],
            'person_roles': json.dumps([{'company_id': c, 'role_id': self.server} for c in (self.md, self.wp)]),
            **fields,
        })

    def save_areas(self, expected, submitted, **fields):
        return self.client.post('/admin/roles', data={
            'csrf_token': 'token', 'tab': 'roles', 'action': 'role_areas', 'company': str(self.md),
            f'before_area_{self.server}': str(expected), f'area_{self.server}': str(submitted), **fields,
        })

    def role_area(self):
        with self.factory() as db:
            return profiles.company_role_area(db, self.md, self.server)

    def test_unchanged_stale_form_does_not_undo_a_saved_move(self):
        self.seed()
        self.assertEqual(self.save_areas(self.foh, self.ops).status_code, 302)
        self.assertEqual(self.save_areas(self.foh, self.foh).status_code, 302)
        self.assertEqual(self.role_area(), self.ops)
        self.assertEqual(self.open_rows(), [(self.md, self.ops), (self.wp, self.ops)])

    def test_conflicting_stale_change_rejects_the_entire_save(self):
        self.seed()
        with self.factory() as db:
            other = m.OperationalArea(name='Management', active=True)
            extra = m.RestaurantRole(name='Host', active=True)
            db.add_all([other, extra]); db.flush()
            other_area, extra_role = other.id, extra.id
            db.commit()
        self.assertEqual(self.save_areas(self.foh, self.ops).status_code, 302)
        response = self.save_areas(self.foh, other_area, **{
            f'before_area_{extra_role}': '', f'area_{extra_role}': str(other_area),
        })
        self.assertEqual(response.status_code, 422)
        self.assertIn(b'the area changed while the page was open', response.data)
        self.assertEqual(self.role_area(), self.ops)
        with self.factory() as db:
            self.assertIsNone(profiles.company_role_area(db, self.md, extra_role))

    def test_contact_save_keeps_existing_archived_assignment(self):
        self.seed()
        with self.factory() as db:
            profiles.set_archived(db, 'role', self.server, True)
            db.commit()
        response = self.save_person(email='contact@example.test')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.open_rows(), [(self.md, self.ops), (self.wp, self.ops)])
        with self.factory() as db:
            self.assertEqual(db.get(m.Employee, self.person).email, 'contact@example.test')
            self.assertEqual(len(db.scalars(select(profiles.RoleProfileAssignment)).all()), 2)

    def test_effective_permissions_are_equal_after_person_save_and_area_move(self):
        self.seed()
        with self.factory() as db:
            accounts = [
                m.RFOneAccount(username=f'area-fixture-{i}', display_name=f'Area Fixture {i}', password_hash='!',
                               status='ACTIVE', is_admin=False, is_owner=False, session_version=1)
                for i in range(2)
            ]
            db.add_all(accounts)
            db.flush()
            identities = [account.id for account in accounts]
            db.add(m.EmployeeContextLink(employee_id=self.person, rfone_account_id=identities[0]))
            db.add(profiles.RolePermission(role_id=self.server, domain_code='TIPS', scope='ALL'))
            db.add(profiles.RolePermission(role_id=self.server, domain_code='TRAINING', scope='SELECTED',
                                           role_code='trainer', items=['SESSION']))
            membership = profiles.membership(db, f'account:{identities[1]}', self.md)
            profiles.assign_role(db, membership_id=membership.id, role_id=self.server)
            db.commit()

        def permissions():
            with self.factory() as db:
                return {(identity, company): profiles.effective_permissions(db, identity, company_id=company)
                        for identity in identities for company in (self.md, self.wp)}

        before = permissions()
        self.assertEqual(sum('TIPS' in grants for grants in before.values()), 3)
        self.assertEqual(self.save_person().status_code, 302)
        self.assertEqual(permissions(), before)
        self.assertEqual(self.save_areas(self.foh, self.ops).status_code, 302)
        self.assertEqual(permissions(), before)
        self.assertEqual(self.open_rows(), [(self.md, self.ops), (self.md, self.ops), (self.wp, self.ops)])

    def test_save_applies_current_area_and_keeps_history(self):
        self.seed()
        r = self.save_person()
        self.assertEqual(r.status_code, 302, r.get_data(as_text=True)[:500])
        self.assertEqual(self.open_rows(), sorted([(self.md, self.foh), (self.wp, self.ops)]))
        with self.factory() as db:
            closed = db.scalars(select(profiles.RoleProfileAssignment).where(profiles.RoleProfileAssignment.valid_to.is_not(None))).all()
            self.assertEqual([(c.area_id) for c in closed], [self.ops])
        # A second save changes nothing.
        self.assertEqual(self.save_person().status_code, 302)
        self.assertEqual(self.open_rows(), sorted([(self.md, self.foh), (self.wp, self.ops)]))


if __name__ == '__main__':
    unittest.main()
