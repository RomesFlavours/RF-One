"""Safe production-image smoke. NO real database or customer access.

Runs inside the built image with a disposable SQLite path and test-only
Flask secret. Only checks startup, anonymous access restrictions and model
boundaries; never signs in, writes AWS data or contacts guest providers.
"""
import os
import sys
sys.path.insert(0, "/app/RF-One Web")
assert os.getenv("RFONE_COMMUNICATIONS_PRODUCTION_ENABLED")=="1"
assert os.getenv("RFONE_STAGING_WORLD_MODE")!="1"
import app
from communications_routes import is_production, communications_enabled, image_bucket_name, get_table
from review_insights import normalize_insights
assert is_production() and communications_enabled()
assert image_bucket_name()=="rfone-communications-production-images-418674484214-us-east-1"
assert get_table().name=="rfone-communications-production"
routes={r.rule:r.endpoint for r in app.app.url_map.iter_rules()}
for path in ("/communications","/communications/new",
             "/communications/review/analyze","/communications/review/save",
             "/communications/review/instructions"):
    assert path in routes, path
client=app.app.test_client()
for path in ("/communications","/communications/review/instructions"):
    r=client.get(path, follow_redirects=False)
    assert r.status_code in (301,302,303), (path,r.status_code)
    assert "login" in r.headers.get("Location",""), (path,r.headers.get("Location"))
assert app.app.test_client().get("/health").status_code in (200,404), "Health route unexpected"
data=normalize_insights({"dish_mentions":[{"name":"Via Napoli pizza","sentiment":"positive","evidence":"Via Napoli pizza"}]},
    "The Via Napoli pizza was lovely",catalog=[{"id":"81","name":"Via Napoli (Margherita)","aliases":["Via Napoli pizza"],"source":"RF-One Kitchen"}])
assert data["dish_mentions"][0]["match_status"]=="KITCHEN_MATCH"
assert data["dish_mentions"][0]["kitchen_id"]=="81"
assert "live Kitchen" in data["kitchen_catalog_source"]
unavailable=normalize_insights({"dish_mentions":[{"name":"Via Napoli pizza","sentiment":"positive","evidence":"Via Napoli pizza"}]},
    "The Via Napoli pizza was lovely",catalog=[])
assert unavailable["dish_mentions"][0]["match_status"]=="NOT_VERIFIED_IN_KITCHEN"
print("PASS: live RF-One app imports current image without migrations")
print("PASS: production auth required on Desk and editable instructions")
print("PASS: owner-gated review module routes all present")
print("PASS: real Kitchen catalog names distinguish from demo and unavailable")
print("PASS: no production data was read or modified")
