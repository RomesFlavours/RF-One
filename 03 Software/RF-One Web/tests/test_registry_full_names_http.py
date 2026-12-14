"""REGISTRY_FULL_NAMES_001 — Registry shows people with the full name kept in the person record.

Throwaway database from the shared web-test bootstrap; no live services. Checks the Registry
People table and its filter, the employee list and search, the person card and its history
(where the account that made a change used to be shortened to "Surname I.").
"""
from pathlib import Path
import re
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_clover_acquisition_http as fixture

m = fixture.m
web = fixture.web_app
SessionFactory = fixture.SessionFactory
PASSWORD = fixture.PASSWORD
SHORT_FORMS = ("Faust J.", "faust J.", "Webber I.", "Rossi M.")


class RegistryFullNamesHttpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with SessionFactory() as db:
            source = m.SourceSystem(code="CLOVER-FN", name="Clover FN")
            db.add(source)
            db.flush()
            merchant = m.Merchant(name="Full Names Test", source_system_id=source.id, source_merchant_id="FN-MD")
            db.add(merchant)
            db.flush()
            location = m.Location(name="Mount Dora FN", merchant_id=merchant.id, source_system_id=source.id,
                                  source_location_id="FN-MD", timezone="America/New_York")
            db.add(location)
            db.flush()
            people = {}
            for code, name in (("FN1", "Jonathan faust"), ("FN2", "Isabella Webber"), ("FN3", "Single")):
                employee = m.Employee(location_id=location.id, source_system_id=source.id,
                                      source_employee_id=code, display_name=name, active=True)
                db.add(employee)
                db.flush()
                people[code] = employee.id
            owner = fixture.account_service.create_account(db, username="fullnames-owner", display_name="Mario Rossi",
                password=PASSWORD, status="ACTIVE", is_admin=True)
            owner.is_owner = True
            fixture.account_service.set_domain_access(db, account_id=owner.id, domain_code="EMPLOYEES",
                                                      enabled=True, role_code="admin")
            db.flush()
            db.add(m.EmployeeDirectoryEvent(employee_id=people["FN1"], account_id=owner.id, action="MANAGEMENT_UPDATED",
                                            details={}))
            db.commit()
            cls.people = people
        web.app.config["TESTING"] = True

    def page(self, path):
        client = web.app.test_client()
        self.assertIn(fixture.login(client, "fullnames-owner").status_code, (302, 303))
        response = client.get(path, base_url=fixture.HOST)
        self.assertEqual(response.status_code, 200, path)
        return re.sub(r"\s+", " ", response.get_data(as_text=True))

    def assert_full(self, body, *names):
        for name in names:
            self.assertIn(name, body)
        for short in SHORT_FORMS:
            if short not in names:
                self.assertNotIn(short, body)

    def test_people_table_and_name_filter(self):
        body = self.page("/admin/roles?tab=people")
        self.assert_full(body, "Jonathan faust", "Isabella Webber", "Single")

    def test_employee_list_and_search(self):
        self.assert_full(self.page("/administration/employees"), "Jonathan faust", "Isabella Webber", "Single")
        self.assert_full(self.page("/administration/employees?q=faust"), "Jonathan faust")
        self.assert_full(self.page("/administration/employees?q=webber"), "Isabella Webber")

    def test_person_card_and_history_actor(self):
        body = self.page(f"/administration/employees/{self.people['FN1']}")
        self.assert_full(body, "Jonathan faust", "Isabella Webber", "Mario Rossi")
        self.assert_full(self.page(f"/administration/employees/{self.people['FN2']}"), "Isabella Webber")


if __name__ == "__main__":
    unittest.main()
