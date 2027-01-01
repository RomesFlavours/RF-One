"""No secrets, network or database required: UAT invariants for both locations."""
from communications_routes import CHANNEL_MAP, LOCATIONS, STATUSES, make_conversation, aggregate, validate_input

assert LOCATIONS == {"WP": "Winter Park", "MD": "Mount Dora"}
assert "google" in CHANNEL_MAP and "yelp" in CHANNEL_MAP
assert "email" in CHANNEL_MAP and "messenger" in CHANNEL_MAP
assert validate_input("WP", "google", "Hello") is None
assert validate_input("MD", "yelp", "Hello") is None
assert validate_input("UNKNOWN", "google", "Hello") is not None
assert validate_input("MD", "invalid", "Hello") is not None
assert validate_input("WP", "email", "") is not None
wp = make_conversation(location="WP", channel="google", sender="Sample WP", body="TEST", rating=5)
md = make_conversation(location="MD", channel="yelp", sender="Sample MD", body="TEST", rating=3)
assert wp["location"] == "WP" and md["location"] == "MD"
assert wp["outbound_status"] == "not_sent" and md["outbound_status"] == "not_sent"
assert wp["sample"] and md["sample"]
assert "completed" in STATUSES
stats = aggregate([wp, md])
assert stats["WP"]["total"] == stats["MD"]["total"] == 1
assert stats["WP"]["rating"] == 5 and stats["MD"]["rating"] == 3
print("PASS: multi-location UAT model and no-send policy")
