"""Organization V2 independent security and functional regression tests."""
import unittest

from sqlalchemy import create_engine, select, func
from sqlalchemy.pool import StaticPool
from app import (
    _seed, create_app, metadata, people, processes, coverage, decisions, skills,
    site_coverage_status, review_metrics
)


class OrganizationV2Tests(unittest.TestCase):
    def setUp(self):
        self.db = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        metadata.create_all(self.db)
        _seed(self.db)
        self.app = create_app(test_engine=self.db)
        self.app.testing = True
        self.client = self.app.test_client()

    def login(self):
        response = self.client.post(
            "/login",
            data={"username": "stage-owner", "password": "test-password-is-long-enough-123"},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302)
        with self.client.session_transaction() as sess:
            return sess["csrf"]

    def test_catalog_seed_idempotent(self):
        _seed(self.db)
        with self.db.connect() as conn:
            self.assertEqual(conn.scalar(select(func.count()).select_from(processes)), 49)
            self.assertEqual(conn.scalar(select(func.count()).select_from(people)), 13)

    def test_health(self):
        self.assertEqual(self.client.get("/health").json["status"], "ok")

    def test_anonymous_cannot_see_data(self):
        for path in ("/", "/processes", "/people", "/coverage", "/review", "/api/summary"):
            res = self.client.get(path)
            self.assertEqual(res.status_code, 302, path)
            self.assertIn("/login", res.headers["Location"])
        self.assertEqual(self.client.post("/process/A01").status_code, 302)

    def test_login_rejects_wrong_password(self):
        response = self.client.post("/login", data={"username": "stage-owner", "password": "bad"})
        self.assertEqual(response.status_code, 200)
        with self.client.session_transaction() as sess:
            self.assertNotIn("org_logged_in", sess)

    def test_all_four_pages(self):
        self.login()
        for path, marker in (
            ("/processes", b"Process Map"), ("/people", b"People & Skills"),
            ("/coverage", b"Operational Coverage"), ("/review", b"Organization Review")
        ):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, (path, response.data[:500]))
            self.assertIn(marker, response.data)
        self.assertEqual(self.client.get("/api/summary").json["process_count"], 49)

    def test_rf_one_original_navigation_and_theme(self):
        self.login()
        response = self.client.get("/processes")
        self.assertEqual(response.status_code, 200)
        page = response.data.decode("utf-8")
        self.assertIn('class="site-header"', page)
        self.assertIn('class="brand-wordmark"', page)
        self.assertIn('class="breadcrumb"', page)
        self.assertIn('class="btn-row org-navigation"', page)
        for route in ("/processes", "/people", "/coverage", "/review"):
            self.assertIn('href="' + route + '"', page)
        self.assertNotIn('class="sidebar"', page)
        self.assertNotIn('class="topbar"', page)
        self.assertIn("/static/css/rf-one.css", page)
        self.assertIn("/static/rf-one.png", page)
        css = self.client.get("/static/css/rf-one.css")
        self.assertEqual(css.status_code, 200)
        self.assertIn(b"--olive-900", css.data)
        login = self.app.test_client().get("/login")
        self.assertIn(b'Rome\'s Flavours', login.data)
        self.assertIn(b"/static/css/rf-one.css", login.data)

    def test_process_update_requires_valid_csrf(self):
        csrf = self.login()
        self.assertEqual(self.client.post("/process/A01", data={"owner": "MATTEO"}).status_code, 403)
        response = self.client.post("/process/A01", data={
            "csrf": csrf, "owner": "MATTEO", "backup": "PINO", "status": "IN_VERIFICA",
            "objective": "Clear owner", "consulted": "Shelbi",
            "kpi": "Weekly 95 percent", "automation": "ASSISTITO"
        })
        self.assertEqual(response.status_code, 302)
        with self.db.connect() as conn:
            row = conn.execute(select(processes).where(processes.c.code == "A01")).mappings().one()
            self.assertEqual(row["owner"], "MATTEO")
            self.assertEqual(row["backup"], "PINO")
            self.assertEqual(row["status"], "IN_VERIFICA")

    def test_reject_invalid_owner_and_bad_backup(self):
        csrf = self.login()
        self.assertEqual(self.client.post("/process/A01", data={
            "csrf": csrf, "owner": "INVENTED", "backup": "MATTEO"
        }).status_code, 400)
        self.assertEqual(self.client.post("/process/A01", data={
            "csrf": csrf, "owner": "MATTEO", "backup": "MATTEO"
        }).status_code, 302)

    def test_skills_are_evidence_based(self):
        csrf = self.login()
        response = self.client.post("/person/ANTHONY/skill", data={
            "csrf": csrf, "skill_key": "boh", "level": 4,
            "evidence": "Quality standard documented review"
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.post("/person/ANTHONY/skill", data={
            "csrf": csrf, "skill_key": "boh", "level": 7
        }).status_code, 400)

    def test_eye_coverage_requires_authorized_person(self):
        csrf = self.login()
        day = "2027-01-02"
        data = {"csrf": csrf, "day": day, "site": "MD", "slot": "Dinner",
                "foh": "TATIANA", "boh": "MATTEO", "eye": "SARA"}
        self.assertEqual(self.client.post("/coverage", data=data).status_code, 400)
        data["eye"] = "GIOVANNA"
        self.assertEqual(self.client.post("/coverage", data=data).status_code, 302)
        with self.db.connect() as conn:
            entry = conn.execute(select(coverage)).mappings().one()
            roster = {r["key"]: dict(r) for r in conn.execute(select(people)).mappings()}
            for skill in conn.execute(select(skills)).mappings():
                roster[skill["person_key"]].setdefault("skill_levels", {})[skill["skill_key"]] = skill["level"]
            self.assertEqual(site_coverage_status(dict(entry), roster), [])

    def test_review_simulation_and_decision_record(self):
        csrf = self.login()
        self.assertEqual(self.client.get("/review?process=A01&candidate=MATTEO").status_code, 200)
        self.assertEqual(self.client.post("/review/decision", data={
            "csrf": csrf, "title": "Introduce a process",
            "unknowns": "Who owns the result?", "consulted": "Pino, Matteo",
            "decision": "Assign and review", "verification": "Next week"
        }).status_code, 302)
        with self.db.connect() as conn:
            self.assertEqual(conn.scalar(select(func.count()).select_from(decisions)), 1)

    def test_metrics_show_uncovered_processes(self):
        with self.db.connect() as conn:
            ps = [dict(r) for r in conn.execute(select(processes)).mappings()]
            ppl = [dict(r) for r in conn.execute(select(people)).mappings()]
        out = review_metrics(ps, ppl, [])
        self.assertEqual(out["process_count"], 49)
        self.assertEqual(len(out["missing_backup"]), 49)
        self.assertIn("loads", out)


if __name__ == "__main__":
    unittest.main()
