"""Tests for the Control Center's independent, read-only reasoning layer."""
import copy
import importlib.util
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("control_center_logic", ROOT / "control_center_logic.py")
logic = importlib.util.module_from_spec(spec)
spec.loader.exec_module(logic)


class ControlCenterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = logic.catalog_from_file()

    def test_catalog_and_dependency_integrity(self):
        logic.validate_catalog(self.catalog)
        self.assertGreaterEqual(len(self.catalog["components"]), 25)
        self.assertIn("purchasing", {row["id"] for row in self.catalog["components"]})

    def test_reject_self_dependency(self):
        doc = copy.deepcopy(self.catalog)
        doc["components"][0]["required"].append(doc["components"][0]["id"])
        with self.assertRaises(ValueError):
            logic.validate_catalog(doc)

    def test_reject_dependency_cycle(self):
        doc = copy.deepcopy(self.catalog)
        lookup = {row["id"]: row for row in doc["components"]}
        lookup["identity"]["required"].append("registry")
        with self.assertRaises(ValueError):
            logic.validate_catalog(doc)

    def test_read_only_probe_cannot_promote_release(self):
        before = json.dumps(self.catalog, sort_keys=True)
        report = logic.evaluate(self.catalog,
              aws_services={"rfone-bank": {"status": "RUNNING"},
                            "rfone-staging-management": {"status": "PAUSED"}},
              github_prs={88: {"merged": True, "state": "closed", "draft": False}})
        after = json.dumps(self.catalog, sort_keys=True)
        self.assertEqual(before, after)
        purchasing = next(row for row in report["components"] if row["id"] == "purchasing")
        self.assertEqual(purchasing["production_status"], "unknown")
        management = next(row for row in report["components"] if row["id"] == "rf_management")
        self.assertTrue(any("PAUSED" in x for x in management["findings"]))

    def test_unavailable_probe_never_means_healthy(self):
        report = logic.evaluate(self.catalog,
            probe_errors=["AWS probe unavailable"])
        self.assertFalse(report["sources_probed"]["aws"])
        self.assertEqual(len(report["alerts"]), 0)
        self.assertIn("AWS probe unavailable", report["probe_errors"])


if __name__ == "__main__":
    unittest.main()
