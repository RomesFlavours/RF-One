"""Do not publish optional Supplier -> Bank snapshot on every MyRF Home load.

Functional Flow First: MyRF Home must render without S3 access or supplier
snapshot work. Supplier changes and dedicated Purchasing page still publish
through the unchanged hook. This is staging-only, no shared database writes.
"""
from pathlib import Path

f=Path("/app/RF-One Web/purchasing_stage_catalog_hook.py")
s=f.read_text(encoding="utf-8")
old='path in ("/", "/purchasing")'
new='path == "/purchasing"'
if s.count(old)==1:
    s=s.replace(old,new,1)
elif s.count(new)==1:
    pass  # Newer staging image already contains the correction.
else:
    raise RuntimeError("Unexpected catalog hook version; refusing stage patch.")
f.write_text(s,encoding="utf-8")
import py_compile
py_compile.compile(str(f),doraise=True)
print("MYRF_HOME_OPTIONAL_CATALOG_SIDE_EFFECT_DISABLED; SUPPLIER_UPDATES_UNCHANGED")
