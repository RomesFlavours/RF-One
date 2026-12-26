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


# Minimal invoice-first alignment inside the current staging image. The
# source branch carries the permanent correction; this is a surgical patch
# so that a newer staging image is not overwritten with older Data Store code.
repo=Path("/app/RF-One Data Store/rfone_data_store/purchasing/repository.py")
code=repo.read_text(encoding="utf-8")
old="is_extra_item=receiving_line.purchase_order_line_id is None,"
new=("is_extra_item=(receiving_line.purchase_order_line_id is None\n"
     "                       and receiving_line.purchase_line_id is None),")
if old in code:
    repo.write_text(code.replace(old,new,1),encoding="utf-8")
elif new not in code:
    raise RuntimeError("Unexpected Receiving reconciliation version; refusing staging patch")
model=Path("/app/RF-One Data Store/rfone_data_store/models.py")
src=model.read_text(encoding="utf-8")
old_check='"purchase_order_line_id IS NOT NULL OR photo_evidence IS NOT NULL"'
new_check='"purchase_order_line_id IS NOT NULL OR purchase_line_id IS NOT NULL OR photo_evidence IS NOT NULL"'
if old_check in src:
    model.write_text(src.replace(old_check,new_check,1),encoding="utf-8")
elif new_check not in src:
    raise RuntimeError("Unexpected Receiving model constraint; refusing staging patch")
print("Canonical invoice-backed receiving reconciler and model aligned in staging.")
