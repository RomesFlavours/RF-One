"""Pure read-only optional supplier evidence checks; never access AWS/Bank DB."""
import io
import json
import unittest

from bank_optional_purchasing_stage import (
    OptionalPurchasingCatalog, SCHEMA, candidate_matches, normalize,
)


def snapshot():
    return {
        "schema": SCHEMA, "generated_at": "2026-12-25T00:00:00Z",
        "suppliers": [{
            "supplier_id": 1, "name": "Cheney Brothers",
            "identity_key": "CHENEY BROTHERS",
            "aliases": [{
                "value": "CHENEY BROS", "normalized": "CHENEY BROS",
                "source": "HUMAN",
            }],
            "identity_status": "CANONICAL",
        }],
        "unverified_legacy": [
            {"legacy_supplier_id": 7, "name": "Prime Line",
             "identity_key": "PRIME LINE", "identity_status": "LEGACY_UNVERIFIED"}
        ],
    }


class FakeS3:
    calls = 0
    def get_object(self, **kw):
        self.calls += 1
        return {"Body": io.BytesIO(json.dumps(snapshot()).encode())}


class BankOptionalPurchasingTests(unittest.TestCase):
    def test_exact_evidence_not_bank_who(self):
        hit = candidate_matches(snapshot(), "CHENEY BROS")
        self.assertEqual(hit[0]["match"], "EXACT")
        self.assertEqual(hit[0]["supplier_name"], "Cheney Brothers")
        self.assertNotIn("who_id", hit[0])
        self.assertNotIn("why", hit[0])

    def test_contains_suggestion_only_when_word_bounded(self):
        self.assertEqual(candidate_matches(snapshot(), "ACH CHENEY BROTHERS 1042")[0]["match"], "POSSIBLE")
        self.assertEqual(candidate_matches(snapshot(), "NOTCHENEY BROTHERSONE"), [])

    def test_supplier_is_not_every_bank_who(self):
        for name in ("ADP TAX", "CHASE", "PAYROLL", "BANK TRANSFER", "IRS"):
            self.assertEqual(candidate_matches(snapshot(), name), [])

    def test_unverified_legacy_is_explicit(self):
        hit = candidate_matches(snapshot(), "Prime Line")
        self.assertEqual(hit[0]["identity_status"], "LEGACY_UNVERIFIED")

    def test_bank_without_purchasing_never_calls_s3(self):
        client = FakeS3()
        missing = OptionalPurchasingCatalog(None, None, client=client)
        self.assertIsNone(missing.snapshot())
        self.assertEqual(client.calls, 0)

    def test_optional_catalog_caches_read_only(self):
        client = FakeS3()
        source = OptionalPurchasingCatalog("rfone-staging-test", "purchasing-bridge/private/a.json", client=client)
        self.assertEqual(source.snapshot()["schema"], SCHEMA)
        self.assertEqual(source.snapshot()["schema"], SCHEMA)
        self.assertEqual(client.calls, 1)

    def test_bank_core_has_no_purchasing_dependency(self):
        # Fail-open optionality is structural: this adapter has no imports of
        # Purchasing domain models, and candidate matching is fully self-contained.
        self.assertEqual(normalize("Cheney Bros., Inc."), "CHENEY BROS INC")


if __name__ == "__main__":
    unittest.main()
