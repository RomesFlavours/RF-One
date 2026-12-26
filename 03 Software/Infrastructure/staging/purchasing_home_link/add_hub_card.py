"""Insert standalone Purchasing in the REAL RF-One Staging workspace.

The root URL is served by staging_hub.py, which replaces the 'home' route.
Earlier template-only overlays changed a page not displayed at '/'.
This patch changes exactly one navigation entry in the staging hub.
No shared tables, Bank, Registry, permissions or production writes.
"""
from pathlib import Path
import py_compile

f=Path("/app/RF-One Web/staging_hub.py")
s=f.read_text(encoding="utf-8")
anchor='"description":"Your released role-based home and responsibilities."}]'
already='"title":"Acquisti / Purchasing"'
if already not in s:
    if s.count(anchor)!=1:
        raise RuntimeError("Unexpected staging hub version; refusing modification")
    new=anchor+'''
        mods.append({"title":"Acquisti / Purchasing",
                     "href":"https://mcyz6c2vdh.us-east-1.awsapprunner.com/",
                     "status":"STAGING · ORDINI & FATTURE", "external":True,
                     "description":"Fornitori, ordini di acquisto, fatture, revisione OpenAI e ricevimento merci. Applicazione autonoma."})
'''
    s=s.replace(anchor,new,1)
if s.count(already)!=1:
    raise RuntimeError("Expected exactly one Purchasing card in hub module list")
if "app.view_functions[\"home\"] = hub" not in s:
    raise RuntimeError("This is not the active staging Home; refusing change")
f.write_text(s,encoding="utf-8")
py_compile.compile(str(f),doraise=True)
print("ACTUAL_STAGING_HUB_PURCHASING_CARD_VERIFIED")
