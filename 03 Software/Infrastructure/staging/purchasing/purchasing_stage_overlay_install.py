"""Install Purchasing into the CURRENT staging image without replacing MyRF.

Patch the live image's app registration and the live image's MyRF template;
copying main/home.html would regress staging-specific MyRF features.
The operation runs only at Docker image BUILD, never at request time.
"""
from pathlib import Path

web=Path("/app/RF-One Web")
app=web/"app.py"
src=app.read_text(encoding="utf-8")
hook='''

# Purchasing ACQ-001 / Bank-first staging module; real RF-One login and BANK access.
from purchasing_routes import register_purchasing_routes as _register_purchasing_routes
_register_purchasing_routes(
    app, SessionFactory=SessionFactory, require_domain_access=require_domain_access,
    load_current_account=load_current_account, require_csrf=require_csrf,
)
'''
if "from purchasing_routes import register_purchasing_routes" not in src:
    src += hook
    app.write_text(src,encoding="utf-8")
home=web/"templates/home.html"
page=home.read_text(encoding="utf-8")
needle='<h2 class="myrf-menu-title">RF-One modules</h2>'
card='''<section class="home-stack" aria-label="Purchasing module">
{% if bank_available or account.is_admin %}
  <a class="domain-card domain-card-released" href="/purchasing">
    <div class="domain-name">Purchasing · Acquisti</div>
    <div class="domain-description">Suppliers (Bank WHO) · Invoices · Receiving — staging</div>
  </a>
{% endif %}
</section>
'''
if 'href="/purchasing"' not in page:
    if needle not in page:
        raise SystemExit("New MyRF menu marker absent; refusing overlay")
    page=page.replace(needle,needle+"\n"+card)
    home.write_text(page,encoding="utf-8")
print("Purchasing route mounted in existing staging app; MyRF home preserved.")
