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
    uploads = []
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

print("PASS: no login, four views, WP/MD, AI placeholder, no external integrations")
