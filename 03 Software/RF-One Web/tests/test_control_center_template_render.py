"""Render all 36 user-facing summaries against a lightweight template fixture."""
import json
from pathlib import Path
import unittest

from jinja2 import DictLoader, Environment
from control_center_logic import catalog_from_file, evaluate

ROOT = Path(__file__).resolve().parents[1]


class ControlCenterSummaryRenderTests(unittest.TestCase):
    def test_summary_is_rendered_for_every_component(self):
        template = (ROOT / "templates" / "control_center.html").read_text(encoding="utf-8")
        env = Environment(loader=DictLoader({
            "base.html": "{% block content %}{% endblock %}",
            "control_center.html": template,
        }), autoescape=True)
        env.globals["url_for"] = lambda endpoint: "/" + endpoint
        env.globals["csrf_token"] = lambda: "test-only-csrf"
        catalog = catalog_from_file(ROOT / "control_center_catalog.json")
        report = evaluate(catalog)
        evidence = {
            "github": {"pull_requests": [], "coverage_note": "test"},
            "aws": {
                "app_runner": [], "databases": [], "dynamodb_tables": [],
                "lambdas": [], "ecs_clusters": [], "ecr_repositories": [],
            },
            "project_decisions": [],
            "snapshot_utc": "test",
        }
        html = env.get_template("control_center.html").render(
            report=report, refreshed=False, evidence_snapshot=evidence,
            by_id={row["id"]: row for row in report["components"]},
            data_policy=catalog["refresh_policy"],
        )
        self.assertEqual(html.count('class="cc-row"'), 36)
        self.assertEqual(html.count("<strong>A cosa serve</strong>"), 36)
        self.assertEqual(html.count("<strong>Cosa fa</strong>"), 36)
        self.assertEqual(html.count("<strong>Con chi interagisce</strong>"), 36)
        self.assertIn("precedenze temporali di un PERT", html)
        self.assertIn("resta autonomo", html)


if __name__ == "__main__":
    unittest.main()
