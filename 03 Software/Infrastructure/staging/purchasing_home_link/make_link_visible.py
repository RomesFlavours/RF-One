"""Fix MyRF staging Purchasing link hidden for non-admin users.

This only changes the already inserted standalone shortcut. It never touches
roles, permissions, Bank, RFOne financial data, or production.
"""
from pathlib import Path
from jinja2 import Environment

p=Path("/app/RF-One Web/templates/home.html")
s=p.read_text(encoding="utf-8")
start="<!-- purchasing-v1-standalone-home-link -->"
opening=start+"\n{% if account.is_admin %}\n<div class=\"home-stack\""
if s.count(opening)!=1:
    raise RuntimeError("Expected previously deployed staging Purchasing card absent.")
s=s.replace(opening,start+"\n<div class=\"home-stack\"",1)
anchor="    <div class=\"domain-description\">Fornitori, fatture, ordini di acquisto e ricevimento merci — ambiente di staging autonomo.</div>\n  </a>\n</div>\n{% endif %}"
if s.count(anchor)!=1:
    raise RuntimeError("Expected Purchasing card closing guard absent.")
s=s.replace(anchor,anchor.replace("\n{% endif %}",""),1)
Environment().parse(s)
if s.count('href="https://mcyz6c2vdh.us-east-1.awsapprunner.com/"')!=1:
    raise RuntimeError("Expected one Purchasing destination.")
p.write_text(s,encoding="utf-8")
print("PURCHASING_HOME_VISIBLE_TO_ALL_AUTHENTICATED_STAGE_USERS; OTHER_HOME_CARDS_UNCHANGED.")
