"""Registry > New person, same name as a Clover record without a card: the page asks the manager
(HIRE_FLOW_001, a name alone never decides) and saves nothing until Yes or No. Disposable SQLite only."""
import json, re, unittest
from sqlalchemy import select, func
import test_registry_clover_confirmation as fixture
from test_registry_clover_confirmation import m, profiles


class SameCloverQuestionHttpTest(unittest.TestCase):
    setUp = fixture.RegistryCloverTest.setUp
    tearDown = fixture.RegistryCloverTest.tearDown

    def seed(self):
        with self.factory() as db:
            loc = db.get(m.Location, self.loc)
            e = m.Employee(display_name='Giulia Pagliaro', location_id=loc.id, source_system_id=loc.source_system_id, source_employee_id='G1')
            db.add(e); db.flush()
            db.add(m.EmployeeCloverLink(employee_id=e.id, location_id=loc.id, merchant_id='WP', external_employee_id='G1',
                                        state='PRESENT', snapshot={'name': 'Giulia Pagliaro'}))
            company = profiles.CompanyContext(name='WP'); db.add(company); db.commit()
            self.giulia, self.company = e.id, company.id

    def create(self, **extra):
        return self.client.post('/admin/roles', data={'csrf_token': 'token', 'tab': 'people', 'action': 'person_create',
            'person': '', 'name': 'Giulia Pagliaro', 'company_ids': [str(self.company)], 'person_roles': '[]', **extra})

    def employees(self):
        with self.factory() as db:
            return db.scalar(select(func.count(m.Employee.id)))

    def test_asks_then_yes_uses_the_clover_record(self):
        self.seed(); before = self.employees()
        resp = self.create()
        self.assertEqual(resp.status_code, 422)
        data = json.loads(re.search(r'<script id="profile-data" type="application/json">(.*?)</script>', resp.get_data(as_text=True), re.S).group(1))
        self.assertIn('Is this the same person', data['error'])
        self.assertEqual(data['reopen']['ask_same_clover'], ['1'])
        self.assertEqual(self.employees(), before)
        self.assertEqual(self.create(same_clover_record='yes').status_code, 302)
        self.assertEqual(self.employees(), before)
        with self.factory() as db:
            self.assertEqual(db.scalar(select(profiles.CompanyMembership.employee_id).where(
                profiles.CompanyMembership.company_id == self.company)), self.giulia)

    def test_no_creates_a_different_person(self):
        self.seed(); before = self.employees()
        self.assertEqual(self.create(same_clover_record='no').status_code, 302)
        self.assertEqual(self.employees(), before + 1)


if __name__ == '__main__':
    unittest.main()
