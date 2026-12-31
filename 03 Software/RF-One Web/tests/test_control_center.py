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
                            "rfone-staging-world": {"status": "PAUSED"}},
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

class PortfolioTests(unittest.TestCase):
    def test_portfolio(self):
        r=logic.evaluate(logic.catalog_from_file())
        snap=json.loads((ROOT/'control_center_evidence.json').read_text())
        logic.portfolio(r,snap)
        rows={x['id']:x for x in r['components']}
        self.assertTrue({'candidate','inventory','invoices','purchased','voice','bank','control'}<=rows.keys())
        for x in rows.values():
            self.assertTrue(all(x[k] for k in ('today','goal','purpose','phase','next_step')))
        self.assertNotIn('suppliers',rows['bank']['required'])
        self.assertIn('purchase_orders',rows['receiving']['optional']+rows['receiving']['required'])
        logic.portfolio(r,snap,{'rfone-staging-bank':{'status':'PAUSED'}})
        self.assertEqual(rows['bank']['staging_label'],'Servizio sospeso')
        self.assertEqual(rows['bank']['production_label'],'Da verificare')

    def test_stage_audit(self):
        r=logic.evaluate(logic.catalog_from_file())
        snap=json.loads((ROOT/'control_center_evidence.json').read_text())
        logic.portfolio(r,snap)
        rows={x['id']:x for x in r['components']}
        self.assertEqual(len(rows),80)
        self.assertTrue(all(x['check_note'] and x['verified_stage'] for x in rows.values()))
        self.assertTrue(rows['inventory']['staging_url'].endswith('/inventory'))
        self.assertNotIn('staging_url',rows['selection'])
        self.assertEqual(rows['rf_management']['staging_label'],'RF1W · accesso')
        logic.portfolio(r,snap,{'rfone-staging-world':{'status':'RUNNING','image':'other'}})
        self.assertEqual(rows['rf_management']['staging_label'],'Versione cambiata')
        self.assertNotIn('staging_url',rows['rf_management'])

    def test_every_module_has_a_comparable_flow(self):
        entries = logic.catalog_from_file()['components']
        ids = {row['id'] for row in entries}
        for row in entries:
            flow = row['flow']
            self.assertEqual(len(flow['steps']), 3)
            self.assertTrue(all(s.strip() for s in flow['steps']))
            self.assertTrue(flow['question'].endswith('?'))
            self.assertTrue(flow['links'])
            self.assertLessEqual(set(flow['links']), ids - {row['id']})
