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
