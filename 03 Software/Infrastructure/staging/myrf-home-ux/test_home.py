"""MyRF Home UI refactor regressions — no new domain changes or migration."""
from pathlib import Path
from unittest import TestCase

from jinja2 import Environment
from patch_home import MARKER, transform

ROOT=Path("/app/RF-One Web")
HOME=ROOT/"templates/home.html"


class MyRFHomeUXTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source=HOME.read_text(encoding="utf8")

    def test_single_coherent_hero(self):
        s=self.source
        self.assertIn(MARKER,s)
        self.assertEqual(s.count('<header class="rf-home-hero"'),1)
        self.assertEqual(s.count("url_for('performance_home')"),1)
        self.assertEqual(s.count("url_for('control_center_home')"),1)
        self.assertEqual(s.count("mcyz6c2vdh.us-east-1.awsapprunner.com"),1)
        self.assertEqual(s.count("mobile_home.html"),1)
        self.assertEqual(s.count("_how_works.html"),1)
        self.assertEqual(s.count("url_for('logout')"),1)
        self.assertNotIn('<header class="myrf-heading">',s)

    def test_work_before_attention_and_proper_tools(self):
        s=self.source
        self.assertLess(s.index('id="myrf-today"'),s.index('id="myrf-operations"'))
        self.assertLess(s.index('id="myrf-connected"'),s.index('id="rfone-modules"'))
        self.assertLess(s.index('id="rfone-modules"'),s.index('id="myrf-tools"'))
        self.assertLess(s.index("rf-home-tool-card"),s.index("mobile_home.html"))
        self.assertIn("rf-home-mobile-tool",s)
        self.assertIn("dashboard.release_only",s)

    def test_preserve_roles_and_operational_features(self):
        s=self.source
        for feature in ("Operational Inbox","My Work · Today","Daily Brief",
                        "My Activities","Management Control","My Decision Log",
                        "My team","Moduli collegati a MyRF","My Schedule",
                        "RF-One modules","Administration","Settings",
                        "Development Journal","Performance Control",
                        "RF-One Control Center","Acquisti / Purchasing"):
            self.assertIn(feature,s,feature)
        self.assertIn("{% for domain in domains_view %}",s)
        self.assertIn("{% if account.is_owner %}",s)
        self.assertIn("csrf_token()",s)

    def test_accessible_responsive_and_valid_jinja(self):
        s=self.source
        Environment().parse(s)
        css=(ROOT/"static/css/myrf-home-ux.css").read_text()
        self.assertIn("@media(max-width:650px)",css)
        self.assertIn("focus-visible",css)
        self.assertIn("prefers-reduced-motion",css)
        self.assertIn('aria-label="MyRF personal workspace"',s)
        self.assertIn('aria-label="Sezioni MyRF"',s)
        self.assertIn("rel=\"noopener noreferrer\"",s)

    def test_idempotent(self):
        self.assertEqual(transform(self.source),self.source)


if __name__=="__main__":
    import unittest
    unittest.main()
