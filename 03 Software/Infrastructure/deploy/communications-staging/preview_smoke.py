"""Self-contained, non-AWS acceptance tests for no-password preview."""
from unittest.mock import patch
from preview_app import app

class DummyTable:
    def scan(self, **kw):
        return {"Items": []}

c = app.test_client()
a = c.get("/communications")
assert a.status_code == 403, a.status_code
h = c.get("/health")
assert h.status_code == 200
grant = c.get("/communications?preview=" + __import__("os").environ["COMMUNICATIONS_PREVIEW_ACCESS_TOKEN"])
assert grant.status_code == 302, grant.status_code
assert grant.headers["Location"].endswith("/communications")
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
print("PASS: anonymous blocked, one-click link works, four views, WP/MD, AI placeholder")
