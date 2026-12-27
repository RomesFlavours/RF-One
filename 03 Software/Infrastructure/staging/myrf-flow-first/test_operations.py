"""MyRF routed Attention and project access-gap visibility, no source mutations."""
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from myrf_operational_bridge import allowed_source


class OperationalBridgeTests(unittest.TestCase):
    def test_attention_details_require_source_access(self):
        account=SimpleNamespace(id=5)
        with patch("myrf_operational_bridge.access.account_may_enter_domain",return_value=False) as gate:
            self.assertFalse(allowed_source(None,account,"BANK"))
            gate.assert_called_once_with(None,account,"BANK")
        with patch("myrf_operational_bridge.access.account_may_use_domain_item",return_value=True) as gate:
            self.assertTrue(allowed_source(None,account,"MANAGEMENT"))
            gate.assert_called_once_with(None,account,"MANAGEMENT","personal")
        self.assertFalse(allowed_source(None,account,None))

    def test_home_and_brief_use_existing_attention_no_new_schema(self):
        home=Path("/app/RF-One Web/templates/home.html").read_text()
        brief=Path("/app/RF-One Web/templates/management_brief.html").read_text()
        panel=Path("/app/RF-One Web/myrf_schedule_panel.py").read_text()
        self.assertIn("MYRF_OPS_BRIDGE_20261227",home)
        self.assertIn("MYRF_OPS_BRIDGE_20261227",brief)
        self.assertIn("MYRF_OPS_SNAPSHOT_20261227",panel)
        self.assertIn('id="rfone-modules"',home)
        self.assertIn('{% for domain in domains_view %}',home)
        self.assertIn("myrf_operational_gaps",home)
        self.assertIn("myrf_routed_attention_count",home)
        self.assertIn("operational_snapshot(db, account)",panel)

    def test_no_shadow_tasks_created(self):
        src=Path("/app/RF-One Web/myrf_operational_bridge.py").read_text()
        self.assertIn("management.personal_attention(db, account)",src)
        self.assertNotIn("session.add(",src)
        self.assertNotIn("db.add(",src)
        self.assertNotIn("create_attention(",src)


if __name__=="__main__":
    unittest.main()
