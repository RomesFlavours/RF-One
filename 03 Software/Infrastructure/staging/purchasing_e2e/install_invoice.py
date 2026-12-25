"""Overlay the invoice workflow onto the already-running Purchasing staging app.

Preserves staged MyRF, Bank boundary and other modules. Changes only the
Purchase routes for the new MyRF invoice flow, without importing Anthropic.
"""
from pathlib import Path

web=Path("/app/RF-One Web")
app=web/"app.py"
src=app.read_text(encoding="utf-8")
hook='''

# Purchasing Invoice V1 — staged human visual confirmation and Receiving.
from purchasing_invoice_routes import register_invoice_routes as _register_invoice_routes
_register_invoice_routes(
    app, SessionFactory=SessionFactory, require_domain_access=require_domain_access,
    load_current_account=load_current_account, require_csrf=require_csrf,
)
'''
if "from purchasing_invoice_routes import register_invoice_routes" not in src:
    src+=hook
    app.write_text(src,encoding="utf-8")
for name in ("purchasing_routes.py","purchasing_master.py","purchasing_supplier_index.py"):
    if not (web/name).exists():
        raise RuntimeError("Required Purchasing module missing from staged image: "+name)
h=(web/"templates/home.html").read_text(encoding="utf-8")
if 'myrf-menu-title' not in h:
    raise RuntimeError("Unexpected MyRF version; refusing overlay.")
print("Purchasing invoice routes installed while preserving the current MyRF Home.")
