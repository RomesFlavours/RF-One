#!/usr/bin/env python
"""POS menu loading (Pino, 4 December 2026: "the loading of the menu can't be so long").

- the Clover catalog is read with the category reads in parallel, and the result is the same as before
  (categories and the items inside each one in Clover's order);
- once a copy is kept, an old copy is served at once and refreshed in the background;
- opening the tables page starts the first read (warm);
- Try again (refresh) still reads Clover now.
No network: the Clover HTTP client is given canned answers.
"""
from __future__ import annotations

import os
import sys
import threading
import time
import unittest

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.normpath(os.path.join(BASE, "..", "..", "RF-One Data Store")))
from rfone_data_store.pos import clover_pos  # noqa: E402

CATS = [{"id": f"C{i}", "name": f"Cat {i}", "sortOrder": 20 - i} for i in range(20)]
ITEMS = [{"id": f"I{c}{j}", "name": f"Item {c}{j}", "price": 100 * j, "modifierGroups": {"elements": []}}
         for c in range(20) for j in range(5)]


class FakeClover(clover_pos.HttpCloverPos):
    def __init__(self, delay=0.05):
        super().__init__("MERCHANTX", "not-a-token")
        self.delay, self.calls, self.version = delay, 0, 1
        self.lock = threading.Lock(); self.active = 0; self.peak = 0

    def _get_all(self, path):
        with self.lock:
            self.calls += 1; self.active += 1; self.peak = max(self.peak, self.active)
        try:
            time.sleep(self.delay)
            if path == "/categories":
                return CATS
            if path.startswith("/categories/"):
                c = int(path.split("/")[2][1:])
                return [{"id": f"I{c}{j}"} for j in reversed(range(5))]    # Clover's order inside the category
            if path.startswith("/items"):
                return [dict(it, name=it["name"] + f" v{self.version}") for it in ITEMS]
            if path.startswith("/modifier_groups"):
                return []
            raise AssertionError(path)
        finally:
            with self.lock:
                self.active -= 1


def sequential(client):
    """The pre-4-Dec reading, for comparison."""
    categories = client._get_all("/categories")
    category_items = {c["id"]: [i["id"] for i in client._get_all(f"/categories/{c['id']}/items")] for c in categories}
    return clover_pos.build_catalog(categories, category_items, client._get_all("/items?expand=modifierGroups"),
                                    client._get_all("/modifier_groups?expand=modifiers"))


class MenuSpeedTest(unittest.TestCase):
    def setUp(self):
        clover_pos.reset_for_tests()

    def strip(self, cat):
        return {k: v for k, v in cat.items() if k != "fetched_at"}

    def test_parallel_read_gives_the_same_catalog_faster_and_within_the_limit(self):
        client = FakeClover()
        t0 = time.time(); before = sequential(client); slow = time.time() - t0
        t0 = time.time(); after = client.fetch_catalog(); fast = time.time() - t0
        self.assertEqual(self.strip(before), self.strip(after))
        self.assertEqual([c["name"] for c in after["categories"]][:2], ["Cat 19", "Cat 18"])
        self.assertEqual(after["categories"][0]["items"], [f"I19{j}" for j in reversed(range(5))])
        self.assertLess(fast, slow / 1.5, (fast, slow))
        # Below 5 at once: on 16 Dec 2026 six at once left no room for an order sent at the same moment.
        self.assertLessEqual(client.peak, 4)

    def test_old_copy_is_served_at_once_and_refreshed_behind(self):
        client = FakeClover(delay=0.2)
        first = clover_pos.catalog(client)
        key = f"{client.mode}:{client.merchant_id}"
        stamp, kept = clover_pos._CATALOG[key]
        clover_pos._CATALOG[key] = (stamp - clover_pos.CATALOG_TTL_SECONDS - 1, kept)
        client.version = 2
        t0 = time.time(); served = clover_pos.catalog(client); waited = time.time() - t0
        self.assertLess(waited, 0.1)
        self.assertIs(served, first)                          # the kept copy, at once
        for _ in range(100):
            if clover_pos._CATALOG[key][1] is not first:
                break
            time.sleep(0.05)
        self.assertIn("v2", clover_pos.catalog(client)["items"]["I00"]["name"])

    def test_try_again_reads_clover_now(self):
        client = FakeClover(delay=0)
        clover_pos.catalog(client)
        client.version = 3
        self.assertIn("v3", clover_pos.catalog(client, refresh=True)["items"]["I00"]["name"])

    def test_warm_starts_the_first_read_without_waiting(self):
        client = FakeClover(delay=0.2)
        t0 = time.time(); clover_pos.warm(client); self.assertLess(time.time() - t0, 0.1)
        key = f"{client.mode}:{client.merchant_id}"
        for _ in range(100):
            if key in clover_pos._CATALOG:
                break
            time.sleep(0.05)
        self.assertIn(key, clover_pos._CATALOG)
        calls = client.calls
        clover_pos.catalog(client)
        self.assertEqual(client.calls, calls)                  # served from the warmed copy

    def test_a_copy_too_old_is_not_served_without_trying_clover(self):
        client = FakeClover(delay=0)
        clover_pos.catalog(client)
        key = f"{client.mode}:{client.merchant_id}"
        stamp, kept = clover_pos._CATALOG[key]
        clover_pos._CATALOG[key] = (stamp - clover_pos.CATALOG_MAX_AGE_SECONDS - 1, kept)
        client.version = 4
        self.assertIn("v4", clover_pos.catalog(client)["items"]["I00"]["name"])


if __name__ == "__main__":
    unittest.main()
