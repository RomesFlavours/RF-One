"""Self-contained, non-AWS acceptance tests for no-password preview."""
from unittest.mock import patch
from preview_app import app

class DummyTable:
    def get_item(self, **kw):
        return {}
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
    instructions_page = c.get("/communications/review/instructions")
    assert instructions_page.status_code == 200, instructions_page.status_code
    assert b"Review Analysis Instructions" in instructions_page.data
    assert b"Save new revision" in instructions_page.data
    settings = c.get("/communications?tab=settings")
    assert b"Review Analysis Instructions" in settings.data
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
from review_guidelines import DEFAULTS, guidance, update_guidance
from review_insights import normalize_insights
review_about_portion = (
    "The Fettuccine Alfredo was delicious and the staff were delightful. "
    "I wish the pasta portion size was a little bigger."
)
sample_insights = normalize_insights({
    "summary": "A happy guest who wants a larger pasta portion.",
    "dish_mentions": [{"name": "Fettuccine Alfredo", "sentiment": "positive", "evidence": "Fettuccine Alfredo"}],
    "praises": [{"topic": "Pasta flavor", "detail": "Liked the food", "evidence": "delicious"},
                {"topic": "Service", "detail": "Liked the people", "evidence": "staff were delightful"}],
    "criticisms": [{"topic": "Portion size", "detail": "Desired more pasta", "evidence": "pasta portion size was a little bigger"}],
    "expectations": [{"expectation": "Larger pasta serving", "evidence": "I wish the pasta portion size was a little bigger"}],
    "operational_implications": [], "educational_points": [
        {"point": "Explain four-course Italian dining", "why_relevant": "Portion expectations"}],
}, review_about_portion)
assert sample_insights["dish_mentions"][0]["match_status"] == "DEMO_MAPPED"
alias_review = "The Via Napoli pizza was great but I wish the pasta portion size was a little bigger."
alias_insights = normalize_insights({
    "dish_mentions": [{"name": "Via Napoli pizza","sentiment": "positive","evidence":"Via Napoli pizza"}],
    "operational_implications": [
        {"area":"BOH","type":"portion size","finding":"Check pasta portion size","certainty":"hypothesis"},
        {"area":"FOH","type":"portion expectations","finding":"Explain Italian portions","certainty":"hypothesis"}
    ]
},alias_review)
assert alias_insights["dish_mentions"][0]["match_status"] == "DEMO_MAPPED"
assert len(alias_insights["operational_implications"]) == 2
assert {x["type"] for x in alias_insights["operational_implications"]} == {
    "portion_standard_check","foh_educational_opportunity"}
assert any(x["area"]=="BOH" and x["type"]=="portion_standard_check" for x in sample_insights["operational_implications"])
assert any(x["area"]=="FOH" and x["type"]=="foh_educational_opportunity" and x["certainty"]=="hypothesis" for x in sample_insights["operational_implications"])
assert sample_insights["kitchen_catalog_source"].startswith("DEMO")
assert all("evidence" not in item or not item["evidence"] or item["evidence"] in review_about_portion
           for item in sample_insights["criticisms"])
class RulesTable:
    def __init__(self):
        self.items={}
    def get_item(self, **kwargs):
        row=self.items.get(kwargs["Key"]["id"])
        return {"Item":row} if row else {}
    def put_item(self, **kwargs):
        self.items[kwargs["Item"]["id"]]=kwargs["Item"]
    def scan(self, **kwargs):
        return {"Items":[x for x in self.items.values() if x.get("kind")=="guidance_revision"]}

rules_table=RulesTable()
current=guidance(rules_table)
assert current["version"] == 0 and "antipasto" in current["sections"]["italian_dining"].lower()
revision=update_guidance(rules_table,DEFAULTS,0,"Test Manager")
assert revision["version"]==1
assert guidance(rules_table)["version"]==1
print("PASS: versioned editable business guidance and portion BOH/FOH hypotheses")
analysis_table = AnalysisTestTable()
analysis_s3 = FakeS3()
with patch("communications_routes.get_table", lambda: analysis_table), \
     patch("review_intake._charge_analysis", lambda table: True), \
     patch("review_intake.analyze_image", lambda image: sample_extraction), \
     patch("review_intake.guidance", lambda table: {"version": 0, "sections": {"italian_dining": "Test only"}}), \
     patch("review_intake.analyze_insights", lambda text, instructions: sample_insights), \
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
        "insights_json": __import__("json").dumps(sample_insights), "guidelines_version": "0",
    }, content_type="multipart/form-data")
    assert reviewed.status_code == 200, (reviewed.status_code, reviewed.data[:1000])
    assert reviewed.get_json()["ok"]
    saved = [x for x in analysis_table.created if x.get("entry_method") == "screenshot_ai"]
    assert len(saved) == 1 and saved[0]["location"] == "MD"
    assert saved[0]["review_date"] == "2026-12-30" and saved[0]["rating"] == 2
    assert saved[0]["responsibility_area"] == "BOH"
    assert saved[0]["mentioned_names"][0]["registry_id"] == "DEMO-FOH-001"
    assert saved[0]["outbound_status"] == "not_sent"
    assert saved[0]["review_insights"]["summary"]
    assert saved[0]["review_insights"]["educational_points"]
    assert len(analysis_s3.uploads) == 1
print("PASS: extracted screenshot -> human review -> saved record, names DEMO Registry, no AI reply")

print("PASS: no login, four views, WP/MD, AI placeholder, no external integrations")
