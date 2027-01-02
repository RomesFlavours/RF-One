"""Read-only smoke test for the canonical RF-One Security System image."""
from pathlib import Path
import os

os.environ.setdefault("RFONE_WEB_TEST_SECRET_KEY", "synthetic-security-release-only-key")
os.environ.setdefault("RFONE_DATABASE_URL", "sqlite:////tmp/rfone-security-release-synthetic.db")
os.environ.setdefault("RFONE_MYRF_RELEASE_MODE", "operational")
os.environ.setdefault("RFONE_REGISTRY_DUPLICATE_WATCH","0")
os.environ.setdefault("RFONE_MONTHLY_STAFF_CHECK","0")

import app as web
from security_system import RP, ORIGIN

routes={p.rule for p in web.app.url_map.iter_rules()}
required={"/login","/security/code","/security/confirm","/security/options",
          "/security/finish","/security/revoke","/security/passkeys"}
assert required <= routes, (required-routes)
assert RP=="rfone.romesflavours.com" and ORIGIN=="https://rfone.romesflavours.com"
assert "security_system_schema" in web.app.extensions
assert "/management/shift" in routes, "Shift regression"

root=Path(__file__).resolve().parents[1]
with web.app.app_context():
    web.app.jinja_env.get_template("login.html")
    web.app.jinja_env.get_template("home.html")
    web.app.jinja_env.get_template("security_passkeys.html")
login=(root/"templates"/"login.html").read_text()
home=(root/"templates"/"home.html").read_text()
js=(root/"static"/"js"/"security-system.js").read_text()
assert all(x in login for x in ('id="rfaccess"','id="rfemail"','id="rfverify"',
                                  'name="username"','name="password"'))
assert "MYRF · STAGING" not in login
assert "Security System</strong>" in home
assert "register a passkey" in home
assert "/security/code" in js and "/security/" in js
assert "rfone_staging_" not in (root/"security_system.py").read_text()
print("SECURITY_SYSTEM_CODE_AND_ROUTES_PASS",flush=True)
