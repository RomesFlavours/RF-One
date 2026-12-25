"""Install Purchasing on existing MyRF staging without changing Bank.

Changes the staging-image files at Docker build time only. An explicit
PURCHASING domain appears through the existing MyRF dynamic Home registry.
Never make Purchasing depend on BANK access or modify Banking routes.
"""
from pathlib import Path

web = Path("/app/RF-One Web")
registry = web / "domain_registry.py"
reg = registry.read_text(encoding="utf-8")
needle = "DOMAINS: tuple[DomainDefinition, ...] = ("
entry = '''    DomainDefinition(
        code="PURCHASING", display_name="Purchasing · Acquisti",
        description="Suppliers, invoice processing and physical receiving (staging pilot).",
        future_path="/purchasing", link="/purchasing",
    ),
'''
if 'code="PURCHASING"' not in reg:
    if needle not in reg:
        raise RuntimeError("Domain registry marker missing; refusing staging overlay")
    registry.write_text(reg.replace(needle, needle + "\n" + entry, 1), encoding="utf-8")

app = web / "app.py"
src = app.read_text(encoding="utf-8")
hook = '''

# ACQ-001: independent Purchasing domain, without any dependency on Bank.
from purchasing_routes import register_purchasing_routes as _register_purchasing_routes
_register_purchasing_routes(
    app, SessionFactory=SessionFactory, require_domain_access=require_domain_access,
    load_current_account=load_current_account, require_csrf=require_csrf,
)
'''
if "from purchasing_routes import register_purchasing_routes" not in src:
    src += hook
    app.write_text(src, encoding="utf-8")
publisher_hook = '''

# Optional Purchasing catalog evidence publication; never affects Bank core.
from purchasing_stage_catalog_hook import register_staging_catalog_publisher
register_staging_catalog_publisher(app, SessionFactory)
'''
src = app.read_text(encoding="utf-8")
if "from purchasing_stage_catalog_hook import register_staging_catalog_publisher" not in src:
    app.write_text(src + publisher_hook, encoding="utf-8")

home = (web / "templates/home.html").read_text(encoding="utf-8")
if '<h2 class="myrf-menu-title">RF-One modules</h2>' not in home:
    raise RuntimeError("Unexpected MyRF Home version; refusing staging overlay")
# Do not edit Home: the canonical Domain registry + access grant populate
# its normal RF-One modules list, below the new MyRF dashboard.
print("Independent Purchasing registered; MyRF Home preserved; Bank untouched.")

# Management staging has a fail-closed URL allowlist. Only grant the
# authenticated Purchasing routes, never enable Bank/production write paths.
guard = web / "staging_guard.py"
g = guard.read_text(encoding="utf-8")
patch = """
# PURCHASING_STAGING_OPT_IN_001: protected Purchasing routes only.
SAFE_EXACT.add("/purchasing")
SAFE_PREFIXES = SAFE_PREFIXES + ("/purchasing/",)
"""
if "PURCHASING_STAGING_OPT_IN_001" not in g:
    if 'SAFE_EXACT = {' not in g or 'SAFE_PREFIXES = (' not in g:
        raise RuntimeError("Unexpected staging guard; refusing access expansion")
    guard.write_text(g + patch, encoding="utf-8")
print("Purchasing allowed by Management staging guard; unrelated paths unchanged.")
