#!/usr/bin/env python
"""HIRE_FLOW_001 (from REGISTRY_CLOVER_CREATE_001) — the HTTP requests the Clover employee writer sends (fake HTTP session, no network)."""
import os
import sys
import unittest

DATA_STORE_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "RF-One Data Store"))
sys.path.insert(0, DATA_STORE_DIR)

import requests  # noqa: E402
from rfone_data_store.technical.connectors.clover import employee_writer as ew  # noqa: E402


class Response:
    def __init__(self, status, data):
        self.status_code, self._data, self.ok = status, data, 200 <= status < 300

    def json(self):
        return self._data


class Session:
    def __init__(self, post=None, get=None):
        self.calls, self._post, self._get = [], post, get or {}
        self.get_sequence = None

    def post(self, url, headers=None, json=None, timeout=None):
        self.calls.append(("POST", url, json, headers["Authorization"]))
        if isinstance(self._post, Exception):
            raise self._post
        return self._post

    def get(self, url, headers=None, params=None, timeout=None):
        self.calls.append(("GET", url, params, headers["Authorization"]))
        if self.get_sequence:
            return self.get_sequence.pop(0)
        for suffix, response in self._get.items():
            if url.endswith(suffix):
                return response
        return Response(404, {})


def writer(session, mode="sandbox"):
    return ew.HttpCloverEmployeeWriter(merchant_id="MD123", token="tok", mode=mode, session=session)


class WriterTest(unittest.TestCase):
    def test_create_posts_once_to_the_merchant_with_base_level_and_existing_role(self):
        s = Session(post=Response(200, {"id": "EMPNEW"}))
        result = writer(s).create_employee(name="Giulia Both", custom_id="RF1-7", role_id="ROLE1")
        self.assertEqual((result.outcome, result.employee_id), ("CREATED", "EMPNEW"))
        self.assertEqual(s.calls, [("POST", "https://apisandbox.dev.clover.com/v3/merchants/MD123/employees",
                                    {"name": "Giulia Both", "customId": "RF1-7", "roles": [{"id": "ROLE1"}]},
                                    "Bearer tok")])        # no system level: permissions stay with Clover

    def test_answers_are_classified_and_never_retried(self):
        for response, outcome in ((Response(400, {"message": "bad"}), "REFUSED"), (Response(401, {}), "REFUSED"),
                                  (Response(500, {}), "UNCERTAIN"), (Response(429, {}), "UNCERTAIN"),
                                  (Response(200, {}), "UNCERTAIN"), (requests.Timeout(), "UNCERTAIN"),
                                  (requests.ConnectionError(), "UNCERTAIN")):
            s = Session(post=response)
            self.assertEqual(writer(s).create_employee(name="n", custom_id="c", role_id="r").outcome, outcome)
            self.assertEqual(len(s.calls), 1)

    def test_role_by_same_name_and_custom_id_search(self):
        s = Session(get={"/roles": Response(200, {"elements": [{"id": "R1", "name": "Server"},
                                                               {"id": "R2", "name": "Server Help"},
                                                               {"id": "R3", "name": "Host"}, {"id": "R4", "name": "HOST "}]}),
                         "/employees": Response(200, {"elements": [{"id": "A", "customId": "RF1-7"},
                                                                   {"id": "B", "customId": "RF1-70"}]})})
        w = writer(s, mode="production")
        self.assertEqual(w.find_roles_by_name("Server").role_ids, ["R1"])             # never "Server Help"
        self.assertEqual(w.find_roles_by_name("Host").role_ids, ["R3", "R4"])          # not unique: caller stops
        self.assertEqual(w.find_roles_by_name("Cook").role_ids, [])
        self.assertEqual(w.find_by_custom_id("RF1-7").employee_ids, ["A"])        # exact custom ID only
        self.assertTrue(all(c[1].startswith("https://api.clover.com/v3/merchants/MD123/") for c in s.calls))
        self.assertFalse(any(c[0] == "POST" for c in s.calls))

    def test_disabled_unless_enabled_and_credentials_per_merchant(self):
        os.environ.pop(ew.ENABLE_ENV, None)
        self.assertIn("not enabled", ew.availability("MD123"))
        os.environ[ew.ENABLE_ENV] = "sandbox"
        try:
            self.assertIn("CLOVER_SANDBOX_API_TOKEN__MD123", ew.availability("MD123"))
            os.environ["CLOVER_SANDBOX_API_TOKEN__MD123"] = "x"
            self.assertIsNone(ew.availability("MD123"))
            self.assertIsNotNone(ew.availability("WP999"))                       # never another merchant's token
        finally:
            os.environ.pop(ew.ENABLE_ENV, None); os.environ.pop("CLOVER_SANDBOX_API_TOKEN__MD123", None)

    def test_set_roles_posts_the_named_role_to_the_same_employee_only(self):
        s = Session(post=Response(200, {"id": "EMP1"}))
        result = writer(s).set_roles("EMP1", ["ROLE_BOH"], name="Anthony W.")
        self.assertEqual((result.outcome, result.employee_id), ("UPDATED", "EMP1"))
        method, url, body, auth = s.calls[0]
        self.assertEqual((method, url, auth), ("POST", "https://apisandbox.dev.clover.com/v3/merchants/MD123/employees/EMP1", "Bearer tok"))
        self.assertEqual(body, {"name": "Anthony W.", "roles": [{"id": "ROLE_BOH"}]})   # name + the one role
        self.assertEqual(len(s.calls), 1)

    def test_read_and_update_reject_different_native_employee_id(self):
        s = Session(post=Response(200, {"id": "OTHER"}),
                    get={"/employees/EMP1": Response(200, {"id": "OTHER", "roles": {"elements": []}})})
        w = writer(s)
        self.assertEqual(w.read_employee("EMP1").problem, ew.READ_ID_MISMATCH)
        self.assertIsNone(w.get_employee("EMP1"))
        result = w.set_roles("EMP1", ["R1"], name="N")
        self.assertEqual(result.outcome, "ID_MISMATCH")
        self.assertEqual(result.employee_id, "OTHER")
        self.assertNotIn("id", next(c[2] for c in s.calls if c[0] == "POST"))

    def test_set_roles_never_sends_more_or_fewer_than_one_role(self):
        # Clover keeps one role per employee and drops the others silently (production test C1, 2026-12-17).
        for role_ids in (["ROLE_ADMIN", "ROLE_BOH"], []):
            s = Session(post=Response(200, {"id": "EMP1"}))
            result = writer(s).set_roles("EMP1", role_ids, name="Anthony W.")
            self.assertEqual(result.outcome, "REFUSED")
            self.assertEqual(s.calls, [])
        for response, outcome in ((Response(404, {}), "REFUSED"), (requests.Timeout(), "UNCERTAIN"), (Response(503, {}), "UNCERTAIN")):
            s = Session(post=response)
            self.assertEqual(writer(s).set_roles("EMP1", ["R"], name="N").outcome, outcome)
            self.assertEqual(len(s.calls), 1)                                       # never retried

    def test_role_rename_and_create_requests(self):
        s = Session(post=Response(200, {"id": "R9"}))
        self.assertEqual(writer(s).rename_role("R9", "Cook", "MANAGER").outcome, "UPDATED")
        self.assertEqual(writer(s).create_role("BOH Manager").outcome, "CREATED")
        self.assertEqual(s.calls, [("POST", "https://apisandbox.dev.clover.com/v3/merchants/MD123/roles/R9",
                                    {"name": "Cook", "systemRole": "MANAGER"}, "Bearer tok"),     # tier read from Clover kept
                                   ("POST", "https://apisandbox.dev.clover.com/v3/merchants/MD123/roles",
                                    {"name": "BOH Manager", "systemRole": "EMPLOYEE"}, "Bearer tok")])

    def test_reads_retry_on_rate_limit_writes_never(self):
        ew.HttpCloverEmployeeWriter._sleep = staticmethod(lambda seconds: None)
        s = Session(post=Response(429, {}))
        s.get_sequence = [Response(429, {}), Response(503, {}),
                          Response(200, {"id": "EMP1", "name": "N", "roles": {"elements": [{"id": "R1", "name": "Host"}]}})]
        w = writer(s)
        self.assertEqual(w.get_employee("EMP1").roles, [{"id": "R1", "name": "Host"}])
        self.assertEqual(sum(1 for c in s.calls if c[0] == "GET"), 3)
        self.assertEqual(w.set_roles("EMP1", ["R1"], name="N").outcome, "UNCERTAIN")
        self.assertEqual(sum(1 for c in s.calls if c[0] == "POST"), 1)                    # never retried

    def test_incomplete_role_expansion_is_not_an_empty_role_list(self):
        for malformed in ({}, {"roles": None}, {"roles": {}}, {"roles": {"elements": None}},
                          {"roles": {"elements": [{}]}},
                          {"roles": {"elements": [], "total": 1}},
                          {"roles": {"elements": [], "next": "next-page"}}):
            session = Session(get={"/employees/EMP1": Response(200, {"id": "EMP1", "name": "N", **malformed})})
            result = writer(session).read_employee("EMP1")
            self.assertIsNone(result.view, malformed)
            self.assertEqual(result.problem, ew.READ_UNAVAILABLE)
        explicit_empty = Session(get={"/employees/EMP1": Response(200, {"id": "EMP1", "roles": {"elements": []}})})
        self.assertEqual(writer(explicit_empty).read_employee("EMP1").view.roles, [])

    def test_employee_read_back(self):
        s = Session(get={"/employees/EMP1": Response(200, {"id": "EMP1", "name": "N", "customId": "RF1-3",
                                                          "roles": {"elements": [{"id": "R1", "name": "Trainee"}]}})})
        view = writer(s).get_employee("EMP1")
        self.assertEqual((view.employee_id, view.custom_id, view.roles), ("EMP1", "RF1-3", [{"id": "R1", "name": "Trainee"}]))
        self.assertEqual(s.calls[0][2], {"expand": "roles"})
        self.assertIsNone(writer(Session()).get_employee("NOPE"))

    def test_production_mode_uses_only_the_merchant_own_token(self):
        os.environ[ew.ENABLE_ENV] = "production"
        try:
            os.environ.update(CLOVER_MD_MERCHANT_ID="MD123", CLOVER_MD_API_TOKEN="mdtok", CLOVER_MERCHANT_ID="WP999", CLOVER_API_TOKEN="wptok")
            self.assertIsNone(ew.availability("MD123"))
            self.assertEqual(ew.get_writer("MD123")._token, "mdtok")
            self.assertEqual(ew.get_writer("WP999")._token, "wptok")
            self.assertIsNotNone(ew.availability("OTHER"))
            os.environ["RFONE_CLOVER_TOKEN__OTHER"] = "own"
            self.assertEqual(ew.get_writer("OTHER")._token, "own")                    # dedicated variable first
        finally:
            os.environ.pop("RFONE_CLOVER_TOKEN__OTHER", None)
            for k in (ew.ENABLE_ENV, "CLOVER_MD_MERCHANT_ID", "CLOVER_MD_API_TOKEN", "CLOVER_MERCHANT_ID", "CLOVER_API_TOKEN"):
                os.environ.pop(k, None)

    def test_simulated_clover_is_refused_outside_a_local_database(self):
        os.environ[ew.ENABLE_ENV] = "simulated"; saved = os.environ.get("RFONE_DATABASE_URL")
        try:
            os.environ["RFONE_DATABASE_URL"] = "postgresql://example/rfone"
            self.assertIn("local", ew.availability("MD123"))
        finally:
            os.environ.pop(ew.ENABLE_ENV, None)
            if saved is None: os.environ.pop("RFONE_DATABASE_URL", None)
            else: os.environ["RFONE_DATABASE_URL"] = saved


if __name__ == "__main__":
    unittest.main()
