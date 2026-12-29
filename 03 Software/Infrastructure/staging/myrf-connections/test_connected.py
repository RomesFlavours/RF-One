"""Connected-modules contract: an app link alone is never a MyRF integration."""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import myrf_connected_sources as registry
from patch_stage_connections import MARKER, update_home, update_panel

class ConnectedModuleTests(TestCase):
    def test_not_authorized_means_not_connected(self):
        from training_integration import check_training_authorization
        person=SimpleNamespace(id=81,is_owner=False)
        db=SimpleNamespace(get_bind=lambda:None)
        with patch.object(registry.mg,"person_id",return_value=81), \
             patch.object(registry.access,"account_may_use_domain_item",return_value=False), \
             patch.object(registry.access,"account_may_enter_domain",return_value=False), \
             patch.object(registry,"inspect") as ins, \
             patch("training_integration.check_training_authorization",
                   return_value=SimpleNamespace(training_account=None)):
            ins.return_value.has_table.return_value=True
            result=registry.modules_for_user(db,person,
                SimpleNamespace(view_functions={},url_map=SimpleNamespace(iter_rules=lambda:[])),[])
        self.assertEqual(result,[])

    def test_proven_source_and_access_shown_even_if_zero_tasks(self):
        account=SimpleNamespace(id=5,is_owner=False)
        app=SimpleNamespace(view_functions={"management_personal":lambda:None})
        db=SimpleNamespace(get_bind=lambda:None)
        with patch.object(registry.mg,"person_id",return_value=5), \
             patch.object(registry.access,"account_may_use_domain_item",return_value=True), \
             patch.object(registry.access,"account_may_enter_domain",return_value=False), \
             patch.object(registry,"inspect") as ins, \
             patch.object(registry,"_registered",return_value=True), \
             patch("training_integration.check_training_authorization",
                   return_value=SimpleNamespace(training_account=None)):
            ins.return_value.has_table.side_effect=lambda t:t in ("management_activities","project_task")
            result=registry.modules_for_user(db,account,app,[])
        self.assertEqual([x["code"] for x in result],["MANAGEMENT","PROJECTS"])
        self.assertEqual(result[0]["task_count"],0)
        self.assertEqual(result[1]["url"],"/management/personal#my-project-tasks")

    def test_module_has_to_have_source_table(self):
        account=SimpleNamespace(id=5,is_owner=False)
        with patch.object(registry.mg,"person_id",return_value=5), \
             patch.object(registry.access,"account_may_use_domain_item",return_value=True), \
             patch.object(registry.access,"account_may_enter_domain",return_value=True), \
             patch.object(registry,"inspect") as ins, \
             patch("training_integration.check_training_authorization",
                   return_value=SimpleNamespace(training_account=None)):
            ins.return_value.has_table.return_value=False
            result=registry.modules_for_user(SimpleNamespace(get_bind=lambda:None),account,SimpleNamespace(view_functions={}),[])
        self.assertEqual(result,[])

    def test_existing_home_navigation_not_replaced(self):
        home=Path("/app/RF-One Web/templates/home.html").read_text()
        schedule=Path("/app/RF-One Web/myrf_schedule_panel.py").read_text()
        self.assertIn(MARKER,home)
        self.assertIn('id="rfone-modules"',home)
        self.assertIn("{% for domain in domains_view %}",home)
        self.assertIn("Operational Inbox",home)
        self.assertIn("Moduli collegati a MyRF",home)
        self.assertIn("myrf_connected_modules",schedule)
        self.assertEqual(update_home(home),home)
        self.assertEqual(update_panel(schedule),schedule)

    def test_does_not_claim_other_sources_connected(self):
        source=Path("/app/RF-One Web/myrf_connected_sources.py").read_text()
        self.assertNotIn('code="BANK"',source)
        self.assertNotIn('code="PURCHASING"',source)
        self.assertNotIn('code="COMPENSATION"',source)
        self.assertEqual(registry.TASK_SOURCES,{"MANAGEMENT","PROJECT","TRAINING"})

if __name__=="__main__":
    import unittest
    unittest.main()
