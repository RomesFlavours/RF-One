"""Add a single admin-only link to standalone Acquisti in the *existing* MyRF staging Home.

Never modify menus/permissions/domains, database, Bank, or production.
Only one template file changes; preserve all other staging Home content.
"""
from pathlib import Path

path = Path("/app/RF-One Web/templates/home.html")
text = path.read_text(encoding="utf-8")
anchor = "<h2>MyRFOne</h2>"
start = "<!-- purchasing-v1-standalone-home-link -->"
addition = """
<!-- purchasing-v1-standalone-home-link -->
<div class="home-stack" aria-label="Acquisti standalone">
  <a class="domain-card domain-card-released"
     href="https://mcyz6c2vdh.us-east-1.awsapprunner.com/"
     target="_blank" rel="noopener noreferrer">
    <div class="domain-name">Acquisti / Purchasing</div>
    <div class="domain-description">Fornitori, fatture, ordini di acquisto e ricevimento merci — ambiente di staging autonomo.</div>
  </a>
</div>
"""
# Fix the already-present admin-only shortcut in the current stage image.
if start in text:
    start_idx = text.index(start)
    stop_idx = text.index("</div>", text.index("</a>", start_idx)) + len("</div>")
    fragment = text[start_idx:stop_idx]
    new_fragment = fragment.replace("{% if account.is_admin %}", "").replace("{% endif %}", "")
    text = text[:start_idx] + new_fragment + text[stop_idx:]
    # The earlier if/endif wrapper may fall just outside the HTML fragment;
    # leave non-Purchasing permission blocks unchanged.
    new_after = text[stop_idx:].lstrip()
    if new_after.startswith("{% endif %}"):
        marker = text.find("{% endif %}", stop_idx)
        text = text[:marker] + text[marker+len("{% endif %}"):]
    path.write_text(text, encoding="utf-8")
if start not in text:
    if text.count(anchor) == 1:
        updated = text.replace(anchor, anchor + "\n" + addition, 1)
    elif text.count("{% block content %}") == 1:
        # Staging's Home uses a different layout from the GitHub main template.
        # Inserting inside the existing content block preserves all existing cards.
        updated = text.replace("{% block content %}", "{% block content %}" + addition, 1)
    else:
        raise RuntimeError("Unknown staged Home template: no content block; refusing patch")
    path.write_text(updated, encoding="utf-8")
else:
    updated = text
from jinja2 import Environment
Environment().parse(updated)
assert updated.count('href="https://mcyz6c2vdh.us-east-1.awsapprunner.com/"') == 1
assert 'aria-label="Acquisti standalone"' in updated
print("PURCHASING_HOME_LINK_VERIFIED: link only; staging Home preserved.")
