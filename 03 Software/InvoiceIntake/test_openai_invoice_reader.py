"""Mock-only tests for the OpenAI Responses invoice reader; never calls the API."""
import json
import tempfile
import unittest
from pathlib import Path
from providers import openai_invoice_reader as ai


def canned(invoices):
    return json.dumps({"output": [{"content": [{
        "type": "output_text",
        "text": json.dumps({"invoices": invoices})
    }]}]}).encode("utf-8")


def invoice(*, complete=True):
    return {
        "header": {key: None for key in ai.HEADER_KEYS},
        "amounts": {key: None for key in ai.AMOUNT_KEYS},
        "lines": [{key: None for key in ai.LINE_KEYS}],
        "pages": [1], "complete": complete, "issues": [],
    }


class OpenAIContractTests(unittest.TestCase):
    def test_schema_rejects_extra_properties(self):
        self.assertFalse(ai.SCHEMA["additionalProperties"])
        self.assertEqual(ai.SCHEMA["required"], ["invoices"])
        self.assertEqual(len(ai.SCHEMA["properties"]["invoices"]["items"]["required"]), 6)

    def test_source_photo_is_sent_with_no_storage(self):
        with tempfile.TemporaryDirectory() as d:
            photo = Path(d) / "invoice.jpg"
            photo.write_bytes(b"test-fixture-not-real-image")
            part = ai._input_part(photo)
            self.assertEqual(part["type"], "input_image")
            self.assertTrue(part["image_url"].startswith("data:image/jpeg;base64,"))
            self.assertEqual(part["detail"], "high")
        def fake_post(request):
            payload = json.loads(request.data)
            self.assertEqual(payload["store"], False)
            self.assertEqual(payload["model"], "test-model")
            self.assertEqual(payload["text"]["format"]["type"], "json_schema")
            self.assertNotIn("anthropic", json.dumps(payload).lower())
            return canned([invoice()])
        result = ai._call_openai(part, api_key="test-key", model="test-model", post=fake_post)
        self.assertEqual(len(result["invoices"]), 1)

    def test_read_image_marks_missing_pages_for_review(self):
        with tempfile.TemporaryDirectory() as d:
            photo = Path(d) / "page1.png"
            photo.write_bytes(b"synthetic")
            out = ai.read_document(str(photo), api_key="test-key", model="test-model",
                post=lambda req: canned([invoice(complete=False)]))
        self.assertEqual(out.method, ai.METHOD)
        self.assertEqual(out.pages_total, 1)
        self.assertEqual(len(out.invoices), 1)
        self.assertTrue(out.invoices[0].conflicts)

    def test_no_invoice_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            photo = Path(d) / "no_invoice.jpeg"
            photo.write_bytes(b"synthetic")
            with self.assertRaisesRegex(Exception, "No identifiable invoices"):
                ai.read_document(str(photo), api_key="test-key", model="test-model",
                    post=lambda req: canned([]))


if __name__ == "__main__":
    unittest.main()
