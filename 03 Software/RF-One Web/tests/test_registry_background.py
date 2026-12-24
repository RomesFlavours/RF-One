import unittest
from unittest.mock import patch
import test_registry_immediate_clover as immediate
import registry_background as bg


class BackgroundTest(unittest.TestCase):
    setUp = immediate.RegistryImmediateCloverTest.setUp
    tearDown = immediate.RegistryImmediateCloverTest.tearDown
    prepare = immediate.RegistryImmediateCloverTest.prepare
    save = immediate.RegistryImmediateCloverTest.save
    card = immediate.RegistryImmediateCloverTest.card
    employees = immediate.RegistryImmediateCloverTest.employees
    data = immediate.RegistryImmediateCloverTest.data

    def test_exception_retry_completes_without_another_registry_save(self):
        self.prepare()
        self.save([('MD', 'Server')])
        card = self.card('New Person')
        with patch.object(bg.Dispatcher, 'start'):
            self.save([('WP', 'Server')], person=f'employee:{card}', background_sync='1')
        success = [{'site': 'WP', 'state': 'DONE', 'reason': ''}]
        with patch.object(bg.sync, 'sync_saved_person', side_effect=[RuntimeError('temporary'), success]) as write, \\
                patch.object(bg, 'sleep', return_value=None) as delay:
            self.assertTrue(bg.process(self.factory))
            self.assertEqual(write.call_count, 2)
            delay.assert_called_once_with(1)
        self.assertEqual(self.client.get('/admin/roles/sync-status?card=' + str(card)).json['rows'][0]['result'][0]['state'], 'DONE')

    def test_retry_when_provider_returns_failed_then_success(self):
        self.prepare()
        self.save([('MD', 'Server')])
        card = self.card('New Person')
        with patch.object(bg.Dispatcher, 'start'):
            self.save([('WP', 'Server')], person=f'employee:{card}', background_sync='1')
        with patch.object(bg.sync, 'sync_saved_person', side_effect=[
                [{'site': 'WP', 'state': 'FAILED', 'reason': 'provider unavailable'}],
                [{'site': 'WP', 'state': 'UNCHANGED', 'reason': ''}]]) as write, \\
                patch.object(bg, 'sleep', return_value=None):
            self.assertTrue(bg.process(self.factory))
            self.assertEqual(write.call_count, 2)

    def test_manual_review_does_not_retry(self):
        self.prepare()
        self.save([('MD', 'Server')])
        card = self.card('New Person')
        with patch.object(bg.Dispatcher, 'start'):
            self.save([('WP', 'Server')], person=f'employee:{card}', background_sync='1')
        with patch.object(bg.sync, 'sync_saved_person', return_value=[
                {'site': 'WP', 'state': 'VERIFY', 'reason': 'ambiguous identity'}]) as write, \\
                patch.object(bg, 'sleep', return_value=None) as delay:
            self.assertTrue(bg.process(self.factory))
            self.assertEqual(write.call_count, 1)
            delay.assert_not_called()

    def test_site_change_survives_restart(self):
        self.prepare()
        self.save([('MD','Server')])
        card = self.card('New Person')
        url = '/admin/roles/sync-status?card=' + str(card)
        with patch.object(bg.Dispatcher,'start') as start:
            response = self.save([('WP','Server')],person=f'employee:{card}',background_sync='1')
            self.assertEqual(response.status_code,302)
            start.assert_called_once()
            self.assertFalse(self.employees('WP'))
            self.assertIsNone(self.client.get(url).json['rows'][0]['result'])
        self.assertTrue(bg.process(self.factory))
        self.assertFalse(bg.process(self.factory))
        self.assertEqual(len(self.employees('WP')),1)
        row = self.client.get(url).json['rows'][0]
        self.assertIn('CREATED', [r['state'] for r in row['result']])
        self.assertEqual(len(row['clover_ids']),2)
