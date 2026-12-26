"""Isolated Owner gate tests: admin is NOT sufficient; GET and POST must be protected."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from flask import Flask

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import control_center_routes as routes


class DummySession:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class OwnerOnlyControlCenterTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.secret_key = "isolated-test-only"
        self.account = None
        self.csrf_checks = 0
        routes.register_control_center_routes(
            self.app,
            require_login=lambda view: view,  # Existing login gate tested elsewhere.
            SessionFactory=lambda: DummySession(),
            load_current_account=lambda db: self.account,
            require_csrf=self.check_csrf,
        )
        self.client = self.app.test_client()

    def check_csrf(self):
        self.csrf_checks += 1

    def test_admin_without_owner_has_no_get_or_post_access(self):
        self.account = SimpleNamespace(status="ACTIVE", is_admin=True, is_owner=False)
        self.assertEqual(self.client.get("/admin/control-center").status_code, 403)
        self.assertEqual(self.client.post("/admin/control-center").status_code, 403)
        self.assertEqual(self.csrf_checks, 0)

    def test_inactive_owner_is_denied(self):
        self.account = SimpleNamespace(status="INACTIVE", is_admin=True, is_owner=True)
        self.assertEqual(self.client.get("/admin/control-center").status_code, 403)

    def test_missing_account_is_denied(self):
        self.assertEqual(self.client.get("/admin/control-center").status_code, 403)

    def test_owner_may_view_and_refresh(self):
        self.account = SimpleNamespace(status="ACTIVE", is_admin=True, is_owner=True)
        with patch.object(routes, "render_template", return_value="owner-page"), \
             patch.object(routes, "collect_aws_services", return_value=({}, None)), \
             patch.object(routes, "collect_github_prs", return_value=({}, None)):
            response = self.client.get("/admin/control-center")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, b"owner-page")
            refresh = self.client.post("/admin/control-center")
            self.assertEqual(refresh.status_code, 200)
            self.assertEqual(refresh.data, b"owner-page")
            self.assertEqual(self.csrf_checks, 1)


if __name__ == "__main__":
    unittest.main()
