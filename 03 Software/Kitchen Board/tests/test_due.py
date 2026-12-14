"""Countdown to the standard release on the Kitchen Board (Pino, 13 Dec 2026)."""
import json
import unittest

from sqlalchemy import text

import due
from test_board import BoardTest as _Base


class DueRules(unittest.TestCase):
    rules = {'minutes': {'pasta': 14, 'pizza personal': 12}, 'standard': 18, 'extra': 30}

    def test_no_rules_no_due(self):
        self.assertIsNone(due.due_minutes([{'id': 'a'}], {}, None))

    def test_longest_dish_plus_extra(self):
        lines = [{'id': 'a'}, {'id': 'b'}, {'id': 'c'}]
        cats = {'a': ['Pasta'], 'b': ['Pizza - Personal'], 'c': ['Pasta']}
        self.assertEqual(due.due_minutes(lines, cats, self.rules), 14 + 1)  # 2 more dishes x 30 s

    def test_standard_when_category_has_no_minutes(self):
        self.assertEqual(due.due_minutes([{'id': 'a'}], {'a': ['Meat & Fish']}, self.rules), 18)

    def test_nothing_known(self):
        self.assertIsNone(due.due_minutes([{'id': 'a'}], {'a': ['Salads']}, {'minutes': {}, 'standard': None, 'extra': 0}))


class DueOnBoard(_Base):
    def make_table(self, rules):
        with self.factory() as db:
            db.execute(text('create table pos_service_rules (location_id integer primary key, rules json)'))
            db.execute(text('insert into pos_service_rules values (1, :r)'), {'r': json.dumps(rules)})
            db.commit()

    def test_board_without_rules_table_still_works(self):
        self.sync()
        order = self.client.get('/api/locations/1/orders', headers=self.api).json['orders'][0]
        self.assertIsNone(order['due_minutes'])

    def test_board_due_from_standard_minutes(self):
        self.make_table({'categories': {}, 'standard_minutes': 20, 'extra_seconds': 60})
        self.sync()
        order = self.client.get('/api/locations/1/orders', headers=self.api).json['orders'][0]
        self.assertEqual(order['due_minutes'], 20 + len(order['lines']) - 1)

    def test_bar_board_has_no_due(self):
        self.make_table({'categories': {}, 'standard_minutes': 20, 'extra_seconds': 0})
        self.sync()
        for order in self.client.get('/api/locations/1/orders?station=bar', headers=self.api).json['orders']:
            self.assertIsNone(order['due_minutes'])


del _Base
if __name__ == '__main__':
    unittest.main()
