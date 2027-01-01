"""Self-contained, non-AWS acceptance tests for no-password preview."""
from unittest.mock import patch
from preview_app import app

class DummyTable:
    def scan(self, **kw):
        return {"Items": []}

c = app.test_client()
h = c.get("/health")
assert h.status_code == 200
with patch("communications_routes.get_table", lambda: DummyTable()):
    for tab in ("inbox", "customers", "analytics", "settings"):
        r = c.get("/communications?tab=" + tab)
        assert r.status_code == 200, (tab, r.status_code, r.data[-500:])
        assert b"Communications Desk" in r.data
        assert b"STAGING" in r.data
    inbox = c.get("/communications")
    assert b"AI Response" in inbox.data and b"placeholder" in inbox.data.lower()
    assert b"Winter Park" in inbox.data and b"Mount Dora" in inbox.data
    # Review import must be outside the normal Inbox layout, hidden in
    # a native accessible modal opened by a single button.
    assert b'<dialog id="review-import-modal"' in inbox.data
    assert b'id="open-review-import"' in inbox.data
    assert b'id="close-review-import"' in inbox.data
    assert b'importModal.showModal()' in inbox.data
    assert b'if (!importModal.open) return;' in inbox.data
    assert inbox.data.index(b'<dialog id="review-import-modal"') < inbox.data.index(b'class="cd-stats"')
    assert b"Click here and press Ctrl+V" in inbox.data
    assert b"review/analyze" in inbox.data
    settings = c.get("/communications?tab=settings")
    assert b"Not connected" in settings.data
    assert b"Google Reviews" in settings.data and b"Yelp" in settings.data
    assert b"Messenger" in settings.data and b"OpenTable" in settings.data

from io import BytesIO
from PIL import Image
from communications_routes import process_image, validate_input

assert validate_input("WP", "google", "", has_image=True) is None
assert validate_input("MD", "email", "", has_image=False) is not None
canvas = Image.new("RGB", (350, 120), color="white")
img = BytesIO()
canvas.save(img, format="PNG")
img.seek(0)

class FakeUpload:
    filename = "pasted-screenshot.png"
    stream = img

clean = process_image(FakeUpload())
assert clean[:3] == bytes.fromhex("ffd8ff")
assert len(clean) > 100

class FakeS3:
    def __init__(self):
        self.uploads = []
    def put_object(self, **kwargs):
        self.uploads.append(kwargs)

class WritableTestTable(DummyTable):
    created = []
    def put_item(self, **kwargs):
        self.created.append(kwargs["Item"])
    def get_item(self, **kwargs):
        return {"Item": self.created[-1]}

with c.session_transaction() as sess:
    csrf_value = sess["csrf"]
fake_s3 = FakeS3()
fake_table = WritableTestTable()
with patch("communications_routes.get_table", lambda: fake_table), patch("communications_routes.s3", lambda: fake_s3):
    response = c.post("/communications/new",
        data={"csrf_token": csrf_value, "location": "MD", "channel": "yelp", "body": "",
              "sender": "Fictional guest", "image": (BytesIO(img.getvalue()), "screenshot.png")},
        content_type="multipart/form-data")
    assert response.status_code == 302, response.status_code
    assert len(fake_s3.uploads) == 1 and fake_s3.uploads[0]["ServerSideEncryption"] == "AES256"
    assert any(x.get("kind") == "conversation" and x.get("image_key") for x in fake_table.created)
print("PASS: manual image-only upload, private object write, MD, no external sends")


# AI screenshot extraction is genuine at runtime, but unit tests use a stub
# to avoid provider charges and verify the reviewed-save boundary.
import os
from review_intake import normalize_analysis, demo_registry_matches
sample_extraction = normalize_analysis({
    "review_date": "2026-12-30", "stars": 2,
    "review_text": "Giulia was helpful but the pasta arrived cold.",
    "mentioned_names": ["Giulia"],
    "responsibility_area": "BOH",
    "responsibility_reason": "Cold pasta is a kitchen issue",
    "source_channel": "google", "location": "MD", "readability": "complete",
})
assert sample_extraction["review_date"] == "2026-12-30"
assert sample_extraction["stars"] == 2 and sample_extraction["responsibility_area"] == "BOH"
assert sample_extraction["mentioned_names"][0]["registry_name"] == "Giulia Rossi"
dual = normalize_analysis({
    "review_text": "Giulia was helpful but we waited too long for table service. The carbonara arrived cold.",
    "mentioned_names": ["Giulia"], "responsibility_area": "FOH", "stars": 2,
    "review_date": "2026-12-30", "location": "MD",
})
assert dual["responsibility_area"] == "BOTH"
assert "food quality and service" in dual["responsibility_reason"]
assert sample_extraction["registry_source"].startswith("DEMO")
assert normalize_analysis({"review_date": "Dec 30", "stars": None, "review_text": "",
                           "responsibility_area": "unknown"})["review_date"] == ""

class AnalysisTestTable(WritableTestTable):
    def update_item(self, **kwargs):
        return {}
analysis_table = AnalysisTestTable()
analysis_s3 = FakeS3()
with patch("communications_routes.get_table", lambda: analysis_table), \
     patch("review_intake._charge_analysis", lambda table: True), \
     patch("review_intake.analyze_image", lambda image: sample_extraction), \
     patch("communications_routes.s3", lambda: analysis_s3):
    with c.session_transaction() as sess:
        csrf_value = sess["csrf"]
    res = c.post("/communications/review/analyze", data={
        "csrf_token": csrf_value, "image": (BytesIO(img.getvalue()), "review-test.png")
    }, content_type="multipart/form-data")
    assert res.status_code == 200, (res.status_code, res.data[:1000])
    ai_data = res.get_json()
    assert ai_data["ai_model"] == "Amazon Nova Lite"
    assert ai_data["analysis"]["review_text"] == sample_extraction["review_text"]
    assert ai_data["nonce"]
    reviewed = c.post("/communications/review/save", data={
        "csrf_token": csrf_value, "nonce": ai_data["nonce"],
        "image": (BytesIO(img.getvalue()), "review-test.png"),
        "review_date": "2026-12-30", "stars": "2", "location": "MD",
        "source_channel": "google", "responsibility_area": "BOH",
        "responsibility_reason": "cold pasta",
        "mentioned_names": "Giulia",
        "review_text": sample_extraction["review_text"],
    }, content_type="multipart/form-data")
    assert reviewed.status_code == 200, (reviewed.status_code, reviewed.data[:1000])
    assert reviewed.get_json()["ok"]
    saved = [x for x in analysis_table.created if x.get("entry_method") == "screenshot_ai"]
    assert len(saved) == 1 and saved[0]["location"] == "MD"
    assert saved[0]["review_date"] == "2026-12-30" and saved[0]["rating"] == 2
    assert saved[0]["responsibility_area"] == "BOH"
    assert saved[0]["mentioned_names"][0]["registry_id"] == "DEMO-FOH-001"
    assert saved[0]["outbound_status"] == "not_sent"
    assert len(analysis_s3.uploads) == 1
print("PASS: extracted screenshot -> human review -> saved record, names DEMO Registry, no AI reply")

print("PASS: no login, four views, WP/MD, AI placeholder, no external integrations")
