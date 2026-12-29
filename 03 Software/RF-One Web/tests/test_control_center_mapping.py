"""Component descriptions and PERT-ready relationship register: isolated regression tests."""
import copy
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("control_center_logic", ROOT / "control_center_logic.py")
logic = importlib.util.module_from_spec(spec)
spec.loader.exec_module(logic)


class FunctionalMappingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = logic.catalog_from_file()
        cls.by_id = {x["id"]: x for x in cls.catalog["components"]}

    def test_all_36_components_have_a_concise_summary(self):
        self.assertEqual(len(self.by_id), 36)
        self.assertGreaterEqual(self.catalog["schema_version"], 2)
        for row in self.catalog["components"]:
            with self.subTest(id=row["id"]):
                for key in ("purpose", "does", "interacts"):
                    value = row["functional_summary"][key]
                    self.assertTrue(value.strip())
                    self.assertLessEqual(len(value), 420)

    def test_validation_rejects_missing_or_empty_descriptions(self):
        doc = copy.deepcopy(self.catalog)
        doc["components"][0]["functional_summary"]["purpose"] = " "
        with self.assertRaises(ValueError):
            logic.validate_catalog(doc)

    def test_graph_remains_consistent_and_acyclic(self):
        logic.validate_catalog(self.catalog)
        ids = set(self.by_id)
        for row in self.catalog["components"]:
            self.assertTrue(set(row["required"]) <= ids)
            self.assertTrue(set(row.get("optional", [])) <= ids)

    def test_standalone_boundaries_preserved(self):
        self.assertNotIn("purchasing", self.by_id["bank"]["required"])
        self.assertNotIn("selection", self.by_id["talent"]["required"])
        self.assertNotIn("training", self.by_id["talent"]["required"])

    def test_pert_is_not_misrepresented_as_approved_activity_schedule(self):
        doc = self.catalog["mapping_semantics"]
        self.assertIn("not automatically PERT", doc["required"])
        self.assertIn("duration estimates", doc["pert_note"])

    def test_evaluator_keeps_all_functional_summary_fields(self):
        evaluated = logic.evaluate(self.catalog)
        self.assertEqual(len(evaluated["components"]), 36)
        for row in evaluated["components"]:
            self.assertEqual(row["functional_summary"],
                self.by_id[row["id"]]["functional_summary"])


if __name__ == "__main__":
    unittest.main()
