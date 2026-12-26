"""Keep MyRF staging Home intact; expose a link to standalone Purchasing.

No changes to Bank/Registry/permissions/database/production. Navigation only.
"""
from pathlib import Path
from jinja2 import Environment

p=Path("/app/RF-One Web/templates/home.html")
before=p.read_text(encoding="utf-8")
marker="<!-- purchasing-v1-standalone-home-link -->"
url="https://mcyz6c2vdh.us-east-1.awsapprunner.com/"
block="""<!-- purchasing-v1-standalone-home-link -->
<div class="home-stack" aria-label="Acquisti standalone">
  <a class="domain-card domain-card-released" href="https://mcyz6c2vdh.us-east-1.awsapprunner.com/" target="_blank" rel="noopener noreferrer">
    <div class="domain-name">Acquisti / Purchasing</div>
    <div class="domain-description">Fornitori, fatture, ordini di acquisto e ricevimento merci — staging autonomo.</div>
  </a>
</div>
"""
if marker in before:
    # Previous shortcut: admin-only wrapper precedes marker. Replace ONLY
    # that wrapper and its accompanying card; never touch another if block.
    point=before.index(marker)
    opener="{% if account.is_admin %}"
    start=before.rfind(opener,0,point)
    if start<0 or before[start+len(opener):point].strip():
        raise RuntimeError("Unexpected shortcut wrapper; do not patch.")
    after=before.index("</a>",point)+len("</a>")
    closing=before.index("</div>",after)+len("</div>")
    rest=before[closing:]
    endif="{% endif %}"
    if not rest.lstrip().startswith(endif):
        raise RuntimeError("Shortcut closing endif not found; do not patch.")
    ending=closing+len(rest)-len(rest.lstrip())+len(endif)
    updated=before[:start]+block+before[ending:]
else:
    anchor="<h2>MyRFOne</h2>"
    if before.count(anchor)==1:
        updated=before.replace(anchor,anchor+"\n"+block,1)
    elif before.count("{% block content %}")==1:
        updated=before.replace("{% block content %}","{% block content %}\n"+block,1)
    else:
        raise RuntimeError("Unknown MyRF Home layout; no changes.")
Environment().parse(updated)
assert updated.count(url)==1
assert updated.count(marker)==1
p.write_text(updated,encoding="utf-8")
print("PURCHASING_LINK_VISIBLE_FOR_AUTHENTICATED_STAGE_ACCOUNTS")
